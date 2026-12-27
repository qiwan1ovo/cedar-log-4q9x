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
ENTRY = BASE / "engine" / "scion_revision.py"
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
        example = runpy.run_path(str(BASE / "tests" / "test_revision.py"))
        edit = example["rice_deck"](self.raw / SOURCE)
        self.starter, self.approved = "revision.starter.json", "patch_spec.json"
        self.plan = {"file": SOURCE, "case_id": "annotation", "comments": ["approved by trial lead"],
                     "operations": [
                         {"op": "text", "page": 1, "shape_id": 2, "old": "SPDA", "new": "SPAD", "notes": "typo"},
                         {"op": "replace", "slide": 1, "shape": 3, "old_text": "Cultivar", "new_text": "Line"},
                         {"op": "table", "slide": 1, "shape": edit["mirror"]["shape"],
                          "row": 1, "col": 1, "before": "Cultivar", "after": "Line"},
                         dict(edit, op="chart", description="Repeat the corrected value in the table")]}

    def inspect_plan(self, starter):
        self.assertIn("Leaf SPDA", starter["source_slides"][0]["heading"])
        self.assertFalse((self.work / "v0.pptx").exists())

    def change_plan(self):
        self.plan["operations"][0]["new"] = "SPAD index"

    def check_deck(self, path, rerun=False):
        slides = Presentation(path).slides
        self.assertEqual(slides[0].shapes.title.text, "Leaf SPAD index" if rerun else "Leaf SPAD")
        self.assertEqual(next(s.table for s in slides[0].shapes if s.has_table).cell(1, 1).text, "−0.72")
        self.assertAlmostEqual(next(s.chart for s in slides[1].shapes if s.has_chart).series[0].values[0], -.72)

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

    def test_starter_and_revision_plan_fallback_and_norm_autofit_strip(self):
        try:
            from lxml import etree as ET
        except ImportError as exc:
            self.fail("lxml is required: " + str(exc))
        import zipfile
        # Inject <a:normAutofit/> into slide 1 shape 2 (the title) in the source PPTX
        src_path = self.raw / SOURCE
        with zipfile.ZipFile(src_path, "r") as zf:
            parts = {n: zf.read(n) for n in zf.namelist()}
        root = ET.fromstring(parts["ppt/slides/slide1.xml"])
        A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
        for sp in root.iter(P_NS + "sp"):
            cnv = sp.find(f"./{P_NS}nvSpPr/{P_NS}cNvPr")
            if cnv is not None and cnv.get("id") == "2":
                body_pr = sp.find(f"./{P_NS}txBody/{A_NS}bodyPr")
                for child in list(body_pr):
                    if child.tag in (A_NS + "noAutofit", A_NS + "normAutofit", A_NS + "spAutoFit"):
                        body_pr.remove(child)
                body_pr.append(ET.Element(A_NS + "normAutofit", fontScale="92500"))
        parts["ppt/slides/slide1.xml"] = ET.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
        with zipfile.ZipFile(src_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, blob in parts.items():
                zf.writestr(name, blob)

        write(self.raw / "case.json", {"case_id": "AUTOFIT-FALLBACK", "output_contract": {}})
        self.invoke("inspect")
        # Edit revision.starter.json directly WITHOUT creating patch_spec.json!
        starter_path = self.work / self.starter
        starter = read(starter_path)
        starter["edits"] = [
            {"op": "words", "slide": 1, "shape": 2, "before": "SPDA", "after": "SPAD", "count": 1}
        ]
        write(starter_path, starter)
        self.assertFalse((self.work / "patch_spec.json").exists())
        stdout_buf = io.StringIO()
        args = [str(ENTRY), "build", "--input", str(self.raw), "--work", str(self.work), "--output", str(self.out)]
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(stdout_buf):
            rc = ENGINE["main"]()
        self.assertEqual(rc, 0, stdout_buf.getvalue())
        self.assertIn("scion_revision build:", stdout_buf.getvalue())
        result = read(self.out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"])
        # Verify modified shape stripped normAutofit -> noAutofit while untouched slide 2 stayed byte-identical
        with zipfile.ZipFile(self.out / result["deck"], "r") as zf:
            s1 = ET.fromstring(zf.read("ppt/slides/slide1.xml"))
            s2_bytes = zf.read("ppt/slides/slide2.xml")
        self.assertEqual(s2_bytes, parts["ppt/slides/slide2.xml"])
        for sp in s1.iter(P_NS + "sp"):
            cnv = sp.find(f"./{P_NS}nvSpPr/{P_NS}cNvPr")
            if cnv is not None and cnv.get("id") == "2":
                body = sp.find(P_NS + "txBody")
                self.assertFalse(any(e.tag == A_NS + "normAutofit" for e in body.iter()))
                self.assertTrue(any(e.tag == A_NS + "noAutofit" for e in body.iter()))

        # Also test revision_plan.json priority over revision.starter.json
        rev_plan = self.work / "revision_plan.json"
        starter["edits"][0]["after"] = "SPAD-v2"
        write(rev_plan, starter)
        res2 = self.invoke("build")
        self.assertEqual(res2["status"], "completed")
        slides = Presentation(self.out / res2["deck"]).slides
        self.assertEqual(slides[0].shapes.title.text, "Leaf SPAD-v2")
