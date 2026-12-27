"""End-to-end publication checks, including a deterministic local Office test double."""
import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import pymupdf as fitz
except ImportError:
    import fitz
from pptx import Presentation

KIT = Path(__file__).resolve().parents[1]


def load(module):
    spec = importlib.util.spec_from_file_location(module, KIT / "engine" / (module + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


engine, evidence, proof = map(load, ("panicle_talk", "talk_evidence", "deck_proof"))


class Rehearsal(unittest.TestCase):
    def test_bilingual_ngram_overlap_and_rate_bounds(self):
        for lang, text in (("zh", "水稻开花期受到干旱胁迫时田间产量下降，灌水处理保持稳定。"),
                           ("en", "Rice grain yield fell under drought at flowering while irrigated plots retained yield.")):
            with self.subTest(language=lang):
                self.assertGreaterEqual(evidence.notes_overlap(text + (" 看图" if lang == "zh" else " Read on."), text), .72)
                self.assertLess(evidence.notes_overlap("Find the experimental unit. 指出试验单位。", text), .3)
                pace = evidence.pacing_audit({"notes": {"explain": (text + " ") * 4}, "seconds": 5},
                                             lang, "agronomists")
                self.assertGreater(pace["deviation_ratio"], 0)
                self.assertEqual(pace["status"], "over")
                self.assertLess(pace["range_seconds"][0], pace["estimated_seconds"])
                self.assertGreater(pace["range_seconds"][1], pace["estimated_seconds"])
                if lang == "zh":
                    self.assertIn("先删次要结果", pace["suggestion"])

    def test_generic_speaker_prompts_do_not_invent_story_coverage(self):
        pages = [{"kind": "cover", "title": "Wheat"}] + [
            {"kind": "claim", "title": title, "notes": {"guide": "Discuss the limits."}}
            for title in ("Plots received irrigation", "Yield increased", "The group discussed wheat")]
        self.assertEqual(evidence.storyline_audit(pages)["missing"], ["boundary"])
        pages[-1]["title"] = "Cross-season transfer was not tested"
        report = evidence.storyline_audit(pages)
        self.assertTrue(report["ordered"])
        self.assertFalse(report["missing"])
        self.assertEqual(report["title_roles"]["boundary"], [4])

    def test_render_defects_have_page_specific_actions(self):
        pages = [{"page": 1, "blank": True, "edge_overflow": 0, "overlapping_lines": 0},
                 {"page": 2, "blank": False, "edge_overflow": 1, "overlapping_lines": 1,
                  "preview_error": "RuntimeError"}]
        with patch.object(proof, "convert", return_value=pages):
            review = proof.evaluate(b"fixture", None, 3)
        actions = {r["category"]: r["page"] for r in review["repair_plan"]}
        self.assertEqual(actions, {"blank": 1, "edge_overflow": 2, "text_overlap": 2,
                                   "page_count": 3, "page_preview": 2})
        for row in review["repair_plan"]:
            self.assertEqual(set(row), {"page", "severity", "category", "object", "detail", "suggested_action"})


class Publication(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.raw, self.work, self.out = [self.base / n for n in ("raw", "review", "public")]
        self.raw.mkdir()
        self.case = {"case_id": "W-93", "slide_count": 2, "duration_seconds": 90}
        (self.raw / "task.md").write_text("Present the rice trial to field agronomists.", encoding="utf8")
        (self.raw / "rice.md").write_text(
            "Rice yield under water stress\n\nWater stress reduced grain yield. Grain yield fell by 0.72 t/ha.\n",
            encoding="utf8")
        self.exports = 0

    def stage(self, verb, code=0, render=False, flags=()):
        engine.save(self.raw / "case.json", self.case)
        argv = [engine.__file__, verb, "--input", str(self.raw), "--work", str(self.work),
                "--output", str(self.out), *map(str, flags)]
        err = io.StringIO()
        with patch.object(sys, "argv", argv), patch.object(shutil, "which", return_value="soffice" if render else None), \
                patch.object(subprocess, "run", side_effect=self.export), contextlib.redirect_stderr(err):
            status = engine.main()
        self.assertEqual(status, code, err.getvalue())
        receipt = self.out / "result.json"
        return engine.read(receipt) if receipt.is_file() else {}

    def export(self, args, **kwargs):
        self.exports += 1
        with fitz.open() as pdf:
            for i, _ in enumerate(Presentation(args[-1]).slides, 1):
                page = pdf.new_page()
                page.insert_text((30, 60), f"Wheat field measurements {i}")
            pdf.save(kwargs["cwd"] / "slides.pdf")
        return subprocess.CompletedProcess(args, 0)

    def test_named_contract_previews_are_hashed_and_reopened(self):
        paths = {"handout/crop.pdf", "plates/p01.png", "plates/p02.png"}
        names = paths | {"result.json", "field/rice.pptx", "render_review.json"}
        self.case.update(required_files=sorted(names), output_contract={"allowed_files": sorted(names)})
        self.stage("inspect")
        draft = self.work / "talk.starter.json"
        self.assertEqual(engine.read(draft)["deck"], "field/rice.pptx")
        self.assertIn("field agronomists", (self.work / "talk_digest.md").read_text(encoding="utf8"))
        receipt = self.stage("build", render=True, flags=("--spec", draft))
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(set(receipt["preview_sha256"]), paths)
        self.assertEqual(self.stage("finalize"), receipt)
        self.assertEqual(self.exports, 1)
        self.assertEqual(set(engine.delivery.file_map(self.out)), names)
        for name in paths:
            digest = hashlib.sha256((self.out / name).read_bytes()).hexdigest()
            self.assertEqual(receipt["artifacts"][name], digest)
            self.assertEqual(receipt["preview_sha256"][name], digest)
        with fitz.open(self.out / "handout/crop.pdf") as doc:
            self.assertEqual(len(doc), 2)
            self.assertIn("measurements 2", doc[1].get_text())

    def test_task_paths_and_repair_plan_survive_verified_publication(self):
        (self.raw / "task.md").write_text(
            "Save the deck as field/crop.pptx. Preview directory: views/\nAudience: field agronomists",
            encoding="utf8")
        self.stage("init")
        plan = engine.read(self.work / "deck_spec.json")
        self.assertEqual(plan["deck"], "field/crop.pptx")
        page = plan["pages"][1]
        page["notes"]["explain"] = page["title"] + ". " + page["bullets"][0]
        page["notes"]["guide"] = "Read the crop stage and treatment carefully. " * 8
        page["seconds"], plan["pages"][0]["seconds"] = 8, 82
        engine.save(self.work / "deck_spec.json", plan)
        self.stage("build", render=True)
        receipt = self.stage("verify")
        self.assertEqual(set(receipt["preview_sha256"]),
                         {"views/slides.pdf", "views/slide-001.png", "views/slide-002.png"})
        native = engine.read(self.out / "slide_audit.json")
        self.assertEqual(native["repair_plan"], engine.read(self.work / "render_review.json")["repair_plan"])
        self.assertTrue({"notes_overlap", "pacing"} <= {r["category"] for r in native["repair_plan"]})
        self.assertGreaterEqual(native["pages"][1]["notes_overlap"], .72)
        self.assertEqual(native["pages"][1]["pacing_audit"]["audience"], "field agronomists")
        self.assertEqual(len(native["render_pages"]), 2)

    def test_unavailable_mandatory_previews_stay_partial_even_with_stale_files(self):
        names = ["fig/page_02.png", "proof/field.pdf"]
        self.case["output_contract"] = {"required_files": names}
        for name in names:
            engine.save(self.out / name, b"old export")
        result = self.stage("build", 1)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["contract_valid"])
        self.assertEqual(result["missing_files"], names)
        self.assertEqual(result["preview_sha256"], {})
        self.assertTrue((self.out / "talk.pptx").is_file())
        report = engine.read(self.out / "slide_audit.json")
        self.assertEqual({r["object"] for r in report["repair_plan"]
                          if r["category"] == "required_preview"}, set(names))
        self.assertFalse(set(names) & result["artifacts"].keys())

    def test_factual_failure_reports_the_page_and_retains_the_last_deck(self):
        self.stage("build")
        original = (self.out / "talk.pptx").read_bytes()
        plan = engine.read(self.work / "deck_spec.json")
        plan["pages"][1]["bullets"] = ["The yield loss was 9.99 t/ha."]
        engine.save(self.work / "deck_spec.json", plan)
        failed = self.stage("build", 1)
        self.assertEqual(failed["status"], "partial")
        self.assertEqual((self.out / "talk.pptx").read_bytes(), original)
        for name in ("slide_audit.json", "render_review.json"):
            action = engine.read(self.work / name)["repair_plan"][0]
            self.assertEqual((action["page"], action["severity"], action["category"]), (2, "error", "facts"))
            self.assertIn("9.99", action["detail"])

    def test_observations_and_recomputed_difference_have_identical_evidence_ledgers(self):
        (self.raw / "rice.md").write_text(
            "Rice yield in field plots\n\nIrrigation yielded 6.40 t/ha.\n\nControl yielded 5.20 t/ha.",
            encoding="utf8")
        self.stage("init")
        operands = {"a": {"subject": "Irrigation", "value": "6.40", "unit": "t/ha", "source": "e2"},
                    "b": {"subject": "Control", "value": "5.20", "unit": "t/ha", "source": "e3"}}
        plan = {"pages": [
            {"kind": "cover", "title": "Rice yield in field plots", "sources": ["e1"], "seconds": 20,
             "bullets": ["A comparison of water treatments"]},
            {"kind": "claim", "title": "Irrigation increased rice yield", "seconds": 70,
             "sources": ["e2", "e3"], "bullets": ["The observed difference was 1.20 t/ha."],
             "claims": [dict(v, metric="yield") for v in operands.values()],
             "derived_metrics": [{"name": "Yield difference", "formula": "a - b", "value": "1.20",
                                  "unit": "t/ha", "inputs": operands}]}]}
        engine.save(self.work / "deck_spec.json", plan)
        self.stage("build")
        self.stage("verify")
        slide = engine.read(self.out / "slide_audit.json")["pages"][1]
        trace = engine.read(self.out / "evidence_map.json")["slides"][1]
        self.assertEqual(slide["claims"], trace["claims"])
        self.assertEqual(slide["derived_metrics"], trace["derived_metrics"])
        calc = trace["derived_metrics"][0]
        self.assertTrue(calc["verified"])
        self.assertEqual(calc["inputs"]["b"]["locator"], "line 5")
        self.assertEqual(calc["recomputed"], "1.20")

    def test_explicit_preview_folder_and_protected_public_readback(self):
        names = {"wheat.pptx", "result.json", "review/crop.pdf", "review/slide-001.png", "review/slide-002.png"}
        self.case["output_contract"] = {"allowed_files": sorted(names), "deck_name": "wheat.pptx",
                                        "preview_dir": "review", "output_pdf": "review/crop.pdf"}
        valid = self.stage("build", render=True)
        self.assertTrue(valid["contract_valid"])
        self.assertEqual(set(engine.delivery.file_map(self.out)), names)
        (self.out / "review/slide-001.png").write_bytes(b"stale grain photo")
        result = self.stage("verify", 1)
        self.assertEqual(result["status"], "partial")
        self.assertIn("review/slide-001.png", result["missing_files"])
        self.assertNotIn("review/slide-001.png", result["preview_sha256"])
        self.assertIn("review/crop.pdf", result["artifacts"])

    def test_unverified_deck_cannot_be_finalized_as_a_standalone_receipt(self):
        self.case["required_files"] = ["talk.pptx"]
        engine.save(self.out / "talk.pptx", b"neither a deck nor a verified publication")
        result = self.stage("finalize", 1)
        self.assertFalse(result["contract_valid"])
        self.assertEqual(result["status"], "partial")
        self.assertIn("deck_spec.json", result["issues"][0])

    def test_missing_case_identifier_reports_partial_without_fabrication(self):
        del self.case["case_id"]
        result = self.stage("build", 2)
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("case_id", result)
        self.assertIn("case_id", result["issues"][0])
        self.assertEqual(engine.read(self.work / "result.json"), result)

    def test_severe_blank_export_keeps_the_prior_deck_and_repair_page(self):
        self.stage("build")
        prior = (self.out / "talk.pptx").read_bytes()
        spec = engine.read(self.work / "deck_spec.json")
        spec["pages"][0]["title"] = "Water supply and the rice harvest"
        engine.save(self.work / "deck_spec.json", spec)

        def blank_export(args, **kwargs):
            with fitz.open() as doc:
                doc.new_page().insert_text((40, 50), "Rice field")
                doc.new_page()
                doc.save(kwargs["cwd"] / "slides.pdf")
            return subprocess.CompletedProcess(args, 0)

        self.export = blank_export
        result = self.stage("build", 1, render=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual((self.out / "talk.pptx").read_bytes(), prior)
        proof = engine.read(self.work / "render_review.json")
        self.assertEqual(proof["rejected"], [2])
        self.assertEqual(proof["retained_sha256"], hashlib.sha256(prior).hexdigest())
        row, = [r for r in proof["repair_plan"] if r["category"] == "blank"]
        self.assertEqual(row["page"], 2)
        self.assertIn(row, engine.read(self.work / "slide_audit.json")["repair_plan"])


if __name__ == "__main__":
    unittest.main()
