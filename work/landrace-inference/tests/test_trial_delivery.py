import sys
sys.dont_write_bytecode = True

import hashlib
import io
import json
import runpy
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "landrace_inference.py"


def save(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode())


def read(path):
    return json.loads(path.read_bytes())


class HarborTrial(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.gettempdir()) / f"crop_td_{secrets.token_hex(6)}"
        folder.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, folder, True)
        self.raw, self.work, self.out = [folder.resolve() / p for p in ("input", "work", "output")]
        self.raw.mkdir()
        self.plan = self.work / "trial.plan.json"
        self.values = self.work / "answers.json"
        self.public = self.out / "result.json"
        self.file = "north harvest.sqlite"
        self.table = "replicates 2026"
        with closing(sqlite3.connect(self.raw / self.file)) as db:
            db.execute('CREATE TABLE "replicates 2026" (arm TEXT, grain INTEGER)')
            db.executemany('INSERT INTO "replicates 2026" VALUES (?,?)',
                           [("rain", 2), ("rain", 4), ("rain", 3), ("drip", 5), ("drip", 6), ("drip", 4)])
            db.commit()
        (self.raw / "task.md").write_bytes(b"Report the irrigated minus rainfed plot mean grain contrast.")

    def cli(self, action, *args, success=True):
        flags = ("--input", "--work", "--output") if action != "verify" else ("--source", "--scratch", "--publish")
        argv = [ENGINE, action, flags[0], self.raw, flags[1], self.work, flags[2], self.out, *args]
        messages = io.StringIO()
        with patch.object(sys, "argv", list(map(str, argv))), redirect_stderr(messages), self.assertRaises(SystemExit) as stop:
            runpy.run_path(str(ENGINE), run_name="__main__")
        self.assertEqual(stop.exception.code == 0, success, (argv, messages.getvalue()))

    def prepare(self, contract, alias):
        save(self.raw / "case.json", {"case_id": "north-026", "output_contract": contract})
        self.cli("inspect")
        starter = read(self.work / "trial.starter.json")
        self.assertEqual(starter["feed"], {"file": self.file, "table": self.table})
        self.assertEqual(set(starter["column_roles"]), {"grain", "arm"})
        save(self.plan, {alias: self.file, "table": self.table, "description": "6 independent plots",
                         "case_id": "planner note", "comments": ["compare arms"],
                         "questions": [{"name": "contrast", "method": "welch_t", "x": "arm", "y": "grain",
                                        "levels": ["drip", "rain"], "notes": "unpooled"}]})

    def completed(self):
        data = read(self.public)
        self.assertEqual(data["case_id"], "north-026")
        self.assertEqual(data["status"], "completed", data.get("output_contract_check"))
        self.assertIs(data["contract_valid"], True)
        self.assertEqual(data["output_contract_check"]["needs_agent_mapping"], [])
        for path, expected in data["artifacts"].items():
            self.assertEqual(hashlib.sha256((self.out / path).read_bytes()).hexdigest(), expected)
        return data

    def test_schema_and_repeat_after_edit(self):
        self.prepare({"type": "object", "required": ["results", "report", "status", "estimates", "figure_svg"],
                      "properties": {"status": {"const": "completed"}, "results": {"type": "object"},
                                     "report": {"type": "string", "const": "brief/north.md"},
                                     "estimates": {"type": "string"}, "figure_svg": {"type": "string"},
                                     "optional_note": {"type": "string"}}}, "source")
        self.cli("build", "--finalize-values", self.values)
        data = self.completed()
        self.assertEqual(data["results"]["contrast"]["difference"], 2)
        self.assertTrue(data["warnings"])
        self.assertEqual(read(self.out / data["estimates"]), data["results"])
        self.assertIn("Mean difference = 2", (self.out / "brief/north.md").read_text(encoding="utf8"))
        self.assertEqual(data["figure_svg"], "figures/trial_01.svg")
        self.cli("verify")
        plan = read(self.plan)
        plan["questions"][0]["levels"].reverse()
        save(self.plan, plan)
        self.cli("verify", success=False)
        self.cli("build")
        self.assertEqual(self.completed()["results"]["contrast"]["difference"], -2)
        self.cli("verify")
        (self.out / "brief/north.md").write_bytes(b"changed")
        self.cli("finalize", success=False)
        self.cli("verify", success=False)

    def test_flat_names_allowlist_and_run(self):
        files = {"summary_json": "archive/findings.json", "report_md": "report/summary.md",
                 "caption_md": "report/legend.md", "figure": "report/contrast.svg"}
        self.prepare(dict(files, allowed_files=["result.json", *files.values()]), "file")
        self.cli("run", "--plan", self.plan)
        data = self.completed()
        self.assertEqual(set(data["artifacts"]), set(files.values()))
        for key, target in files.items():
            self.assertEqual(data[key], target)
        self.assertEqual(read(self.out / files["summary_json"])["contrast"]["n"], 6)
        self.cli("verify", "--plan", self.plan)

    def test_descriptors_and_overlay(self):
        self.prepare({"results": {"type": "file", "required": True, "value": "north.json"},
                      "report_md": {"type": "string", "required": True, "value": "north.md"},
                      "site": {"type": "integer", "required": True},
                      "other": {"type": "string", "required": False}}, "data")
        self.cli("build", "--finalize-values", self.values, success=False)
        partial = read(self.public)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["output_contract_check"]["needs_agent_mapping"], ["site"])
        save(self.values, {"site": "7"})
        self.cli("finalize", "--finalize-values", self.values, success=False)
        save(self.values, {"site": 7})
        self.cli("finalize", "--finalize-values", self.values)
        self.assertEqual(self.completed()["site"], 7)
        self.cli("verify")
        self.assertEqual(self.completed()["report_md"], "north.md")
        self.assertEqual(read(self.out / "north.json")["contrast"]["n"], 6)

    def test_unavailable_sources_and_path_escape(self):
        self.prepare({"results": "../outside.json"}, "file")
        self.cli("build", success=False)
        self.assertFalse((self.out.parent / "outside.json").exists())
        save(self.raw / "case.json", {"case_id": "north-026"})
        save(self.plan, {"source": "does-not-exist.csv", "method": "describe", "y": "grain"})
        self.cli("run", success=False)
        self.assertFalse(self.public.exists())

    def test_file_only_contract_and_remembered_work_plan(self):
        self.prepare({"required_files": ["evidence/results.json", "field/report.md"]}, "source")
        approved = self.work / "approved.json"
        self.plan.rename(approved)
        self.cli("build", "--plan", approved)
        self.cli("verify")
        data = self.completed()
        self.assertEqual(read(self.out / "evidence/results.json"), data["analyses"])
        self.assertIn("field/report.md", data["artifacts"])
        approved.unlink()
        self.cli("verify", success=False)

    def test_direct_detailed_spec_and_source_drift(self):
        self.prepare({"required": ["estimates", "results", "status"], "properties": {
            "estimates": {"type": "object"}, "results": {"type": "array"}, "status": {"const": "completed"}}},
                     "data")
        self.plan.unlink()
        approved = self.work / "stat_spec.json"
        spec = {"file": self.file, "table": self.table, "notes": "before harvest",
                "columns": {"arm": {"role": "factor"}, "grain": {"role": "numeric"}},
                "questions": [{"kind": "groups", "tag": "grain", "primary": "welch", "factor": "arm",
                               "outcome": "grain", "levels": ["drip", "rain"], "estimand": "Mean contrast"}]}
        save(approved, spec)
        self.cli("build")
        self.assertEqual(self.completed()["estimates"]["grain"]["n"], 6)
        spec["questions"][0]["levels"].reverse()
        save(approved, spec)
        self.cli("build")
        self.assertEqual(self.completed()["results"][0]["levels"], ["rain", "drip"])
        (self.raw / "task.md").write_bytes(b"A new question.")
        self.cli("run", "--spec", approved, success=False)
