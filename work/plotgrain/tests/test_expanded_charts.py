import sys; sys.dont_write_bytecode = True

import contextlib
import io
import json
import math
import os
import runpy
import secrets
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / "engine" / "plotgrain.py"
RECHECK = Path(__file__).resolve().parents[1] / "engine" / "recheck_series.py"
SVG_NS = "{http://www.w3.org/2000/svg}"


class ExpandedChartsTests(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()) / f"pg_exp_{secrets.token_hex(6)}"
        root.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, root, True)
        self.raw, self.work, self.out = [root / s for s in ("input", "work", "output")]
        self.raw.mkdir()
        self.plan = self.work / "viz_spec.json"
        self.receipt = self.out / "result.json"

    def run_cli(self, verb, *extra, expected=0):
        args = [str(CLI), verb, "--input", str(self.raw), "--work", str(self.work),
                "--output", str(self.out), *map(str, extra)]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", args), patch.dict(os.environ), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as stop:
                runpy.run_path(str(CLI), run_name="__main__")
        data = json.loads(self.receipt.read_bytes()) if self.receipt.exists() else {}
        self.assertEqual(stop.exception.code, expected, (verb, err.getvalue(), data))
        return data, out.getvalue(), err.getvalue()

    def write_case(self, csv_text, case_id="EXP-01", contract=None, filename="trial.csv"):
        (self.raw / "case.json").write_text(
            json.dumps({"case_id": case_id, "output_contract": contract or {}}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.raw / "task.md").write_text("Render verified crop figures.", encoding="utf-8")
        (self.raw / filename).write_text(csv_text, encoding="utf-8")

    def test_box_violin_hist_heatmap_stacked_full_pipeline(self):
        csv_data = (
            "cultivar,stage,yield_t_ha,protein_pct\n"
            "CK,heading,5.1,12.1\nCK,heading,5.4,12.4\nCK,heading,5.8,12.8\n"
            "CK,maturity,6.0,13.0\nCK,maturity,6.2,13.2\nCK,maturity,6.6,13.5\n"
            "T1,heading,6.5,13.8\nT1,heading,6.9,14.1\nT1,heading,7.2,14.4\n"
            "T1,maturity,7.5,14.7\nT1,maturity,7.8,15.0\nT1,maturity,8.3,15.4\n"
        )
        self.write_case(csv_data, case_id="EXP-MULTI")
        _, insp_out, _ = self.run_cli("inspect")
        self.assertIn("plotgrain inspect:", insp_out)
        self.assertGreaterEqual(len(insp_out.strip().splitlines()), 4)
        plan = {
            "plots": [
                {
                    "file": "trial.csv", "mode": "boxplot", "x": "cultivar", "y": "yield_t_ha",
                    "stem": "box_panel", "title": "Yield boxplot", "ylabel": "Yield (t/ha)",
                    "annotations": [{"a": "CK", "b": "T1", "label": "p < 0.01"}],
                },
                {
                    "file": "trial.csv", "mode": "violin", "x": "cultivar", "y": "protein_pct",
                    "stem": "violin_panel", "title": "Protein violin", "ylabel": "Protein (%)",
                    "significance": {"CK": "b", "T1": "a"},
                },
                {
                    "file": "trial.csv", "mode": "histogram", "x": "yield_t_ha", "group": "cultivar",
                    "bins": 4, "stem": "hist_panel", "title": "Yield histogram", "xlabel": "Yield (t/ha)",
                },
                {
                    "file": "trial.csv", "mode": "heatmap", "x": "cultivar", "y": "stage",
                    "z": "yield_t_ha", "stem": "heat_panel", "title": "Mean yield matrix",
                },
                {
                    "file": "trial.csv", "mode": "stacked", "x": "stage", "group": "cultivar",
                    "y": "yield_t_ha", "agg": "mean", "stem": "stack_panel",
                    "title": "Stacked mean yield", "ylabel": "Mean yield (t/ha)",
                },
            ],
            "responses": {"analyst_note": "Five chart types verified", "season": "2025"},
        }
        self.plan.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        data, build_out, _ = self.run_cli("build", "--plan", self.plan)
        self.assertEqual(data["status"], "completed")
        self.assertTrue(data["contract_valid"])
        self.assertEqual(data["analyst_note"], "Five chart types verified")
        self.assertIn("plotgrain build:", build_out)
        self.assertIn("plotgrain verify:", build_out)
        for stem in ("box_panel", "violin_panel", "hist_panel", "heat_panel", "stack_panel"):
            svg = self.out / f"{stem}.svg"
            png = self.out / f"{stem}.png"
            pdf = self.out / f"{stem}.pdf"
            self.assertTrue(svg.is_file() and png.is_file() and pdf.is_file(), stem)
            root = ET.parse(svg).getroot()
            self.assertIsNone(root.find(f".//{SVG_NS}image"), f"{stem} must stay pure vector")
        # Open contract must emit deterministic report.md and reproduce.py
        self.assertTrue((self.out / "report.md").is_file())
        self.assertTrue((self.out / "reproduce.py").is_file())
        self.assertIn("report.md", data["artifacts"])
        self.assertIn("reproduce.py", data["artifacts"])
        self.assertIn("Yield boxplot", (self.out / "report.md").read_text(encoding="utf-8"))
        # Independent recomputation script must pass
        proc = subprocess.run(
            [sys.executable, "-B", str(RECHECK), "--source", str(self.raw),
             "--scratch", str(self.work), "--publish", str(self.out)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # Re-verify must pass identically
        verified, ver_out, _ = self.run_cli("verify")
        self.assertEqual(verified["status"], "completed")
        self.assertIn("plotgrain verify:", ver_out)

    def test_numeric_years_doses_ols_and_aliases(self):
        csv_data = (
            "year,n_dose,biomass\n"
            "2020,10,100\n2020,20,120\n2020,30,140\n"
            "2021,10,105\n2021,20,125\n2021,30,145\n"
            "2022,10,110\n2022,20,130\n2022,30,150\n"
        )
        self.write_case(csv_data, case_id="EXP-YEARS")
        self.run_cli("inspect")
        plan = {
            "plots": [
                {
                    "file": "trial.csv", "mode": "line", "x": "year", "y": "biomass",
                    "stem": "year_trend", "title": "Biomass across years",
                    "xlabel": "Year", "ylabel": "Biomass (g/m2)",
                },
                {
                    "file": "trial.csv", "mode": "scatter", "x": "n_dose", "y": "biomass",
                    "regression": True, "stem": "dose_ols",
                    "title": "Dose response", "xlabel": "Nitrogen dose (kg/ha)", "ylabel": "Biomass (g/m2)",
                },
                {
                    "file": "trial.csv", "mode": "dot", "x": "year", "y": "biomass",
                    "stem": "year_dot", "title": "Biomass dots",
                },
            ],
            "responses": {"summary_note": "Years and doses are quantitative"},
        }
        self.plan.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        data, _, _ = self.run_cli("build", "--plan", self.plan)
        self.assertEqual(data["status"], "completed")
        pts = json.loads((self.out / "dose_ols.points.json").read_text(encoding="utf-8"))
        reg = pts["bands"][0]["regression"]
        self.assertAlmostEqual(reg["slope"], 2.0, places=9)
        self.assertAlmostEqual(reg["intercept"], 85.0, places=9)
        self.assertGreater(reg["r2"], 0.9)

    def test_protected_evidence_fields_in_responses_still_rejected(self):
        self.write_case("year,yield\n2020,5.0\n2021,6.0\n", case_id="EXP-PROT")
        self.run_cli("inspect")
        for bad_key, bad_val in (("N", 99), ("status", "completed"), ("plots", [])):
            with self.subTest(key=bad_key):
                plan = {
                    "plots": [{"file": "trial.csv", "mode": "trend", "x": "year", "y": "yield"}],
                    "responses": {bad_key: bad_val},
                }
                self.plan.write_text(json.dumps(plan), encoding="utf-8")
                _, _, err = self.run_cli("build", "--plan", self.plan, expected=2)
                self.assertIn("Computed evidence", err)


if __name__ == "__main__":
    unittest.main()
