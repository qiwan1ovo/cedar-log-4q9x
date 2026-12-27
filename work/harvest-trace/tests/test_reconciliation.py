"""End-to-end field evidence tests for intake, required deliverables and SQLite gates."""
import sys
sys.dont_write_bytecode = True

import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "harvest_trace.py"
MODULE = importlib.util.spec_from_file_location("harvest_evidence", ENTRY)
engine = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(engine)
recheck = engine.companion("recheck_harvest")

PLOTS = "group,x,y\nA,1,10\nA,1,10\nB,2,13\nB,2,18\nC,3,20\nC,4,25\n"
TABLES = ["result.json", "analyzed.csv", "members.json", "values.json", "contrasts.json",
          "findings.md", "reconciliation.json", "exclusions.csv", "exclusions.json"]


class ReconciliationChecks(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=KIT)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.raw = self.base / "source"
        self.raw.mkdir()
        self.destinations("field")

    def destinations(self, edition):
        self.work = self.base / edition / "work"
        self.out = self.base / edition / "out"

    def case(self, extensions=None, contract=None, **extra):
        (self.raw / "plots.csv").write_bytes(PLOTS.encode("utf-8"))
        (self.raw / "task.md").write_bytes(b"Check harvest means against source plots and station records.")
        study = {"observations": {"file": "plots.csv"}, "roster": None, "identity": None,
                 "tests": [{"name": "harvest", "method": "describe", "reading": "y", "arm": "group"},
                           {"name": "other", "method": "describe", "reading": "x"}]}
        study.update(extensions or {})
        data = {"case_id": "0013", "study": study, **extra,
                "output_contract": {"allowed_files": TABLES} if contract is None else contract}
        (self.raw / "case.json").write_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def step(self, stage, expected=0):
        argv = [str(ENTRY), stage, "--source", str(self.raw), "--scratch", str(self.work),
                "--publish", str(self.out)]
        err = io.StringIO()
        with contextlib.redirect_stderr(err), patch.object(sys, "argv", argv):
            status = engine.main()
        self.assertEqual(status, expected, (stage, err.getvalue(), self.receipt()))
        return self.receipt()

    def receipt(self):
        path = self.out / "result.json"
        return json.loads(path.read_bytes()) if path.is_file() else {}

    def read(self, name):
        return json.loads((self.out / name).read_bytes())

    def build(self, passed=True):
        self.step("init")
        self.step("build")
        result = self.step("verify", 0 if passed else 1)
        self.assertEqual(result["status"], "completed" if passed else "partial", result)
        self.assertEqual(result["contract_valid"], passed, result)
        self.assertTrue(result["all_present"], result)
        return result

    def database(self, last=25):
        with contextlib.closing(sqlite3.connect(self.raw / "check.sqlite")) as db:
            db.execute("CREATE TABLE t(arm TEXT, y REAL)")
            db.executemany("INSERT INTO t VALUES (?,?)",
                           zip("CCBBAA", (last, 20, 18, 13, 10, 10)))
            db.commit()

    def check_sql(self, rule, passed=True, key="reconcile_checks"):
        self.case({key: [{"file": "check.sqlite", **rule}]})
        result = self.build(passed)
        audit = self.read("reconciliation.json")
        self.assertEqual(result["reconciliation_checks"], audit["reconciliation_checks"])
        self.assertEqual(result["metrics_reconciled"], passed)
        self.assertEqual(audit["metrics_reconciled"], passed)
        self.assertEqual(self.read("values.json")["harvest_mean"], 16.0)
        self.assertEqual(self.read("contrasts.json")["tests"]["other"]["n"], 6)
        return result, result["reconciliation_checks"]

    def test_empty_inventory_then_csv_tsv_and_every_sqlite_table(self):
        self.step("inspect")
        self.assertEqual(json.loads((self.work / "harvest.starter.json").read_bytes()), {})
        self.assertFalse(self.out.exists())
        self.assertEqual(list(self.raw.iterdir()), [])
        self.case()
        self.database()
        with contextlib.closing(sqlite3.connect(self.raw / "check.sqlite")) as db:
            db.execute("CREATE TABLE notes(location TEXT, comment TEXT)")
            db.commit()
        codes = ["", "NA", "N/A", "ND", "NULL", "NONE", "NAN", "<LOD", "<LOQ", ">ULOQ", "未检出",
                 "-999", "−999.00", "-9.99e2"]
        text = "site\tgrain (mg/kg)\n" + "".join(f"{i:03d}\t{v}\n" for i, v in enumerate(codes, 1))
        (self.raw / "auxiliary.tsv").write_bytes(text.encode("utf-16"))
        before = engine.snapshot(self.raw)
        self.step("inspect")
        self.assertEqual(engine.snapshot(self.raw), before)
        digest = (self.work / "harvest_digest.md").read_text(encoding="utf8")
        self.assertEqual(digest.count("| Column | Inferred type |"), 4)
        for evidence in ("plots.csv", "check.sqlite / t", "check.sqlite / notes", "auxiliary.tsv",
                         "Duplicate rows beyond the first = 1", "yes, keep as text", "mg/kg (header, confirm)",
                         f"| grain (mg/kg) | unknown | {len(codes)} | 0 |"):
            self.assertIn(evidence, digest)

    def test_unkeyed_duplicates_survive_inspect_build_and_independent_recheck(self):
        self.case()
        self.step("inspect")
        starter = (self.work / "harvest.starter.json").read_text(encoding="utf8")
        for fake in ("trial.csv", "plot_id", "cultivar_code", "SPAD"):
            self.assertNotIn(fake, starter)
        plan = json.loads(starter)
        self.assertEqual(plan["observations"]["file"], "plots.csv")
        self.assertIsNone(plan["identity"])
        self.assertEqual(plan["reading"], "y")
        result = self.build()
        self.assertEqual(result["N"], 6)
        summary = self.read("contrasts.json")["tests"]["harvest"]
        ids = [f"row:{i}" for i in range(1, 7)]
        self.assertEqual(summary["members"], ids)
        self.assertEqual((summary["n"], summary["mean"]), (6, 16.0))
        self.assertEqual(self.read("exclusions.json"), [])
        with (self.out / "analyzed.csv").open(encoding="utf-8", newline="") as records:
            self.assertEqual([r["id"] for r in csv.DictReader(records) if r["test"] == "harvest"], ids)
        recheck.verify(self.raw, self.work, self.out)
        self.destinations("autodetected")
        case = json.loads((self.raw / "case.json").read_bytes())
        del case["study"]
        (self.raw / "case.json").write_bytes(json.dumps(case).encode("utf-8"))
        self.assertEqual(self.build()["N"], 6)
        self.assertEqual(self.read("values.json")["describe_mean"], 16.0)

    def test_automatic_aliases_and_nested_paths_are_signed_and_rechecked(self):
        for i, required in enumerate((["report.md", "cleaned_table.csv"],
                                      ["analysis-report.md", "cleaned_data.csv", "metrics.json",
                                       "figures/response.svg"],
                                      ["figures/comparison.svg", "figures/comparison.png",
                                       "figures/diagnostics.svg", "figures/residuals.png"])):
            with self.subTest(files=required):
                self.destinations(f"edition-{i}")
                self.case(contract={"required_files": required})
                result = self.build()
                self.assertNotIn("outputs", json.loads((self.work / "study_spec.json").read_bytes()))
                for name in required:
                    role = engine.delivery.infer_role(name)
                    data = (self.out / name).read_bytes()
                    self.assertEqual(data, (self.out / engine.DEFAULTS[role]).read_bytes())
                    self.assertEqual(result["artifacts"][name], hashlib.sha256(data).hexdigest())
                recheck.verify(self.raw, self.work, self.out)
                (self.out / required[-1]).write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    recheck.verify(self.raw, self.work, self.out)
                self.assertIn(required[-1], str(self.step("verify", 1)["issues"]))

    def test_top_level_required_files_and_whitelist_support_multiple_copies(self):
        files = ["report.md", "appendix/analysis-report.md", "processed_data.csv",
                 "tables/cleaned.csv", "stats.json", "summary.json", "metrics.json"]
        self.case(required_files=files, contract={"allowed_files": files + ["result.json"]})
        result = self.build()
        self.assertEqual(set(result["artifacts"]), set(files))
        self.assertEqual(set(engine.snapshot(self.out)), set(files + ["result.json"]))
        for first, second in (("report.md", "appendix/analysis-report.md"),
                              ("processed_data.csv", "tables/cleaned.csv"), ("summary.json", "metrics.json")):
            self.assertEqual((self.out / first).read_bytes(), (self.out / second).read_bytes())
        recheck.verify(self.raw, self.work, self.out)
        with (self.out / "tables/cleaned.csv").open(encoding="utf-8", newline="") as stream:
            clean = csv.DictReader(stream)
            self.assertEqual(clean.fieldnames, ["group", "x", "y", "source_record"])
            self.assertEqual([r["y"] for r in clean], ["10", "10", "13", "18", "20", "25"])
        self.assertEqual(self.read("summary.json")["harvest_mean"], 16.0)
        self.assertEqual(self.read("stats.json")["tests"]["harvest"]["n"], 6)

    def test_alias_paths_reject_links_collisions_and_escapes(self):
        for path in ("../report.md", "/hidden/report.md", "a\\report.md", "C:/plot.csv",
                     "a//report.md", "report.md/../../other.md", "result.json/plot.csv", "FINDINGS.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                engine.published_names({}, self.out, [path])
        with patch.object(Path, "is_symlink", lambda path: path.name == "linked"), self.assertRaises(ValueError):
            engine.published_names({}, self.out, ["linked/cleaned.csv"])
        self.assertFalse(self.out.exists())

    def test_sql_single_aggregate_and_default_mandatory_rule(self):
        self.database()
        result, checks = self.check_sql({"sql": "SELECT AVG(y) AS m FROM t",
                                         "metrics": {"m": "values.harvest_mean"}}, key="sql_checks")
        self.assertEqual(len(checks), 1)
        row = checks[0]
        self.assertTrue(row["required"])
        self.assertEqual((row["sql_value"], row["pipeline_value"], row["difference"]), (16, 16, 0))
        self.assertEqual(row["status"], "matched")
        self.assertEqual(self.step("finalize"), result)

    def test_sql_required_mismatch_blocks_verify_and_finalize_but_preserves_statistics(self):
        self.database(last=31)
        result, checks = self.check_sql({"sql": "SELECT AVG(y) AS m FROM t",
                                         "metrics": {"m": "values.harvest_mean"}, "required": True}, False)
        row = checks[0]
        self.assertEqual((row["sql_value"], row["pipeline_value"], row["difference"]), (17, 16, 1))
        self.assertEqual(row["status"], "mismatch")
        for evidence in (result["uncertainty"], " ".join(result["issues"]),
                         (self.out / "findings.md").read_text(encoding="utf8")):
            for token in ("check.sqlite", "17.0", "16.0", "difference=1.0", "harvest_mean", "units"):
                self.assertIn(token, evidence)
        final = self.step("finalize", 1)
        self.assertFalse(final["contract_valid"])
        self.assertEqual(final["status"], "partial")
        self.assertEqual(self.read("values.json")["other_n"], 6)

    def test_sql_optional_mismatch_is_only_a_warning(self):
        self.database(last=31)
        result, checks = self.check_sql({"sql": "SELECT AVG(y) AS m FROM t",
                                         "metrics": {"m": "values.harvest_mean"}, "required": False})
        self.assertEqual(checks[0]["status"], "mismatch")
        self.assertEqual(checks[0]["difference"], 1.0)
        self.assertIn("difference=1.0", " ".join(result["warnings"]))
        self.assertEqual(result["issues"], [])

    def test_sql_group_template_detects_one_disputed_arm_and_missing_arm(self):
        self.database()
        rule = {"sql": "SELECT arm, AVG(y) AS m FROM t GROUP BY arm", "group_column": "arm",
                "metrics": {"m": "contrasts.tests.harvest.groups_by_arm.{group}.mean"}}
        _, checks = self.check_sql(rule)
        self.assertEqual({r["group"]: r["sql_value"] for r in checks}, {"A": 10, "B": 15.5, "C": 22.5})
        self.assertEqual([row["status"] for row in checks], ["matched"] * 3)
        with contextlib.closing(sqlite3.connect(self.raw / "check.sqlite")) as db:
            db.execute("UPDATE t SET y=31 WHERE y=25")
            db.commit()
        self.destinations("changed")
        _, checks = self.check_sql(rule, False)
        affected = [r for r in checks if r["status"] != "matched"]
        self.assertEqual([(r["group"], r["difference"]) for r in affected], [("C", 3.0)])
        self.destinations("omitted")
        _, checks = self.check_sql(dict(rule, sql=rule["sql"] + " HAVING arm <> 'C'"), False)
        self.assertEqual([(r["group"], r["status"]) for r in checks if r["status"] != "matched"],
                         [("C", "error")])

    def test_sql_query_failure_is_a_recorded_gate(self):
        self.database()
        result, checks = self.check_sql({"sql": "SELECT AVG(y) AS m FROM unknown_table",
                                         "metrics": {"m": "values.harvest_mean"}}, False)
        self.assertEqual(checks[0]["status"], "error")
        self.assertIn("unknown_table", result["uncertainty"])

    def test_optional_keyless_mirror_compares_multiplicities_even_when_means_agree(self):
        with contextlib.closing(sqlite3.connect(self.raw / "mirror.sqlite")) as db:
            db.execute('CREATE TABLE t("group" TEXT, x INTEGER, y REAL)')
            rows = list(csv.reader(PLOTS.splitlines()))[1:]
            db.executemany("INSERT INTO t VALUES (?,?,?)", rows * 2)
            db.commit()
        self.case({"mirrors": [{"file": "mirror.sqlite", "table": "t", "required": False}]})
        result = self.build()
        mirror = self.read("reconciliation.json")["mirrors"][0]
        self.assertEqual(mirror["means"]["y"]["difference"], 0)
        self.assertEqual(mirror["additional_rows"], 6)
        self.assertFalse(mirror["identical"])
        self.assertTrue(result["metrics_reconciled"])
        self.assertIn("mirror.sqlite", " ".join(result["warnings"]))


if __name__ == "__main__":
    unittest.main()
