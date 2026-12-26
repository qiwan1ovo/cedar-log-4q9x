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
import hashlib
import io
import json
import os
import re
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from lxml import etree as ET
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
except ImportError as exc:
    raise RuntimeError("Install python-pptx and lxml to test the revision pipeline") from exc


run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
BASE = Path(__file__).resolve().parents[1]
ENGINE = BASE / "engine" / "scion_revision.py"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def load(path):
    return json.loads(path.read_bytes())


def store(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def unroll(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as stream:
        return {key: stream.read(key) for key in stream.namelist()}


def roll(parts):
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for key, value in parts.items():
            archive.writestr(key, value)
    return target.getvalue()


def rice_deck(path):
    deck = Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[5])
    title = first.shapes.title
    para = title.text_frame.paragraphs[0]
    for text, bold, face in [("Leaf SP", True, "SimHei"), ("DA", False, "SimSun")]:
        run = para.add_run()
        run.text = text
        run.font.bold = bold
        run.font.color.rgb = RGBColor.from_string("19543E" if bold else "422F1A")
        ET.SubElement(run._r.get_or_add_rPr(), A + "ea", typeface=face)
    label = first.shapes.add_textbox(Pt(60), Pt(135), Pt(400), Pt(36))
    label.text = "Cultivar 001 at 25 °C"
    table = first.shapes.add_table(3, 2, Pt(60), Pt(195), Pt(490), Pt(160))
    for i, pair in enumerate([["Cultivar", "SPAD change"], ["001", "3.14"], ["002", "-0.5"]]):
        for j, val in enumerate(pair):
            table.table.cell(i, j).text = val
    third = deck.slides.add_slide(deck.slide_layouts[5])
    third.shapes.title.text = "Chlorophyll changed after water stress"
    data = CategoryChartData()
    data.categories = ["001", "002"]
    data.add_series("SPAD change", (3.14, -.5))
    graph = third.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(40), Pt(108), Pt(620), Pt(330), data)
    last = deck.slides.add_slide(deck.slide_layouts[5])
    last.shapes.title.text = "Replicate the comparison across growing seasons"
    last.notes_slide.notes_text_frame.text = "Keep cultivar 001 distinct from cultivar 1."
    deck.save(path)
    return {"op": "point", "slide": 2, "shape": graph.shape_id, "series": 1, "point": 1,
            "before": "3.14", "after": "−0.72",
            "mirror": {"slide": 1, "shape": table.shape_id, "row": 2, "column": 2}}


class RevisionRun(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(crop_workspace()))
        self.root = tmp
        self.source = self.root / "trial input"
        self.work = self.root / "notes and plans"
        self.out = self.root / "release"
        self.source.mkdir()
        self.input = self.source / "rice.pptx"
        self.edit = rice_deck(self.input)
        self.plan = self.work / "patch_spec.json"
        self.manifest = self.work / "slide_inventory.json"
        self.receipt = self.out / "result.json"
        self.output = self.out / "revised.pptx"
        self.mapping = self.out / "content_map.json"
        self.log = self.out / "change_log.md"
        self.script = self.out / "reproduce.sh"
        self.case = {"case_id": 0}
        store(self.source / "case.json", self.case)
        (self.source / "task.md").write_bytes("更新水稻叶绿素校正结果，保留品种编码。".encode("utf-8"))

    def run_step(self, verb, code=0):
        run = run_cli(ENGINE, verb, self.source, self.work, self.out)
        report = load(self.receipt)
        self.assertEqual(run.returncode, code, (run.stderr, report))
        self.assertIs(type(report["case_id"]), type(self.case["case_id"]))
        self.assertEqual(report["case_id"], self.case["case_id"])
        expected = "completed" if code == 0 and verb == "verify" else "partial"
        self.assertEqual(report["status"], expected)
        return report

    def setup_patch(self, **overrides):
        self.run_step("init")
        plan = load(self.plan)
        plan.update(edits=[self.edit])
        plan.update(overrides)
        store(self.plan, plan)
        return plan

    def release(self):
        self.run_step("build")
        return self.run_step("verify")

    def test_minimal_annotated_work_order_can_omit_all_empty_operations(self):
        self.run_step("init")
        change = dict(self.edit, rationale="Rice yield correction", replicate_metadata=[11, 12])
        change["mirror"] = dict(self.edit["mirror"], treatment_code="R-2")
        requested = {"case_id": "annotation", "edits": [change]}
        store(self.plan, requested)
        result = run_cli(ENGINE, "build", self.source, self.work, self.out, aliases=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.run_step("verify")
        self.assertEqual((report["deck"], report["page_count"]), ("revised.pptx", 3))
        self.assertEqual(load(self.plan), requested)
        self.assertEqual(load(self.mapping)["edits"][0]["result"]["cell"], "B2")
        store(self.plan, {"add": [{"title": "Missing plot evidence", "lines": []}]})
        self.run_step("build", 2)

    def test_visible_cell_chart_and_workbook_move_together(self):
        self.setup_patch()
        index = load(self.manifest)
        self.assertEqual(len(index["slides"]), 3)
        chart = next(x for x in index["slides"][1]["objects"] if x["kind"] == "chart")
        self.assertEqual(chart["series"][0]["points"]["1"], "3.14")
        before = unroll(self.input.read_bytes())
        for page in index["slides"]:
            self.assertEqual(page["xml_sha256"], hashlib.sha256(before[page["part"]]).hexdigest())
        report = self.release()
        self.assertEqual(report["unchanged_slides"], 1)
        published = Presentation(self.output)
        table = next(s.table for s in published.slides[0].shapes if s.has_table)
        self.assertEqual(table.cell(1, 1).text, "−0.72")
        self.assertEqual(table.cell(1, 0).text, "001")
        saved = next(s.chart for s in published.slides[1].shapes if s.has_chart)
        self.assertEqual(list(saved.series[0].values), [-.72, -.5])
        parts = unroll(self.output.read_bytes())
        proof = load(self.mapping)
        self.assertEqual(proof["xml_locks"]["verified"], 2)
        self.assertTrue(proof["xml_locks"]["all_untouched_identical"])
        self.assertEqual(proof["edits"][0]["result"]["cell"], "B2")
        self.assertIn("B2", self.log.read_text(encoding="utf-8"))
        self.assertIn("−0.72", self.log.read_text(encoding="utf-8"))
        book = unroll(parts[proof["edits"][0]["result"]["workbook"]])
        self.assertIn(b">-0.72<", book["xl/worksheets/sheet1.xml"])
        for path, data in before.items():
            if path not in proof["parts"]["changed"]:
                self.assertEqual(parts[path], data, path)
        self.assertEqual(set(proof["parts"]["changed"]), {
            "ppt/slides/slide1.xml", "ppt/charts/chart1.xml", proof["edits"][0]["result"]["workbook"]})

    def test_final_book_has_every_revised_grain_measurement(self):
        second = dict(self.edit, point=2, before=-.5, after=1.75,
                      mirror=dict(self.edit["mirror"], row=3))
        self.setup_patch(edits=[self.edit, second])
        self.release()
        proof = load(self.mapping)
        self.assertEqual(len(proof["final_workbooks"]), 1)
        name, info = next(iter(proof["final_workbooks"].items()))
        parts = unroll(self.output.read_bytes())
        self.assertEqual(info["sha256"], hashlib.sha256(parts[name]).hexdigest())
        self.assertEqual([(v["cell"], v["value"]) for v in info["points"]], [("B2", "-0.72"), ("B3", "1.75")])
        table = next(s.table for s in Presentation(self.output).slides[0].shapes if s.has_table)
        self.assertEqual(table.cell(2, 1).text, "1.75")
        book = unroll(parts[name])
        sheet = "xl/worksheets/sheet1.xml"
        book[sheet] = book[sheet].replace(b">-0.72<", b">0.72<")
        parts[name] = roll(book)
        self.output.write_bytes(roll(parts))
        self.assertIn("Workbook cell", str(self.run_step("verify", 1)["issues"]))

    def test_autofit_scope_and_absent_notes_survive_one_title_edit(self):
        deck = Presentation(self.input)
        first = deck.slides[0]
        title = first.shapes.title
        other = next(s for s in first.shapes if s.has_text_frame and s.shape_id != title.shape_id)
        for shape in (title, other):
            props = shape._element.find(P + "txBody/" + A + "bodyPr")
            for child in list(props):
                if "autofit" in child.tag.lower():
                    props.remove(child)
            ET.SubElement(props, A + "spAutoFit")
        deck.save(self.input)
        self.setup_patch(edits=[{"op": "words", "slide": 1, "shape": title.shape_id,
                                 "before": "SPDA", "after": "SPAD"}])
        self.release()
        updated = Presentation(self.output)
        self.assertFalse(updated.slides[0].has_notes_slide)
        self.assertTrue(updated.slides[2].has_notes_slide)
        shapes = {s.shape_id: s for s in updated.slides[0].shapes}
        self.assertIsNone(shapes[title.shape_id]._element.find(".//" + A + "spAutoFit"))
        self.assertIsNotNone(shapes[other.shape_id]._element.find(".//" + A + "spAutoFit"))

    def test_incorrect_mirror_is_atomic_and_no_double_write(self):
        plan = self.setup_patch()
        wrong = copy.deepcopy(plan)
        wrong["edits"][0]["mirror"]["row"] = 3
        twice = copy.deepcopy(plan)
        twice["edits"].append(dict(self.edit["mirror"], op="cell", before="−0.72", after="1.8"))
        for bad in (wrong, twice, dict(plan, edits=[self.edit, self.edit])):
            store(self.plan, bad)
            self.run_step("build", 2)
            self.assertFalse(self.output.exists())
        self.assertEqual((self.work / "v0.pptx").read_bytes(), self.input.read_bytes())

    def test_standalone_table_correction_and_example_text(self):
        self.run_step("init")
        plan = load(BASE / "schemas" / "slide-delta.schema.json")["examples"][0]
        plan["edits"].append(dict(self.edit["mirror"], op="cell", column=1, before="001", after="003"))
        store(self.plan, plan)
        self.release()
        orig = ET.fromstring(unroll(self.input.read_bytes())["ppt/slides/slide1.xml"])
        actual = ET.fromstring(unroll(self.output.read_bytes())["ppt/slides/slide1.xml"])
        for name in ("rPr", "ea", "srgbClr"):
            self.assertEqual([ET.tostring(el) for el in orig.iter(A + name)],
                             [ET.tostring(el) for el in actual.iter(A + name)])
        deck = Presentation(self.output)
        self.assertEqual(deck.slides[0].shapes.title.text, "Leaf SPAD")
        table = next(s.table for s in deck.slides[0].shapes if s.has_table)
        self.assertEqual(table.cell(1, 0).text, "003")
        self.assertEqual(table.cell(2, 0).text, "002")

    def test_new_deck_is_readable_and_deterministic(self):
        self.input.unlink()
        additions = [{"title": "水稻叶片对缺水的响应", "lines": ["开花期停止灌水。", "记录叶片叶绿素读数。"],
                      "credit": "温室试验记录"},
                     {"title": "The drought treatment reduced leaf SPAD", "lines": ["SPAD change was −0.72."]}]
        plan = self.setup_patch(edits=[], add=additions)
        self.assertIsNone(plan["draft"])
        self.assertEqual(load(self.manifest)["slides"], [])
        self.release()
        artifact = self.output.read_bytes()
        source = Presentation(self.output)
        self.assertEqual(len(source.slides), 2)
        self.assertEqual(source.slides[0].shapes[0].text, additions[0]["title"])
        self.assertIn("−0.72", source.slides[1]._element.xml)
        self.assertEqual([p["state"] for p in load(self.mapping)["slides"]], ["new", "new"])
        self.release()
        self.assertEqual(self.output.read_bytes(), artifact)

    def test_safely_attach_notes_to_new_slide_with_or_without_a_master(self):
        for empty in (False, True):
            with self.subTest(new_deck=empty):
                if empty:
                    self.input.unlink()
                addition = {"title": "Sampling at flowering", "lines": ["Score each rice plot."],
                            "at": 1, "notes": "Check that dry matter refers to whole plants."}
                self.setup_patch(edits=[], add=[addition], order=[] if empty else [3, 2, 1])
                self.release()
                saved = Presentation(self.output)
                self.assertEqual(saved.slides[0].notes_slide.notes_text_frame.text, addition["notes"])
                if not empty:
                    self.assertIn("cultivar 001", saved.slides[1].notes_slide.notes_text_frame.text)
                    self.assertFalse(saved.slides[2].has_notes_slide)

    def test_added_page_uses_final_position_after_reorder(self):
        self.setup_patch(order=[3, 1], remove=[2], edits=[],
                         add=[{"title": "Irrigation resumed at heading", "lines": ["Confirm the field log."], "at": 2}])
        self.release()
        proof = load(self.mapping)
        self.assertEqual([item["original_position"] for item in proof["slides"]], [3, None, 1])
        self.assertEqual(proof["xml_locks"]["verified"], 2)
        titles = [slide.shapes[0].text for slide in Presentation(self.output).slides]
        self.assertEqual(titles[1], "Irrigation resumed at heading")
        self.assertEqual(titles[2], "Leaf SPDA")

    def test_new_slide_collision_is_rejected(self):
        new = {"title": "Leaf potassium declined", "lines": ["Compare the two nitrogen treatments."], "at": 2}
        self.setup_patch(add=[new, new])
        self.run_step("build", 2)
        self.assertFalse(self.output.exists())

    def test_fixed_scale_must_show_the_corrected_observation(self):
        deck = Presentation(self.input)
        graph = next(s.chart for s in deck.slides[1].shapes if s.has_chart)
        graph.value_axis.minimum_scale = 0
        graph.value_axis.maximum_scale = 5
        deck.save(self.input)
        plan = self.setup_patch()
        self.assertIn("minimum", str(self.run_step("build", 1)["issues"]))
        plan["edits"][0]["after"] = "6.5"
        store(self.plan, plan)
        self.assertIn("maximum", str(self.run_step("build", 1)["issues"]))
        plan["edits"][0]["after"] = "2.5"
        store(self.plan, plan)
        self.release()

    def test_a_deleted_custom_show_cannot_remain_active(self):
        parts = unroll(self.input.read_bytes())
        main = ET.fromstring(parts["ppt/presentation.xml"])
        attrs = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        target = main.find(P + "sldIdLst")[1].get(attrs)
        group = ET.SubElement(main, P + "custShowLst")
        show = ET.SubElement(group, P + "custShow", name="Leaf trial only", id="42")
        ET.SubElement(ET.SubElement(show, P + "sldLst"), P + "sld", {attrs: target})
        parts["ppt/presentation.xml"] = ET.tostring(main)
        pres = ET.fromstring(parts["ppt/presProps.xml"])
        for item in list(pres.findall(P + "showPr")):
            pres.remove(item)
        props = ET.SubElement(pres, P + "showPr")
        ET.SubElement(props, P + "custShow", id="42")
        parts["ppt/presProps.xml"] = ET.tostring(pres)
        self.input.write_bytes(roll(parts))
        self.setup_patch(edits=[], remove=[2])
        self.assertIn("active custom show", str(self.run_step("build", 1)["issues"]))
        props.clear()
        ET.SubElement(props, P + "sldRg", st="1", end="3")
        parts["ppt/presProps.xml"] = ET.tostring(pres)
        self.input.write_bytes(roll(parts))
        self.setup_patch(edits=[], remove=[2])
        self.assertIn("show range", str(self.run_step("build", 1)["issues"]))

    def test_integer_valued_floats_are_not_slide_positions(self):
        self.setup_patch(edits=[dict(self.edit, slide=2.0)])
        self.assertIn("integral JSON", str(self.run_step("build", 2)["issues"]))

    def test_retained_hyperlink_to_a_removed_slide_blocks_deletion(self):
        deck = Presentation(self.input)
        deck.slides[0].shapes.title.click_action.target_slide = deck.slides[2]
        deck.save(self.input)
        self.setup_patch(edits=[], remove=[3])
        self.assertIn("links to a slide", str(self.run_step("build", 1)["issues"]))
        self.assertFalse(self.output.exists())

    def test_dynamic_contract_and_nested_pptx_destination(self):
        self.case = {"case_id": "0020-麦", "draft": "rice.pptx", "output_contract": {
            "required_files": [{"path": "review/final.pptx"}, "result.json", "content_map.json",
                               "change_log.md", "reproduce.sh"],
            "result_json": {"required": ["reviewer"],
                            "properties": {"reviewer": {}, "page_count": {}, "content_map": {}}}}}
        store(self.source / "case.json", self.case)
        self.assertIsNone(self.run_step("init")["reviewer"])
        initial = load(self.plan)
        self.assertEqual(initial["deliver"], "review/final.pptx")
        initial["edits"] = [self.edit]
        store(self.plan, initial)
        self.run_step("build", 1)
        self.run_step("verify", 1)
        initial["responses"]["reviewer"] = "Crop physiology group"
        store(self.plan, initial)
        final = self.release()
        self.assertEqual(final["page_count"], 3)
        self.assertEqual(final["reviewer"], initial["responses"]["reviewer"])
        self.assertTrue((self.out / final["deck"]).exists())
        self.assertEqual(final["content_map"], self.mapping.name)
        self.assertEqual(self.run_step("verify"), final)

    def test_drift_in_report_inventory_source_or_result_cannot_pass(self):
        self.setup_patch()
        self.release()
        for path in (self.log, self.mapping, self.script, self.manifest, self.source / "task.md", self.receipt):
            with self.subTest(file=path.name):
                before = path.read_bytes()
                if path in (self.manifest, self.receipt):
                    store(path, dict(load(path), injected="drift"))
                else:
                    path.write_bytes(before + b" extra")
                self.run_step("verify", 1)
                path.write_bytes(before)
                self.release()

    def test_workbook_only_edit_is_detected_on_disk(self):
        self.setup_patch()
        self.run_step("build")
        parts = unroll(self.output.read_bytes())
        xlsx = next(n for n in parts if n.endswith(".xlsx"))
        book = unroll(parts[xlsx])
        name = "xl/worksheets/sheet1.xml"
        book[name] = book[name].replace(b">-0.72<", b">0.72<")
        parts[xlsx] = roll(book)
        self.output.write_bytes(roll(parts))
        self.assertIn("Workbook cell", str(self.run_step("verify", 1)["issues"]))
        self.assertFalse(self.mapping.exists())

    def test_replay_program_handles_spaces_cjk_and_shell_punctuation(self):
        edit = {"op": "words", "slide": 1, "shape": 2, "before": "SPDA", "after": "SPAD 麦 $HOME 'A'"}
        self.setup_patch(edits=[edit])
        self.release()
        shell = self.script.read_bytes()
        self.assertTrue(shell.startswith(b"#!/bin/sh\nset -eu\n"))
        self.assertNotIn(b"\r", shell)
        self.assertNotIn(str(self.root).encode(), shell)
        code = re.search(rb"<<'SCION_REPLAY'\n(.*)\nSCION_REPLAY\n$", shell, re.S).group(1)
        other = self.root / "second publication"
        command = [sys.executable, "-B", "-", ENGINE, self.source, self.root / "replay work", other]
        # The generated replay launches the real CLI. Give its children the same Office-free environment.
        offline = dict(os.environ, PATH="")
        run = subprocess.run(command, input=code, capture_output=True, timeout=60, env=offline)
        self.assertEqual(run.returncode, 0, run.stderr)
        for record in (self.output, self.mapping, self.log, self.script, self.receipt):
            self.assertEqual((other / record.name).read_bytes(), record.read_bytes())
        (self.source / "task.md").write_bytes(b"Changed input")
        rerun = subprocess.run(command, input=code, capture_output=True, timeout=60, env=offline)
        self.assertNotEqual(rerun.returncode, 0)

    def test_empty_plan_unknown_target_or_escaping_destination(self):
        self.run_step("init")
        self.run_step("build", 1)
        plan = load(self.plan)
        for updates in ({"deliver": "../escape.pptx"}, {"edits": [dict(self.edit, shape=999)]},
                        {"edits": [dict(self.edit, op="delete_everything")]},
                        {"responses": {"status": "completed"}}, {"draft": "maize.pptx"}):
            with self.subTest(change=updates):
                store(self.plan, dict(plan, **updates))
                self.run_step("build", 1 if "draft" in updates else 2)
        self.assertFalse((self.root / "escape.pptx").exists())

    def test_ambiguous_deck_or_invalid_zip_still_checkpoints(self):
        other = self.source / "second.pptx"
        other.write_bytes(self.input.read_bytes())
        self.run_step("init", 1)
        other.unlink()
        self.input.write_bytes(b"wrong PPTX")
        self.run_step("init", 2)

    def test_help_for_every_entrypoint(self):
        for options in ([], ["init"], ["build"], ["verify"]):
            run = subprocess.run([sys.executable, "-B", ENGINE, *options, "--help"], capture_output=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn(b"usage", run.stdout.lower())

    def test_native_trial_table_and_chart_are_editable_and_replayable(self):
        self.case["output_contract"] = {
            "required_fields": ["evidence_map", "reproduce", "wcag"],
            "required_files": ["evidence_map.json", "reproduce.py"]}
        store(self.source / "case.json", self.case)
        new = {"title": "Rice flag-leaf SPAD at heading", "at": 2,
               "table": {"headers": ["Line", "SPAD"], "rows": [["001", "37.2"], ["002", "41.6"]]},
               "chart": {"categories": ["001", "002"], "type": "column",
                         "series": [{"name": "Wet", "values": [37.2, 41.6]},
                                    {"name": "Dry", "values": [31.2, 33.4]}]},
               "notes": "Read both cultivar codes as text.", "credit": "Heading-stage field register"}
        self.setup_patch(add=[new])
        result = self.release()
        self.assertEqual(result["reproduce"], "reproduce.py")
        self.assertEqual(result["evidence_map"], "evidence_map.json")
        self.assertEqual(result["wcag"]["threshold"], 4.5)
        self.assertGreaterEqual(result["wcag"]["minimum_ratio"], 4.5)
        self.assertGreater(len(result["wcag"]["checks"]), 5)
        self.assertEqual(result, self.run_step("verify"))
        page = Presentation(self.output).slides[1]
        chart = next(s.chart for s in page.shapes if s.has_chart)
        self.assertEqual(list(chart.series[1].values), [31.2, 33.4])
        table = next(s.table for s in page.shapes if s.has_table)
        self.assertEqual(table.cell(1, 0).text, "001")
        self.assertEqual(table.cell(2, 1).text, "41.6")
        for i in range(3):
            for j in range(2):
                props = table.cell(i, j)._tc.tcPr
                borders = {side for side in "LRTB" if props.find(A+"ln"+side+"/"+A+"solidFill") is not None}
                self.assertEqual(borders, [{"T", "B"}, set(), {"B"}][i])
        evidence = load(self.out / result["evidence_map"])
        self.assertEqual(evidence["slides"][1]["plan_path"], "add[0]")
        self.assertEqual(evidence["slides"][1]["credit"], new["credit"])
        self.assertEqual(evidence["three_rule_tables"][0]["horizontal_rules"], 3)
        book = evidence["native_charts"][0]
        self.assertEqual(len(book["points"]), 4)
        self.assertEqual(book["points"][-1]["cell"], "C3")
        self.assertNotIn(book["workbook"], evidence["final_workbooks"])
        self.assertEqual(evidence["deck_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())
        replay = self.out / "reproduce.py"
        second = self.root / "heading replay"
        cmd = [sys.executable, "-B", replay, "--kit-home", BASE, "--source", self.source,
               "--scratch", self.root / "recheck", "--publish", second]
        child = subprocess.run(cmd, capture_output=True, env=dict(os.environ, PATH=""), timeout=60)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(self.output.read_bytes(), (second / self.output.name).read_bytes())
        self.assertEqual((second / "evidence_map.json").read_bytes(), (self.out / "evidence_map.json").read_bytes())

    def test_chart_and_table_without_lines_use_only_native_objects(self):
        new = [{"title": "Nitrate by block", "table": {"headers": ["Plot", "mg/kg"],
                "rows": [["A", 0], ["B", 26]]}},
               {"title": "Nitrogen response", "chart": {"type": "line", "categories": ["A", "B"],
                "name": "Yield difference", "values": ["−2.5", 0]}}]
        self.setup_patch(edits=[], add=new)
        self.release()
        deck = Presentation(self.output)
        self.assertTrue(deck.slides[-2].shapes[-1].has_table)
        self.assertTrue(deck.slides[-1].shapes[-1].has_chart)
        self.assertEqual(list(deck.slides[-1].shapes[-1].chart.series[0].values), [-2.5, 0])
        proof = load(self.out / "evidence_map.json")
        self.assertEqual(proof["wcag"]["unresolved"], [])
        (self.out / "evidence_map.json").write_bytes(b"{}")
        self.assertIn("Changed verification artifact", str(self.run_step("verify", 1)["issues"]))

    def test_low_contrast_explicit_title_color_is_rejected(self):
        deck = Presentation(self.input)
        slide = deck.slides[0]
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor.from_string("FFFFFF")
        for run in slide.shapes.title.text_frame.paragraphs[0].runs:
            run.font.color.rgb = RGBColor.from_string("888888")
        deck.save(self.input)
        self.setup_patch(edits=[{"op": "words", "slide": 1, "shape": slide.shapes.title.shape_id,
                                 "before": "SPDA", "after": "SPAD"}])
        self.assertIn("below 4.5", str(self.run_step("build", 1)["issues"]))
        self.assertFalse(self.output.exists())

    def test_inspect_lists_objects_notes_and_formula_without_initializing_publication(self):
        parts = unroll(self.input.read_bytes())
        book = next(name for name in parts if name.endswith(".xlsx"))
        cells = unroll(parts[book])
        sheet = "xl/worksheets/sheet1.xml"
        tree = ET.fromstring(cells[sheet])
        cell = next(c for c in tree.iter() if c.get("r") == "B2")
        ET.SubElement(cell, cell.tag[:-1]+"f").text = "AVERAGE(D2:F2)"
        cells[sheet] = ET.tostring(tree)
        parts[book] = roll(cells)
        self.input.write_bytes(roll(parts))
        raw = self.input.read_bytes()
        proc = run_cli(ENGINE, "inspect", self.source, self.work, self.out)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.work / "v0.pptx").exists())
        inventory = load(self.work / "object_inventory.json")
        self.assertEqual(len(inventory["slides"]), 3)
        chart = next(row for row in inventory["slides"][1]["objects"] if row["kind"] == "chart")
        self.assertEqual(chart["series"][0]["categories"], ["001", "002"])
        self.assertEqual(chart["workbooks"][0]["formulas"][0]["cell"], "B2")
        self.assertIn("001", str(inventory["slides"][2]["notes"]["text"]))
        self.assertIn("shape", (self.work / "revision_digest.md").read_text(encoding="utf8").lower())
        self.assertEqual(self.input.read_bytes(), raw)
        self.setup_patch()
        self.assertIn("formula", str(self.run_step("build", 2)["issues"]))
        self.assertEqual(self.input.read_bytes(), raw)

    def test_generated_chart_cannot_create_formula_or_inconsistent_categories(self):
        self.run_step("init")
        template = load(self.plan)
        for labels, values in [(["001", "002"], [15]), (["=1+1", "002"], [20, 22])]:
            with self.subTest(labels=labels):
                page = {"title": "Wheat SPAD by line",
                        "chart": {"name": "SPAD", "values": values, "categories": labels}}
                store(self.plan, dict(template, add=[page]))
                self.run_step("build", 2)
                self.assertFalse(self.output.exists())
