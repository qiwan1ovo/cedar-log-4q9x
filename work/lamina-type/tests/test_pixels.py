"""Visible-pixel controls for native edits and deterministic typesetting."""
import hashlib
import io
import json
import random
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw

from engine import lamina_type as cli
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
                final_default, meta_default = audit(original, candidate, [], "targeted_typo", self.work)
                self.assertEqual(meta_default["composition"]["mode"], "full")
                self.assertEqual(final_default.tobytes(), candidate.tobytes())
                final, meta = audit(original, candidate, [], "targeted_typo", self.work, composite=True)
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
        result, meta = audit(original, candidate, [], "formula_fix", self.work, composite=True)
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
        result, meta = audit(original, drifted, labels, "long_title_and_delete", self.work, composite=True)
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

    def test_union_and_retain_gate_boundaries(self):
        paper = Image.new("RGB", (180, 110), "white")
        labels = [dict(label_id="dose", action="edit", box=[10, 10, 40, 40],
                       erase=[[20, 20, 50, 50], [60, 20, 70, 30]]),
                  dict(label_id="ABA", action="retain", box=[80, 10, 120, 50])]
        edited = paper.copy()
        edited.paste("#f3ffff", (10, 10, 40, 40))  # delta == 12
        edited.paste("#f2ffff", (90, 20, 97, 21))  # 7 < 0.005 * 1600
        _, metrics = audit(paper, edited, labels, "targeted_typo", self.work)
        a, b = metrics["per_label_audit"]
        self.assertEqual((a["box_area"], a["changed_pixels"]), (1500, 0))
        self.assertEqual(a["defects"], ["target_unchanged"])
        self.assertEqual((b["changed_pixels"], b["defects"]), (7, []))
        edited.paste("#f2ffff", (20, 20, 30, 30))
        edited.paste("#f2ffff", (60, 20, 62, 25))
        edited.putpixel((97, 20), (242, 255, 255))
        _, metrics = audit(paper, edited, labels, "targeted_typo", self.work)
        a, b = metrics["per_label_audit"]
        self.assertEqual(a["changed_pixels"], 110)
        self.assertEqual(b["defects"], ["retain_box_mutated"])

    def test_outside_components_exact_counts_and_two_pixel_tolerance(self):
        paper = Image.new("RGB", (180, 110), "white")
        edited = paper.copy()
        labels = [dict(label_id="tip", box=[10, 10, 40, 40])]
        edited.paste("black", (38, 12, 42, 32))
        # One connected outline encloses a separate component. Never count a bbox twice.
        ImageDraw.Draw(edited).rectangle((75, 25, 95, 45), outline="black")
        edited.paste("black", (79, 29, 84, 32))
        edited.paste("black", (120, 50, 124, 54))
        for mode in ("exact", "localized", "full"):
            with self.subTest(mode=mode):
                # Inject the same outside changes after any compositing step.
                _, metrics = audit(paper, edited, labels, "formula_fix", self.work,
                                   exact=mode == "exact", composite=mode == "localized",
                                   final_transform=lambda image: edited)
                self.assertEqual(metrics["composition"]["mode"], mode)
                self.assertCountEqual([(r["bbox"], r["changed_pixels"]) for r in metrics["outside_drift_clusters"]],
                                      [([75, 25, 96, 46], 80), ([79, 29, 84, 32], 15), ([120, 50, 124, 54], 16)])
                self.assertCountEqual([r["changed_pixels"] for r in metrics["blocking_defects"]],
                                      [80] if mode == "full" else [80, 16])

        # Bridge the gap for grouping, without charging the dilation to the cluster.
        edited = paper.copy()
        edited.paste("black", (15, 15, 25, 25))
        edited.paste((210, 255, 255), (80, 15, 100, 40))  # delta == 45
        edited.paste((209, 255, 255), (110, 20, 113, 24))
        edited.paste((209, 255, 255), (114, 20, 117, 24))
        for count in (23, 24):
            edited.putpixel((116, 23), (210 if count == 23 else 209, 255, 255))
            _, metrics = audit(paper, edited, labels, "formula_fix", self.work)
            self.assertEqual(metrics["outside_drift_clusters"],
                             [{"bbox": [110, 20, 117, 24], "changed_pixels": count}])
            self.assertEqual(bool(metrics["blocking_defects"]), count == 24)

    def test_full_canvas_jitter_and_noise_pass_but_displaced_arrow_blocks(self):
        source, work, out = (self.work / name for name in ("input", "work", "output"))
        source.mkdir()
        work.mkdir()
        box = [35, 26, 105, 55]
        label = dict(label_id="leaf", source_text="SPDA", expected_text="SPAD", box=box)
        (work / "labels_plan.json").write_text(json.dumps({"labels": [label]}), encoding="utf-8")
        (work / "readback.json").write_text(json.dumps({"rows": {"leaf": {"observed_text": "SPAD"}}}),
                                            encoding="utf-8")
        paper = (232, 240, 227)
        original = Image.new("RGB", (320, 160), paper)
        draw = ImageDraw.Draw(original)
        draw.rectangle((10, 10, 309, 149), outline="#306550", width=3)
        draw.line((25, 110, 100, 90, 247, 124), fill="#185a3b", width=4)
        draw.text((45, 32), "SPDA", fill="black")

        def arrow(image, y):
            pen = ImageDraw.Draw(image)
            pen.line((145, y, 245, y), fill="black", width=2)
            pen.polygon([(238, y - 4), (248, y), (238, y + 4)], fill="black")

        arrow(original, 48)
        original.save(source / "original.png")
        for jitter, noise, distance in ((1, 16, 0), (2, 20, 0), (1, 16, 8)):
            with self.subTest(jitter=jitter, noise=noise, arrow_displacement=distance):
                edited = original.copy()
                edited.paste(paper, box)
                ImageDraw.Draw(edited).text((45, 32), "SPAD", fill="black")
                edited.paste(paper, (140, 40, 255, 64))
                arrow(edited, 48 + distance)
                shifted = ImageChops.offset(edited, jitter, -jitter)
                rng = random.Random(27)
                noisy = bytes(max(0, min(255, v + rng.randint(-noise, noise))) for v in shifted.tobytes())
                Image.frombytes("RGB", shifted.size, noisy).save(work / "edited.png")
                log = io.StringIO()
                with redirect_stdout(log), redirect_stderr(log):
                    code = cli.main(["deliver", "--input", str(source), "--work", str(work),
                                     "--output", str(out), "--candidate", "edited.png"])
                self.assertEqual(code, 0, log.getvalue())
                result = json.loads((out / "result.json").read_bytes())
                metrics = json.loads((work / "figure_audit.json").read_bytes())
                self.assertEqual(metrics["composition"]["mode"], "full")
                self.assertGreater(metrics["outside_advisory_fraction"], .05)
                self.assertEqual(any("--composite" in w for w in metrics["warnings"]), distance == 0)
                if distance:
                    self.assertIn("outside_drift_detected", {d["code"] for d in result["blocking_defects"]})
                    self.assertEqual(result["status"], "needs_review")
                else:
                    self.assertEqual(result["blocking_defects"], [])
                    self.assertIs(result["all_verified"], True)
                    self.assertIs(result["visual_verified"], True)
                    self.assertEqual(result["status"], "completed")

    def test_residual_ink_exact_thresholds_and_disconnected_edges(self):
        original = Image.new("RGB", (128, 90), "white")
        labels = [dict(label_id="limit", box=[10, 10, 90, 50], action="delete")]
        # Two disconnected strokes touch opposite sides. Neither is a crossing line.
        original.paste("black", (10, 20, 35, 21))
        original.paste("black", (65, 20, 90, 21))
        for count, shade, blocked in [(4, 237, False), (3, 236, False), (4, 236, True)]:
            with self.subTest(count=count, shade=shade):
                final = Image.new("RGB", original.size, "white")
                final.paste((shade, 255, 255), (10, 20, 10 + count, 21))
                _, metrics = audit(original, final, labels, "long_title_and_delete", self.work)
                check = metrics["deletion_audit"][0]
                self.assertEqual((check["orig_ink"], check["crossing_pixels"]), (50, 0))
                self.assertEqual("residual_delete_ink" in check["defects"], blocked)

    def test_crossing_connectors_on_tinted_paper(self):
        for coords in ([(10, 12), (109, 39)], [(50, 0), (50, 35), (120, 35)]):
            with self.subTest(coords=coords):
                clean = Image.new("RGB", (128, 90), "#c1d8ca")
                ImageDraw.Draw(clean).line(coords, fill="#215939", width=2)
                original = clean.copy()
                original.paste("black", (16, 41, 46, 45))
                box = [10, 10, 110, 50]
                labels = [dict(label_id="limit", box=box, action="delete")]
                _, good = audit(original, clean, labels, "long_title_and_delete", self.work)
                self.assertEqual(good["blocking_defects"], [])
                self.assertGreater(good["deletion_audit"][0]["crossing_pixels"], 0)
                cut = clean.copy()
                cut.paste("white", box)
                _, bad = audit(original, cut, labels, "long_title_and_delete", self.work)
                self.assertIn("delete_cut_crossing_line", bad["deletion_audit"][0]["defects"])

    def test_wide_padding_drift_warning_and_final_pixel_transform(self):
        original = Image.new("RGB", (400, 100), "white")
        labels = [dict(label_id="axis", box=[50, 20, 90, 45])]
        candidate = Image.new("RGB", (412, 100), "white")
        def encode_decode(image):
            out = image.copy()
            out.paste("black", (50, 20, 60, 30))
            out.paste("black", (380, 20, 384, 24))
            return out
        _, metrics = audit(original, candidate, labels, "formula_fix", self.work, final_transform=encode_decode)
        self.assertTrue(any("aspect" in w for w in metrics["warnings"]))
        self.assertEqual(metrics["per_label_audit"][0]["changed_pixels"], 100)
        self.assertEqual(metrics["outside_drift_clusters"], [{"bbox": [380, 20, 384, 24], "changed_pixels": 16}])
        label, left, right = metrics["strips"]
        self.assertEqual(label["box"], (38, 8, 102, 57))
        self.assertEqual((left["margin"], right["margin"]), ("left", "right"))
        with Image.open(self.work / right["path"]) as strip:
            self.assertEqual(strip.getpixel((3 * 20, 3 * 120)), (0, 0, 0))

    def test_glossary_composite_excludes_retain_areas(self):
        paper = Image.new("RGB", (150, 120), "white")
        candidate = paper.copy()
        candidate.paste("black", (20, 20, 31, 32))
        candidate.paste("black", (80, 30, 111, 48))
        labels = [dict(label_id="root", action="edit", box=[15, 15, 38, 40]),
                  dict(label_id="ABA", action="retain", box=[75, 25, 119, 54])]
        final, metrics = audit(paper, candidate, labels, "glossary_translate", self.work, composite=True)
        self.assertEqual(metrics["composition"]["mode"], "localized")
        self.assertEqual(final.getpixel((25, 25)), (0, 0, 0))
        self.assertEqual(final.getpixel((91, 42)), (255, 255, 255))
        self.assertEqual(metrics["outside_changed_pixels"], 0)
        self.assertEqual(metrics["blocking_defects"], [])
