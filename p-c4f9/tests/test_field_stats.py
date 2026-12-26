import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import contextlib
import io
import os
import runpy
from unittest.mock import patch

import csv
import json
import math
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "landrace_inference.py"
SPAD = ((30, 31, 32, 33, 34), (34, 37, 38, 39, 42), (28, 32, 36, 40, 49))
READINGS = [(str(level), str(value)) for level, group in enumerate(SPAD, 1) for value in group]
GROUPS = {"tag": "spad", "kind": "groups", "outcome": "SPAD", "factor": "cultivar_code",
          "levels": ["1", "2", "3"], "primary": "welch",
          "estimand": "Mean SPAD difference among rice cultivars at tillering"}
REGRESSION = {"tag": "growth", "kind": "regression", "outcome": "yield",
              "predictors": ["SPAD", "nitrate"], "primary": "hc3",
              "estimand": "Adjusted yield slope per SPAD unit at fixed soil nitrate"}
PLOTS = [(31, 12, 3.08), (38, 10, 3.29), (29, 16, 3.21), (43, 17, 4.35),
         (36, 24, 4.12), (34, 26, 4.05), (33, 17, 3.27), (38, 19, 3.78),
         (41, 22, 4.22), (28, 23, 3.81), (35, 9, 3.29), (48, 38, 7.82),
         (40, 18, 3.97), (32, 26, 4.03), (43, 12, 3.84), (31, 26, 3.89)]


def encode(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def decode(path):
    return json.loads(path.read_bytes())


def run_engine(entry, step, raw, work, out):
    """Run the real CLI with fresh script globals, sharing only cached library imports."""
    args = [str(entry), step, "--source", str(raw), "--scratch", str(work), "--publish", str(out)]
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", args), patch.dict(os.environ), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            runpy.run_path(str(entry), run_name="__main__")
        except SystemExit as stop:
            return subprocess.CompletedProcess(args, stop.code, stdout.getvalue(), stderr.getvalue())
    raise AssertionError("The engine did not report a CLI exit status")


class FieldInference(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        space = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [space / name for name in ("trial", "plan", "paper")]
        self.raw.mkdir()
        self.lock = self.work / "stat_spec.json"
        self.result = self.out / "result.json"
        self.estimates = self.out / "estimates.json"
        self.prose = self.out / "interpretation.md"
        self.case = {"case_id": "田间-008", "output_contract": {
            "required_files": ["estimates.json", "interpretation.md"]}}
        encode(self.raw / "case.json", self.case)
        (self.raw / "task.md").write_bytes(
            "Analyse independent wheat or rice plots, one plant per plot. Report exclusions.".encode("utf-8"))

    def table(self, rows=READINGS, headers=("cultivar_code", "SPAD"), file="rice.csv"):
        path = self.raw / file
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t" if file.endswith(".tsv") else ",", lineterminator="\n")
            writer.writerow(headers)
            writer.writerows(rows)
        return path

    def call(self, stage, expected=0):
        trial = run_engine(ENGINE, stage, self.raw, self.work, self.out)
        result = decode(self.result) if self.result.is_file() else {}
        self.assertEqual(trial.returncode, expected, (stage, trial.stderr, result))
        self.assertEqual(result["status"], "completed" if stage == "verify" and not expected else "partial")
        return result

    def specify(self, *questions):
        spec = decode(self.lock)
        for field, description in spec["columns"].items():
            role = "factor" if field in {"cultivar_code", "water", "alive"} else "numeric"
            unit = {"SPAD": "SPAD", "yield": "t/ha", "nitrate": "mg/kg"}.get(field, "")
            description.update(role=role, confirmed=True, unit=unit)
        spec["questions"] = list(questions)
        encode(self.lock, spec)
        return spec

    def finish(self):
        self.call("build")
        self.call("verify")
        return decode(self.estimates)

    def test_help_available_without_a_case(self):
        for suffix in ([], ["init"], ["build"], ["verify"]):
            with self.subTest(args=suffix):
                proc = subprocess.run([sys.executable, "-B", ENGINE, *suffix, "--help"],
                                      capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(b"usage", proc.stdout.lower())

    def test_raw_column_confirmation_precedes_inference(self):
        self.table()
        receipt = self.call("init")
        self.assertEqual(receipt["case_id"], "田间-008")
        draft = decode(self.lock)
        self.assertEqual(draft["columns"]["cultivar_code"]["role"], "factor")
        self.assertFalse(draft["columns"]["cultivar_code"]["confirmed"])
        self.assertFalse(self.estimates.exists())
        spec = self.specify(GROUPS)
        spec["columns"]["cultivar_code"]["confirmed"] = False
        encode(self.lock, spec)
        self.call("build", 1)
        self.assertFalse(self.estimates.exists())
        self.assertFalse(self.prose.exists())

    def test_manual_roles_and_annotations_need_no_empty_responses(self):
        self.table()
        self.call("init")
        plan = {"case_id": "cross-reference", "feed": {"file": "rice.csv", "detail": "after heading"},
                "columns": {"cultivar_code": {"role": "factor", "memo": "rice"},
                            "SPAD": {"role": "numeric", "unit": "SPAD"}},
                "questions": [dict(GROUPS, review="mean contrasts across genotypes")]}
        encode(self.lock, plan)
        self.assertEqual(self.finish()["spad"]["n"], 15)
        self.assertEqual(decode(self.lock), plan)
        self.assertEqual(decode(self.result)["case_id"], self.case["case_id"])
        effective = decode(self.work / "before-inference.json")["effective"]
        self.assertEqual(effective["responses"], {})
        self.assertEqual(effective["columns"]["cultivar_code"]["unit"], "")

    def test_closed_contract_keeps_analysis_private_for_both_plan_routes(self):
        self.table()
        self.case["output_contract"] = {"type": "object", "required": ["case_id", "status"],
            "properties": {"case_id": {"type": "string"}, "status": {"type": "string"}},
            "additionalProperties": False}
        encode(self.raw / "case.json", self.case)
        for route in ("manual", "trial"):
            work, out = self.work / route, self.out / route
            def run(stage):
                return run_engine(ENGINE, stage, self.raw, work, out)
            first = run("init")
            self.assertEqual(first.returncode, 0, first.stderr)
            if route == "manual":
                encode(work / "stat_spec.json", {"feed": {"file": "rice.csv"},
                       "columns": {"cultivar_code": {"role": "factor"}, "SPAD": {"role": "numeric"}},
                       "questions": [GROUPS]})
            else:
                encode(work / "trial.plan.json", {"feed": {"file": "rice.csv"},
                       "questions": [{"method": "describe", "outcome": "SPAD"}]})
            for stage in ("build", "verify", "finalize", "verify"):
                run_result = run(stage)
                self.assertEqual(run_result.returncode, 0, (route, stage, run_result.stderr))
            receipt = out / "result.json"
            public = decode(receipt)
            self.assertEqual(public, {"case_id": self.case["case_id"], "status": "completed"})
            self.assertTrue(decode(work / "delivery_record.json")["native"]["analyses"])
            encode(receipt, dict(public, extra=True))
            self.assertNotEqual(run("verify").returncode, 0)

    def test_an_empty_analysis_plan_does_no_testing(self):
        self.table()
        self.call("init")
        self.specify()
        self.call("build", 1)
        self.assertFalse(self.estimates.exists())

    def test_prespecified_anova_and_holm_family(self):
        self.table()
        self.call("init")
        self.specify(dict(GROUPS, primary="anova"))
        data = self.finish()["spad"]
        self.assertEqual(data["n"], 15)
        self.assertEqual(data["means"], {"1": 32, "2": 38, "3": 37})
        self.assertEqual(len(data["shapiro"]), 3)
        self.assertTrue(0 <= data["levene"]["p"] <= 1)
        # The primary test is deliberately not the one with the smallest p value.
        self.assertAlmostEqual(data["anova"]["p"], 0.17279922666, places=7)
        self.assertAlmostEqual(data["welch"]["p"], 0.01776131149, places=7)
        self.assertAlmostEqual(data["kruskal"]["p"], 0.07913823545, places=7)
        self.assertEqual(data["primary"], "anova")
        pairs = sorted(data["pairwise"], key=lambda row: row["p"])
        self.assertEqual({(p["left"], p["right"]) for p in pairs}, {("1", "2"), ("1", "3"), ("2", "3")})
        previous = 0
        for remaining, pair in zip((3, 2, 1), pairs):
            previous = max(previous, min(1, remaining * pair["p"]))
            self.assertAlmostEqual(pair["holm"], previous, places=8)
            self.assertLess(pair["ci95"][0], pair["g"])
            self.assertGreater(pair["ci95"][1], pair["g"])
        first = next(p for p in pairs if (p["left"], p["right"]) == ("1", "2"))
        self.assertAlmostEqual(first["g"], -2.31, delta=.005)
        self.assertIn("SPAD", self.prose.read_text(encoding="utf-8"))

    def test_missing_and_censored_values_are_not_zero(self):
        self.table(READINGS + [("1", "ND"), ("2", "<LOD"), ("3", "-999"), ("1", "NA"),
                               ("2", "38.O"), ("", "40"), ("1", "0")], file="drought.tsv")
        self.call("init")
        self.specify(GROUPS)
        data = self.finish()["spad"]
        self.assertEqual((data["n"], len(data["excluded"])), (16, 6))
        self.assertAlmostEqual(data["means"]["1"], sum(SPAD[0]) / 6)

    def test_drought_survival_orientation_and_exact_probability(self):
        rows = [(regime, "yes" if i < count else "no")
                for regime, count in (("dry", 3), ("wet", 8)) for i in range(10)]
        self.table(rows, ("water", "alive"))
        self.call("init")
        self.specify({"tag": "survival", "kind": "binary", "outcome": "alive", "factor": "water",
                      "levels": ["dry", "wet"], "event": "yes", "primary": "fisher",
                      "estimand": "Survival risk under drought minus risk under irrigation"})
        result = self.finish()["survival"]
        self.assertEqual(result["table"], [[3, 7], [8, 2]])
        self.assertEqual(result["n"], 20)
        self.assertAlmostEqual(result["rd"], -0.5)
        self.assertAlmostEqual(result["odds_ratio"], 6 / 56)
        self.assertAlmostEqual(result["fisher"]["p"], 0.069778518695, places=9)

    def test_regression_robust_uncertainty_and_influence(self):
        self.table(PLOTS, ("SPAD", "nitrate", "yield"), "wheat.csv")
        self.call("init")
        self.specify(REGRESSION)
        data = self.finish()["growth"]
        self.assertEqual(data["n"], 16)
        for term, b, se in (("SPAD", .10208056, .04478997), ("nitrate", .10029675, .04225307)):
            self.assertAlmostEqual(data["coefficients"][term], b, places=6)
            self.assertAlmostEqual(data["hc3"][term], se, places=6)
        self.assertEqual(len(data["cooks_d"]), 16)
        self.assertAlmostEqual(max(data["cooks_d"]), 6.74144184, places=5)
        self.assertTrue(data["refit"])
        self.assertTrue(math.isfinite(data["reset2"]["p"]))
        self.assertTrue(0 <= data["reset2"]["p"] <= 1)

    def test_fishing_and_invalid_methods_are_rejected(self):
        self.table()
        self.call("init")
        self.specify(dict(GROUPS, primary="min_p"))
        self.call("build", 2)
        self.assertFalse(self.estimates.exists())

    def test_duplicate_regression_predictor_is_invalid(self):
        self.table(PLOTS, ("SPAD", "nitrate", "yield"))
        self.call("init")
        self.specify(dict(REGRESSION, predictors=["SPAD", "SPAD"]))
        self.call("build", 2)
        self.assertFalse(self.estimates.exists())

    def test_read_only_sqlite_and_exact_contract(self):
        db = self.raw / "dry #3.sqlite"
        with closing(sqlite3.connect(db)) as connection:
            connection.execute('CREATE TABLE "田间""plots" (cultivar_code INTEGER, SPAD REAL)')
            connection.executemany('INSERT INTO "田间""plots" VALUES (?, ?)', READINGS)
            connection.commit()
        self.case["case_id"] = 568
        self.case["output_contract"]["required_fields"] = ["irrigation_code"]
        encode(self.raw / "case.json", self.case)
        before = {p.name: p.read_bytes() for p in self.raw.iterdir()}
        checkpoint = self.call("init")
        self.assertIs(type(checkpoint["case_id"]), int)
        self.assertIn("irrigation_code", checkpoint)
        spec = self.specify(GROUPS)
        self.assertEqual(spec["feed"]["relation"], '田间"plots')
        spec["responses"]["irrigation_code"] = "0007"
        encode(self.lock, spec)
        self.assertEqual(self.finish()["spad"]["means"]["3"], 37)
        self.assertEqual(decode(self.result)["irrigation_code"], "0007")
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.raw.iterdir()})

    def test_changed_means_cannot_pass_reverification(self):
        self.table()
        self.call("init")
        self.specify(GROUPS)
        estimates = self.finish()
        estimates["spad"]["means"]["2"] += .25
        encode(self.estimates, estimates)
        self.call("verify", 1)

    def test_changed_interpretation_cannot_pass_reverification(self):
        self.table()
        self.call("init")
        self.specify(GROUPS)
        self.call("build")
        with self.prose.open("ab") as report:
            report.write(b"\nThe three cultivars are equivalent.\n")
        self.call("verify", 1)

    def test_rewritten_raw_readings_cannot_pass_original_plan(self):
        path = self.table()
        self.call("init")
        self.specify(GROUPS)
        self.call("build")
        original = self.estimates.read_bytes()
        path.write_bytes(path.read_bytes().replace(b"1,30\n", b"1,40\n"))
        self.call("verify", 1)
        self.assertEqual(self.estimates.read_bytes(), original)

    def test_small_groups_and_extreme_standardized_effects(self):
        self.table([("1", "1"), ("1", "2"), ("2", "3"), ("2", "4"),
                    ("3", "40.00001"), ("3", "40.00002"), ("4", "35.00001"), ("4", "35.00002")])
        self.call("init")
        self.specify(dict(GROUPS, levels=["1", "2", "3", "4"]))
        item = self.finish()["spad"]
        self.assertIsNone(item["shapiro"]["1"]["p"])
        self.assertAlmostEqual(item["pairwise"][0]["ci95"][0], -5.9810598381, places=7)
        self.assertAlmostEqual(item["pairwise"][0]["ci95"][1], .4530604183, places=7)
        far = item["pairwise"][-1]
        self.assertTrue(0 < far["ci95"][0] < far["g"] < far["ci95"][1])

    def test_plan_cannot_be_reselected_after_inference(self):
        self.table()
        self.call("init")
        self.specify(dict(GROUPS, primary="anova"))
        self.call("build")
        recorded = (self.work / "before-inference.json").read_bytes()
        self.specify(GROUPS)
        self.call("build", 1)
        self.assertEqual((self.work / "before-inference.json").read_bytes(), recorded)
        self.assertEqual(decode(self.estimates)["spad"]["primary"], "anova")

    def test_cultivar_code_cannot_be_a_numeric_predictor(self):
        self.table()
        self.call("init")
        spec = self.specify(dict(REGRESSION, predictors=["cultivar_code"], outcome="SPAD"))
        spec["columns"]["cultivar_code"].update(role="numeric", rationale="Numbers are stored in this field")
        encode(self.lock, spec)
        self.call("build", 2)
        self.assertFalse(self.estimates.exists())

    def test_confirmed_integer_measurements_warn_without_downgrading(self):
        self.table([(level, 1 + idx % 4) for idx, (level, _) in enumerate(READINGS)])
        self.call("init")
        self.specify(GROUPS)
        self.finish()
        receipt = decode(self.result)
        self.assertEqual(receipt["status"], "completed")
        self.assertIn("numeric coding for SPAD", str(receipt["warnings"]))

    def test_sentinel_variants_and_absent_key(self):
        self.table(READINGS + [("2", "-999.0"), ("2", "−999"), ("1", "-9.99E2")])
        self.call("init")
        spec = self.specify(GROUPS)
        del spec["columns"]["SPAD"]
        encode(self.lock, spec)
        self.call("build", 1)
        self.call("init")
        self.specify(GROUPS)
        item = self.finish()["spad"]
        self.assertEqual(item["n"], 15)
        self.assertEqual(len(item["excluded"]), 3)

    def test_zero_cell_odds_ratio_is_explicit(self):
        self.table([("dry", "yes")] * 4 + [("wet", "no")] * 5, ("water", "alive"))
        self.call("init")
        self.specify({"tag": "survival", "kind": "binary", "outcome": "alive", "factor": "water",
                      "levels": ["dry", "wet"], "event": "yes", "primary": "fisher",
                      "estimand": "Drought survival risk minus irrigation survival risk"})
        item = self.finish()["survival"]
        self.assertEqual(item["rd"], 1.)
        self.assertIsNone(item["odds_ratio"])
        self.assertEqual(item["odds_limit"], "infinite")
        self.assertIsNone(item["odds_ci95"][1])

    def test_utf16_raw_ledgers_and_read_only_input(self):
        self.case["output_contract"]["required_files"] += ["review/" + k + ".csv" for k in
                                                           ("missing", "duplicates", "outliers", "mismatches")]
        encode(self.raw / "case.json", self.case)
        data = READINGS + [("2", "ND"), ("9", "31"), ("3", "31.O"), ("1", "100"), ("1", "30")]
        source = self.table(data, ("品种编码", "叶绿素 (SPAD)"), "田间.tsv")
        original = source.read_text(encoding="utf-8").encode("utf-16")
        source.write_bytes(original)
        self.raw.chmod(0o555)
        source.chmod(0o444)
        try:
            self.call("init")
            plan = decode(self.lock)
            plan["columns"]["品种编码"].update(role="factor", confirmed=True)
            plan["columns"]["叶绿素 (SPAD)"].update(role="numeric", confirmed=True, unit="SPAD")
            plan["questions"] = [dict(GROUPS, outcome="叶绿素 (SPAD)", factor="品种编码")]
            encode(self.lock, plan)
            estimates = self.finish()
            self.assertEqual(source.read_bytes(), original)
        finally:
            self.raw.chmod(0o755)
            source.chmod(0o644)
        self.assertEqual(estimates["spad"]["n"], 17)
        receipt = decode(self.result)
        self.assertTrue(receipt["all_present"])
        for ledger, reason in (("missing", "missing_or_censored"), ("duplicates", "same_raw_row"),
                               ("outliers", "outside_column_iqr_fence"), ("mismatches", "outside_declared_levels")):
            published = self.out / "review" / (ledger + ".csv")
            self.assertEqual(published.read_bytes(), (self.work / receipt["raw_audit"][ledger]["scratch"]).read_bytes())
            self.assertIn(reason, published.read_text(encoding="utf-8"))
        self.assertIn("| Group | n | Mean | SD |", self.prose.read_text(encoding="utf-8"))
        changed = self.work / "audit" / "missing.csv"
        changed.write_bytes(b"record,column\n")
        self.assertIn("Raw audit drift", str(self.call("verify", 1)["issues"]))
        self.assertEqual(changed.read_bytes(), b"record,column\n")

    def test_no_site_packages_retains_counts_without_fabricating_inference(self):
        self.table()
        self.call("init")
        self.specify(GROUPS)
        proc = subprocess.run([sys.executable, "-B", "-S", ENGINE, "build", "--source", self.raw,
                               "--scratch", self.work, "--publish", self.out], capture_output=True, timeout=45)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(decode(self.result)["status"], "partial")
        self.assertIn("SciPy", decode(self.result)["uncertainty"])
        self.assertEqual(decode(self.work / "descriptive-review.json")["spad"]["groups"]["2"]["mean"], 38)
        self.assertFalse(self.estimates.is_file())
        self.assertFalse(decode(self.result)["all_present"])
        self.assertIn("No inferential test", self.prose.read_text(encoding="utf-8"))

    def test_standalone_recheck_rebuilds_group_and_holm_results(self):
        self.table()
        self.call("init")
        self.specify(GROUPS)
        self.call("build")
        cmd = [sys.executable, "-B", ENGINE.with_name("recheck_trials.py"), "--source", self.raw,
               "--scratch", self.work, "--publish", self.out]
        result = subprocess.run(cmd, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        estimates = decode(self.estimates)
        estimates["spad"]["pairwise"][0]["holm"] = .123456
        encode(self.estimates, estimates)
        failed = subprocess.run(cmd, capture_output=True, timeout=45)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn(b"Holm", failed.stderr)

    def test_constant_group_cannot_be_silently_dropped(self):
        self.table([("1", "21")] * 6 + READINGS[5:])
        self.call("init")
        self.specify(GROUPS)
        receipt = self.call("build", 2)
        self.assertIn("Zero variance in 1", receipt["uncertainty"])
        self.assertTrue(decode(self.work / "descriptive-review.json")["spad"]["groups"]["1"]["zero_variance"])
        self.assertFalse(self.estimates.exists())

    def paired_trial(self, extra=()):
        rows = [("p3", "after", 22), ("p1", "before", 12), ("p4", "before", 21),
                ("p3", "before", 19), ("p5", "before", 40), ("p1", "after", 13),
                ("p2", "before", 11), ("p4", "after", 19), ("p2", "after", 15),
                ("p6", "after", "NA"), ("p7", "after", 17), ("p7", "before", 17)]
        self.table(rows + list(extra), ("plot_id", "visit", "SPAD"))
        self.call("init")
        questions = [{"tag": method, "kind": "paired", "subject": "plot_id", "factor": "visit",
                      "levels": ["after", "before"], "outcome": "SPAD", "primary": method,
                      "estimand": "同一小区灌溉前后 SPAD 配对变化"} for method in ("paired_t", "wilcoxon")]
        spec = self.specify(*questions)
        spec["columns"]["plot_id"]["role"] = "identifier"
        spec["columns"]["visit"]["role"] = "factor"
        encode(self.lock, spec)

    def test_paired_visits_are_keyed_and_zero_differences_not_dropped_from_mean(self):
        self.paired_trial()
        results = self.finish()
        t, signed = results["paired_t"], results["wilcoxon"]
        self.assertEqual(t["n"], 5)
        self.assertEqual(t["pairs"][0], {"subject": "p1", "difference": 1., "records": [7, 3]})
        self.assertAlmostEqual(t["mean_difference"], 1.2)
        self.assertEqual([x["record"] for x in t["excluded"]], [6, 11])
        self.assertAlmostEqual(t["paired_t"]["statistic"], 1.2 / math.sqrt(5.7/5))
        self.assertEqual(signed["wilcoxon"]["nonzero_n"], 4)
        self.assertAlmostEqual(signed["p"], .375)
        self.assertEqual(decode(self.out / "members.json")["paired_t"]["pairs"], t["pairs"])

    def test_ambiguous_paired_visit_fails_closed(self):
        self.paired_trial([("p3", "before", 20)])
        self.assertIn("Repeated subject", self.call("build", 2)["uncertainty"])
        self.assertFalse(self.estimates.exists())

    def test_correlation_ties_fisher_intervals_and_holm(self):
        rows = [(13, 29), (15, 32), (17, 32), (20, 34), (27, 33), (28, 41), ("NA", 55), (32, 29)]
        self.table(rows, ("nitrogen", "SPAD"))
        self.call("init")
        questions = [{"tag": method, "kind": "correlation", "predictor": "nitrogen", "outcome": "SPAD",
                      "primary": method, "estimand": "植株氮含量和叶色关系"} for method in ("pearson", "spearman")]
        self.specify(*questions)
        results = self.finish()
        p, s = results["pearson"], results["spearman"]
        self.assertEqual(p["n"], 7)
        self.assertEqual(p["included_records"], [2, 3, 4, 5, 6, 7, 9])
        self.assertAlmostEqual(s["r"], 8.5 / math.sqrt(28 * 27))
        self.assertAlmostEqual(p["ci95"][1], math.tanh(math.atanh(p["r"]) + 1.959963985 / 2))
        lo, hi = sorted((p, s), key=lambda r: r["p"])
        self.assertAlmostEqual(lo["holm"], min(1., 2*lo["p"]))
        self.assertAlmostEqual(hi["holm"], max(lo["holm"], hi["p"]))
        self.assertIn("Fisher-z", self.prose.read_text(encoding="utf-8"))

    def test_auto_integer_levels_duplicate_refit_and_replay(self):
        self.table(READINGS + [READINGS[0]], headers=("assignment", "SPAD"))
        self.call("init")
        encode(self.lock, {"mode": "auto", "feed": {"file": "rice.csv"}})
        item = self.finish()["group_means"]
        self.assertEqual(item["primary"], "welch_anova")
        self.assertEqual(item["n"], 16)
        self.assertEqual(item["duplicate_sensitivity"]["result"]["n"], 15)
        self.assertEqual(item["duplicate_sensitivity"]["result"]["means"]["1"], 32)
        self.assertNotEqual(item["means"]["1"], 32)
        self.assertTrue(decode(self.result)["warnings"])
        self.assertIn("integer_levels", decode(self.work / "raw-columns.json")["tables"][0]["columns"]["assignment"]["alerts"])
        self.assertNotIn("{'", self.prose.read_text(encoding="utf-8"))
        self.assertTrue((self.out / "audit" / "duplicates.csv").is_file())
        replay = self.work.parent / "replay"
        argv = ["reproduce.py", "--source", str(self.raw), "--kit-home", str(ENGINE.parents[1]),
                "--scratch", str(self.work.parent / "replay-work"), "--publish", str(replay)]
        with patch.object(sys, "argv", argv):
            runpy.run_path(str(self.out / "reproduce.py"), run_name="__main__")
        self.assertEqual((replay / "estimates.json").read_bytes(), self.estimates.read_bytes())
        self.assertEqual(decode(replay / "result.json")["status"], "completed")

    def test_drop_exact_and_required_field_whitelist(self):
        self.case["output_contract"] = {"allowed_files": ["result.json", "interpretation.md"],
                                        "required_fields": ["station"], "required_files": ["interpretation.md"]}
        encode(self.raw / "case.json", self.case)
        self.table(READINGS + [READINGS[4]])
        self.call("init")
        spec = self.specify(GROUPS)
        spec.update(duplicates="drop_exact", responses={"station": "大田 007"})
        encode(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"result.json", "interpretation.md"})
        self.assertEqual(result["station"], "大田 007")
        self.assertNotIn("allowed_files", result)
        self.assertEqual(result["analyses"]["spad"]["n"], 15)
        self.assertEqual(result["analyses"]["spad"]["excluded"][0]["record"], 17)

    def test_private_receipt_with_only_report_allowed(self):
        self.case["output_contract"] = {"allowed_files": ["interpretation.md"],
                                        "required_files": ["interpretation.md"]}
        self.result = self.work / "result.json"
        encode(self.raw / "case.json", self.case)
        self.table()
        self.call("init")
        self.specify(GROUPS)
        self.call("build")
        self.assertEqual(self.call("verify")["status"], "completed")
        self.assertEqual([p.name for p in self.out.iterdir()], ["interpretation.md"])

    def test_sql_derive_rechecks_the_projection_against_the_closed_database(self):
        path = self.raw / "wheat.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE plots(arm INT, wet REAL, water REAL, season INT)")
            db.executemany("INSERT INTO plots VALUES(?,?,?,?)",
                           [(a, float(v)+2, 2., 2024) for a, v in READINGS] + [(2, 111., 1., 2023)])
            db.commit()
        original = path.read_bytes()
        self.call("init")
        spec = {"mode": "auto", "feed": {"file": path.name},
                "sql": "WITH harvest AS (SELECT * FROM plots WHERE season=2024) "
                       "SELECT arm,wet,water FROM harvest ORDER BY arm,wet",
                "derive": {"grain": "wet - water", "grain_g": "grain * 1000"},
                "questions": [dict(GROUPS, outcome="grain_g", factor="arm")]}
        encode(self.lock, spec)
        result = self.finish()["spad"]
        self.assertEqual(result["means"], {"1": 32000, "2": 38000, "3": 37000})
        self.assertEqual(path.read_bytes(), original)

    def test_invalid_derive_rejected_before_estimating(self):
        self.table()
        self.call("init")
        spec = self.specify(GROUPS)
        spec["derive"] = {"unsafe": "SPAD.__class__"}
        encode(self.lock, spec)
        self.call("build", 2)
        self.assertFalse(self.estimates.is_file())
