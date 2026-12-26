import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import contextlib
import copy
import io
import json
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.util import Pt
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
except ImportError as exc:
    raise RuntimeError("Install Pillow, PyMuPDF and python-pptx to exercise the talk pipeline") from exc


run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "engine" / "panicle_talk.py"


def dump(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def load(path):
    return json.loads(path.read_bytes())


def paper_with_plate(path):
    # A synthetic root phenotype sketch, explicitly labeled as a diagram.
    im = Image.new("RGB", (450, 150), "#F4F7F2")
    pen = ImageDraw.Draw(im)
    for x in (80, 190, 290, 380):
        pen.line((x, 35, x, 130), "#6F4932", width=5)
        pen.line((x, 74, x-15, 115), "#6F4932", width=3)
        pen.ellipse((x-28, 8, x+2, 40), "#087566")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    with fitz.open() as doc:
        page = doc.new_page(width=480, height=400)
        page.insert_image(fitz.Rect(60, 90, 420, 210), stream=buf.getvalue())
        page.insert_text((60, 230), "Fig. 3. Schematic of root scoring under water stress.")
        doc.save(str(path))


def research_pages():
    def slide(kind, title, sources, **data):
        return {"kind": kind, "title": title, "sources": sources, "seconds": 40,
                "notes": {"explain": title, "guide": "Trace the treatment and the outcome.",
                          "transition": "Consider the limits of the field trial."}, **data}
    chart = {"type": "column", "unit": "t/ha", "points": [
        {"label": "Drought", "value": "−0.72", "source": "e3"},
        {"label": "Irrigation", "value": "0.25", "source": "e4"}]}
    return [
        slide("cover", "Rice in a dry season", ["e1"], bullets=["Water availability at flowering"]),
        slide("columns", "Water supply separated the treatment plots", ["e2"],
              columns=[{"heading": "Drought", "lines": ["Water was withheld.", "Soil dried during flowering."]},
                       {"heading": "Irrigation", "lines": ["Water was supplied through flowering."]}]),
        slide("metrics", "Grain yield responded differently across treatments", ["e3", "e4"],
              metrics=[dict(point, unit=chart["unit"]) for point in chart["points"]],
              bullets=["Values show signed changes from the reference plots."]),
        slide("chart", "The yield change was negative under drought", ["e3", "e4"],
              chart=chart, bullets=["The change under drought was −0.72 t/ha."]),
        slide("figure", "Root scoring followed a common protocol", ["e5"],
              figure={"id": "f1", "type": "schematic", "caption": "Fig. 3. Root scoring protocol."}),
        slide("schematic", "Sampling linked water supply to harvest", ["e2"],
              steps=["Assign water supply", "Score roots", "Measure grain yield"]),
        slide("claim", "The finding applies to these plots", ["e2"], bullets=["Repeat the trial across seasons."])
    ]


class TalkDelivery(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(crop_workspace()))
        base = folder
        self.raw, self.work, self.out = [base / x for x in ("input", "working", "output")]
        self.raw.mkdir()
        self.receipt = self.out / "result.json"
        self.index = self.work / "paper_index.json"
        self.spec = self.work / "deck_spec.json"
        self.audit = self.out / "slide_audit.json"
        self.deck = self.out / "talk.pptx"
        self.case = {"case_id": 0, "duration_seconds": 280, "slide_count": 7}
        dump(self.raw / "case.json", self.case)
        (self.raw / "task.md").write_bytes(b"Present the rice field trial to crop scientists.")
        (self.raw / "article.md").write_bytes(
            b"# Rice in a dry season\n\nWater supply separated the treatment plots. "
            b"Water was withheld or supplied during flowering. Root scoring preceded harvest.\n")
        (self.raw / "grain.csv").write_bytes(
            b"treatment,change,unit\nDrought,-0.72,t/ha\nIrrigation,0.25,t/ha\n")
        paper_with_plate(self.raw / "roots.pdf")

    def call(self, step, code=0):
        result = run_cli(CLI, step, self.raw, self.work, self.out)
        report = load(self.receipt)
        self.assertEqual(result.returncode, code, (result.stderr, report))
        self.assertEqual(report["status"], "completed" if step == "verify" and code == 0 else "partial")
        self.assertIs(type(report["case_id"]), int)
        self.assertEqual(report["case_id"], 0)
        return report

    def prepare(self):
        self.call("init")
        plan = load(self.spec)
        plan["pages"] = research_pages()
        dump(self.spec, plan)
        return plan

    def test_annotated_short_plan_keeps_case_budget_and_readonly_author_copy(self):
        self.call("init")
        plan = {"pages": research_pages(), "case_id": "comment", "explanation": "Agronomy seminar"}
        plan["pages"][0].pop("notes")
        plan["pages"][1]["notes"]["annex"] = {"field_code": "017"}
        plan["pages"][2]["metrics"][0]["analysis"] = {"n": 6}
        dump(self.spec, plan)
        self.assertEqual(run_cli(CLI, "build", self.raw, self.work, self.out, aliases=True).returncode, 0)
        report = self.call("verify")
        self.assertEqual(report["duration_seconds"], 280)
        self.assertEqual(load(self.spec), plan)
        first = Presentation(self.deck).slides[0]
        self.assertIn("Introduce the crop", first.notes_slide.notes_text_frame.text)
        self.assertNotIn("017", (self.out / "speaker_notes.md").read_text(encoding="utf8"))

    def test_complete_native_deck_real_template_and_contract(self):
        skin = Presentation()
        skin.slide_width = Pt(930)
        skin.slides.add_slide(skin.slide_layouts[0]).shapes.title.text = "Discard this example"
        skin.save(self.raw / "campus.pptx")
        self.case.update(template="campus.pptx", output_contract={
            "result_schema": {"properties": {"crop": {}, "duration_seconds": {}}},
            "required_files": ["export/rice.pptx", "wireframes.svg"]})
        dump(self.raw / "case.json", self.case)
        original = {p.name: p.read_bytes() for p in self.raw.iterdir()}
        plan = self.prepare()
        self.assertIsNone(load(self.receipt)["crop"])
        self.assertTrue(load(self.index)["templates"]["campus.pptx"]["layouts"])
        self.assertEqual(load(self.index)["figures"]["f1"]["dpi"], 300)
        plan["responses"]["crop"] = "rice"
        dump(self.spec, plan)
        self.call("build")
        result = self.call("verify")
        self.assertEqual(result["crop"], "rice")
        self.assertEqual(result["duration_seconds"], 280)
        deck = Presentation(self.out / result["deck"])
        self.assertEqual(len(deck.slides), 7)
        self.assertEqual(deck.slide_width, Pt(930))
        report = load(self.audit)
        self.assertEqual(report["method"], "wireframe")
        self.assertEqual(report["pages"][3]["chart"]["invertIfNegative"], 0)
        self.assertTrue(report["pages"][3]["chart"]["workbook_matches"])
        self.assertEqual(report["pages"][4]["figure"]["representation"], "schematic")
        self.assertIn("[Schematic]", deck.slides[4]._element.xml)
        self.assertIn("[Schematic]", deck.slides[5]._element.xml)
        self.assertNotIn("[Schematic]", deck.slides[3]._element.xml)
        self.assertTrue((self.out / "wireframes.svg").read_bytes().startswith(b"<svg"))
        for slide in deck.slides:
            self.assertNotIn("Discard this example", slide._element.xml)
            message = slide.notes_slide.notes_text_frame.text
            for text in ("Evidence", "Reading guide", "Explanation", "Transition", "40 s"):
                self.assertIn(text, message)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.raw.iterdir()})
        self.assertEqual(self.call("verify"), result)

    def test_unusable_optional_document_does_not_block_valid_plan(self):
        (self.raw / "broken.pdf").write_bytes(b"truncated PDF")
        self.prepare()
        self.assertTrue(any("broken.pdf" in w for w in load(self.index)["warnings"]))
        self.call("build")
        self.call("verify")
        receipt = load(self.receipt)
        self.assertFalse(receipt["issues"])
        self.assertTrue(any("broken.pdf" in w for w in receipt["warnings"]))

    def test_exact_source_binding_for_each_metric_and_bar(self):
        config = self.prepare()
        for key, value in (("value", "0.72"), ("label", "Irrigation"), ("source", "e4"),
                           ("value", "-0.720"), ("value", "-0.71")):
            with self.subTest(key=key, value=value):
                variant = copy.deepcopy(config)
                variant["pages"][3]["chart"]["points"][0][key] = value
                dump(self.spec, variant)
                self.call("build", 1)
        config["pages"][2]["metrics"][0]["unit"] = "mg/kg"
        dump(self.spec, config)
        self.call("build", 1)

    def test_schematic_cannot_become_an_empirical_figure(self):
        plan = self.prepare()
        plan["pages"][4]["figure"]["type"] = "empirical"
        dump(self.spec, plan)
        self.assertIn("schematic", str(self.call("build", 1)["issues"]))

    def test_disk_geometry_notes_and_numeric_tampering(self):
        self.prepare()
        self.call("build")
        original = self.deck.read_bytes()
        with zipfile.ZipFile(io.BytesIO(original)) as zf:
            parts = {name: zf.read(name) for name in zf.namelist()}
        changes = (("ppt/slides/slide4.xml", b"0.72", b"0.77"),
                   ("ppt/notesSlides/notesSlide3.xml", b"40 s", b"54 s"),
                   ("ppt/slides/slide2.xml", b'<a:off x="0"', b'<a:off x="-500000"'))
        for name, old, new in changes:
            with self.subTest(part=name):
                self.assertIn(old, parts[name])
                with zipfile.ZipFile(self.deck, "w") as zf:
                    for key, value in parts.items():
                        zf.writestr(key, value.replace(old, new, 1) if key == name else value)
                self.call("verify", 1)
                self.deck.write_bytes(original)
                self.call("build")
        self.call("verify")

    def test_source_index_crop_and_audit_are_not_trusted(self):
        self.prepare()
        self.call("build")
        for path in (self.audit, self.index, self.work / "crops" / "f1.png",
                     self.work / "wireframes.svg", self.raw / "grain.csv"):
            with self.subTest(path=path.name):
                before = path.read_bytes()
                if path == self.index:
                    data = load(path)
                    data["evidence"]["e3"]["text"] = "Drought 9.99 t/ha"
                    dump(path, data)
                else:
                    path.write_bytes(before + b"edited")
                self.call("verify", 1)
                path.write_bytes(before)
                self.call("build")

    def test_schema_path_and_routing_errors_leave_partial_result(self):
        config = self.prepare()
        for patch in ({"deck": "../leak.pptx"}, {"responses": {"status": "completed"}},
                      {"layout": 900}, {"pages": [dict(config["pages"][0], steps=["Plant", "Harvest"])]}):
            with self.subTest(patch=patch):
                dump(self.spec, dict(config, **patch))
                self.call("build", 2)
        self.assertFalse((self.out.parent / "leak.pptx").exists())

    def test_empty_inbox_still_checkpoints_and_offers_a_plan(self):
        for name in ("grain.csv", "article.md", "roots.pdf"):
            (self.raw / name).unlink()
        self.call("init")
        self.assertEqual(load(self.spec)["pages"], [])
        self.call("build", 1)
        self.assertFalse(self.deck.exists())

    def test_guide_fixture_and_reproducible_build(self):
        self.case = {"case_id": 0, "duration_minutes": 1.5}
        dump(self.raw / "case.json", self.case)
        (self.raw / "article.md").write_bytes(b"Water stress in rice\n\nWater stress reduced grain yield. "
                                               b"Grain yield fell by 0.72 t/ha.\n")
        self.call("init")
        self.assertEqual(len(load(self.spec)["pages"]), 2)
        self.call("build")
        self.call("verify")
        schema = load(ROOT / "schemas" / "talk-outline.schema.json")
        dump(self.spec, schema["examples"][0])
        self.call("build")
        original = self.deck.read_bytes()
        self.call("build")
        self.assertEqual(original, self.deck.read_bytes())
        self.call("verify")

    def test_chinese_notes_and_empirical_plate_keep_exact_values(self):
        self.case.update(duration_seconds=80, slide_count=2, language="zh")
        dump(self.raw / "case.json", self.case)
        (self.raw / "article.md").write_bytes(
            "水稻温室试验\n\n在 25 °C 下测得叶绿素读数为 41.2 SPAD。".encode("utf-8"))
        plate = Image.new("RGB", (300, 120), "#F9F9F0")
        ImageDraw.Draw(plate).ellipse((15, 35, 280, 85), fill="#537A2D")
        plate.save(self.raw / "leaf.png")
        self.call("init")
        config = load(self.spec)
        self.assertEqual(config["language"], "zh")
        notes = {"explain": "说明温室处理条件。", "guide": "核对叶片读数。", "transition": "讨论生育期的影响。"}
        config["pages"] = [
            {"kind": "cover", "seconds": 40, "title": "水稻温室试验", "bullets": ["叶片生理测定"],
             "sources": ["e1"], "notes": notes},
            {"kind": "figure", "seconds": 40, "title": "叶绿素读数达到 41.2 SPAD", "sources": ["e2"],
             "figure": {"id": "f1", "type": "empirical", "caption": "温室叶片，测定温度为 25 °C。"},
             "notes": notes}]
        dump(self.spec, config)
        self.call("build")
        self.call("verify")
        slide = Presentation(self.deck).slides[1]
        self.assertIn("看图指引", slide.notes_slide.notes_text_frame.text)
        self.assertNotIn("[Schematic]", slide._element.xml)
        self.assertEqual(load(self.audit)["pages"][1]["figure"]["representation"], "empirical")
        config["pages"][1]["figure"]["caption"] = "温室叶片，测定温度为 25 K。"
        dump(self.spec, config)
        self.call("build", 1)

    def test_extra_result_field_required_until_answered(self):
        self.case["output_contract"] = {"required_result_fields": ["location"]}
        dump(self.raw / "case.json", self.case)
        spec = self.prepare()
        self.assertIsNone(self.call("build", 1)["location"])
        self.call("verify", 1)
        spec["responses"]["location"] = "Rice research field"
        dump(self.spec, spec)
        self.call("build")
        self.assertEqual(self.call("verify")["location"], "Rice research field")

    def test_commands_have_help_without_any_inputs(self):
        for verb in ([], ["init"], ["build"], ["verify"]):
            proc = subprocess.run([sys.executable, "-B", CLI, *verb, "--help"], capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0)
            self.assertIn(b"usage", proc.stdout.lower())

    def test_native_three_rule_table_binds_each_treatment_and_value(self):
        plan = self.prepare()
        page = plan["pages"][2]
        page.pop("metrics")
        page.update(kind="table", table={"headers": ["Treatment", "Change", "Unit"],
                    "rows": [["Drought", "−0.72", "t/ha"], ["Irrigation", "0.25", "t/ha"]],
                    "sources": ["e3", "e4"]})
        dump(self.spec, plan)
        self.call("build")
        self.call("verify")
        saved = Presentation(self.deck)
        table, = [s.table for s in saved.slides[2].shapes if s.has_table]
        self.assertEqual(table.cell(1, 1).text, "−0.72")
        self.assertEqual(table.cell(2, 0).text, "Irrigation")
        self.assertEqual(len(table._tbl.xpath(".//a:lnT/a:solidFill")), 3)
        self.assertEqual(len(table._tbl.xpath(".//a:lnB/a:solidFill")), 6)
        self.assertFalse(table._tbl.xpath(".//a:lnL/a:solidFill|.//a:lnR/a:solidFill"))
        evidence = load(self.out / "evidence_map.json")["slides"][2]
        self.assertTrue(evidence["table"]["editable"])
        self.assertEqual([item["sources"] for item in evidence["grounding"]], [["e3"], ["e4"]])
        audit = load(self.audit)
        self.assertGreaterEqual(audit["minimum_contrast"], 4.5)
        self.assertEqual(audit["pages"][2]["table"]["rules"], ["top", "header", "bottom"])
        checks = audit["pages"][2]["contrast"]["checks"]
        self.assertEqual(len([c for c in checks if "field-table/" in c["object"]]), 9)
        table.cell(1, 1).text = "0.75"
        saved.save(self.deck)
        self.assertTrue(self.call("verify", 1)["issues"])

    def test_table_never_invents_a_unit_or_swaps_treatment_arms(self):
        plan = self.prepare()
        page = plan["pages"][2]
        page.pop("metrics")
        page.update(kind="table", table={"headers": ["Treatment", "Change (t/ha)"],
                    "columns": ["treatment", "change"], "rows": [["Drought", "-0.72"], ["Irrigation", "0.25"]]})
        dump(self.spec, plan)
        self.call("build")
        for field, value in (("sources", ["e4", "e3"]), ("rows", [["Drought", "0.25"]]),
                             ("headers", ["Treatment", "Change (kg/ha)"]),
                             ("rows", [["Drought", "-0.720"]])):
            with self.subTest(field=field, value=value):
                changed = copy.deepcopy(plan)
                changed["pages"][2]["table"][field] = value
                dump(self.spec, changed)
                self.call("build", 1)
        plan["pages"][2]["table"]["rows"] = [["Drought"]]
        dump(self.spec, plan)
        self.assertIn("too short", self.call("build", 2)["issues"][0])
