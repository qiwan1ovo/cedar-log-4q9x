"""End-to-end delivery, timing and independent proof on temporary inputs."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from pptx import Presentation
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT))
from audit.tool_probes import Run, plan, read, slide, write, xml_change, change_part
import delivery as d
from panicle_talk import main
from proof_gate import contrast


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.run_cli = Run(Path(tmp.name))
        self.run_cli.paper()
        self.src, self.work, self.out = self.run_cli.src, self.run_cli.work, self.run_cli.out
        self.spec = self.work / "deck_plan.json"
        self.case = self.src / "case.json"
        self.args = ["--input", str(self.src), "--work", str(self.work), "--output", str(self.out)]
        write(self.spec, plan(slide()))

    def invoke(self, verb="build", *args, failure=None, mode="wireframe"):
        stream = StringIO()
        with redirect_stdout(stream):
            code = main([verb, *self.args, "--render-mode", mode, *args])
        data = json.loads(stream.getvalue())
        if failure is None:
            self.assertEqual(code, 0, data)
        else:
            self.assertEqual(code, 1, data)
            self.assertEqual(data["status"], "partial")
            self.assertRegex(" ".join(data["issues"]), failure)
        return data

    def test_init_alias_and_explicit_plan_preserve_source(self):
        (self.src / "task.md").write_text("请用中文制作 2 页幻灯片，时长 1 分钟。输出为 results/talk.pptx。",
                                          encoding="utf8")
        before = d.file_map(self.src)
        self.assertEqual(self.invoke("init")["pages"], 1)
        starter = read(self.work / "talk.starter.json")
        self.assertEqual((starter["language"], starter["duration_seconds"]), ("zh", 60))
        custom = self.work / "approved.json"
        self.spec.replace(custom)
        result = self.invoke("build", "--spec", str(custom))
        self.assertEqual(result["deck"], "results/talk.pptx")
        self.invoke("verify", "--spec", str(custom))
        self.assertEqual(before, d.file_map(self.src))
        self.assertEqual(sum(s["seconds"] for s in read(self.out / "slide_audit.json")["slides"]), 60)

    def test_schema_examples_and_role_content(self):
        scheme = read(ROOT / "schemas/talk-outline.schema.json")
        Draft202012Validator.check_schema(scheme)
        validator = Draft202012Validator(scheme)
        for example in scheme["examples"]:
            validator.validate(example)
        for key in ["figure", "chart", "table", "schematic"]:
            self.assertFalse(validator.is_valid(plan(slide(kind=key))))
        for bad in (dict(role="prior"), dict(page=0), dict(seconds=-1), dict(notes={})):
            self.assertFalse(validator.is_valid(plan(slide(**bad))))

    def test_page_ranges_and_mixed_duration(self):
        write(self.case, {"min_slides": 3, "max_slides": 4, "duration_seconds": 100})
        self.invoke(failure="count violates")
        write(self.spec, plan(slide(seconds=32), slide()))
        self.invoke()
        pages = read(self.out / "slide_audit.json")["slides"]
        self.assertEqual(sum(p["seconds"] for p in pages), 100)
        self.assertEqual(pages[1]["seconds"], 32)
        for key in ("exact_slides", "max_slides"):
            write(self.case, {key: 2})
            self.invoke(failure="count violates")
        write(self.spec, plan(slide(seconds=35), cover_seconds=10))
        self.assertEqual(self.invoke()["duration_seconds"], 45)

    def test_closed_contract_private_audit_and_whitelist(self):
        rules = {"required_files": ["exports/deck.pptx", "result.json", "img/cover.png"],
                 "allowed_files": ["exports/deck.pptx", "result.json", "img/cover.png"],
                 "result_schema": {"type": "object", "additionalProperties": False,
                     "required": ["case_id", "scope"], "properties": {
                         "case_id": {"type": "integer"}, "scope": {"type": "object",
                             "properties": {"n": {"type": "integer", "minimum": 1}}, "required": ["n"]}}}}
        write(self.case, {"case_id": 0, "output_contract": rules})
        self.invoke(failure="scope")
        self.run_cli.finalize({"scope": {"n": 0}}, error="minimum")
        self.run_cli.finalize({"scope": {"n": 3}})
        self.invoke("verify")
        self.assertEqual(set(d.file_map(self.out)), set(rules["allowed_files"]))
        self.assertEqual(read(self.out / "result.json"), {"case_id": 0, "scope": {"n": 3}})
        self.assertTrue(read(self.work / "delivery_record.json")["contract_valid"])
        self.assertTrue((self.work / "artifacts/slide_audit.json").is_file())
        self.run_cli.finalize({"unexpected": 2}, error="closed")
        (self.out / "unknown.txt").write_bytes(b"not allowed")
        self.invoke("verify", failure="allowed_files")

    def test_private_only_result_and_seed_change_log(self):
        seed = Presentation()
        seed.slides.add_slide(seed.slide_layouts[0])
        seed.save(self.src / "original.pptx")
        write(self.case, {"seed_deck": "original.pptx", "allowed_files": ["revised.pptx"]})
        self.invoke()
        self.assertEqual(list(d.file_map(self.out)), ["revised.pptx"])
        changes = read(self.work / "artifacts/slide_changes.json")
        self.assertEqual([s["action"] for s in changes], ["rewritten", "added"])
        self.invoke("verify")
        (self.work / "artifacts/slide_changes.json").write_bytes(b"[]")
        self.invoke("verify", failure="Private artifact changed")

    def test_contract_replay_after_finalize(self):
        write(self.src / "output_contract.json", {
            "required_fields": [{"name": "source_note", "type": "string"}], "preview_dir": "sample/pages"})
        self.invoke(failure="source_note")
        self.run_cli.finalize({"source_note": "Direct quotation"})
        run = subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"),
                              "--work", str(self.work.parent / "redo"),
                              "--publish", str(self.work.parent / "copy"), "--render-mode", "wireframe"],
                             capture_output=True, text=True, encoding="utf8", errors="replace", cwd=ROOT)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        copy = self.work.parent / "copy"
        self.assertEqual(read(copy / "result.json")["source_note"], "Direct quotation")
        for name in ("evidence_map.json", "speaker_notes.md", "sample/pages/slide-002.png"):
            self.assertEqual((copy / name).read_bytes(), (self.out / name).read_bytes())

    def test_atomic_write_protects_existing_and_rejects_paths(self):
        saved = self.spec.read_bytes()
        with patch.object(Path, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                d.atomic_write(self.spec, b"broken")
        self.assertEqual(saved, self.spec.read_bytes())
        self.assertEqual(list(self.work.iterdir()), [self.spec])
        for name in ("", "../x", "a/../x", "/absolute", "C:/out", "x\\evil", "CON", "abc ", "NUL.txt", "x:y"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                d.safe(self.out, name)
        for paths in ((self.src, self.src, self.out), (self.src, self.work, self.src / "export"),
                      (self.src, self.work, self.work.parent)):
            with self.assertRaises(ValueError):
                d.roots(*paths)
        with patch.object(Path, "is_symlink", lambda path: path == self.work):
            with self.assertRaisesRegex(ValueError, "Linked"):
                d.safe(self.work, "artifact.txt")

    def test_sealed_index_plan_source_result_and_receipt(self):
        self.invoke()
        for path, problem in ((self.work / "paper_pages.json", "index changed"),
                              (self.src / "study.txt", "Source or plan"),
                              (self.out / "result.json", "Public result"),
                              (self.work / "delivery_record.json", "seal"),
                              (self.spec, "Source or plan")):
            with self.subTest(path=path.name):
                prior = path.read_bytes()
                if path in (self.spec, self.work / "delivery_record.json"):
                    write(path, dict(read(path), title="Changed title"))
                else:
                    path.write_bytes(prior + b"\n")
                self.invoke("verify", failure=problem)
                path.write_bytes(prior)
        self.invoke("verify")

    def test_contrast_remeasured_and_notes_reopened(self):
        self.assertAlmostEqual(contrast("#FFFFFF", "#000000"), 21)
        self.invoke()
        path = self.out / "talk.pptx"
        data = path.read_bytes()
        path.write_bytes(change_part(data, r"ppt/slides/slide2.xml",
                                     xml_change(".//{*}rPr/{*}solidFill/{*}srgbClr", "F8FAF9", "val")))
        self.invoke("verify", failure="WCAG")
        path.write_bytes(change_part(data, r"ppt/notesSlides/notesSlide2.xml", xml_change(".//{*}t", "edited")))
        self.invoke("verify", failure="Speaker notes")

    def test_warnings_are_soft_and_auditable(self):
        s = slide(title="A comparison between groups suggests a measured response",
                  notes="A comparison between groups suggests a measured response in this trial.")
        write(self.spec, plan(s, s, s))
        result = self.invoke()
        warnings = read(self.out / "slide_audit.json")["warnings"]
        self.assertEqual(warnings, result["warnings"])
        for code in ("notes_overlap", "pacing", "storyline"):
            self.assertTrue(any(code in w for w in warnings), warnings)
        self.assertTrue(result["contract_valid"])
        write(self.spec, plan(dict(s, notes=s["title"])))
        self.invoke(failure="notes")

    def test_timeout_unavailable_and_required_pdf(self):
        with patch("proof_gate.shutil.which", return_value="soffice"), patch(
                "proof_gate.subprocess.run", side_effect=subprocess.TimeoutExpired("soffice", 90)) as cmd:
            result = self.invoke(mode="office")
            self.assertEqual(cmd.call_args.kwargs["timeout"], float(os.getenv("SOFFICE_TIMEOUT", 90)))
            self.assertTrue(any("office_fallback" in s for s in result["warnings"]))
            self.assertFalse(result["rendered"])
        with Image.open(self.out / "previews/slide-001.png") as image:
            self.assertGreater(len(image.getcolors(100000)), 2)
            self.assertNotEqual(image.getpixel((1, 1)), image.getpixel((1, 100)))
        with patch("proof_gate.shutil.which", return_value=None):
            self.assertFalse(self.invoke(mode="auto")["rendered"])
            write(self.case, {"required_files": ["talk.pptx", "must/actual.pdf"]})
            failed = self.invoke(mode="auto", failure="actual.pdf")
            self.assertEqual(failed["missing_files"], ["must/actual.pdf"])
            self.assertFalse((self.out / "must/actual.pdf").exists())

    @unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"), "LibreOffice unavailable")
    def test_real_office_pdf_and_custom_previews(self):
        with redirect_stdout(sys.stderr):
            try:
                import pymupdf
            except ImportError:
                self.skipTest("PyMuPDF unavailable")
        write(self.case, {"required_files": ["publication/slides.pdf", "fig/view02.png"],
                          "preview_pdf": "publication/slides.pdf"})
        result = self.invoke(mode="office")
        self.assertTrue(result["rendered"], result)
        with pymupdf.open(self.out / "publication/slides.pdf") as pdf:
            self.assertEqual(len(pdf), 2)
            self.assertIn("controlled conditions", pdf[0].get_text())
        self.assertEqual((self.out / "fig/view02.png").read_bytes(),
                         (self.out / "previews/slide-002.png").read_bytes())
        self.invoke("verify")

    def test_managed_previews_expire_and_unrelated_files_survive(self):
        write(self.spec, plan(slide(), slide()))
        self.invoke()
        keep = self.out / "user-owned.md"
        keep.write_bytes(b"untouched")
        self.assertTrue((self.out / "previews/slide-003.png").is_file())
        write(self.spec, plan(slide()))
        self.invoke()
        self.assertEqual(keep.read_bytes(), b"untouched")
        self.assertFalse((self.out / "previews/slide-003.png").exists())
        self.invoke("verify")

    def test_manual_pace_and_protected_file_bindings(self):
        (self.src / "task.md").write_bytes(b"Refer to example.pptx. Save as study/final.pptx.")
        write(self.case, {"required_fields": ["deck_name", "speaker_notes", "evidence_map"]})
        write(self.spec, plan(slide(seconds=15), slide(seconds=20)))
        result = self.invoke()
        self.assertEqual(result["duration_seconds"], 35)
        self.assertEqual(result["deck_name"], "study/final.pptx")
        self.assertEqual(result["speaker_notes"], "speaker_notes.md")
        self.run_cli.finalize({"deck_name": "fake.pptx"}, error="system fields")
        self.invoke("verify")

    def test_specialty_units_and_conflicting_table_headings(self):
        q = "Sensor A recorded 17 RFU. Sampling took 45 min."
        self.run_cli.paper(q)
        s = slide(q, kind="chart", chart={"categories": ["Sensor A"], "values": [17], "unit": "RFU"})
        self.run_cli.build(s)
        self.run_cli.build(dict(s, chart=dict(s["chart"], unit="RF")), error="unsupported")
        self.run_cli.build(slide(q, kind="table", table={"headers": ["Name", "Time (h)"],
                           "rows": [["Sampling", "45 min"]]}), error="different units")
