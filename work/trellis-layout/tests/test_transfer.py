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


import copy
import contextlib
import hashlib
from unittest.mock import patch
import io
import json
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from PIL import Image
    from lxml import etree as ET
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.enum.text import MSO_ANCHOR
    from pptx.util import Pt
except ImportError as exc:
    raise RuntimeError("The layout suite requires python-pptx, Pillow and lxml") from exc


run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
ENGINE = Path(__file__).resolve().parents[1] / "engine" / "trellis_layout.py"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def write(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def read(path):
    return json.loads(path.read_bytes())


def unzip(path):
    with zipfile.ZipFile(path) as bag:
        return {item: bag.read(item) for item in bag.namelist()}


def mutate(path, member, change):
    parts = unzip(path)
    parts[member] = change(parts[member])
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bag:
        for key, content in parts.items():
            bag.writestr(key, content)


def table(slide):
    tbl = slide.shapes.add_table(3, 2, Pt(24), Pt(140), Pt(350), Pt(210)).table
    for row, pair in enumerate((("Cultivar", "SPAD"), ("001", "41.2 ± 0.3"), ("002", "38.7 ± 0.1"))):
        for col, value in enumerate(pair):
            c = tbl.cell(row, col)
            c.fill.background()
            c.text = value
            c.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(0, 0, 0)
    return tbl


def picture(slide):
    buf = io.BytesIO()
    image = Image.new("RGB", (210, 90), "#E8DCCA")
    for i in range(140):
        image.putpixel((20+i, 66-i//4), (15, 70, 46))
    image.save(buf, format="PNG")
    buf.seek(0)
    return slide.shapes.add_picture(buf, Pt(350), Pt(200), Pt(230), Pt(230))


class LayoutMigration(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = Path(stack.enter_context(crop_workspace()))
        base = temp
        self.raw, self.work, self.out = [base / d for d in ("inbox", "scratch", "release")]
        self.raw.mkdir()
        self.draft = self.raw / "rice.pptx"
        self.template = self.raw / "faculty.pptx"
        self.receipt = self.out / "result.json"
        self.spec = self.work / "adapt_spec.json"
        self.details = self.out / "transfer_audit.json"
        self.product = self.out / "adapted.pptx"
        self.case = {"draft": self.draft.name, "template": self.template.name, "case_id": "T-4201"}
        write(self.raw / "case.json", self.case)
        (self.raw / "task.md").write_bytes("迁移水稻干旱胁迫结果".encode("utf-8"))
        deck = Presentation()
        self.cover = deck.slides.add_slide(deck.slide_layouts[0])
        self.cover.shapes.title.text = "Rice drought response 2025"
        self.cover.placeholders[1].text = "case_id: T-4201"
        self.trial = deck.slides.add_slide(deck.slide_layouts[1])
        self.trial.shapes.title.text = "Leaf chlorophyll after 7 days"
        self.trial.placeholders[1].text = "SPAD 41.2 at 25 °C\nn = 8"
        self.source = deck
        self.source.save(self.draft)
        self.skin = Presentation()
        self.skin.slide_width = Pt(960)
        self.skin.save(self.template)

    def call(self, stage, expected=0):
        proc = run_cli(ENGINE, stage, self.raw, self.work, self.out)
        result = read(self.receipt)
        self.assertEqual(proc.returncode, expected, (stage, proc.stdout, proc.stderr, result))
        state = "completed" if stage == "verify" and expected == 0 else "partial"
        self.assertEqual(result["status"], state)
        return result

    def finish(self):
        self.call("build")
        return self.call("verify")

    def test_sparse_plan_maps_all_source_pages_independent_of_template_samples(self):
        self.skin.slides.add_slide(self.skin.slide_layouts[0])
        self.skin.save(self.template)
        for day in (10, 14, 20):
            page = self.source.slides.add_slide(self.source.slide_layouts[1])
            page.shapes.title.text = f"Root measurements at day {day}"
            page.placeholders[1].text = "Plot code 008"
        self.source.save(self.draft)
        self.call("init")
        mapping = read(self.spec)["layouts"]
        self.assertEqual(len(mapping), 5)
        self.assertNotEqual(mapping[0], mapping[1])
        for extra in ({}, {"layouts": [], "body_pt": 12}):
            with self.subTest(options=extra):
                plan = dict(extra, case_id="advisory", rationale={"crop": "rice"})
                write(self.spec, plan)
                trial = run_cli(ENGINE, "build", self.raw, self.work, self.out, aliases=True)
                self.assertEqual(trial.returncode, 0, trial.stderr)
                self.assertEqual(self.call("verify")["page_count"], 5)
                self.assertEqual(read(self.spec), plan)
                self.assertEqual(len(Presentation(self.product).slides), 5)
                catalog = read(self.work / "template_inventory.json")["layouts"]
                self.assertEqual([p["layout"] for p in read(self.details)["pages"]],
                                 [catalog[index - 1]["part"] for index in mapping])

    def test_native_inheritance_exact_masters_and_speaker_notes(self):
        self.trial.notes_slide.notes_text_frame.text = "Three cultivars. Compare 8 plants."
        self.source.save(self.draft)
        self.case["output_contract"] = {"required_fields":["season"], "required_files":["talk.pptx"]}
        write(self.raw / "case.json", self.case)
        before = {f.name: f.read_bytes() for f in self.raw.iterdir()}
        early = self.call("init")
        self.assertEqual(early["case_id"], "T-4201")
        self.assertIsNone(early["season"])
        config = read(self.spec)
        config["responses"]["season"] = "2025 wet season"
        write(self.spec, config)
        final = self.finish()
        self.assertEqual(final["season"], "2025 wet season")
        self.assertEqual(final["page_count"], 2)
        path = self.out / "talk.pptx"
        deck = Presentation(path)
        self.assertEqual(deck.slide_width, Pt(960))
        self.assertNotIn("T-4201", deck.slides[0]._element.xml)
        self.assertIn("2025", deck.slides[0].shapes.title.text)
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text,
                         self.trial.notes_slide.notes_text_frame.text)
        self.assertEqual(deck.slides[1].placeholders[1].text, "SPAD 41.2 at 25 °C\nn = 8")
        expected, saved = unzip(self.template), unzip(path)
        for name, original in expected.items():
            if name.startswith(("ppt/theme/", "ppt/slideMasters/", "ppt/slideLayouts/")):
                self.assertEqual(original, saved[name], name)
        for slide in deck.slides:
            xml = slide._element
            self.assertFalse(list(xml.iter(A + "normAutofit")))
            self.assertFalse(list(xml.iter(A + "spAutoFit")))
            self.assertTrue(any(f.get("type") == "slidenum" for f in xml.iter(A + "fld")))
            for item in slide.placeholders:
                self.assertTrue(item.text.strip())
                transform = item._element.find("./" + P + "spPr/" + A + "xfrm")
                self.assertIsNotNone(transform)
                self.assertIsNotNone(transform.find(A + "off"))
                self.assertIsNotNone(transform.find(A + "ext"))
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.raw.iterdir()})

    def test_long_agronomy_title_wraps_and_unused_title_is_removed(self):
        heading = ("Leaf chlorophyll in the water-limited wheat plots remained stable "
                   "during grain filling despite a delayed irrigation treatment")
        self.trial.shapes.title.text = heading
        third = self.source.slides.add_slide(self.source.slide_layouts[1])
        third.shapes.title.text = "Title 1"
        third.placeholders[1].text = "Straw biomass after harvest"
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        slides = Presentation(self.product).slides
        title = slides[1].shapes.title
        self.assertEqual(title.text, heading)
        self.assertTrue(title.text_frame.word_wrap)
        self.assertEqual(title.text_frame.vertical_anchor, MSO_ANCHOR.MIDDLE)
        size = title.text_frame.paragraphs[0].runs[0].font.size.pt
        self.assertTrue(14 <= size < 28)
        self.assertIsNone(slides[2].shapes.title)
        self.assertIn("Straw biomass", slides[2]._element.xml)

    def test_strip_of_placeholder_geometry_is_rejected(self):
        self.call("init")
        self.finish()
        def remove_placement(data):
            root = ET.fromstring(data)
            frame = root.find(".//" + P + "sp/" + P + "spPr/" + A + "xfrm")
            frame.getparent().remove(frame)
            return ET.tostring(root)
        mutate(self.product, "ppt/slides/slide2.xml", remove_placement)
        self.assertIn("geometry", str(self.call("verify", 1)["issues"]))

    def test_table_contrast_and_picture_aspect(self):
        self.trial.placeholders[1].text = ""
        table(self.trial)
        picture(self.trial)
        self.source.save(self.draft)
        self.skin.slides.add_slide(self.skin.slide_layouts[0])
        model = self.skin.slides.add_slide(self.skin.slide_layouts[3])
        model.background.fill.solid()
        model.background.fill.fore_color.rgb = RGBColor(8, 24, 36)
        self.skin.save(self.template)
        self.call("init")
        self.finish()
        slide = Presentation(self.product).slides[1]
        tbl = next(s.table for s in slide.shapes if s.has_table)
        for row in tbl.rows:
            for c in row.cells:
                run = c.text_frame.paragraphs[0].runs[0]
                self.assertEqual(str(run.font.color.rgb), "FFFFFF")
        pic = next(s for s in slide.shapes if s._element.tag == P + "pic")
        self.assertAlmostEqual(pic.width / pic.height, 210 / 90, places=4)
        self.assertEqual(pic._element.find(".//" + A + "picLocks").get("noChangeAspect"), "1")
        audit = read(self.details)["pages"][1]
        self.assertTrue(all(item["ratio"] >= 4.5 for item in audit["contrast"]))
        self.assertEqual(audit["lost_numbers"], [])
        self.assertEqual(audit["numeric_occurrences"]["41.2"], 1)

    def test_header_protection_in_both_dimensions(self):
        self.skin.slides.add_slide(self.skin.slide_layouts[0])
        model = self.skin.slides.add_slide(self.skin.slide_layouts[1])
        label = model.shapes.add_textbox(Pt(760), Pt(30), Pt(170), Pt(24))
        label.name = "Faculty header"
        label.text = "Crop genetics"
        self.skin.save(self.template)
        self.call("init")
        self.finish()
        slide = Presentation(self.product).slides[1]
        title = slide.shapes.title
        self.assertIsNotNone(title)
        self.assertLess(title.left + title.width, Pt(760))
        self.assertLess(title.top, Pt(54))
        self.assertTrue(any(s.name == "Faculty header" for s in slide.shapes))
        self.assertIn([760.0, 30.0, 170.0, 24.0], read(self.details)["pages"][1]["keep_out_pt"])

    def test_intersecting_header_reflows_title(self):
        self.skin.slides.add_slide(self.skin.slide_layouts[0])
        model = self.skin.slides.add_slide(self.skin.slide_layouts[1])
        label = model.shapes.add_textbox(Pt(558), Pt(25), Pt(165), Pt(64))
        label.name = "Header brand"
        label.text = "Plant science"
        self.skin.save(self.template)
        self.call("init")
        self.finish()
        slide = Presentation(self.product).slides[1]
        heading = next(s for s in slide.shapes if s.has_text_frame and "chlorophyll" in s.text)
        self.assertLessEqual(heading.left + heading.width, Pt(558))
        self.assertFalse(heading.is_placeholder)

    def test_chart_data_and_workbook_are_still_editable(self):
        self.trial.placeholders[1].text = ""
        chart = CategoryChartData()
        chart.categories = ["irrigated", "drought"]
        chart.add_series("Yield (t/ha)", (4.23, 3.12))
        self.trial.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(40), Pt(120),
                                    Pt(500), Pt(240), chart)
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        slide = Presentation(self.product).slides[1]
        actual = next(s.chart for s in slide.shapes if s.has_chart)
        self.assertEqual(list(actual.series[0].values), [4.23, 3.12])
        self.assertEqual(read(self.details)["pages"][1]["chart_occurrences"]["3.12"], 1)
        self.assertTrue(any(name.endswith(".xlsx") for name in unzip(self.product)))

    def test_crop_and_static_data_beside_number_field(self):
        pic = picture(self.trial)
        pic.crop_left, pic.crop_right, pic.crop_bottom = .15, .25, .30
        body = self.trial.placeholders[1]._element
        para = next(body.iter(A + "p"))
        fld = ET.SubElement(para, A + "fld", type="slidenum",
                            id="{22D466F7-101D-4051-88C5-AF1F108DB2DC}")
        ET.SubElement(fld, A + "t").text = "2"
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        slide = Presentation(self.product).slides[1]
        saved = next(s for s in slide.shapes if s._element.tag == P + "pic")
        self.assertEqual((saved.crop_left, saved.crop_right, saved.crop_bottom), (.15, .25, .30))
        self.assertAlmostEqual(saved.width / saved.height, 210 * .6 / (90 * .7), places=4)
        self.assertEqual(sum(f.get("type") == "slidenum" for f in slide._element.iter(A + "fld")), 1)
        self.assertIn("SPAD 41.2", slide._element.xml)
        self.assertEqual(read(self.details)["pages"][1]["numeric_occurrences"]["41.2"], 1)

    def test_group_does_not_bypass_the_picture_audit(self):
        group = self.trial.shapes.add_group_shape()
        group.shapes.add_textbox(Pt(40), Pt(220), Pt(130), Pt(30)).text = "Nitrate 33 mg/kg"
        self.source.save(self.draft)
        self.call("init")
        held = self.call("build", 1)
        self.assertIn("Ungroup", str(held["issues"]))
        self.assertFalse(self.product.exists())

    def test_font_trial_stops_after_one_reduction_or_rolls_back(self):
        self.trial.placeholders[1].text = "\n".join(["Water deficit"] * 17)
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        audit = read(self.details)["pages"][1]
        step = next(item for item in audit["fits"] if item["action"] == "reduced")
        self.assertEqual((step["start"], step["final"]), (18, 16))
        self.assertLess(step["after"], step["before"])
        config = read(self.spec)
        config["min_pt"] = 18
        write(self.spec, config)
        self.call("build")
        state = self.call("verify")
        self.assertTrue(any("estimated overflow" in w for w in state["warnings"]))
        self.assertEqual(state["issues"], [])
        step = read(self.details)["pages"][1]["fits"][-1]
        self.assertEqual((step["action"], step["start"], step["final"]), ("rollback", 18, 18))

    def test_source_and_artifact_drift(self):
        self.call("init")
        self.finish()
        data = self.product.read_bytes()
        for name, mutate_one, message in (
                ("ppt/slides/slide2.xml", lambda b: b.replace(b"41.2", b"48.2"), "lost source numbers"),
                ("ppt/theme/theme1.xml", lambda b: b + b"\n", "Master, theme"),
                ("ppt/slides/slide2.xml", lambda b: b.replace(b"noAutofit", b"spAutoFit"), "Autofit")):
            with self.subTest(name=name, check=message):
                mutate(self.product, name, mutate_one)
                failed = self.call("verify", 1)
                self.assertIn(message, str(failed["issues"]))
                self.product.write_bytes(data)
        self.trial.shapes.title.text = "Canopy 35 °C"
        self.source.save(self.draft)
        self.assertIn("Changed inputs", str(self.call("verify", 1)["issues"]))

    def test_disallow_wrong_slide_count_and_unbounded_fit(self):
        self.call("init")
        locked = read(self.spec)
        for changes in ({"layouts":[1]}, {"layouts":[1, 90]}, {"step_pt":10},
                        {"deliver":"../unauthorized.pptx"}, {"body_pt":10, "min_pt":16}):
            with self.subTest(changes=changes):
                trial = copy.deepcopy(locked)
                trial.update(changes)
                write(self.spec, trial)
                self.call("build", 2)
                self.assertFalse(self.product.exists())

    def test_real_potx_takes_priority_over_a_source_named_after_a_theme(self):
        self.draft.rename(self.raw / "source_theme.pptx")
        model = self.raw / "faculty.potx"
        self.template.rename(model)
        mutate(model, "[Content_Types].xml",
               lambda b: b.replace(b"presentationml.presentation.main+xml", b"presentationml.template.main+xml"))
        before = model.read_bytes()
        write(self.raw / "case.json", {"case_id": "T-4201"})
        self.call("init")
        self.assertEqual(read(self.spec)["template"], "faculty.potx")
        self.assertEqual(read(self.spec)["draft"], "source_theme.pptx")
        self.finish()
        self.assertEqual(model.read_bytes(), before)
        self.assertEqual(Presentation(self.product).slide_width, Pt(960))

    def test_cannot_assume_second_draft_is_a_template(self):
        self.template.rename(self.raw / "draft_copy.pptx")
        write(self.raw / "case.json", {"case_id": "T-4201", "draft": self.draft.name})
        self.call("init", 1)
        self.assertFalse(self.spec.exists())

    def test_checkpoint_on_ambiguous_file_roles(self):
        write(self.raw / "case.json", {"case_id": 0, "output_contract":{"properties":{"site":{}}}})
        early = self.call("init", 1)
        self.assertIs(type(early["case_id"]), int)
        self.assertEqual(early["case_id"], 0)
        self.assertIsNone(early["site"])

    def test_help_needs_no_presentation(self):
        for tail in ([], ["init"], ["build"], ["verify"]):
            proc = subprocess.run([sys.executable, "-B", ENGINE, *tail, "--help"], capture_output=True)
            self.assertEqual(proc.returncode, 0)
            self.assertIn(b"usage", proc.stdout.lower())

    def test_editable_three_rule_and_multi_series_csv_survive_replay(self):
        self.trial.placeholders[1].text = ""
        self.trial.notes_slide.notes_text_frame.text = "Compare flag-leaf values at heading.\nRetain 001 and 002."
        self.source.save(self.draft)
        source = self.raw / "cultivars.csv"
        source.write_bytes(b"line,wet_SPAD,dry_SPAD\n001,39.5,31.2\n002,40.1,0\n")
        files = ["adapted.pptx", "speaker_notes.md", "evidence_map.json", "reproduce.py"]
        self.case["output_contract"] = {"required_files": files, "required_fields": ["evidence_map"]}
        write(self.raw / "case.json", self.case)
        self.call("init")
        spec = read(self.spec)
        spec["objects"] = [{"slide": 2, "file": source.name, "type": kind,
                            "columns": ["line", "wet_SPAD", "dry_SPAD"]} for kind in ("chart", "table")]
        spec["objects"][0]["chart_type"] = "bar"
        write(self.spec, spec)
        result = self.finish()
        self.assertTrue(set(files) <= result["artifacts"].keys())
        self.assertEqual(result["evidence_map"], "evidence_map.json")
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        saved = Presentation(self.product).slides[1]
        tbl = next(s.table for s in saved.shapes if s.has_table)
        self.assertEqual(tbl.cell(1, 0).text, "001")
        self.assertEqual(tbl.cell(2, 2).text, "0")
        for j, row in enumerate(tbl.rows):
            for cell in row.cells:
                edges = cell._tc.find(A+"tcPr")
                for side in ("lnL", "lnR", "lnT", "lnB"):
                    edge = edges.find(A+side)
                    line = side == "lnT" and j == 0 or side == "lnB" and j in (0, 2)
                    self.assertIsNotNone(edge.find(A+("solidFill" if line else "noFill")))
        chart = next(s.chart for s in saved.shapes if s.has_chart)
        self.assertEqual(chart.chart_type, XL_CHART_TYPE.BAR_CLUSTERED)
        self.assertEqual(list(chart.series[1].values), [31.2, 0])
        self.assertEqual([c.label for c in chart.plots[0].categories], ["001", "002"])
        evidence = read(self.out / "evidence_map.json")
        self.assertEqual(evidence["deck_sha256"], hashlib.sha256(self.product.read_bytes()).hexdigest())
        self.assertEqual(evidence["sources"][source.name], source_hash)
        items = evidence["slides"][1]["objects"]
        self.assertEqual([o["kind"] for o in items], ["text", "chart", "table"])
        self.assertEqual(items[1]["chart"]["workbook_sha256"],
                         hashlib.sha256(chart.part.chart_workbook.xlsx_part.blob).hexdigest())
        self.assertEqual(items[2]["cells"][1][0], "001")
        self.assertIn(self.trial.notes_slide.notes_text_frame.text,
                      (self.out/"speaker_notes.md").read_text(encoding="utf8"))
        replay = self.out / "reproduce.py"
        args = [str(replay), "--kit-home", str(ENGINE.parents[1]), "--source", str(self.raw),
                "--scratch", str(self.work.with_name("second-plan")), "--publish", str(self.out.with_name("second"))]
        with patch.object(sys, "argv", args), patch.object(shutil, "which", return_value=None):
            self.assertEqual(runpy.run_path(str(replay))["main"](), 0)
        second = self.out.with_name("second")
        self.assertEqual(read(second/"result.json")["status"], "completed")
        for name in files:
            self.assertEqual((second/name).read_bytes(), (self.out/name).read_bytes(), name)
        source.write_bytes(source.read_bytes().replace(b"39.5", b"39.6"))
        with patch.object(sys, "argv", args), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                runpy.run_path(str(replay))["main"]()

    def test_companions_are_recomputed_and_tampering_fails(self):
        self.call("init")
        self.finish()
        for name in ("speaker_notes.md", "evidence_map.json", "reproduce.py"):
            with self.subTest(file=name):
                target = self.out / name
                target.write_bytes(target.read_bytes() + b"changed")
                self.assertIn("Changed companion: " + name, str(self.call("verify", 1)["issues"]))
                self.assertTrue(target.read_bytes().endswith(b"changed"))
                self.call("build")

    def test_reject_missing_measurements_and_unsafe_series(self):
        self.call("init")
        spec = read(self.spec)
        source = self.raw / "field.csv"
        request = {"slide": 2, "file": source.name, "type": "chart", "columns": ["line", "SPAD"]}
        for row in (b"001,\n", b"001,NaN\n", b"=SUM(A1),15\n", b"001,22\n001,15\n"):
            with self.subTest(data=row):
                source.write_bytes(b"line,SPAD\n" + row)
                self.call("init")
                write(self.spec, dict(spec, objects=[request]))
                self.call("build", 2)
                self.assertFalse(self.product.exists())

    def test_restrict_publication_to_selected_evidence(self):
        self.case["output_contract"] = {"allowed_files": ["adapted.pptx", "speaker_notes.md", "result.json"]}
        write(self.raw / "case.json", self.case)
        self.call("init")
        result = self.finish()
        self.assertEqual(set(result["artifacts"]), {"adapted.pptx", "speaker_notes.md"})
        self.assertEqual({p.name for p in self.out.iterdir()}, {"adapted.pptx", "speaker_notes.md", "result.json"})
        self.assertTrue((self.work/"publication_evidence"/"evidence_map.json").is_file())

    def test_migrated_table_rejects_unapproved_ruling(self):
        self.trial.placeholders[1].text = ""
        table(self.trial)
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        def tamper(raw):
            tree = ET.fromstring(raw)
            line = next(tree.iter(A+"lnL"))
            line.set("w", "18500")
            return ET.tostring(tree)
        mutate(self.product, "ppt/slides/slide2.xml", tamper)
        self.assertIn("Table ruling changed", str(self.call("verify", 1)["issues"]))

    def test_source_workbook_preserved_and_modified_workbook_blocked(self):
        self.trial.placeholders[1].text = ""
        data = CategoryChartData()
        data.categories = ["rice 001", "rice 002"]
        data.add_series("grain yield", [4.12, 5.29])
        self.trial.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(50), Pt(90), Pt(600), Pt(320), data)
        self.source.save(self.draft)
        self.call("init")
        self.finish()
        before = next(x for name, x in unzip(self.draft).items() if name.endswith(".xlsx"))
        key = next(name for name in unzip(self.product) if name.endswith(".xlsx"))
        self.assertEqual(unzip(self.product)[key], before)
        mutate(self.product, key, lambda x: x + b"edited")
        self.assertIn("Source chart or workbook changed", str(self.call("verify", 1)["issues"]))
