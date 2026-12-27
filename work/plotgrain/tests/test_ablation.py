import sys; sys.dont_write_bytecode = True

import runpy
import unittest
from pathlib import Path


class FieldAblation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(__file__).resolve().parents[1] / "audit" / "ablation_check.py"
        cls.results = runpy.run_path(str(script))["measure"]()

    def test_measured_zero_and_svg_break(self):
        self.assertEqual(self.results["paths"], ["MLLL", "MLML"])
        self.assertEqual(self.results["markers"], 4)
        self.assertIn("bridge", self.results["caught"])

    def test_nd_zero_fill_reverses_mean_difference(self):
        self.assertEqual(self.results["means"], [74.90, 82.30, 68.58, -6.32, 7.40])

    def test_rehashed_svg_marker_and_bar_faults(self):
        self.assertIn("marker", self.results["caught"])
        self.assertIn("baseline", self.results["caught"])

    def test_task_expectations_and_delivery_fields(self):
        self.assertCountEqual(self.results["violations"], ["expected_source", "expected_columns",
                                                            "expected_groups", "require_gap_breaks"])
        self.assertCountEqual(self.results["missing"], ["station", "season"])

    def test_multitable_date_wide_and_ci95_replay(self):
        self.assertEqual(self.results["wide_groups"], 9)
        self.assertIn("CI95", self.results["caught"])

    def test_reproduce_from_blank_directories(self):
        self.assertEqual(self.results["replayed"], 3)
