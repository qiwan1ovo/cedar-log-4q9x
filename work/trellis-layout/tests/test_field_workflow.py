"""Exercise inspect, an annotated agent plan, automatic readback, and contract publication."""
import sys
sys.dont_write_bytecode = True

import contextlib
import io
import json
import runpy
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from pptx import Presentation
except ImportError as exc:
    raise RuntimeError("These editable-deck checks require python-pptx") from exc

BASE = Path(__file__).resolve().parents[1]
ENTRY = BASE / "engine" / "trellis_layout.py"
ENGINE = runpy.run_path(str(ENTRY))
SOURCE = "wheat_source_204.pptx"


def write(path, item):
    path.write_bytes(json.dumps(item, ensure_ascii=False).encode("utf8"))


def read(path):
    return json.loads(path.read_bytes())


class FieldWorkflow(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = stack.enter_context(ENGINE["delivery"].crop_workspace())
        self.raw, self.work, self.out = (root / name for name in ("input", "work", "output"))
        self.raw.mkdir()
        (self.raw / "task.md").write_bytes(b"Prepare the corrected wheat trial presentation.")
        stack.enter_context(patch.object(shutil, "which", return_value=None))
        deck = Presentation()
        cover = deck.slides.add_slide(deck.slide_layouts[0])
        cover.shapes.title.text = "Flag leaf at heading"
        measurement = deck.slides.add_slide(deck.slide_layouts[1])
        measurement.shapes.title.text = "Irrigated plots"
        measurement.notes_slide.notes_text_frame.text = "Explain cultivar identifiers."
        deck.save(self.raw / SOURCE)
        template = Presentation()
        template.save(self.raw / "institute_master_5.pptx")
        (self.raw / "harvest.tsv").write_bytes(b"cultivar\tkg_ha\n001\t5400\n002\t0\n")
        self.starter, self.approved = "layout.starter.json", "adapt_spec.json"
        self.plan = {"source": SOURCE, "master": "institute_master_5.pptx", "case_id": "annotation",
                     "layout_names": [template.slide_layouts[i].name for i in (0, 1)],
                     "objects": [{"op": "chart", "feed": "harvest.tsv", "page": 2, "notes": "native chart",
                                  "fields": ["cultivar", "kg_ha"]}], "comments": ["preserve units"]}

    def inspect_plan(self, starter):
        self.assertEqual(starter["template"], self.plan["master"])
        self.assertEqual(starter["available_layouts"]["1"], self.plan["layout_names"][0])
        self.assertEqual(starter["source_columns"]["harvest.tsv"], ["cultivar", "kg_ha"])

    def change_plan(self):
        self.plan["objects"][0]["op"] = "table"

    def check_deck(self, path, rerun=False):
        slide = Presentation(path).slides[1]
        if rerun:
            self.assertEqual(next(s.table for s in slide.shapes if s.has_table).cell(1, 1).text, "5400")
        else:
            self.assertEqual(list(next(s.chart for s in slide.shapes if s.has_chart).series[0].values), [5400, 0])
        self.assertEqual(slide.notes_slide.notes_text_frame.text, "Explain cultivar identifiers.")

    def invoke(self, verb, *extra, success=True):
        args = [ENTRY, verb, "--input", self.raw, "--work", self.work, "--output", self.out, *extra]
        errors = io.StringIO()
        with patch.object(sys, "argv", list(map(str, args))), contextlib.redirect_stderr(errors):
            rc = ENGINE["main"]()
        receipt = self.out / "result.json"
        result = read(receipt) if receipt.exists() else {}
        self.assertEqual(rc == 0, success, (verb, rc, errors.getvalue(), result))
        if success and verb != "inspect":
            self.assertEqual(result["status"], "completed", result)
            self.assertIs(result["contract_valid"], True)
            self.assertEqual(result["output_contract_check"]["needs_agent_mapping"], [])
            if not result.get("rendered"):
                self.assertTrue(any("LibreOffice unavailable" in w for w in result["warnings"]))
            self.assertEqual(result["issues"], [])
        return result

    def prepare(self, contract):
        write(self.raw / "case.json", {"case_id": 41, "output_contract": contract})
        self.invoke("inspect")
        self.assertFalse(self.out.exists())
        starter = read(self.work / self.starter)
        self.assertEqual(starter["draft"], SOURCE)
        self.inspect_plan(starter)
        write(self.work / self.approved, self.plan)

    def test_schema_build_and_changed_plan_rerun(self):
        fields = {"deck": {"type": "string"}, "pptx": {"type": "string"}, "slide_deck": {"type": "string"},
                  "output_pptx": {"type": "string", "const": "custom/field.pptx"},
                  "status": {"const": "completed"}, "contract_valid": {"const": True},
                  "revised_deck": {"type": "string"}, "report_md": {"type": "string"},
                  "summary_json": {"type": "string"}}
        self.prepare({"type": "object", "required": list(fields), "properties": {
            **fields, "deck_pdf": {"type": "string", "default": "custom/optional.pdf"}}})
        for iteration in range(2):
            if iteration:
                self.change_plan()
                write(self.work / self.approved, self.plan)
            result = self.invoke("build", "--finalize-values", self.work / "unneeded.json")
            for key in ("deck", "pptx", "slide_deck", "output_pptx", "revised_deck"):
                self.assertEqual(result[key], "custom/field.pptx")
            self.assertNotIn("deck_pdf", result)
            self.check_deck(self.out / result["deck"], bool(iteration))
            self.assertEqual(read(self.work / self.approved), self.plan)
            self.assertEqual(self.invoke("verify"), result)
            self.assertEqual(self.invoke("finalize", "--finalize-values", self.work / "unneeded.json"), result)

    def test_flat_custom_artifact_and_tampering(self):
        paths = {"slide_deck": "talk/final.pptx", "report_md": "notes/report.md", "summary_json": "audit/check.json"}
        self.prepare(paths)
        result = self.invoke("run")
        for key, name in paths.items():
            self.assertEqual(result[key], name)
            self.assertGreater((self.out / name).stat().st_size, 0)
            self.assertIn(name, result["artifacts"])
        changed = self.out / paths["report_md"]
        changed.write_bytes(b"different notes")
        bad = self.invoke("verify", success=False)
        self.assertFalse(bad["contract_valid"])
        self.assertIn(paths["report_md"], bad["missing_files"])
        self.assertEqual(changed.read_bytes(), b"different notes")

    def test_marginal_table_contrast_is_advisory(self):
        self.change_plan()
        self.prepare({"pptx": "transferred.pptx"})
        with patch.dict(ENGINE["audit"].__globals__, ratio=lambda fg, bg: 4.3):
            result = self.invoke("build")
            self.assertTrue(any("contrast 4.30" in item for item in result["warnings"]))
            self.assertEqual(self.invoke("verify"), result)
        with patch.dict(ENGINE["audit"].__globals__, ratio=lambda fg, bg: 1.2):
            self.assertTrue(self.invoke("build", success=False)["issues"])

    def test_nested_paths_and_reviewed_values(self):
        self.prepare({"revised_deck": {"type": "file", "required": True, "value": "trial-v2.pptx"},
                      "report": {"type": "string", "required": True, "value": "release.md"},
                      "deck_pdf": {"type": "pdf", "required": False, "value": "trial-v2.pdf"},
                      "station": {"type": "string", "required": True},
                      "allowed_files": ["trial-v2.pptx", "release.md", "result.json"]})
        overlay = self.work / "values.json"
        early = self.invoke("build", "--finalize-values", overlay, success=False)
        self.assertEqual(early["output_contract_check"]["needs_agent_mapping"], ["station"])
        self.assertEqual(early["status"], "partial")
        write(overlay, {"station": "North nursery"})
        final = self.invoke("finalize", "--finalize-values", overlay)
        self.assertEqual(final["station"], "North nursery")
        self.assertEqual(set(final["artifacts"]), {"trial-v2.pptx", "release.md"})
        self.assertEqual({p.name for p in self.out.iterdir()}, {"trial-v2.pptx", "release.md", "result.json"})
        self.assertEqual(self.invoke("verify"), final)

    def test_mandatory_pdf_requires_actual_rendering(self):
        self.prepare({"deck": "output.pptx", "deck_pdf": "handouts/field.pdf"})
        incomplete = self.invoke("build", success=False)
        self.assertFalse(incomplete["contract_valid"])
        self.assertIn("handouts/field.pdf", incomplete["missing_files"])
        self.assertTrue((self.out / "output.pptx").is_file())
        self.assertFalse((self.out / "handouts/field.pdf").exists())
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz

        def render(command, **kwargs):
            with fitz.open() as pdf:
                for i, slide in enumerate(Presentation(command[-1]).slides, 1):
                    pdf.new_page().insert_text((80, 80), f"Field trial {i}")
                pdf.save(kwargs["cwd"] / "slides.pdf")

        with patch.object(shutil, "which", return_value="soffice"), patch("subprocess.run", side_effect=render):
            result = self.invoke("run")
        self.assertEqual(result["deck_pdf"], "handouts/field.pdf")
        pdf = self.out / result["deck_pdf"]
        self.assertEqual(pdf.read_bytes(), (self.out / "slides.pdf").read_bytes())
        self.assertEqual(self.invoke("verify"), result)
        pdf.write_bytes(b"altered")
        self.assertFalse(self.invoke("verify", success=False)["contract_valid"])

    def test_layout_plan_starter_fallback_and_frozen_template_autofit_warning(self):
        # Default python-pptx template slideMaster1.xml contains <a:normAutofit/>
        write(self.raw / "case.json", {"case_id": "TL-FALLBACK", "output_contract": {}})
        out_buf = io.StringIO()
        args = [str(ENTRY), "inspect", "--input", str(self.raw), "--work", str(self.work), "--output", str(self.out)]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(out_buf):
            self.assertEqual(ENGINE["main"](), 0)
        self.assertIn("trellis_layout inspect:", out_buf.getvalue())
        self.assertFalse((self.work / "adapt_spec.json").exists())

        # Build directly from layout.starter.json without creating adapt_spec.json
        out_buf = io.StringIO()
        args = [str(ENTRY), "build", "--input", str(self.raw), "--work", str(self.work), "--output", str(self.out)]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(out_buf):
            self.assertEqual(ENGINE["main"](), 0)
        self.assertIn("trellis_layout build:", out_buf.getvalue())
        result = read(self.out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"])
        self.assertTrue(any("Frozen template master/layout retains AutoFit" in w for w in result["warnings"]))
        # Migrated slides remain strictly AutoFit-free
        A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        for slide in Presentation(self.out / result["deck"]).slides:
            self.assertFalse(list(slide._element.iter(A_NS + "normAutofit")))
            self.assertFalse(list(slide._element.iter(A_NS + "spAutoFit")))

        # layout_plan.json overrides layout.starter.json cleanly
        starter = read(self.work / "layout.starter.json")
        starter["objects"] = [{"op": "table", "feed": "harvest.tsv", "page": 2, "fields": ["cultivar", "kg_ha"]}]
        write(self.work / "layout_plan.json", starter)
        result2 = self.invoke("build")
        self.assertEqual(result2["status"], "completed")
        slide2 = Presentation(self.out / result2["deck"]).slides[1]
        self.assertEqual(next(s.table for s in slide2.shapes if s.has_table).cell(1, 1).text, "5400")

    def test_template_only_pages_composition_and_report_summary_autobind(self):
        # Remove draft PPTX so only the template PPTX + harvest.tsv remain
        (self.raw / SOURCE).unlink()
        write(self.raw / "case.json", {
            "case_id": "TL-COMPOSE",
            "output_contract": {
                "required_files": ["deck.pptx", "report.md", "summary.json"],
                "required_fields": ["report_md", "summary_json"],
            },
        })
        self.invoke("inspect")
        starter = read(self.work / "layout.starter.json")
        self.assertIsNone(starter["draft"])
        self.assertEqual(starter["template"], "institute_master_5.pptx")
        starter["pages"] = [
            {"title": "Winter Wheat Trial 2025", "subtitle": "Field station summary", "notes": "Welcome remarks."},
            {
                "title": "Grain Yield by Cultivar",
                "lines": ["Cultivar 001 reached 5400 kg/ha.", "Zero-input check recorded 0 kg/ha."],
                "table": {"headers": ["Cultivar", "SPAD"], "rows": [["001", "41.5"], ["002", "38.2"]]},
                "chart": {"file": "harvest.tsv", "columns": ["cultivar", "kg_ha"], "chart_type": "column"},
                "notes": "Highlight cultivar 001 yield.",
            },
        ]
        write(self.work / "layout_plan.json", starter)
        result = self.invoke("build")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"])
        self.assertEqual(result["deck"], "deck.pptx")
        self.assertEqual(result["report_md"], "report.md")
        self.assertEqual(result["summary_json"], "summary.json")
        self.assertEqual(result["page_count"], 2)
        self.assertTrue((self.out / "report.md").is_file())
        self.assertTrue((self.out / "summary.json").is_file())
        deck = Presentation(self.out / "deck.pptx")
        self.assertEqual(len(deck.slides), 2)
        self.assertIn("Winter Wheat Trial 2025", deck.slides[0].shapes.title.text)
        self.assertEqual(deck.slides[0].notes_slide.notes_text_frame.text, "Welcome remarks.")
        self.assertEqual(next(s.table for s in deck.slides[1].shapes if s.has_table).cell(1, 1).text, "41.5")
        self.assertEqual(list(next(s.chart for s in deck.slides[1].shapes if s.has_chart).series[0].values), [5400, 0])
        # Verify independently
        self.assertEqual(self.invoke("verify"), result)
