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


import base64
import contextlib
import importlib.util
import io
import hashlib
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


# Change availability in the child only. JSON schema checks and the actual engine still run.
LAUNCH = r"""
import sys
sys.dont_write_bytecode = True
import os
import runpy
import shutil
import types

mode = sys.argv[1]
sys.argv = sys.argv[2:]
sys.modules["playwright"] = sys.modules["playwright.sync_api"] = None
if mode != "native":
    os.environ["PATH"] = ""
    lookup = shutil.which
    shutil.which = lambda cmd, *a, **kw: None if cmd == "rsvg-convert" else lookup(cmd, *a, **kw)
    for name in ("pymupdf", "fitz", "cairosvg", "resvg_py"):
        sys.modules[name] = None
    if mode == "broken":
        from contextlib import contextmanager
        def unusable(*args, **kwargs):
            raise OSError("missing native rendering library")
        @contextmanager
        def missing_browser():
            yield types.SimpleNamespace(chromium=types.SimpleNamespace(launch=unusable))
        sys.modules["playwright"] = types.ModuleType("playwright")
        browser = types.ModuleType("playwright.sync_api")
        browser.sync_playwright = missing_browser
        sys.modules["playwright.sync_api"] = browser
        for name, call in (("pymupdf", "open"), ("fitz", "open"),
                           ("cairosvg", "svg2png"), ("resvg_py", "svg_to_bytes")):
            module = types.ModuleType(name)
            setattr(module, call, unusable)
            sys.modules[name] = module
runpy.run_path(sys.argv[0], run_name="__main__")
"""
ENGINE = Path(__file__).resolve().parents[1] / "engine" / "canopy_ink.py"


def available_mupdf(source):
    # A working installation must not be reported as absent after losing the browser.
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            with fitz.open(stream=source, filetype="svg") as deck:
                return any(deck[0].get_pixmap(alpha=True).samples)
    except ImportError:
        return False
    except (AttributeError, RuntimeError, ValueError, OSError, TypeError):
        return False


class OfflineSeries(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        workspace = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [workspace / p for p in ("input", "work", "release")]
        self.raw.mkdir()
        self.vector = self.out / "wheat.svg"
        (self.raw / "task.md").write_bytes(b"Correct the wheat drought assay. Preserve leaf nitrogen units.")
        (self.raw / "wheat.svg").write_bytes(
            b'<svg xmlns="h\x74tp://www.w3.org/2000/svg" width="340" height="110" viewBox="0 0 340 110">'
            b'<rect id="soil" x="25" y="70" width="290" height="18" fill="#994400"/>'
            b'<text id="leaf" x="25" y="36" font-size="16">Leef nitrogen 32 mg/kg</text></svg>')
        (self.raw / "case.json").write_bytes(json.dumps({
            "case_id": "WHT-001", "output_contract": {"required_files": ["wheat.svg", "wheat.png"]}
        }, allow_nan=False).encode("utf-8"))
        (self.raw / "style.json").write_bytes(b'{"text":"#203540","fill":"#086831"}')
        (self.raw / "terms.csv").write_bytes(b"source,target\nLeef,Leaf\n")
        self.original = {p.name: p.read_bytes() for p in self.raw.iterdir()}

    def invoke(self, mode, step, codes=(0,)):
        run = subprocess.run([sys.executable, "-B", "-c", LAUNCH, mode, ENGINE, step,
                              "--source", self.raw, "--scratch", self.work, "--publish", self.out],
                             capture_output=True, timeout=60)
        self.assertNotIn(b"Traceback (most recent call last)", run.stderr)
        receipt = json.loads((self.out / "result.json").read_bytes())
        self.assertIn(run.returncode, codes, (mode, step, run.stderr, receipt))
        self.assertEqual(receipt["case_id"], "WHT-001")
        self.assertEqual(self.original, {p.name: p.read_bytes() for p in self.raw.iterdir()})
        return run.returncode, receipt

    def check_vector(self):
        root = ET.parse(self.vector)
        self.assertEqual("".join(root.find(".//*[@id='leaf']").itertext()), "Leaf nitrogen 32 mg/kg")
        self.assertEqual(root.find(".//*[@id='soil']").get("height"), "18")

    def partial(self, receipt):
        self.assertEqual(receipt["status"], "partial")
        self.assertTrue(receipt.get("uncertainty"))
        self.assertRegex(str(receipt["uncertainty"]).lower(), r"svg|png|raster|render|pixel")
        self.check_vector()
        self.assertFalse((self.out / "wheat.png").exists())
        panel = receipt["pieces"]["wheat.svg"]
        self.assertEqual(panel["vector_sha256"], hashlib.sha256(self.vector.read_bytes()).hexdigest())
        self.assertIsNone(panel.get("raster_sha256"))

    def test_no_renderer_preserves_corrected_vector_and_detects_tampering(self):
        self.invoke("offline", "init")
        for stage in ("build", "verify"):
            self.partial(self.invoke("offline", stage, (1,))[1])
        self.vector.write_bytes(self.vector.read_bytes().replace(b"32 mg/kg", b"320 mg/kg"))
        _, result = self.invoke("offline", "verify", (1,))
        self.assertEqual(result["status"], "partial")
        self.assertIn("wheat.svg", str(result["problems"]))
        self.assertIn(b"320 mg/kg", self.vector.read_bytes())

    def test_broken_native_installations_are_unavailable(self):
        self.invoke("broken", "init")
        self.partial(self.invoke("broken", "build", (1,))[1])
        self.partial(self.invoke("broken", "verify", (1,))[1])

    def test_without_playwright_uses_local_renderer_or_reports_its_absence(self):
        self.invoke("native", "init")
        code, report = self.invoke("native", "build", (0, 1))
        if code == 1:
            self.assertFalse(available_mupdf(self.original["wheat.svg"]), report)
            self.partial(report)
            self.partial(self.invoke("native", "verify", (1,))[1])
            return
        self.check_vector()
        _, result = self.invoke("native", "verify")
        self.assertEqual(result["status"], "completed")
        png = (self.out / "wheat.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(result["pieces"]["wheat.svg"]["raster_sha256"], hashlib.sha256(png).hexdigest())


class RendererOrder(unittest.TestCase):
    soil = (b'<svg xmlns="h\x74tp://www.w3.org/2000/svg" width="2" height="2">'
            b'<rect width="2" height="2" fill="#975430"/></svg>')
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEklEQVR4nGOc"
                           "HmLAwMDAxAAGAA3VAR9DsWHKAAAAAElFTkSuQmCC")

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("panel_renderer", ENGINE)
        cls.engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.engine)

    def test_broken_library_invalid_png_and_cli_timeout_reach_browser_in_order(self):
        calls = []

        def failed_open(**kwargs):
            calls.append("mupdf")
            raise OSError("Unavailable native library")

        def cairo(bytestring, output_width, output_height):
            calls.append("cairo")
            return self.png[:-12]  # IEND is missing

        def resvg(svg_string, width, height):
            calls.append("resvg")
            return b""

        def cli(command, **options):
            calls.append(("cli", command[0], options["check"], bool(options["input"])))
            raise subprocess.TimeoutExpired(command, options["timeout"])

        def browser(drawings, size):
            calls.append(("browser", size))
            return [self.png]

        modules = {"pymupdf": SimpleNamespace(open=failed_open), "cairosvg": SimpleNamespace(svg2png=cairo),
                   "resvg_py": SimpleNamespace(svg_to_bytes=resvg)}
        with patch.dict(sys.modules, modules), patch.object(self.engine.shutil, "which", return_value="rsvg-convert"), \
                patch.object(self.engine.subprocess, "run", side_effect=cli):
            result = self.engine.svg_proofs([self.soil], browser)
        self.assertEqual(result, ("playwright", [self.png]))
        self.assertEqual(calls, ["mupdf", "cairo", "resvg", ("cli", "rsvg-convert", True, True),
                                 ("browser", (2, 2))])

    def test_legacy_fitz_is_quiet_and_stops_the_chain(self):
        pixmap = SimpleNamespace(tobytes=lambda fmt: self.png)
        page = SimpleNamespace(rect=SimpleNamespace(width=2, height=2), get_pixmap=lambda alpha: pixmap)

        def noisy_open(**kwargs):
            print("renderer diagnostic")
            return contextlib.nullcontext([page])

        fitz = SimpleNamespace(open=noisy_open)
        original = __import__

        def noisy_import(name, *args, **kwargs):
            if name == "fitz":
                print("legacy renderer")
            return original(name, *args, **kwargs)

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, {"pymupdf": None, "fitz": fitz}), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("builtins.__import__", side_effect=noisy_import):
            result = self.engine.svg_proofs([self.soil], self.fail)
        self.assertEqual(result, ("pymupdf/fitz", [self.png]))
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("legacy renderer", stderr.getvalue())
        self.assertIn("renderer diagnostic", stderr.getvalue())

    def test_partial_batch_restarts_with_one_renderer(self):
        frames = [self.soil, self.soil.replace(b"975430", b"714328")]
        with patch.dict(sys.modules, {"pymupdf": None, "fitz": None}), \
                patch.object(self.engine, "cairo_png", side_effect=[self.png, OSError("no surface")]) as cairo, \
                patch.object(self.engine, "resvg_png", return_value=self.png) as resvg:
            result = self.engine.svg_proofs(frames, self.fail)
        self.assertEqual(result, ("resvg_py", [self.png, self.png]))
        self.assertEqual(cairo.call_args_list, resvg.call_args_list)
        self.assertEqual(resvg.call_count, len(frames))

    def test_cairo_and_rsvg_convert_can_each_finish_without_browser(self):
        for name in ("cairosvg", "rsvg-convert"):
            with self.subTest(renderer=name):
                modules = {"pymupdf": None, "fitz": None, "resvg_py": None, "cairosvg": None}
                if name == "cairosvg":
                    modules[name] = SimpleNamespace(svg2png=lambda **kwargs: self.png)
                with patch.dict(sys.modules, modules), \
                        patch.object(self.engine.shutil, "which", return_value="rsvg-convert"), \
                        patch.object(self.engine.subprocess, "run", return_value=SimpleNamespace(stdout=self.png)) as cli:
                    result = self.engine.svg_proofs([self.soil], self.fail)
                self.assertEqual(result, (name, [self.png]))
                self.assertEqual(cli.call_count, int(name == "rsvg-convert"))
                if cli.called:
                    self.assertEqual(cli.call_args.args[0], ["rsvg-convert", "--format=png", "--width", "2", "--height", "2"])
                    self.assertTrue(cli.call_args.kwargs["capture_output"])
