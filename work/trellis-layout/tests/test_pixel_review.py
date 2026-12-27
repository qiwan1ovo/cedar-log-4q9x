"""Deterministic RGB and rollback checks, without starting an office worker."""
import importlib.util
import json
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

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("deck_proof", ROOT / "engine" / "deck_proof.py")
proof = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(proof)
WHITE = (1, 1, 1)
STRIPE = tuple(v / 255 for v in (208, 216, 231))
DARK = (.06, .11, .21)


def sample_pdf(*colors):
    with fitz.open() as document:
        for color in colors:
            page = document.new_page(width=320, height=160)
            page.draw_rect((10, 12, 290, 90), fill=color, color=None)
            page.insert_text((22, 47), "SPAD 42", fontsize=18, color=WHITE)
            page.insert_text((22, 69), "day 19", fontsize=13, color=WHITE)
        return document.tobytes()


class PixelReview(unittest.TestCase):
    def test_striped_row_is_a_single_failing_cell(self):
        guide = {"objects": [{"shape_id": 7, "kind": "table", "bounds_pt": [10, 12, 280, 78],
                              "cell_boxes": [{"row": 0, "col": 0, "bounds_pt": [10, 12, 280, 78]}]}]}
        page, = proof.inspect_pdf(sample_pdf(STRIPE), fitz, [guide])
        self.assertAlmostEqual(page["min_contrast"], 1.43, delta=.04)
        self.assertEqual((page["low_contrast_spans"], page["low_contrast_cells"]), (2, 1))
        for defect in page["defects"]:
            self.assertEqual(defect["cell"], [0, 0])
            self.assertEqual(defect["foreground"], "FFFFFF")
            self.assertEqual(defect["shape_ids"], [7])

    def test_local_light_band_and_invisible_ink_are_repairable(self):
        with fitz.open() as document:
            page = document.new_page(width=300, height=160)
            page.draw_rect(page.rect, color=None, fill=DARK)
            page.draw_rect((0, 45, 300, 56), color=None, fill=STRIPE)
            page.insert_text((20, 65), "Crop yields", color=WHITE, fontsize=30)
            document.new_page(width=300, height=160).insert_text((20, 65), "Yield", color=WHITE)
            first, second = proof.inspect_pdf(document.tobytes(), fitz)
        self.assertAlmostEqual(first["min_contrast"], 1.43, delta=.04)
        self.assertEqual(second["min_contrast"], 1)
        self.assertFalse(second["blank"])
        self.assertEqual(second["low_contrast_spans"], 1)

    def test_partial_intersection_is_never_inherited(self):
        data = sample_pdf(STRIPE)
        guide = {"keep_out_pt": [[0, 0, 320, 100]]}
        frozen, = proof.inspect_pdf(data, fitz, [guide])
        self.assertIsNone(frozen["min_contrast"])
        self.assertEqual(len(frozen["inherited_render_warnings"]), 2)
        self.assertFalse(frozen["defects"])
        right = frozen["spans"][0]["bbox"][2]
        guide["objects"] = [{"shape_id": 2, "kind": "text", "bounds_pt": [right-.1, 25, 100, 20]}]
        mixed, = proof.inspect_pdf(data, fitz, [guide])
        self.assertEqual(mixed["low_contrast_spans"], 1)
        self.assertEqual(mixed["defects"][0]["shape_ids"], [2])
        self.assertLess(mixed["min_contrast"], 4.5)
        self.assertEqual(len(mixed["inherited_render_warnings"]), 1)

    def test_frozen_overlap_and_edge_are_advisory_until_editable(self):
        with fitz.open() as document:
            page = document.new_page(width=240, height=160)
            page.insert_text((-5, 20), "Institute", fontsize=16)
            page.insert_text((1, 21), "Genetics", fontsize=16)
            page.insert_text((20, 80), "Methods", fontsize=16)
            data = document.tobytes()
        guide = {"keep_out_pt": [[0, 0, 240, 35]]}
        result, = proof.inspect_pdf(data, fitz, [guide])
        self.assertEqual(result["min_contrast"], 21)
        self.assertFalse(result["defects"])
        self.assertTrue(any("overlap" in w for w in result["inherited_render_warnings"]))
        self.assertTrue(any("edge" in w for w in result["inherited_render_warnings"]))
        guide["objects"] = [{"shape_id": 1, "bounds_pt": [0, 0, 53, 25]}]
        result, = proof.inspect_pdf(data, fitz, [guide])
        self.assertEqual((result["overlapping_lines"], result["edge_overflow"]), (1, 1))

    def test_office_queue_times_out_in_an_independent_process(self):
        program = """
import subprocess
from engine import deck_proof
try:
    with deck_proof._office_queue(.08):
        raise AssertionError("Second process entered the critical section")
except subprocess.TimeoutExpired:
    pass
"""
        with proof._office_queue(3):
            subprocess.run([sys.executable, "-B", "-c", program], cwd=ROOT, check=True, timeout=5)
        with proof._office_queue(1) as remaining:
            self.assertEqual(remaining, 1)


class TargetedRepair(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="crop_")
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.target = self.work / "release.pptx"
        self.target.write_bytes(b"accepted")
        self.guide = [{"objects": [{"shape_id": n, "bounds_pt": [10, 12, 280, 78]}]}
                      for n in (1, 2)]

    def run_check(self, exports, repair):
        def save(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())

        def convert(blob, work, pages):
            return proof.inspect_pdf(exports[blob], fitz, pages)

        with patch.object(proof, "convert", side_effect=convert) as render:
            proof.check(self.work, self.target, b"first", 2, b"draft", False, ValueError,
                        Path.joinpath, save, self.guide, repair)
        return render.call_count

    def readback(self):
        return json.loads((self.work / "render_review.json").read_bytes())

    def test_rejects_pixel_regression_despite_improved_target(self):
        exports = {b"first": sample_pdf(DARK, STRIPE), b"second": sample_pdf((.02, .02, .02), DARK)}

        def repair(blob, pages, number):
            self.assertEqual((blob, [p["page"] for p in pages], number), (b"first", [2], 1))
            return b"second", self.guide

        with self.assertRaisesRegex(ValueError, "retained"):
            self.run_check(exports, repair)
        record = self.readback()
        self.assertEqual(record["rejected"], [2])
        self.assertFalse(record["zero_regression"])
        trial, = record["repair_history"]
        self.assertEqual((trial["before_defects"], trial["after_defects"]), (2, 0))
        self.assertFalse(trial["accepted"])
        self.assertEqual(self.target.read_bytes(), b"accepted")

    def test_two_round_limit_and_native_rejection_keep_previous_bytes(self):
        exports = {b"first": sample_pdf(DARK, STRIPE), b"next": sample_pdf(DARK, (.64, .64, .64)),
                   b"last": sample_pdf(DARK, (.52, .52, .52))}
        attempts = []

        def repair(blob, pages, number):
            attempts.append(number)
            return (b"next" if number == 1 else b"last"), self.guide

        with self.assertRaisesRegex(ValueError, "retained"):
            self.run_check(exports, repair)
        self.assertEqual(attempts, [1, 2])
        self.assertFalse(self.readback()["repair_history"][-1]["accepted"])
        self.assertEqual(self.target.read_bytes(), b"accepted")
        def native_rejected(*args):
            raise ValueError("native rejection")

        with self.assertRaisesRegex(ValueError, "retained"):
            self.run_check(exports, native_rejected)
        self.assertIn("native rejection", self.readback()["repair_history"][0]["reason"])
        self.assertEqual(self.target.read_bytes(), b"accepted")

    def test_page_hierarchy_anomaly_enters_the_same_gate(self):
        self.guide[1].update(title_id=2, title_hierarchy_anomalies=["collapsed title"])
        exports = {b"first": sample_pdf(DARK, DARK), b"fixed": sample_pdf(DARK, (.19, .14, .14))}

        def repair(blob, pages, number):
            self.assertEqual(pages[0]["defects"][0]["kind"], "title_hierarchy")
            self.assertEqual(pages[0]["defects"][0]["shape_ids"], [2])
            return b"fixed", [self.guide[0], {"objects": self.guide[1]["objects"]}]

        self.assertEqual(self.run_check(exports, repair), 2)
        review = self.readback()
        self.assertTrue(review["zero_regression"])
        self.assertEqual(review["deck_sha256"], proof.sha(b"fixed"))
        self.assertEqual(review["repair_history"][0]["unchanged_pages"], [1])
        self.assertTrue(review["repair_history"][0]["accepted"])

