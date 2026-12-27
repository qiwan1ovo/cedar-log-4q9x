import sys
sys.dont_write_bytecode = True

import csv
import hashlib
import importlib.util
import io
import json
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path

entry = Path(__file__).resolve().parents[1] / "engine" / "trial_tools.py"
module = importlib.util.spec_from_file_location("crop_trial_tools", entry)
trial = importlib.util.module_from_spec(module)
module.loader.exec_module(trial)


def write(path, content):
    path.write_bytes(json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf8"))


def read(path):
    return json.loads(path.read_bytes())


class CropTools(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
        if self.root.exists() or self.root.is_symlink():
            raise FileExistsError(self.root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.addCleanup(self.cleanup_workspace)
        self.raw, self.work, self.out = [self.root / k for k in ("raw", "plan", "evidence")]
        self.raw.mkdir()
        self.path = self.work / "rice.json"

    def cleanup_workspace(self):
        try:
            self.assertTrue(self.root.is_dir())
        finally:
            shutil.rmtree(self.root, ignore_errors=True)

    def call(self, verb, code=0, starter=False):
        args = [verb, "--source", self.raw, "--scratch", self.work, "--publish", self.out]
        if verb != "inspect" and not starter:
            args.extend(["--plan", self.path])
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            actual = trial.main([str(arg) for arg in args])
        self.assertEqual(actual, code, stderr.getvalue())

    def field(self):
        write(self.raw / "case.json", {"case_id": "Wheat-004", "output_contract": {"allowed_files": []}})
        with (self.raw / "rice.csv").open("w", encoding="utf8", newline="") as stream:
            out = csv.writer(stream, lineterminator="\n")
            out.writerow(["plot_id", "arm", "cultivar", "stage", "alive", "rain", "pre", "post", "weight"])
            for i in range(36):
                out.writerow([f"{i:03d}", "AB"[i % 2], "ABC"[i % 3], "early" if i % 5 < 3 else "late",
                              int(i % 7 >= 3), 3 + i % 11, 28+i % 9, 28 + (i*3) % 13 + i % 2,
                              "NA" if i == 3 else 130 if i == 29 else 25 + i % 6 + i % 7])
        self.call("inspect")
        starter = read(self.work / "trial.starter.json")
        starter["column_roles"].update(plot_id="identifier", arm="factor", cultivar="factor", stage="factor",
                                        alive="factor", rain="numeric", pre="numeric", post="numeric",
                                        weight="numeric")
        return starter

    def test_empty_inventory_and_rerun(self):
        self.call("inspect")
        self.assertTrue((self.work / "trial_digest.md").exists())
        self.assertTrue(read(self.work / "trial_inventory.json")["warnings"])
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.raw.iterdir()))
        self.field()
        self.call("screen", starter=True)
        self.call("audit-only", starter=True)
        result = read(self.out / "result.json")
        self.assertTrue(all(x["exploratory"] for x in result["analyses"].values()))
        self.assertIn("Exploratory", str(result["warnings"]))

    def test_reviewed_plan_takes_precedence_and_aliases_preserve_the_starter(self):
        self.field()
        starter = self.work / "trial.starter.json"
        earlier = starter.read_bytes()
        reviewed = {"case_id": "annotated", "feed": {"file": "rice.csv", "site": "lowland"},
                    "derive": [{"column": "half", "expression": "weight / 2", "note": "dry mass"}],
                    "questions": [{"method": "describe", "name": "dry", "outcome": "half", "note": "flag leaf"}]}
        trial.core.schema_check(reviewed)
        write(self.work / "trial.plan.json", reviewed)
        for verb in ("build", "verify"):
            status = trial.main([verb, "--input", str(self.raw), "--work", str(self.work), "--output", str(self.out)])
            self.assertEqual(status, 0)
        receipt = read(self.out / "result.json")
        self.assertEqual(receipt["case_id"], "Wheat-004")
        self.assertEqual(receipt["analyses"]["dry"]["n"], 35)
        self.assertEqual(starter.read_bytes(), earlier)
        self.assertEqual(read(self.work / "trial.plan.json"), reviewed)

    def test_all_thirteen_methods_in_one_plan(self):
        plan = self.field()
        plan.update(derive={"dry_mass": "weight / 2"})
        plan["questions"] = [
            {"name": method, "method": method, "group": "arm", "outcome": "post"}
            for method in ("student_t", "welch_t", "mann_whitney")]
        plan["questions"].extend({"name": method, "method": method, "group": "cultivar", "outcome": "post"}
                                 for method in ("anova", "welch_anova", "kruskal"))
        plan["questions"].extend({"name": method, "method": method, "subject": "plot_id", "before": "pre",
                                  "after": "post"} for method in ("paired_t", "wilcoxon"))
        plan["questions"].extend({"name": method, "method": method, "outcome": "dry_mass", "predictor": "rain"}
                                 for method in ("spearman", "pearson"))
        plan["questions"].extend([
            {"name": "chi_square", "method": "chi_square", "group": "cultivar", "outcome": "stage"},
            {"name": "fisher", "method": "fisher", "group": "arm", "outcome": "alive", "event": "1"},
            {"name": "ols", "method": "ols", "outcome": "dry_mass", "predictors": ["rain", "pre"]},
            {"name": "describe", "method": "describe", "outcome": "weight"},
            {"name": "auto", "method": "auto"}])
        write(self.path, plan)
        self.call("analyze")
        self.call("audit-only")
        self.call("finalize")
        self.call("verify")
        evidence = read(self.out / "analysis_evidence.json")
        fits = evidence["analyses"]
        self.assertEqual(set(fits), trial.METHODS)
        self.assertEqual(fits["chi_square"]["df"], 2)
        self.assertGreaterEqual(fits["chi_square"]["cramers_v"], 0.)
        self.assertEqual(fits["ols"]["n"], 35)
        self.assertNotIn(5, fits["ols"]["members"])
        self.assertEqual(len(fits["ols"]["cooks_d"]), 35)
        self.assertEqual(len(fits["ols"]["hc3"]), 3)
        self.assertIn("reset2", fits["ols"])
        self.assertGreaterEqual(fits["spearman"]["holm"], fits["spearman"]["p"])
        self.assertTrue(evidence["independent_recompute"])
        self.assertEqual(len(list((self.out / "figures").glob("*.svg"))), 15)
        for name, digest in evidence["figure_sha256"].items():
            self.assertEqual(digest, hashlib.sha256((self.out / name).read_bytes()).hexdigest())
        with (self.out / "cleaned.csv").open(encoding="utf8", newline="") as stream:
            incomplete = list(csv.DictReader(stream))[3]
        self.assertEqual((incomplete["weight"], incomplete["dry_mass"]), ("", ""))
        self.assertEqual(set(p.name for p in self.out.glob("*.csv")),
                         {"raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "descriptives.csv", "posthoc.csv"})
        alerts = (self.out / "row_quality.csv").read_text(encoding="utf8")
        self.assertIn("modified_z", alerts)
        self.assertIn("tukey", alerts)
        self.assertEqual(set(evidence["quality_counts"]), {"missing", "duplicates", "mismatches", "outliers"})
        self.assertNotIn("{'", (self.out / "interpretation.md").read_text(encoding="utf8"))
        evidence["analyses"]["ols"]["coefficients"]["rain"] += 1
        write(self.out / "analysis_evidence.json", evidence)
        self.call("audit-only", 1)
        self.call("analyze")
        self.call("audit-only")
        (self.raw / "rice.csv").write_bytes(b"plot,arm\n000,A\n")
        self.call("audit-only", 1)

    def test_metadata_pragmas_are_read_only_and_restricted(self):
        database = self.raw / "field.sqlite"
        with closing(sqlite3.connect(database)) as db:
            db.executescript("CREATE TABLE grain(plot TEXT,dry_g REAL); INSERT INTO grain VALUES('001',2);")
        before = database.read_bytes()
        header, rows = trial.core.api.select_rows(database, "PRAGMA table_info('grain')")
        self.assertEqual([row[header.index("name")] for _, row in rows], ["plot", "dry_g"])
        _, rows = trial.core.api.select_rows(database, "pragma query_only;")
        self.assertEqual(rows[0][1], ["1"])
        for sql in ("PRAGMA writable_schema=on", "PRAGMA query_only=OFF", "pragma table_info(sqlite_master)",
                    "PRAGMA journal_mode", "PRAGMA table_info(grain);DROP TABLE grain"):
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                trial.core.api.select_rows(database, sql)
        self.assertEqual(database.read_bytes(), before)

    def test_wrong_role_or_anonymous_pair_not_accepted(self):
        plan = self.field()
        plan["questions"] = [{"method": "paired_t", "before": "pre", "after": "post"}]
        write(self.path, plan)
        self.call("analyze", 2)
        plan["questions"] = [{"method": "pearson", "outcome": "post", "predictor": "arm"}]
        write(self.path, plan)
        self.call("analyze", 2)
        self.assertFalse((self.out / "analysis_evidence.json").exists())

    def test_low_cardinality_numeric_measurement_is_advisory(self):
        plan = self.field()
        plan["questions"] = [{"method": "welch_t", "group": "arm", "outcome": "alive"}]
        del plan["column_roles"]["alive"]
        write(self.path, plan)
        self.call("build")
        self.call("verify")
        receipt = read(self.out / "result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertIn("integer levels", str(receipt["warnings"]))
