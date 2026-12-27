"""Native-only migration checks for sparse research intake and scientific runs."""
import hashlib
import io
import json
import re
import runpy
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.util import Pt

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "engine" / "trellis_layout.py"
run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def read(path):
    return json.loads(path.read_bytes())


class NativeOptions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="crop_")
        self.addCleanup(temp.cleanup)
        self.raw, self.work, self.out = [Path(temp.name) / n for n in ("input", "work", "output")]
        self.raw.mkdir()
        self.case = self.raw / "case.json"
        self.draft = self.raw / "draft.pptx"
        self.template = self.raw / "template.pptx"
        self.receipt = self.out / "result.json"
        self.source = Presentation()
        cover = self.source.slides.add_slide(self.source.slide_layouts[0])
        cover.shapes.title.text = "Nitrogen in wheat"
        cover.placeholders[1].text = "Autumn trial\nStation 4"
        self.source.save(self.draft)
        Presentation().save(self.template)

    def command(self, stage, expected=0):
        result = run_cli(CLI, stage, self.raw, self.work, self.out)
        self.assertEqual(result.returncode, expected, (stage, result.stdout, result.stderr))
        return result

    def test_missing_case_and_task_use_a_stable_read_only_snapshot(self):
        before = {p.name: p.read_bytes() for p in self.raw.iterdir()}
        inspected = self.command("inspect")
        identity = re.search(rb"case_id=(auto-[a-f0-9]{8})\b", inspected.stdout)
        self.assertIsNotNone(identity)
        starter = read(self.work / "layout.starter.json")
        self.assertEqual(starter["page_plan"][0]["role"], "cover")
        self.assertIn("task.md", str(starter["warnings"]))
        self.assertIn("case_id", str(starter["warnings"]))
        self.assertFalse(self.out.exists())
        self.command("run")
        self.command("verify")
        result = read(self.receipt)
        self.assertEqual(result["case_id"], identity[1].decode())
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"])
        self.assertIn("task.md", str(result["warnings"]))
        self.assertIn("case_id", str(result["warnings"]))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.raw.iterdir()})
        (self.raw / "trial.txt").write_bytes(b"Leaf area 24 cm2")
        changed = self.command("inspect")
        self.assertNotIn(identity[1], changed.stdout)

    def test_case_id_priority_and_invalid_json(self):
        for data, expected in (({"task_id": "LAB-8"}, "LAB-8"),
                               ({"id": "ID-7", "task_id": "LAB-8"}, "ID-7"),
                               ({"case_id": "TRIAL-3", "id": "ID-7", "task_id": "LAB-8"}, "TRIAL-3")):
            with self.subTest(fields=data):
                self.case.write_bytes(json.dumps(data).encode())
                inspected = self.command("inspect")
                self.assertIn(("case_id=" + expected + " ").encode(), inspected.stdout)
                flags = read(self.work / "layout.starter.json")["warnings"]
                self.assertEqual(any("Missing case_id" in w for w in flags), "case_id" not in data)
        for malformed in (b'{"id":', b'[]', b'{"id":"A","id":"B"}'):
            with self.subTest(malformed=malformed):
                self.case.write_bytes(malformed)
                self.command("inspect", 2)
                self.command("run", 2)
                self.assertFalse(self.receipt.exists())

    def test_only_custom_layout_without_placeholders_still_migrates(self):
        skin = Presentation()
        blank = skin.slide_layouts[6]
        for layout in list(skin.slide_layouts):
            if layout != blank:
                skin.slide_layouts.remove(layout)
        blank._element.set("type", "cust")
        blank.name = "Research canvas"
        for shape in list(blank.shapes):
            shape._element.getparent().remove(shape._element)
        skin.save(self.template)
        self.command("run")
        result = read(self.receipt)
        self.assertEqual(result["status"], "completed")
        report = read(self.out / "transfer_audit.json")["pages"][0]
        self.assertEqual(report["layout_name"], "Research canvas")
        self.assertEqual(report["inherited"], [])
        self.assertTrue(any("no usable placeholders" in w for w in report["warnings"]))
        target = Presentation(self.out / result["deck"])
        self.assertEqual(len(target.slide_layouts), 1)
        self.assertEqual(len(target.slide_layouts[0].placeholders), 0)
        saved = [s.text for s in target.slides[0].shapes if s.has_text_frame]
        self.assertIn("Nitrogen in wheat", saved)
        self.assertIn("Autumn trial\nStation 4", saved)

    def test_opt_in_flattens_nested_picture_and_preserves_scientific_baselines(self):
        trial = self.source.slides.add_slide(self.source.slide_layouts[5])
        trial.shapes.title.text = "Carbon assimilation at 25 °C"
        group = trial.shapes.add_group_shape()
        source = io.BytesIO()
        Image.new("RGB", (180, 90), "#325D40").save(source, format="PNG")
        group.shapes.add_picture(source, Pt(20), Pt(100), Pt(200), Pt(100))
        nested = group.shapes.add_group_shape()
        unit = nested.shapes.add_textbox(Pt(250), Pt(120), Pt(300), Pt(50))
        runs = [("CO", None), ("2", "-25000"), (" 430 μmol mol", None), ("−1", "30000")]
        for value, baseline in runs:
            run = unit.text_frame.paragraphs[0].add_run()
            run.text = value
            if baseline:
                run._r.get_or_add_rPr().set("baseline", baseline)
        note = "CO₂ 430 μmol mol⁻¹ at 25 °C\n8 plots, 42.1 ± 1.6 mg kg⁻¹"
        trial.notes_slide.notes_text_frame.text = note
        data = self.source.slides.add_slide(self.source.slide_layouts[5])
        data.shapes.title.text = "Leaf nitrogen"
        table = data.shapes.add_table(2, 2, Pt(25), Pt(130), Pt(270), Pt(130)).table
        for i, row in enumerate((("Plot", "Nitrogen\n(mg kg⁻¹)"), ("004", ""))):
            for j, value in enumerate(row):
                table.cell(i, j).text = value
        self.source.save(self.draft)
        self.command("init")
        self.command("build", 1)
        self.assertIn("Ungroup", str(read(self.receipt)["issues"]))
        settings = self.work / "adapt_spec.json"
        plan = read(settings)
        plan["flatten_groups"] = True
        settings.write_bytes(json.dumps(plan).encode())
        self.command("build")
        self.command("verify")
        path = self.out / read(self.receipt)["deck"]
        cover, migrated, values = Presentation(path).slides
        self.assertIn("Autumn trial\nStation 4", [s.text for s in cover.shapes if s.has_text_frame])
        self.assertIsNone(migrated._element.find(".//" + P + "grpSp"))
        self.assertEqual(migrated.notes_slide.notes_text_frame.text, note)
        self.assertIn(note, (self.out / "speaker_notes.md").read_text(encoding="utf8"))
        scientific = next(s for s in migrated.shapes if s.has_text_frame and s.text.startswith("CO"))
        saved = [(r.find(A+"t").text, r.find(A+"rPr").get("baseline")) for r in scientific._element.iter(A+"r")]
        self.assertEqual(saved, runs)
        picture = next(s for s in migrated.shapes if s._element.tag == P+"pic")
        self.assertEqual(picture.image.blob, source.getvalue())
        self.assertAlmostEqual(picture.width / picture.height, 2, places=4)
        audit = read(self.out / "transfer_audit.json")["pages"][1]
        self.assertEqual(audit["images"][0]["sha256"], hashlib.sha256(source.getvalue()).hexdigest())
        self.assertEqual(audit["lost_numbers"], [])
        saved_table = next(s.table for s in values.shapes if s.has_table)
        self.assertEqual(saved_table.cell(0, 1).text, "Nitrogen\n(mg kg⁻¹)")
        self.assertEqual(saved_table.cell(1, 1).text, "")
        # Alter only one superscript, leaving all text, chart and picture bytes intact.
        with zipfile.ZipFile(path) as package:
            parts = {name: package.read(name) for name in package.namelist()}
        slide = "ppt/slides/slide2.xml"
        parts[slide] = parts[slide].replace(b'baseline="30000"', b'baseline="0"')
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name, payload in parts.items():
                package.writestr(name, payload)
        self.command("verify", 1)
        self.assertIn("baseline", str(read(self.receipt)["issues"]))

