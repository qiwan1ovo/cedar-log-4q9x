"""Synthetic sources only. Leave originals untouched and write inside the test tree."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw
from pptx import Presentation

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "engine"))
from source_reader import crop_figure, decode, digest, normalize, pdf, read_sources


class SourcePages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=BASE)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "in"
        self.root.mkdir()
        self.target = self.root.parent / "out" / "crop.png"

    def crop(self, idx, **spec):
        return crop_figure(self.root, idx, {"page": 1, "figure": spec}, self.target)

    @staticmethod
    def image_bytes():
        img = Image.new("RGB", (140, 70), "white")
        ImageDraw.Draw(img).polygon([(18, 18), (122, 18), (70, 55)], fill="#087566")
        data = io.BytesIO()
        img.save(data, "PNG")
        return data.getvalue()

    def test_formats_preserve_precision_rows_and_ignore_metadata(self):
        for ext in ["txt", "md", "tex"]:
            (self.root / ("text." + ext)).write_text("Text\f-1.30 ± 0.05 m²", encoding="utf-8-sig")
        (self.root / "data.json").write_text('[{"v": 4.00}]', encoding="utf-8")
        for name, sep in [("data.csv", ","), ("data.tsv", "\t")]:
            (self.root / name).write_bytes(f"Group{sep}Time (min)\nA{sep}45.00".encode())
        for name in ["case.json", "task.md", "output_contract.json"]:
            (self.root / name).write_bytes(b"{}")
        index = read_sources(self.root)
        self.assertEqual(len(index["pages"]), 9)
        self.assertIsNone(index["paper"])
        self.assertEqual(index["warnings"], [])
        for p in index["pages"]:
            if p["page"] == 2:
                self.assertEqual(p["text"], "-1.30 ± 0.05 m²")
            elif p["source"].endswith((".csv", ".tsv")):
                self.assertEqual(p["rows"][1], ["A", "45.00"])
            elif p["source"].endswith(".json"):
                self.assertIn("4.00", p["text"])
        self.assertEqual(decode("试验".encode("gb18030")), "试验")
        self.assertEqual(decode("试验".encode("utf-16")), "试验")
        self.assertEqual(normalize("ﬁﬂﬀ speciﬁ-\ncation de\u00ad\nvice −4.90 m⁻²\n光\n学"),
                         "fiflff specification device −4.90 m⁻² 光学")

    def test_column_order_pages_captions_and_raster(self):
        with pdf.open() as doc:
            p = doc.new_page(width=550, height=470)
            for x, y, t in [(20, 25, "Left begins"), (301, 28, "Right begins"),
                            (20, 78, "Left ends"), (301, 81, "Right ends")]:
                p.insert_text((x, y), t)
            p.insert_image((30, 175, 230, 275), stream=self.image_bytes())
            p.insert_text((30, 302), "Fig. 1: A polymer device")
            p.insert_text((310, 302), "Fig. 2: Other device")
            doc.new_page().insert_text((30, 50), "Page two")
            doc.save(self.root / "paper.pdf")
        index = read_sources(self.root)
        first, second = index["pages"]
        self.assertEqual([s for s in first["text"].splitlines() if not s.startswith("Fig.")], ["Left begins", "Left ends", "Right begins", "Right ends"])
        self.assertEqual(second["page"], 2)
        item, = index["figures"]
        self.assertEqual(item["kind"], "raster")
        self.assertEqual(item["caption"], "Fig. 1: A polymer device")
        self.assertIn(item["figure_id"], digest(index))
        self.assertEqual(json.loads(json.dumps(index)), index)
        meta = self.crop(index, figure_id=item["figure_id"], caption_anchor="Fig. 1")
        self.assertEqual(meta["sha256"], hashlib.sha256(self.target.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, "same-column"):
            self.crop(index, figure_id=item["figure_id"], caption_anchor="Fig. 2")
        with self.assertRaisesRegex(ValueError, "cited page"):
            crop_figure(self.root, index, {"page": 2, "figure": {"figure_id": item["figure_id"]}}, self.target)

    def test_vector_rotation_display_and_original_are_identical(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation), pdf.open() as doc:
                page = doc.new_page(width=410, height=300)
                page.draw_rect((45, 80, 200, 150), color=(.2, .6, .5), width=2)
                page.draw_line((50, 145), (150, 85), width=2)
                page.insert_text((45, 168), "Figure 3. Sensor transfer")
                page.set_rotation(rotation)
                doc.save(self.root / "vector.pdf")
                source = [40, 75, 205, 155]
                display = list(pdf.Rect(source) * page.rotation_matrix)
                index = read_sources(self.root)
                item, = index["figures"]
                self.assertEqual(item["kind"], "vector")
                self.assertEqual(index["pages"][0]["rotation"], rotation)
                self.assertEqual(item["crop_box"], display)
                from_id = self.crop(index, figure_id=item["figure_id"], caption_anchor="Sensor transfer")
                manual = self.crop(index, crop_box=source, coord_mode="unrotated", dpi=300)
                self.assertEqual(from_id, {**manual, "figure_id": item["figure_id"]})
                self.assertEqual(self.crop(index, crop_box=display), manual)
                self.assertEqual(manual["dpi"], 300)
                w, h = manual["pixels"]
                self.assertEqual(w < h, rotation in (90, 270))
                with Image.open(self.target) as img:
                    self.assertAlmostEqual(img.info["dpi"][0], 300, delta=.02)

    def test_ambiguous_or_distant_caption_blank_and_invalid_crops(self):
        with pdf.open() as doc:
            p = doc.new_page(width=500, height=500)
            p.draw_rect((40, 50, 220, 160), color=(.1, .2, 0))
            for y, i in [(180, 1), (205, 10), (305, 3)]:
                p.insert_text((40, y), f"Fig. {i} example")
            doc.save(self.root / "figure.pdf")
        idx = read_sources(self.root)
        good = [35, 40, 225, 165]
        meta = self.crop(idx, crop_box=good, caption_anchor="Fig. 1", dpi=220)
        self.assertEqual(meta["caption"], "Fig. 1 example")
        for args in [dict(caption_anchor="example"), dict(caption_anchor="Fig. 3"),
                     dict(dpi=219), dict(dpi=601), dict(crop_box=[2, 2, 20, 20]),
                     dict(crop_box=[-4, 0, 50, 50]), dict(crop_box=[0, 1, 2]),
                     dict(crop_box=[0, 1, float("nan"), 2]), dict(figure_id="unknown")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.crop(idx, **{"crop_box": good, **args})

    def test_independent_images_templates_and_broken_companions(self):
        (self.root / "paper.txt").write_bytes(b"Look at the attached image.")
        (self.root / "asset.png").write_bytes(self.image_bytes())
        Image.new("RGB", (90, 60), "red").save(self.root / "flat.jpg")
        (self.root / "broken.pdf").write_bytes(b"not a PDF")
        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[0])
        deck.save(self.root / "seed.pptx")
        index = read_sources(self.root)
        self.assertEqual(index["paper"], "paper.txt")
        self.assertTrue(any("broken.pdf" in w for w in index["warnings"]))
        tpl, = index["templates"]
        self.assertGreater(len(tpl["layouts"]), 1)
        self.assertEqual(tpl["slide_count"], 1)
        self.assertEqual(self.crop(index, figure_id="asset.png")["pixels"], [140, 70])
        with self.assertRaisesRegex(ValueError, "solid-color"):
            self.crop(index, figure_id="flat.jpg")


    def test_three_columns_multiline_caption_and_typeset_exponents(self):
        with pdf.open() as doc:
            p = doc.new_page(width=600, height=500)
            for x, label in [(25, "A"), (225, "B"), (425, "C")]:
                for i in (1, 2):
                    p.insert_text((x, 20 + 20 * i), f"Column {label}{i}")
            for x, y, text, size in [(30, 100, "H", 15), (41, 104, "2", 9),
                                      (46, 100, "O", 15), (30, 130, "x", 15), (38, 124, "2", 9)]:
                p.insert_text((x, y), text, fontsize=size)
            p.draw_rect((30, 180, 115, 235), width=2)
            p.draw_rect((135, 180, 215, 235), width=2)
            p.insert_text((30, 255), "Fig. 4. Response of the two materials\\n(a) raw and (b) treated")
            doc.save(self.root / "multi.pdf")
        idx = read_sources(self.root)
        page, = idx["pages"]
        order = [t[-2:] for t in page["text"].splitlines() if t.startswith("Column")]
        self.assertEqual(order, ["A1", "A2", "B1", "B2", "C1", "C2"])
        self.assertIn("H₂O", page["text"])
        self.assertIn("x²", page["text"])
        figure, = idx["figures"]
        self.assertEqual(figure["crop_box"], [25, 175, 220, 240])
        self.crop(idx, figure_id=figure["figure_id"], caption_anchor="(b) treated")
