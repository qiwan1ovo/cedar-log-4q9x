"""Independent pixel and typography checks using in-memory field panels."""
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

from engine import typeset


ROOTS = [Path(__file__).resolve().parents[1]]


class TypographyTests(unittest.TestCase):
    def test_freetype_only_renders_every_scientific_character(self):
        def reset():
            typeset._supports.cache_clear()
            typeset._coverage.cache_clear()

        self.addCleanup(reset)
        reset()
        with patch.object(typeset, "TTFont", None):
            for symbol in "₂⁻³μµΔ±≤−":
                with self.subTest(symbol=symbol):
                    paper = Image.new("RGB", (60, 60), "white")
                    job = dict(label_id="unit", box=[4, 4, 56, 56], expected_text=symbol)
                    output, _ = typeset.render(paper, None, [job], {"size": 28}, ROOTS, uniform=True)
                    self.assertIsNotNone(ImageChops.difference(output, paper).getbbox())
            with self.assertRaisesRegex(ValueError, "U\\+10FFFF"):
                typeset._select("CO" + chr(0x10FFFF), {}, ROOTS)

    def test_glyph_selection_does_not_replace_the_whole_run(self):
        first, second = ("crop.ttf", 0), ("symbol.ttf", 0)
        with patch.object(typeset, "_faces", return_value=[first, second]), \
                patch.object(typeset, "_supports", side_effect=lambda f, c: f == second or c != "₂"):
            self.assertEqual(typeset._select("CO₂", {}, ROOTS), {"C": first, "O": first, "₂": second})

    def test_simplified_chinese_collection_index_and_explicit_zero(self):
        face = Path("NotoSansCJK-Regular.ttc")
        with patch.object(typeset, "_installed", return_value={face.name.lower(): face}):
            self.assertEqual(list(typeset._faces({}, [])), [(str(face), 2)])
            self.assertEqual(list(typeset._faces({"font_index": 0}, [])), [(str(face), 0)])

    def test_irregular_mask_preserves_rgb_and_alpha_outside(self):
        original = Image.new("RGBA", (260, 90), (31, 64, 65, 119))
        clean = Image.new("RGB", (130, 45), "white")
        mask = Image.new("L", original.size)
        pen = ImageDraw.Draw(mask)
        pen.ellipse((5, 7, 241, 84), fill=255)
        pen.rectangle((40, 2, 50, 25), fill=0)
        job = dict(label_id="marker", expected_text="PODs", box=[80, 20, 170, 70],
                   erase=mask, font_size=24)
        output, evidence = typeset.render(original, clean, [job], {}, ROOTS)
        self.assertEqual(evidence["outside_changed_pixels"], 0)
        self.assertEqual(original.getpixel((100, 50)), (31, 64, 65, 119))
        self.assertEqual(output.getpixel((80, 37)), (255, 255, 255, 255))
        for band in ImageChops.difference(original, output).split():
            self.assertIsNone(ImageChops.subtract(band, mask).getbbox())

    def test_render_samples_original_ink_before_clean_erase(self):
        job = dict(label_id="meter", box=[6, 6, 132, 49], expected_text="SPAD", size=28)
        green = (18, 86, 62)
        for mode in ("RGB", "RGBA"):
            with self.subTest(mode=mode):
                clean = Image.new(mode, (140, 56), "#f7f5ed")
                original = clean.copy()
                pen = ImageDraw.Draw(original)
                pen.fontmode = "1"
                pen.text((24, 18), "SPDA", fill=green if mode == "RGB" else green + (160,))
                output, _ = typeset.render(original, clean, [job], {}, ROOTS)
                darkest = tuple(lo for lo, _ in output.getextrema())
                self.assertEqual(darkest, green if mode == "RGB" else green + (255,))

    def test_median_deletion_and_textured_ring_refusal(self):
        flat = Image.new("RGB", (120, 50), "#dcdfd7")
        paper = flat.copy()
        pen = ImageDraw.Draw(paper)
        pen.rectangle((40, 20, 86, 29), fill="black")
        job = dict(label_id="threshold", box=[12, 9, 105, 39], delete=True)
        output, _ = typeset.render(paper, None, [job], {}, ROOTS, uniform=True)
        self.assertEqual(flat.tobytes(), output.tobytes())
        pen.line((10, 8, 105, 8), fill="black", width=2)
        with self.assertRaisesRegex(ValueError, "flat background"):
            typeset.render(paper, None, [job], {}, ROOTS, uniform=True)

    def test_rotation_and_left_alignment_are_in_label_coordinates(self):
        paper = Image.new("RGB", (80, 280), "white")
        images = []
        for rotation in (90, 270):
            job = dict(label_id="scale", box=[5, 5, 75, 275], rotation=rotation, alignment="left",
                       color=[215, 0, 0], size=27, expected_text="Root mass")
            image, report = typeset.render(paper, None, [job], {}, ROOTS, uniform=True)
            left, top, right, bottom = report["labels"][0]["ink_box"]
            self.assertGreater(bottom - top, right - left)
            self.assertLess(min(280 - bottom, top), 12)
            self.assertEqual(image.getchannel(0).getextrema(), (215, 255))
            images.append(image)
        self.assertEqual(images[0].rotate(180).tobytes(), images[1].tobytes())

    def test_standalone_thresholds_statistics_and_scientific_notation(self):
        for atom in ("< 5", "> +7.3", "≤ −2", "≥ 0.9", "≈ -1", "R² = 0.92", "r² = −0.3",
                     "F = 1.1", "t = -3", "r = +1", "−2.5 × 10⁻³", "1 × 10⁺³ μmol m⁻² s⁻¹"):
            with self.subTest(atom=atom):
                self.assertIsNotNone(typeset._KEEP.fullmatch(atom))
                text = f"Wheat {atom} yield"
                with patch.object(typeset, "_font") as font:
                    font.return_value.getlength.return_value = 1
                    lines = typeset._balanced(text, dict.fromkeys(text))
                self.assertEqual(len(lines), 2)
                self.assertTrue(any(atom in line for line in lines), lines)

    def test_automatic_wrap_only_when_readability_improves(self):
        text = "Wheat canopy water stress"
        face = typeset._select(text, {}, ROOTS)["W"]
        width = round(typeset._font(face, 8).getlength(text))
        paper = Image.new("RGB", (3 * width, 56), "white")
        job = dict(label_id="title", expected_text=text, box=[5, 5, round(width * .8), 51])

        def fit(**changes):
            _, report = typeset.render(paper, None, [{**job, **changes}], {}, ROOTS, uniform=True)
            return report["labels"][0]

        auto = fit()
        self.assertEqual(len(auto["lines"]), 2)
        self.assertEqual(" ".join(auto["lines"]), job["expected_text"])
        self.assertGreaterEqual(auto["font_size"], 8)
        for setting in (False, 1):
            single = fit(wrap=setting)
            self.assertEqual(single["lines"], [job["expected_text"]])
            self.assertLess(single["font_size"], 8)
        roomy = [5, 5, paper.width - 5, 51]
        self.assertEqual(len(fit(box=roomy)["lines"]), 1)
        self.assertEqual(len(fit(font_size=6, box=roomy)["lines"]), 1)

    def test_only_active_labels_authorize_erasure(self):
        paper = Image.new("RGB", (100, 40), "black")
        clean = Image.new("RGB", paper.size, "white")
        jobs = [dict(label_id="protected", action="retain", box=[5, 5, 35, 30]),
                dict(label_id="absent", action="absent_skip"),
                dict(label_id="other", not_in_figure=True, box=[36, 5, 52, 30]),
                dict(label_id="threshold", action="delete", box=[60, 5, 95, 30])]
        mask = typeset.erase_mask(paper.size, jobs, ROOTS)
        self.assertEqual(mask.getbbox(), (60, 5, 95, 30))
        output, report = typeset.render(paper, clean, jobs, {}, ROOTS)
        self.assertEqual(ImageChops.difference(output, paper).getbbox(), mask.getbbox())
        self.assertEqual([item["label_id"] for item in report["labels"]], ["threshold"])

    def test_semantic_wrap_does_not_split_measurements(self):
        for atom in ("10 μm", "p < 0.05", "(n = 6)", "CO₂", "10⁻³ μmol m⁻² s⁻¹"):
            with self.subTest(atom=atom):
                text = f"Root growth {atom} crop yield"
                selected = typeset._select(text, {}, ROOTS)
                lines = typeset._balanced(text, selected)
                self.assertEqual(len(lines), 2)
                self.assertEqual(" ".join(lines), text)
                self.assertTrue(any(atom in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
