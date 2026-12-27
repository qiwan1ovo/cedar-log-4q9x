import sys
sys.dont_write_bytecode = True

import contextlib
import hashlib
import io
import json
import os
import runpy
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


CLI = Path(__file__).resolve().parents[1] / "engine" / "plotgrain.py"


class QuickRelease(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()) / f"pg_qr_{secrets.token_hex(6)}"
        root.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, root, True)
        self.raw, self.work, self.out = [root / s for s in ("input", "work", "output")]
        self.raw.mkdir()
        self.plan = self.work / "viz_spec.json"
        self.values = self.work / "contract_values.json"
        self.receipt = self.out / "result.json"

    def cli(self, verb, *extra, expected=0):
        args = [str(CLI), verb, "--input", str(self.raw), "--work", str(self.work),
                "--output", str(self.out), *map(str, extra)]
        err = io.StringIO()
        with patch.object(sys, "argv", args), patch.dict(os.environ), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as stop:
                runpy.run_path(str(CLI), run_name="__main__")
        data = json.loads(self.receipt.read_bytes()) if self.receipt.exists() else {}
        self.assertEqual(stop.exception.code, expected, (err.getvalue(), data))
        if verb != "inspect" and not expected:
            self.assertEqual(data["status"], "completed")
            self.assertIs(data["contract_valid"], True)
            self.assertEqual(data["output_contract_check"]["needs_agent_mapping"], [])
        return data

    def trial(self, rules, alias="source"):
        (self.raw / "case.json").write_text(json.dumps({"case_id": "W7", "output_contract": rules}), encoding="utf8")
        (self.raw / "task.md").write_text("Plot water use by day and treatment.", encoding="utf8")
        (self.raw / "irrigation.csv").write_bytes(
            b"day,regime,water_mm\n2,dry,3\n2,wet,5\n4,dry,6\n4,wet,9\n6,dry,NA\n")
        self.cli("inspect")
        draft = json.loads((self.work / "plot.starter.json").read_bytes())["plots"][0]
        self.assertEqual(draft["feed"]["file"], "irrigation.csv")
        self.assertIn(draft["horizontal"], ("day", "regime", "water_mm"))
        plan = {"case_id": "W7", "description": "Field water use", "notes": ["No imputation"],
                "plots": [{alias: "irrigation.csv", "type": "line", "x": "day", "y": "water_mm",
                           "group": "regime", "title": "Water use", "comments": "Daily series"}]}
        self.plan.write_text(json.dumps(plan), encoding="utf8")
        return plan

    def test_schema_and_changed_plan_in_place(self):
        fields = {"figure": {"type": "string"}, "figure_png": {"const": "paper/water.png"},
                  "figure_svg": {"type": "string"}, "figure_pdf": {"type": "string"},
                  "caption_md": {"type": "string"}, "report_md": {"type": "string"},
                  "summary_json": {"type": "string"}, "status": {"const": "completed"},
                  "contract_valid": {"const": True}}
        plan = self.trial({"type": "object", "properties": fields, "required": list(fields)})
        with patch.dict(sys.modules, {"pymupdf": None, "fitz": None}):
            data = self.cli("build", "--finalize-values", self.values)
            self.assertTrue(any("rasterizer" in w for w in data["warnings"]))
            self.assertEqual(data["figure"], data["figure_png"])
            self.assertEqual(data["figure"], "paper/water.png")
            self.assertEqual(data["plots"][0]["groups"], {"dry": 2, "wet": 2})
            self.assertEqual(data["N"], 4)
            for key in fields.keys() - {"contract_valid", "status"}:
                name = data[key]
                blob = (self.out / name).read_bytes()
                self.assertEqual(hashlib.sha256(blob).hexdigest(), data["artifacts"][name])
            plan["plots"][0]["title"] = "Revised water use"
            self.plan.write_text(json.dumps(plan), encoding="utf8")
            updated = self.cli("build")
            self.assertNotEqual(updated["artifacts"][data["figure"]], data["artifacts"][data["figure"]])
            self.assertEqual(self.cli("verify"), updated)
            self.assertEqual(self.cli("finalize", "--finalize-values", self.values), updated)
        self.assertEqual(self.cli("verify")["artifacts"], updated["artifacts"])

    def test_flat_paths_and_allowed_files(self):
        paths = {"figure": "art/plot.svg", "figure_png": "art/plot.png", "figure_pdf": "art/plot.pdf",
                 "caption_md": "notes/caption.md", "report": "notes/report.md", "results": "values.json"}
        self.trial(dict(paths, allowed_files=["result.json", *paths.values()]), "file")
        data = self.cli("run", "--plan", self.plan)
        self.assertEqual({k: data[k] for k in paths}, paths)
        self.assertEqual(set(data["artifacts"]), set(paths.values()))
        self.assertEqual(self.cli("verify"), data)
        self.assertIn("Source SHA-256", (self.out / paths["report"]).read_text(encoding="utf8"))

    def test_nested_answers_and_missing_overlay(self):
        self.trial({"figure_svg": {"type": "file", "required": True, "value": "water.svg"},
                    "caption": {"type": "string", "required": True, "value": "text/cap.md"},
                    "estimates": {"type": "array", "required": True},
                    "station": {"type": "string", "required": True},
                    "analyst": {"type": "string", "required": False}}, "data")
        data = self.cli("build", "--finalize-values", self.values, expected=1)
        self.assertEqual(data["output_contract_check"]["needs_agent_mapping"], ["station"])
        self.values.write_bytes(b'{"station": "Lowland"}')
        data = self.cli("finalize", "--finalize-values", self.values)
        self.assertEqual((data["station"], data["figure_svg"], data["caption"]),
                         ("Lowland", "water.svg", "text/cap.md"))
        self.assertEqual(data["estimates"][0]["groups"], {"dry": 2, "wet": 2})
        self.assertEqual(self.cli("verify"), data)

    def test_inspect_real_sqlite_before_metadata_and_grouped_counts(self):
        self.cli("inspect")
        self.assertEqual(json.loads((self.work / "plot.starter.json").read_bytes())["plots"], [])
        with contextlib.closing(sqlite3.connect(self.raw / "roots.db")) as db:
            db.executescript("CREATE TABLE beds(treatment TEXT, variety TEXT, grams REAL);"
                             "INSERT INTO beds VALUES('A','red',1.25),('A','gold',1.56),('B','red',1.5);")
        self.cli("inspect")
        draft = json.loads((self.work / "plot.starter.json").read_bytes())["plots"][0]
        self.assertEqual(draft["feed"], {"file": "roots.db", "relation": "beds"})
        (self.raw / "case.json").write_bytes(b'{"case_id":"T7","output_contract":{"figure":"field.png"}}')
        (self.raw / "task.md").write_bytes(b"Count roots for each treatment and variety.")
        self.plan.write_bytes(b'{"plots":[{"data":{"path":"roots.db","table":"beds"},'
                              b'"kind":"count","x":"treatment","group":"variety"}]}')
        data = self.cli("build")
        self.assertEqual(data["plots"][0]["groups"], {"A / red": 1, "A / gold": 1, "B / red": 1})
