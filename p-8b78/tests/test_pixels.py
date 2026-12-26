"""Visible-pixel controls for native edits and deterministic typesetting."""
import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw

from engine.pixels import audit


class PixelTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)

    def test_area_boundary_and_channel_threshold(self):
        original = Image.new("RGB", (100, 80), "white")
        for width, mode in ((45, "localized"), (46, "full")):
            with self.subTest(width=width):
                candidate = Image.new("RGB", original.size, (243, 255, 255))
                candidate.paste((242, 255, 255), (0, 0, width, 80))
                final, meta = audit(original, candidate, [], "targeted_typo", self.work)
                info = meta["composition"]
                self.assertEqual(info["changed_fraction"], width / 100)
                self.assertEqual(info["mode"], mode)
                self.assertEqual(info["shift"], [0, 0])
                if mode == "full":
                    self.assertEqual(final.tobytes(), candidate.tobytes())

    def test_components_merge_across_scanlines_and_feather(self):
        original = Image.new("RGB", (200, 90), "#c8c8c8")
        candidate = original.copy()
        candidate.paste("#bebebe", (22, 32, 30, 52))
        candidate.paste("black", (30, 32, 52, 52))
        pen = ImageDraw.Draw(candidate)
        pen.line([(104, 20), (104, 58), (147, 58), (147, 20)], fill="black", width=1)
        result, meta = audit(original, candidate, [], "formula_fix", self.work)
        self.assertCountEqual(meta["composition"]["regions"], [(20, 22, 62, 62), (94, 10, 158, 69)])
        self.assertEqual(result.getpixel((15, 42))[0], 200)
        self.assertGreater(result.getpixel((22, 42))[0], result.getpixel((28, 42))[0])
        self.assertEqual(result.getpixel((30, 42))[0], 0)

    def test_registration_and_channel_specific_tone_match(self):
        paper = (225, 225, 225)
        original = Image.new("RGB", (320, 180), paper)
        plot = ImageDraw.Draw(original)
        plot.rectangle((16, 15, 285, 167), outline=(40, 100, 120), width=3)
        plot.line((32, 116, 151, 133, 268, 97), fill=(105, 65, 140), width=5)
        plot.rectangle((90, 47, 139, 60), fill=(33, 55, 75))
        candidate = original.copy()
        candidate.paste(paper, (90, 47, 140, 61))
        candidate.paste((65, 85, 100), (181, 47, 213, 61))
        offsets = (5, -8, 3)
        drifted = ImageChops.offset(candidate, 4, -3).point(
            [max(0, min(255, v + d)) for d in offsets for v in range(256)])
        labels = [{"label_id": "threshold", "box": [75, 32, 155, 76]},
                  {"label_id": "title", "box": [166, 32, 228, 76]}]
        result, meta = audit(original, drifted, labels, "long_title_and_delete", self.work)
        info = meta["composition"]
        self.assertEqual(info["shift"], [-4, 3])
        self.assertEqual(info["tone_offsets"], [[-5, 8, -3]] * 2)
        self.assertEqual(meta["outside_changed_pixels"], 0)
        self.assertEqual(result.tobytes(), candidate.tobytes())
        self.assertGreater(meta["grid_corr"], 0.98)

    def test_edge_ink_is_advisory_but_a_redraw_loses_structure(self):
        original = Image.new("RGB", (150, 70), "white")
        original.paste("#39542a", (35, 10, 91, 41))
        edited = original.copy()
        ImageDraw.Draw(edited).rectangle((0, 0, 149, 69), outline="black", width=2)
        _, meta = audit(original, edited, [], "glossary_translate", self.work)
        self.assertEqual(meta["grid_corr"], 1.0)
        self.assertTrue(any("outer two" in msg for msg in meta["warnings"]))
        _, bad = audit(original, ImageChops.invert(original), [], "targeted_typo", self.work)
        self.assertLess(bad["grid_corr"], 0.65)

    def test_masked_exact_route_excludes_glyphs_from_structure(self):
        original = Image.new("RGB", (128, 96), "#ddeeff")
        mask = Image.new("L", original.size, 255)
        ImageDraw.Draw(mask).ellipse((44, 31, 82, 74), fill=0)
        candidate = original.copy()
        candidate.paste("black", (0, 0, 128, 96), mask)
        out, meta = audit(original, candidate, [], "formula_fix", self.work, exact=True, mask=mask)
        self.assertEqual(out.tobytes(), candidate.tobytes())
        self.assertEqual(meta["grid_corr"], 1.0)
        self.assertEqual(meta["outside_changed_pixels"], 0)
        candidate.putpixel((59, 46), (29, 41, 63))
        _, changed = audit(original, candidate, [], "formula_fix", self.work, exact=True, mask=mask)
        self.assertEqual(changed["outside_changed_pixels"], 1)

    def test_glossary_keeps_full_candidate_and_alpha_at_original_size(self):
        original = Image.new("RGBA", (240, 120), (0, 50, 81, 76))
        candidate = Image.new("RGBA", (120, 60), (0, 50, 81, 75))
        candidate.paste((0, 0, 0, 255), (40, 24, 60, 35))
        out, meta = audit(original, candidate, [], "glossary_translate", self.work)
        self.assertEqual(meta["composition"]["mode"], "full")
        self.assertEqual(meta["aspect_drift"], 0)
        reference = candidate.resize(original.size, getattr(Image, "Resampling", Image).LANCZOS)
        self.assertEqual(out.tobytes(), reference.tobytes())
        _, drift = audit(original, candidate.crop((0, 0, 112, 60)), [], "glossary_translate", self.work)
        self.assertGreater(drift["aspect_drift"], 0.05)

    def test_review_views_refresh_without_removing_unrelated_files(self):
        paper = Image.new("RGB", (150, 90), "white")
        _, meta = audit(paper, paper, [], "glossary_translate", self.work)
        self.assertEqual(len(meta["strips"]), 3)
        self.assertEqual(len(list((self.work / "audit_tiles").glob("*.png"))), 4)
        strip = meta["strips"][0]
        path = self.work / strip["path"]
        with Image.open(path) as view:
            self.assertEqual(view.size, (450, 180))
        self.assertEqual(strip["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        paper.save(path.parent / "901.png")
        labels = [{"label_id": "plot", "box": [12, 11, 66, 35]}]
        _, meta = audit(paper, paper, labels, "glossary_translate", self.work)
        self.assertEqual(meta["strips"][0]["label_id"], "plot")
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["001.png", "901.png"])
