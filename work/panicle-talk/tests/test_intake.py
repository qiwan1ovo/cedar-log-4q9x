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
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

try:
    from PIL import Image
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
except ImportError as exc:
    raise RuntimeError("The paper extraction tests require PyMuPDF and Pillow") from exc


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "panicle_talk.py"
spec = importlib.util.spec_from_file_location("panicle_talk_intake", ENGINE)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


def raster(color, image_format="PNG"):
    stream = io.BytesIO()
    Image.new("RGB", (120, 60), color).save(stream, format=image_format)
    return stream.getvalue()


class Intake(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(crop_workspace()))
        base = tmp.resolve()
        self.raw, self.work = base / "paper", base / "cache"
        self.raw.mkdir()
        self.work.mkdir()

    def extract(self):
        paths = sorted((p for p in self.raw.rglob("*") if p.is_file()), reverse=True)
        archive = {p.relative_to(self.raw).as_posix(): p.read_bytes() for p in paths}
        index = {k: hashlib.sha256(v).hexdigest() for k, v in archive.items()}
        result = engine.extract_sources(self.raw, self.work, index)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        self.assertEqual(archive, {p.relative_to(self.raw).as_posix(): p.read_bytes()
                                  for p in self.raw.rglob("*") if p.is_file()})
        return result

    def test_rotated_pdf_uses_actual_figure_bounds_and_caption(self):
        with fitz.open() as doc:
            page = doc.new_page(width=480, height=340)
            page.insert_image(fitz.Rect(30, 50, 210, 140), stream=raster("#31612b"))
            page.insert_text((30, 163), "Fig. 2. Low-nitrogen leaf at 31.2 SPAD")
            page.insert_text((270, 160), "Fig. 3. Unrelated wheat control")
            page.insert_text((30, 230), "Wheat yield changed by -1.20 t/ha.")
            page.set_rotation(90)
            doc.save(str(self.raw / "wheat.pdf"))
        result = self.extract()
        self.assertEqual(result["warnings"], [])
        self.assertIn("Wheat yield changed by -1.20 t/ha.", [r["text"] for r in result["evidence"].values()])
        fig, = result["figures"].values()
        self.assertEqual(fig["caption"], "Fig. 2. Low-nitrogen leaf at 31.2 SPAD")
        self.assertIn("page 1", fig["locator"])
        self.assertEqual(fig["dpi"], 300)
        self.assertEqual((fig["source_rotation"], fig["displayed_rotation"]), (90, 0))
        self.assertEqual(fig["crop_normalized"], [round(x, 9) for x in (30/480, 50/340, 210/480, 140/340)])
        path = self.work / fig["path"]
        self.assertEqual(fig["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        with Image.open(path) as crop:
            self.assertEqual((fig["width"], fig["height"]), crop.size)
            self.assertAlmostEqual(min(crop.info["dpi"]), 300, delta=.1)
            self.assertAlmostEqual(crop.width, fig["dpi"] * 180 / 72, delta=2)
            self.assertAlmostEqual(crop.height, fig["dpi"] * 90 / 72, delta=2)
            self.assertEqual(crop.getpixel((crop.width//2, crop.height//2)), (49, 97, 43))
        self.assertEqual(result, self.extract())

    def test_raw_tokens_keep_codes_precision_and_units(self):
        (self.raw / "task.md").write_bytes(b"Do not treat 999 kg/ha as evidence.")
        (self.raw / "a.md").write_bytes(
            "# Drought reduces tillering\nRice at 25 °C\nretained 8 shoots.\n\n"
            "```text\n999 kg/ha\n```\n## 光合作用\n- CO₂ declined by −3.40%.\n".encode("utf-8-sig"))
        (self.raw / "b.csv").write_bytes('line,SPAD,note\n001,32.00,"flag, shaded"\n'.encode("utf-8-sig"))
        (self.raw / "c.tsv").write_bytes("cultivar\tchange\n03\t−0.20\n".encode("utf-8"))
        result = self.extract()
        self.assertEqual(result["warnings"], [])
        entries = result["evidence"]
        self.assertEqual(list(entries), [f"e{i}" for i in range(1, 7)])
        self.assertEqual(entries["e1"]["text"], "Drought reduces tillering")
        self.assertEqual(entries["e2"]["text"], "Rice at 25 °C retained 8 shoots.")
        self.assertEqual(entries["e3"]["text"], "光合作用")
        self.assertNotIn("999", str(entries))
        self.assertEqual(entries["e4"]["text"], "CO₂ declined by −3.40%.")
        self.assertEqual(entries["e5"]["cells"], {"line": "001", "SPAD": "32.00", "note": "flag, shaded"})
        self.assertEqual(entries["e6"]["cells"], {"cultivar": "03", "change": "−0.20"})

    def test_invalid_companions_do_not_block_valid_plots(self):
        (self.raw / "notes.md").write_bytes(b"Chlorophyll declined during drought.")
        (self.raw / "unreadable.pdf").write_bytes(b"missing PDF content")
        (self.raw / "partial.csv").write_bytes(b"plot,SPAD\n111,19.0\n112,16.0,extra\n")
        (self.raw / "duplicate.csv").write_bytes(b"plot,plot\n114,012\n")
        (self.raw / "empty.tsv").write_bytes(b"id\tyield\n")
        plates = self.raw / "plates"
        plates.mkdir()
        (plates / "rice.jpeg").write_bytes(raster("#3e6630", "JPEG"))
        (plates / "wheat.png").write_bytes(raster("#aa6630"))
        result = self.extract()
        self.assertEqual(len(result["warnings"]), 4)
        for name in ["partial.csv", "empty.tsv", "unreadable.pdf", "duplicate.csv"]:
            self.assertTrue(any(name in w for w in result["warnings"]))
        self.assertEqual(len(result["evidence"]), 1)
        self.assertEqual(result["evidence"]["e1"]["file"], "notes.md")
        self.assertEqual([r["file"] for r in result["figures"].values()],
                         ["plates/rice.jpeg", "plates/wheat.png"])
        for ref in result["figures"].values():
            self.assertIsNone(ref["dpi"])
            self.assertEqual(ref["caption"], "")
            with Image.open(self.work / ref["path"]) as plate:
                self.assertEqual(plate.format, "PNG")
                self.assertEqual(plate.size, (120, 60))

    def test_pdf_credits_rejoin_wrapped_words_without_flattening_scientific_symbols(self):
        sample = ("Coﬀee ﬁelds at ﬂowering: ﬃ ﬄ ﬅ ﬆ\nChloro-\nphyll and photo\u00ad\n"
                  "synthesis in well-\nwatered rice IR-\n64 retained CO₂ and −1.20 t ha⁻¹.")
        normalized = engine.pdf_passage(sample)
        self.assertEqual(normalized, "Coffee fields at flowering: ffi ffl st st Chlorophyll and "
                         "photosynthesis in well-watered rice IR-64 retained CO₂ and −1.20 t ha⁻¹.")
        self.assertEqual(engine.pdf_passage("水稻叶片\n氮含量 2.10%"), "水稻叶片氮含量 2.10%")
        self.assertEqual(engine.pdf_passage("Sowing 1999-\n2003"), "Sowing 1999-2003")

    def test_wrapped_pdf_citation_stays_on_its_original_page(self):
        with fitz.open() as doc:
            page = doc.new_page(width=480, height=310)
            page.insert_text((40, 80), "Fisher et al.\n(2021) measured chloro-\nphyll in wheat at flowering.")
            doc.save(str(self.raw / "wheat.pdf"))
        evidence = self.extract()["evidence"]
        self.assertEqual(evidence["e1"]["text"], "Fisher et al. (2021) measured chlorophyll in wheat at flowering.")
        self.assertEqual(evidence["e1"]["locator"], "page 1, block 1")
        page = {"kind": "claim", "title": "Wheat plots reached flowering", "sources": ["e1"],
                "notes": {}, "prior": [{"source": "e1", "credit": "Fisher et al. (2021)"}]}
        self.assertEqual(engine.page_facts(page, {"evidence": evidence}, 2, "A")["prior"],
                         {"e1": "Fisher et al. (2021)"})
