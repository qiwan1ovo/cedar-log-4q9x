import sys
sys.dont_write_bytecode = True

import contextlib
import io
import json
import runpy
import shutil
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt

BASE = Path(__file__).resolve().parents[1]
ENTRY = BASE / "engine" / "scion_revision.py"
ENGINE = runpy.run_path(str(ENTRY))
OFFICE = bool(shutil.which("soffice") or shutil.which("libreoffice"))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def read_json(path):
    return json.loads(path.read_bytes())


def make_editable_deck(path):
    """Build a 3-slide starting deck with grouped text, chart title, speaker notes and a summary slide."""
    deck = Presentation()
    deck.slide_width = Inches(13.333)
    deck.slide_height = Inches(7.5)

    # Slide 1: title + multi-paragraph bullet box + grouped caption
    s1 = deck.slides.add_slide(deck.slide_layouts[6])
    t1 = s1.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(12), Inches(0.8))
    t1.text = "Catalyst Yield Overview — 78.4%"
    body = s1.shapes.add_textbox(Inches(0.6), Inches(1.5), Inches(5.8), Inches(3.2))
    tf = body.text_frame
    tf.text = "Draft bullet A: old reading 78.4%."
    tf.add_paragraph().text = "Draft bullet B: verbose baseline method note."
    tf.add_paragraph().text = "Draft bullet C: extra line to be condensed."
    grp = s1.shapes.add_group_shape()
    sub = grp.shapes.add_textbox(Inches(0.6), Inches(5.1), Inches(5.5), Inches(0.7))
    sub.text = "Group tag: Reactor-Alpha"
    s1.notes_slide.notes_text_frame.text = "Initial reading was 78.4% before recalibration."

    # Slide 2: native chart with chart title + empty notes
    s2 = deck.slides.add_slide(deck.slide_layouts[6])
    t2 = s2.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(12), Inches(0.8))
    t2.text = "Reaction Conversion Across Runs"
    cdata = CategoryChartData()
    cdata.categories = ["Run-1", "Run-2"]
    cdata.add_series("Yield (%)", [78.4, 82.0])
    ch_shape = s2.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.6), Inches(1.5), Inches(7.5), Inches(4.8), cdata)
    ch_shape.chart.has_title = True
    ch_shape.chart.chart_title.text_frame.text = "Catalyst Yield (78.4% baseline)"

    # Slide 3: summary slide + untouched notes
    s3 = deck.slides.add_slide(deck.slide_layouts[6])
    t3 = s3.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(12), Inches(0.8))
    t3.text = "Summary and Key Findings"
    b3 = s3.shapes.add_textbox(Inches(0.6), Inches(1.6), Inches(11), Inches(2.0))
    b3.text = "Headline yield remained 78.4% in pilot testing."
    s3.notes_slide.notes_text_frame.text = "Keep slide 3 presenter notes untouched."

    deck.save(str(path))
    return {
        "s1_title": t1.shape_id, "s1_body": body.shape_id, "s1_group_child": sub.shape_id,
        "s2_chart": ch_shape.shape_id, "s3_body": b3.shape_id,
    }


class EditorialOperationsAndDelivery(unittest.TestCase):
    def invoke(self, raw, work, out, verb, *extra, office=False):
        args = [str(ENTRY), verb, "--input", str(raw), "--work", str(work), "--output", str(out), *extra]
        lookup = shutil.which

        def maybe_no_office(name, *a, **kw):
            if not office and name in ("soffice", "libreoffice"):
                return None
            return lookup(name, *a, **kw)

        out_s, err_s = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", args), patch.object(shutil, "which", maybe_no_office), \
                contextlib.redirect_stdout(out_s), contextlib.redirect_stderr(err_s):
            rc = ENGINE["main"]()
        return rc, out_s.getvalue(), err_s.getvalue()

    def test_rewrite_notes_group_chart_title_series_figure_and_stale_sync(self):
        with ENGINE["delivery"].crop_workspace() as root:
            raw, work, out = (Path(root) / n for n in ("input", "work", "output"))
            raw.mkdir()
            ids = make_editable_deck(raw / "starting.pptx")
            img_path = raw / "artifacts/micrograph.png"
            img_path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (600, 300), "#2E6B5E").save(img_path, format="PNG")
            (raw / "task.md").write_text("Revise yield to 84.1%, condense slide 1, update chart and notes.", encoding="utf-8")
            write_json(raw / "case.json", {
                "case_id": "EDIT-DEEP-09",
                "output_contract": [
                    "case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"
                ],
            })

            # Step 1: update only title & chart series -> stale_readings should catch body/notes/chart_title/summary
            plan = {
                "draft": "starting.pptx",
                "deliver": "presentation.pptx",
                "edits": [
                    {"op": "words", "slide": 1, "shape": ids["s1_title"], "before": "78.4%", "after": "84.1%"},
                    {"op": "series", "slide": 2, "shape": ids["s2_chart"],
                     "categories": ["Run-1", "Run-2", "Run-3"],
                     "series": [{"name": "Yield (%)", "values": [84.1, 82.0, 86.5]}]},
                ],
            }
            write_json(work / "patch_spec.json", plan)
            rc, _, err = self.invoke(raw, work, out, "build")
            self.assertEqual(rc, 0, err)
            res1 = read_json(out / "result.json")
            self.assertGreaterEqual(len(res1["stale_readings"]), 3)
            locs = {item["location"] for item in res1["stale_readings"]}
            self.assertIn("notes", locs)
            self.assertTrue(any("chart" in loc for loc in locs))

            # Verify slide 3 stayed byte-identical during step 1
            with zipfile.ZipFile(raw / "starting.pptx") as orig_z, zipfile.ZipFile(out / "presentation.pptx") as out_z:
                self.assertEqual(orig_z.read("ppt/slides/slide3.xml"), out_z.read("ppt/slides/slide3.xml"))
                self.assertEqual(orig_z.read("ppt/notesSlides/notesSlide2.xml"), out_z.read("ppt/notesSlides/notesSlide2.xml"))

            # Step 2: synchronize body (rewrite), group child (words), chart_title, notes (replace_all & set),
            # insert aspect-safe figure on slide 1, update slide 3 summary, and append slide 4
            plan["edits"].extend([
                {"op": "rewrite", "slide": 1, "shape": ids["s1_body"],
                 "lines": ["Recalibrated yield reaches 84.1%.", "Baseline method condensed for review."]},
                {"op": "words", "slide": 1, "shape": ids["s1_group_child"],
                 "before": "Reactor-Alpha", "after": "Reactor-Beta"},
                {"op": "note", "slide": 1, "replace_all": "Recalibrated yield is 84.1%.\nDescribe sensor drift bounds."},
                {"op": "chart_title", "slide": 2, "shape": ids["s2_chart"], "before": "78.4%", "after": "84.1%"},
                {"op": "note", "slide": 2, "set": "Walk through Run-1 to Run-3 progression.\nNote Run-3 peak at 86.5%."},
                {"op": "figure", "slide": 1, "path": "artifacts/micrograph.png",
                 "caption": "Fig. 1: Post-recalibration catalyst surface.", "box": [0.54, 0.22, 0.40, 0.56]},
                {"op": "words", "slide": 3, "shape": ids["s3_body"], "before": "78.4%", "after": "84.1%"},
            ])
            plan["add"] = [{
                "role": "limitations",
                "title": "Next step: scale-up stability testing",
                "lines": ["Verify 86.5% yield over 500 h operation.", "Assess thermal cycling loss."],
                "notes": "Summarize scale-up scope and duration.",
            }]
            plan["budget"] = {"minutes": 1, "audience": "review committee"}
            plan["checklist"] = [
                {"id": "CHK-1", "slide": 1, "target": "notes", "expected": {"contains": "84.1%", "absent": "78.4%"}},
                {"id": "CHK-2", "slide": 2, "target": "chart", "expected": {"contains": "Run-3"}},
                {"id": "CHK-3", "slide": 3, "target": "body", "expected": {"contains": "84.1%", "absent": "78.4%"}},
            ]
            write_json(work / "patch_spec.json", plan)
            rc, _, err = self.invoke(raw, work, out, "build")
            self.assertEqual(rc, 0, err)
            res2 = read_json(out / "result.json")
            self.assertEqual(res2["status"], "completed")
            self.assertTrue(res2["contract_valid"])
            self.assertEqual(res2["stale_readings"], [])
            self.assertEqual(res2["page_count"], 4)
            self.assertTrue(all(c["passed"] for c in res2["checklist_results"]))
            self.assertEqual(res2["deck_plan"], "deck_plan.json")
            self.assertEqual(res2["speaker_notes"], "speaker_notes.md")

            pres = Presentation(str(out / "presentation.pptx"))
            self.assertEqual(len(pres.slides), 4)
            self.assertIn("Reactor-Beta", " ".join(
                s.text for g in pres.slides[0].shapes if hasattr(g, "shapes") for s in g.shapes if s.has_text_frame
            ))
            # Slide 1 figure keeps 600:300 = 2.0 aspect ratio
            pic = next(s for s in pres.slides[0].shapes if s.shape_type == 13)
            self.assertAlmostEqual(pic.width / pic.height, 2.0, delta=0.05)
            # Slide 2 chart updated to 3 points
            chart = next(s.chart for s in pres.slides[1].shapes if s.has_chart)
            self.assertEqual(list(chart.series[0].values), [84.1, 82.0, 86.5])
            self.assertIn("84.1%", chart.chart_title.text_frame.text)
            # Slide 3 notes remained byte-identical because slide 3 had no note op
            with zipfile.ZipFile(raw / "starting.pptx") as orig_z, zipfile.ZipFile(out / "presentation.pptx") as out_z:
                self.assertEqual(orig_z.read("ppt/notesSlides/notesSlide2.xml"), out_z.read("ppt/notesSlides/notesSlide2.xml"))

    def test_public_contract_honest_pdf_missing_and_package_hygiene(self):
        with ENGINE["delivery"].crop_workspace() as root:
            raw, work, out = (Path(root) / n for n in ("input", "work", "output"))
            raw.mkdir()
            (raw / "task.md").write_text("Deliver presentation and real PDF export.", encoding="utf-8")
            write_json(raw / "case.json", {
                "case_id": "PUB-CONTRACT-88",
                "output_contract": [
                    "case_id", "status", "editable_source", "export_artifact",
                    "content_map", "compliance_checks", "exceptions",
                ],
            })
            write_json(work / "patch_spec.json", {
                "draft": None,
                "deliver": "presentation.pptx",
                "add": [{"title": "Clean executive finding", "lines": ["Measured gain is 12.4%."],
                         "notes": "Present the gain and discuss limits."}],
            })
            # Without LibreOffice -> partial, no fake PDF, honest exception
            rc, _, _ = self.invoke(raw, work, out, "build", office=False)
            self.assertNotEqual(rc, 0)
            partial = read_json(out / "result.json")
            self.assertEqual(partial["status"], "partial")
            self.assertFalse(partial["contract_valid"])
            self.assertFalse(list(out.glob("*.pdf")))
            self.assertTrue(any("LibreOffice" in e for e in partial["exceptions"]))

            # With LibreOffice (if installed on host) -> full completion
            if OFFICE:
                rc, _, err = self.invoke(raw, work, out, "build", office=True)
                self.assertEqual(rc, 0, err)
                ok = read_json(out / "result.json")
                self.assertEqual(ok["status"], "completed")
                self.assertTrue(ok["contract_valid"])
                self.assertEqual(ok["editable_source"], "presentation.pptx")
                self.assertEqual(ok["export_artifact"], "slides.pdf")
                self.assertEqual(ok["exceptions"], [])

        # Package hygiene check on the real skill directory
        files = []
        for path in BASE.rglob("*"):
            self.assertFalse(path.is_symlink() or getattr(path, "is_junction", lambda: False)(), path)
            self.assertNotEqual(path.name, "__pycache__")
            if path.is_file():
                files.append(path)
                self.assertIn(path.suffix.lower(), {".py", ".md", ".txt", ".json"})
                self.assertLess(path.stat().st_size, 500_000)
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("\0", text)
                if path.suffix.lower() == ".py":
                    self.assertIn("dont_write_bytecode", text)
        self.assertLess(len(files), 50)
        self.assertLess(sum(p.stat().st_size for p in files), 2_000_000)


if __name__ == "__main__":
    unittest.main()
