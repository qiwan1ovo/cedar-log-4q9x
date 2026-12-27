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
import hashlib
import io
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def module(filename):
    path = Path(__file__).resolve().parents[1] / "engine" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


proof = module("deck_proof.py")
engine = module("scion_revision.py")


class RenderGate(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        place = Path(stack.enter_context(crop_workspace()))
        self.root = place.resolve()
        self.target = self.root / "wheat.pptx"
        self.before = b"wheat irrigation study"
        self.trial = b"new leaf area measurements"

    def check(self, verifying=False):
        return proof.check(self.root, self.target, self.trial, 1, self.before, verifying,
                           ValueError, engine.local, engine.write)

    def test_office_command_and_real_pdf_ink_readback(self):
        # Replace only the external converter. The staged PPTX and PDF rasterization are real.
        try:
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
        except ImportError:
            with patch.object(proof.shutil, "which", return_value="soffice"), \
                    patch.dict(sys.modules, {"pymupdf": None, "fitz": None}):
                with self.assertRaisesRegex(ImportError, "PyMuPDF unavailable"):
                    proof.convert(self.trial, self.root)
            return
        try:
            from pptx import Presentation
        except ImportError as exc:
            self.fail(str(exc))
        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[5]).shapes.title.text = "Wheat SPAD 42"
        deck.slides.add_slide(deck.slide_layouts[6])
        stream = io.BytesIO()
        deck.save(stream)
        blob = stream.getvalue()

        def export(command, **kwargs):
            directory = kwargs["cwd"]
            self.assertIn("--headless", command)
            self.assertIn("-env:UserInstallation=" + (directory / "profile").as_uri(), command)
            self.assertEqual(command[command.index("--convert-to") + 1], "pdf:impress_pdf_Export")
            self.assertEqual(Path(command[-1]).read_bytes(), blob)
            self.assertTrue(kwargs["check"])
            self.assertEqual(kwargs["timeout"], expected_timeout)
            with fitz.open() as doc:
                doc.new_page(width=360, height=180).insert_text((40, 60), "Wheat SPAD 42")
                doc.new_page(width=360, height=180)
                doc.save(directory / "slides.pdf")
            return subprocess.CompletedProcess(command, 0)

        for expected_timeout in (90, 37):
            with self.subTest(seconds=expected_timeout), patch.dict(proof.os.environ), \
                    patch.object(proof.shutil, "which", return_value="soffice"), \
                    patch.object(proof.subprocess, "run", side_effect=export) as converter:
                proof.os.environ.pop("SOFFICE_TIMEOUT", None)
                if expected_timeout != 90:
                    proof.os.environ["SOFFICE_TIMEOUT"] = str(expected_timeout)
                report = proof.evaluate(blob, self.root, 2)
                converter.assert_called_once()
                self.assertTrue(report["rendered"], report["warnings"])
        self.assertTrue(report["rendered"], report["warnings"])
        ink, blank = report["pages"]
        self.assertEqual((ink["blank"], ink["text_lines"], blank["blank"]), (False, 1, True))
        self.assertNotEqual(ink["pixels_sha256"], blank["pixels_sha256"])
        self.assertIn("Slide 2 rendered as a solid color", report["warnings"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_optional_converter_absence_or_timeout_is_recorded(self):
        for cause in (ImportError("LibreOffice unavailable"), subprocess.TimeoutExpired("soffice", 90)):
            with self.subTest(error=type(cause)), patch.object(proof, "convert", side_effect=cause):
                result = self.check()
                self.assertFalse(result["rendered"])
                self.assertIn("unavailable", result["warnings"][0])
                self.assertEqual(self.check(True), result)
                self.assertFalse(self.target.exists())
                previous = self.root / "versions" / (hashlib.sha256(self.before).hexdigest() + ".pptx")
                self.assertEqual(previous.read_bytes(), self.before)

    def test_blank_candidate_restores_exact_source_or_keeps_prior_publication(self):
        def rendered(blob, folder):
            return [{"page": 1, "blank": blob == self.trial, "edge_overflow": 0, "overlapping_lines": 0}]
        with patch.object(proof, "convert", side_effect=rendered):
            with self.assertRaisesRegex(ValueError, "Blank page"):
                self.check()
            self.assertEqual(self.target.read_bytes(), self.before)
            old = b"previous verified revision"
            self.target.write_bytes(old)
            with self.assertRaisesRegex(ValueError, "Blank page"):
                self.check()
            self.assertEqual(self.target.read_bytes(), old)
            with self.assertRaisesRegex(ValueError, "rebuild|Rebuild"):
                self.check(True)

    def test_real_line_intersections_exclude_padding_and_same_ink(self):
        row = (1, 2, 40, 20, "Leaf area")
        self.assertEqual(proof.collisions([row, (1, 19, 40, 37, "Water use")]), 0)
        self.assertEqual(proof.collisions([row, row]), 0)
        self.assertEqual(proof.collisions([row, (3, 5, 42, 23, "Water use")]), 1)

    def test_saved_previews_cannot_authorize_different_slide_bytes(self):
        with patch.object(proof, "convert", return_value=[
                {"page": 1, "blank": False, "edge_overflow": 0, "overlapping_lines": 1}]):
            result = self.check()
        self.assertTrue(result["rendered"])
        self.assertIn("overlapping", result["warnings"][0])
        audit = json.loads((self.root / "render_review.json").read_bytes())
        self.assertEqual(audit["count"], 1)
        self.trial += b" tampered"
        with self.assertRaisesRegex(ValueError, "changed"):
            self.check(True)

    def test_open_crop_release_publishes_and_authenticates_each_preview(self):
        """The local Office simulator creates a real multipage PDF from the edited slide count."""
        try:
            from pptx import Presentation
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
        except ImportError as exc:
            self.fail("Install the field deck test dependencies: " + str(exc))
        path = Path(__file__).resolve().parents[1] / "fixtures" / "smoke_check.py"
        spec = importlib.util.spec_from_file_location("crop_preview_demo", path)
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        runs = []

        def export(command, **kwargs):
            if command[0] == sys.executable:
                with patch.object(sys, "argv", list(map(str, command[2:]))):
                    self.assertEqual(engine.main(), 0, command[3])
                return subprocess.CompletedProcess(command, 0)
            self.assertEqual(command[0], "soffice")
            root = kwargs["cwd"]
            self.assertIn("-env:UserInstallation=" + (root / "profile").as_uri(), command)
            self.assertTrue({"--headless", "--nolockcheck", "--norestore"} <= set(command))
            deck = Presentation(command[-1])
            with fitz.open() as pdf:
                for i, _ in enumerate(deck.slides, 1):
                    page = pdf.new_page(width=480, height=270)
                    page.insert_text((28, 45), f"Crop trial {i} / heading and grain yield")
                pdf.save(root / "slides.pdf")
            runs.append(len(deck.slides))
            return subprocess.CompletedProcess(command, 0)

        with patch.object(shutil, "which", return_value="soffice"), \
                patch.object(subprocess, "run", side_effect=export):
            demo.run(self.root)
        out = self.root / "output"
        result = json.loads((out / "result.json").read_bytes())
        self.assertEqual(runs, [result["page_count"]])
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["rendered"])
        expected = {"slides.pdf", *(f"previews/slide-{i:03d}.png" for i in range(1, runs[0] + 1))}
        self.assertEqual(set(result["preview_sha256"]), expected)
        for name in expected:
            data = (out / name).read_bytes()
            self.assertTrue(data.startswith(b"%PDF-" if name.endswith(".pdf") else b"\x89PNG\r\n\x1a\n"))
            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(result["preview_sha256"][name], digest)
            self.assertEqual(result["artifacts"][name], digest)
        changed = "previews/slide-001.png"
        (out / changed).write_bytes(b"substituted crop graphic")
        argv = [engine.__file__, "verify", "--source", str(self.root / "input"),
                "--scratch", str(self.root / "work"), "--publish", str(out)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(engine.main(), 0)
        failure = json.loads((out / "result.json").read_bytes())
        self.assertFalse(failure["contract_valid"])
        self.assertEqual(failure["status"], "partial")
        self.assertIn(changed, failure["missing_files"])
        self.assertEqual((out / changed).read_bytes(), b"substituted crop graphic")

    def test_absent_office_keeps_native_crop_delivery_complete(self):
        path = Path(__file__).resolve().parents[1] / "fixtures" / "smoke_check.py"
        spec = importlib.util.spec_from_file_location("crop_native_demo", path)
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)

        def local_command(command, **kwargs):
            self.assertEqual(command[0], sys.executable)
            with patch.object(sys, "argv", list(map(str, command[2:]))):
                self.assertEqual(engine.main(), 0, command[3])
            return subprocess.CompletedProcess(command, 0)

        with patch.object(shutil, "which", return_value=None), \
                patch.object(subprocess, "run", side_effect=local_command):
            demo.run(self.root)
        out = self.root / "output"
        result = json.loads((out / "result.json").read_bytes())
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"])
        self.assertFalse(result["rendered"])
        self.assertTrue(any("LibreOffice unavailable" in warning for warning in result["warnings"]))
        self.assertFalse(result["issues"])
        self.assertNotIn("LibreOffice unavailable", result["uncertainty"])
        self.assertFalse((out / "slides.pdf").exists())
        self.assertFalse((out / "previews").exists())
