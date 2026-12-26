import sys
sys.dont_write_bytecode = True

import csv
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "furrow_cells.py"


def save(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode("utf8"))


def rows(path):
    with path.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


class TrialDeliverables(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.raw, self.work, self.out = (root / name for name in ("source", "work", "output"))
        self.raw.mkdir()
        self.work.mkdir()
        self.plan = self.work / "plan.json"
        (self.raw / "plots.csv").write_bytes(
            b"plot,nitrogen,date\n001,1250,03/04/24\n001,1250,03/04/24\n002,ND,2024-04-01\n"
            b"003,bad,2024-04-01\n004,2,2024-04-01\n004,4,2024-04-01\n")
        (self.raw / "task.md").write_bytes(b"Check wheat leaf nitrogen against the spring field book.")
        save(self.plan, {"file": "plots.csv", "keys": ["plot"], "measurements": {
            "nitrogen": {"from_unit": "mg/kg", "to_unit": "g/kg"}}})

    def request(self, contract):
        save(self.raw / "case.json", {"case_id": "WHEAT-027", "output_contract": contract})

    def invoke(self, verb="build", *flags, ok=True):
        args = [sys.executable, "-B", ENTRY, verb, "--input", self.raw, "--work", self.work,
                "--output", self.out, "--plan", self.plan, *flags]
        outcome = subprocess.run(args, capture_output=True, timeout=60)
        self.assertEqual(outcome.returncode == 0, ok, (outcome.stdout, outcome.stderr))
        receipt = self.out / "result.json"
        result = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        if ok:
            self.assertEqual(result["status"], "completed", result)
            self.assertIs(result["contract_valid"], True, result)
            self.assertIs(result["all_present"], True, result)
        return result

    def test_flat_paths_and_distinct_json_ledgers(self):
        contract = {
            "cleaned_csv": "/app/output/plots/leaf.csv", "cell_audit": "audit/measurements.csv",
            "row_lineage_csv": "audit/samples.csv", "summary": "harvest.json", "report_md": "field.md",
            "duplicates": "audit/matched.csv", "duplicates_json": "audit/matched.json",
            "conflicts_csv": "audit/disputes.csv", "missing": "audit/gaps.csv", "outliers_csv": "tails.csv",
            "quarantine": "review.json", "invalid_numeric_csv": "numeric-fault.csv"}
        self.request(contract)
        result = self.invoke("run")
        for key, value in contract.items():
            self.assertEqual(result[key], value)
            path = value.removeprefix("/app/output/")
            self.assertIn(path, result["artifacts"])
            self.assertTrue((self.out / path).stat().st_size)
        self.assertEqual(rows(self.out / "plots/leaf.csv")[0]["nitrogen"], "1.25")
        self.assertEqual(json.loads((self.out / "audit/matched.json").read_bytes()),
                         rows(self.out / "audit/matched.csv"))
        self.assertEqual(json.loads((self.out / "review.json").read_bytes()),
                         rows(self.out / "audit/disputes.csv"))
        self.assertEqual(json.loads((self.out / "harvest.json").read_bytes())["input_rows"], 6)
        self.assertEqual(len(rows(self.out / "audit/measurements.csv")), 18)
        self.assertEqual(len(rows(self.out / "audit/samples.csv")), 6)
        self.assertEqual(result["output_contract_check"]["needs_agent_mapping"], [])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["issues"], [])

    def test_nested_paths_with_allowlist_and_omitted_optional_artifact(self):
        self.request({
            "clean_csv": {"required": True, "type": "csv", "value": "苗期.csv"},
            "summary_json": {"required": True, "type": "json", "value": "notes.json"},
            "quarantine_json": {"required": True, "type": "string", "value": "disputes.json"},
            "report": {"required": False, "type": "file", "value": "unrequested.md"},
            "allowed_files": ["result.json", "苗期.csv", "notes.json", "disputes.json"]})
        result = self.invoke("build", "--finalize-values", self.work / "not-needed.json")
        self.assertEqual(set(result["artifacts"]), {"苗期.csv", "notes.json", "disputes.json"})
        self.assertEqual({p.name for p in self.out.iterdir()}, set(result["artifacts"]) | {"result.json"})
        self.assertEqual(result["clean_csv"], "苗期.csv")
        self.assertEqual(len(json.loads((self.out / "disputes.json").read_bytes())), 2)
        self.assertEqual(self.invoke("verify"), result)

    def test_closed_schema_defaults_and_const(self):
        props = {"status": {"type": "string"}, "all_present": {"const": True},
                 "contract_valid": {"const": True}, "cleaned_table": {"const": "grain.csv"},
                 "ledger_csv": {"type": "string", "default": "review/ledger.csv"},
                 "summary": {"type": "object", "required": ["retained"]}}
        for key in ("data_csv", "cleaned", "cell_audit_csv", "row_lineage", "report", "summary_csv",
                    "outliers", "conflicts", "missing_csv", "duplicates_csv", "duplicates_json"):
            props[key] = {"type": "string"}
        self.request({"type": "object", "additionalProperties": False, "properties": props,
                      "required": list(props)})
        result = self.invoke()
        self.assertEqual(set(result), set(props))
        self.assertEqual(result["cleaned_table"], "grain.csv")
        self.assertEqual(result["ledger_csv"], "review/ledger.csv")
        self.assertEqual(result["summary"]["retained"], 3)
        for name, value in result.items():
            if name not in {"status", "all_present", "contract_valid", "summary"}:
                self.assertTrue((self.out / value).is_file(), value)
        self.assertEqual(rows(self.out / result["summary_csv"])[0]["input_rows"], "6")
        self.assertEqual(self.invoke("verify"), result)

    def test_named_files_keep_the_original_summary_grain(self):
        (self.raw / "plots.csv").write_bytes(b"plot,n,mean\n001,24,1.2\n002,30,1.6\n")
        save(self.plan, {"dataset": "plots.csv", "mode": "aggregate", "measures": {"mean": {}}})
        self.request({"deliverables": {"summary_csv": {"path": "trial/means.csv"},
                                       "report_md": "trial/notes.md"}})
        self.invoke()
        self.assertEqual(rows(self.out / "trial/means.csv"), rows(self.raw / "plots.csv"))
        self.assertEqual((self.out / "trial/notes.md").read_bytes(), (self.out / "report.md").read_bytes())

    def test_missing_semantic_answer_can_be_supplied_later(self):
        self.request({"required": ["cleaned_csv", "station"], "properties": {
            "cleaned_csv": {"type": "string"}, "station": {"type": "string"}}})
        result = self.invoke("build", "--finalize-values", self.work / "absent.json", ok=False)
        self.assertEqual(result["output_contract_check"]["needs_agent_mapping"], ["station"])
        values = self.work / "answers.json"
        save(values, {"station": "North nursery"})
        result = self.invoke("finalize", "--finalize-values", values)
        self.assertEqual(result["station"], "North nursery")

    def test_unsafe_or_colliding_aliases_do_not_publish(self):
        for contract in ({"clean_csv": "../escape.csv"}, {"cleaned": "result.json"},
                         {"row_lineage": "same.csv", "cell_audit": "same.csv"}):
            with self.subTest(contract=contract):
                self.request(contract)
                self.invoke(ok=False)
                self.assertFalse((self.out.parent / "escape.csv").exists())
                self.assertFalse((self.out / "same.csv").exists())
