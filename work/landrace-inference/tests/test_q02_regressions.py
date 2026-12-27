"""Synthetic field trials exercising the public CLI and independently computed estimates."""
import sys
sys.dont_write_bytecode = True

import csv
import io
import json
import math
import runpy
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

try:
    import numpy as np
    from scipy import stats
except ImportError as exc:
    raise unittest.SkipTest("Regression suite requires NumPy and SciPy") from exc


KIT = Path(__file__).resolve().parents[1]
CASE_ID = "麦田-Q02"
HEADER = ("Question", "Source", "Method", "Direction / Contrast", "Unit", "N (excluded)", "Estimate",
          "95% CI", "Effect Size", "Statistic", "df", "Raw p", "Adjusted p")


def save(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
                      + "\n").encode("utf8"))


def load(path):
    return json.loads(path.read_bytes())


def read_csv(path):
    with path.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


class FieldRegressions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=KIT, prefix="field_q02_")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw, self.work, self.out = (self.root / name for name in ("raw", "review", "publish"))
        self.raw.mkdir()
        self.work.mkdir()
        self.plan = self.work / "trial.plan.json"
        save(self.raw / "case.json", {"case_id": CASE_ID})
        (self.raw / "task.md").write_bytes("报告 95% 区间。".encode("utf8"))

    def cli(self, verb, *, out=None, expected=0, extra_args=(), capture=False):
        independent = verb == "recheck"
        program = "recheck_trials.py" if independent else "landrace_inference.py"
        script = KIT / "engine" / program
        argv = [script] if independent else [script, verb]
        argv.extend(["--source", self.raw, "--scratch", self.work, "--publish", out or self.out])
        if verb != "inspect" and self.plan.exists():
            argv.extend(["--plan", self.plan])
        argv.extend(extra_args)
        stdout, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", list(map(str, argv))), redirect_stderr(errors), redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(script), run_name="__main__")
        self.assertEqual(stopped.exception.code, expected, (verb, errors.getvalue(), stdout.getvalue()))
        return (stdout.getvalue(), errors.getvalue()) if capture else errors.getvalue()

    def table(self, header, rows, file="plots.csv"):
        with (self.raw / file).open("w", newline="", encoding="utf8") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)

    def build(self, questions, **plan):
        if not all("feed" in q or "source" in q for q in questions):
            plan.setdefault("feed", {"file": "plots.csv"})
        save(self.plan, {"questions": questions, **plan})
        self.cli("build")
        self.cli("verify")
        return self.results()

    def results(self):
        evidence = load(self.out / "analysis_evidence.json")
        receipt = load(self.out / "result.json")
        self.assertEqual(receipt["case_id"], CASE_ID)
        self.assertEqual(evidence["case_id"], CASE_ID)
        self.assertEqual(receipt["status"], "completed")
        self.assertIs(receipt["contract_valid"], True)
        self.assertEqual(receipt["output_contract_check"]["needs_agent_mapping"], [])
        self.assertEqual(set(receipt["analyses"]), set(evidence["analyses"]))
        for name, full in evidence["analyses"].items():
            compact = receipt["analyses"][name]
            self.assertEqual(compact["evidence_file"], "analysis_evidence.json")
            self.assertNotIn("members", compact)
            self.assertNotIn("excluded_records", compact)
            self.assertEqual(compact["excluded_count"], len(full["excluded_records"]))
            for scalar in ("method", "status", "n", "unit", "direction", "p", "difference", "r", "rd", "hedges_g"):
                if scalar in full:
                    self.assertEqual(compact.get(scalar), full[scalar])
        self.assertTrue(evidence["independent_recompute"])
        self.assertIn(CASE_ID, self.report())
        return evidence["analyses"]

    def report(self):
        return (self.out / "interpretation.md").read_text(encoding="utf8")

    def close(self, actual, expected):
        self.assertLess(abs(actual - expected), 1e-9, (actual, expected))

    def check_t(self, fit, estimate, test):
        self.close(fit["difference"], estimate)
        self.close(fit["statistic"], test.statistic)
        self.close(fit["df"], test.df)
        self.close(fit["p"], test.pvalue)
        self.assertEqual(len(fit["ci95"]), 2)
        for observed, bound in zip(fit["ci95"], test.confidence_interval(.95)):
            self.close(observed, bound)

    def dual_trial(self):
        # T01 and T02 share both readings. Their plot IDs are different.
        treatment, control = [13, 13, 14, 15, 76], [10, 11, 12, 10, 9]
        before = [10, 10, 11, 12, 9, 8, 9, 11, 12, 9]
        after = treatment + control
        rows = [[f"{'T' if i < 5 else 'C'}{i % 5 + 1:02d}", "T" if i < 5 else "C", x, y]
                for i, (x, y) in enumerate(zip(before, after))]
        self.table(["plot_id", "arm", "baseline", "harvest"], rows + [["T06", "T", 9, ""], ["C06", "C", 12, "bad"]])
        self.cli("inspect")
        fits = self.build([
            {"name": "G1", "method": "welch_t", "group": "arm", "outcome": "harvest", "levels": ["T", "C"]},
            {"name": "P1", "method": "paired_t", "subject": "plot_id", "before": "baseline", "after": "harvest"}],
            case_id="planner-note", duplicates="keep", column_roles={"plot_id": "identifier", "arm": "factor",
                                                                  "baseline": "numeric", "harvest": "numeric"})
        return fits, treatment, control, np.array(before), np.array(after)

    def test_01_independent_plots_and_within_plot_change(self):
        fits, t, c, pre, post = self.dual_trial()
        self.assertEqual(set(fits), {"G1", "P1"})
        group, paired = fits["G1"], fits["P1"]
        for fit in (group, paired):
            self.assertEqual(fit["n"], 10)
            self.assertEqual(fit["members"], list(range(2, 12)))
            self.assertEqual(fit["excluded_records"], [12, 13])
            self.assertNotIn("duplicate_sensitivity", fit)
        self.assertEqual(group["sizes"], {"T": 5, "C": 5})
        self.assertEqual(group["levels"], ["T", "C"])
        self.check_t(group, np.mean(t) - np.mean(c), stats.ttest_ind(t, c, equal_var=False))
        self.check_t(paired, np.mean(post - pre), stats.ttest_rel(post, pre))
        pooled = math.sqrt((np.var(t, ddof=1) + np.var(c, ddof=1)) / 2)
        self.close(group["cohens_d"], (np.mean(t) - np.mean(c)) / pooled)
        self.close(group["hedges_g"], math.gamma(4) / (2 * math.gamma(3.5)) * group["cohens_d"])
        lo, hi = group["hedges_g_ci95"]
        self.assertLess(lo, group["hedges_g"])
        self.assertGreater(hi, group["hedges_g"])
        self.close(paired["cohens_dz"], np.mean(post - pre) / np.std(post - pre, ddof=1))
        for name, fit in fits.items():
            sensitivity = fit["outlier_sensitivity"]
            self.assertEqual(sensitivity["n"], 9)
            if name == "G1":
                test = stats.ttest_ind(t[:-1], c, equal_var=False)
                difference = np.mean(t[:-1]) - np.mean(c)
            else:
                changes = np.delete(post - pre, 4)
                test, difference = stats.ttest_1samp(changes, 0), np.mean(changes)
            self.close(sensitivity["difference"], difference)
            self.close(sensitivity["p"], test.pvalue)
            self.assertEqual(len(sensitivity["ci95"]), 2)
            for actual, value in zip(sensitivity["ci95"], test.confidence_interval()):
                self.close(actual, value)
        counts = load(self.out / "analysis_evidence.json")["raw_quality_counts"]
        self.assertEqual((counts["missing"], counts["mismatches"], counts["duplicates"]), (1, 1, 0))
        report = self.report()
        heading = next(line for line in report.splitlines() if line.startswith("| Question"))
        self.assertEqual(tuple(cell.strip() for cell in heading.strip("|").split("|")), HEADER)
        self.assertNotIn("{'", report)
        for text in ("T minus C", "harvest minus baseline", "配对差衡量样本内变化", "不能替代独立处理组间差",
                     "未预设实际意义阈值", "统计显著性不能单独证明", "3.35", "方向", "幅度"):
            self.assertIn(text, report)
        self.assertRegex(report, "(?i)shapiro")
        self.assertRegex(report, "(?i)levene")

    def test_01b_only_exact_copies_are_removed_in_sensitivity(self):
        self.table(["plot_id", "arm", "grain"], [
            ["t1", "T", 7], ["t2", "T", 7], ["t3", "T", 10], ["t3", "T", 10],
            ["c1", "C", 4], ["c2", "C", 5], ["c3", "C", 6]])
        fit = self.build([{"name": "grain", "method": "welch_t", "group": "arm", "outcome": "grain",
                           "levels": ["T", "C"]}], duplicates="keep", column_roles={"plot_id": "identifier"})["grain"]
        self.assertEqual(fit["n"], 7)
        self.close(fit["difference"], 3.5)
        alt = fit["duplicate_sensitivity"]
        self.assertEqual(alt["n"], 6)
        self.close(alt["difference"], 3.0)
        self.close(alt["p"], stats.ttest_ind([7, 7, 10], [4, 5, 6], equal_var=False).pvalue)

    def test_01c_student_rank_contrast_and_robust_slope(self):
        x = np.arange(1., 17.)
        y = np.array([5, 7, 9, 8, 11, 12, 15, 14, 15, 18, 19, 19, 22, 24, 23, 55.])
        self.table(["arm", "dose", "yield (t/ha)"], zip("AB" * 8, x, y))
        questions = [{"name": method, "method": method, "outcome": "yield (t/ha)", "group": "arm",
                      "levels": ["B", "A"], "practical_threshold": 2.5}
                     for method in ("student_t", "mann_whitney")]
        questions.append({"name": "growth", "method": "ols", "outcome": "yield (t/ha)", "predictors": ["dose"]})
        fits = self.build(questions)
        a, b = y[1::2], y[::2]
        self.check_t(fits["student_t"], np.mean(a) - np.mean(b), stats.ttest_ind(a, b, equal_var=True))
        self.assertEqual(fits["student_t"]["unit"], "t/ha")
        self.assertEqual(fits["student_t"]["practical_threshold"], 2.5)
        self.assertIn("预设实际意义阈值为 2.5", self.report())
        self.assertIn("区间仍涵盖幅度低于阈值的效应", self.report())
        rank = fits["mann_whitney"]
        ref = stats.mannwhitneyu(a, b, alternative="two-sided")
        self.close(rank["statistic"], ref.statistic)
        self.close(rank["p"], ref.pvalue)
        self.close(rank["median_difference"], np.median(a) - np.median(b))
        self.close(rank["cliffs_delta"], np.mean(np.sign(a[:, None] - b)))
        ols = fits["growth"]
        lin = stats.linregress(x, y)
        self.close(ols["r_squared"], lin.rvalue ** 2)
        self.close(ols["adj_r_squared"], 1 - (1 - lin.rvalue ** 2) * 15 / 14)
        self.close(ols["coefficients"]["dose"], lin.slope)
        # The HC3 variance equals the sum of squared leave-one-out changes from the full coefficient.
        slopes = [stats.linregress(np.delete(x, i), np.delete(y, i)).slope for i in range(len(x))]
        se = math.sqrt(sum((s - lin.slope) ** 2 for s in slopes))
        self.close(ols["hc3"]["dose"], se)
        self.close(ols["p"]["dose"], 2 * stats.t.sf(abs(lin.slope / se), 14))
        self.assertEqual(ols["residual_df"], 14)
        self.assertIn(17, ols["refit"]["excluded_records"])
        keep = [i for i in range(len(x)) if i + 2 not in ols["refit"]["excluded_records"]]
        self.close(ols["refit"]["coefficients"]["dose"], stats.linregress(x[keep], y[keep]).slope)
        self.assertIn("HC3", self.report())
        self.assertIn("Cook", self.report())
        self.assertIn("RESET", self.report())

    def test_02_zero_changes_belong_to_the_sample_but_not_the_ranks(self):
        changes = np.array([0, 2, 4, -1, 0, 3, 5])
        self.table(["plot_id", "pre", "post"], [(i, 10 + i, 10 + i + d) for i, d in enumerate(changes)])
        fit = self.build([{"name": "W", "method": "wilcoxon", "subject": "plot_id",
                           "before": "pre", "after": "post"}])["W"]
        self.cli("audit-only")
        self.assertEqual((fit["n"], fit["nonzero_n"]), (7, 5))
        self.assertEqual(fit["members"], list(range(2, 9)))
        self.assertEqual([p["difference"] for p in fit["pairs"]], changes.tolist())
        self.close(fit["difference"], np.mean(changes))
        self.close(fit["median_difference"], np.median(changes))
        self.assertEqual(fit["descriptives"]["after minus before"]["n"], 7)
        self.close(fit["rank_biserial_r"], 13 / 15)
        test = stats.wilcoxon(changes[changes != 0], alternative="two-sided")
        self.close(fit["statistic"], test.statistic)
        self.close(fit["p"], test.pvalue)
        for actual, bound in zip(fit["ci95"], stats.ttest_1samp(changes, 0).confidence_interval()):
            self.close(actual, bound)
        self.close(load(self.out / "assumptions.json")["W"]["shapiro_differences"]["p"], stats.shapiro(changes).pvalue)
        self.assertIn("nonzero_n", self.report())
        self.assertIn("post minus pre", self.report())

    def test_02b_long_visits_drop_only_exact_duplicates(self):
        self.table(["plot_id", "visit", "spad"], [
            ["A", "pre", 12], ["A", "post", 12], ["B", "post", 13], ["B", "pre", 11], ["B", "pre", 11],
            ["C", "pre", 14], ["C", "post", 15], ["D", "pre", 13], ["D", "post", 12],
            ["E", "pre", 10], ["E", "post", 14], ["F", "pre", 12]])
        fits = self.build([{"name": method, "method": method, "subject": "plot_id", "time": "visit",
                            "outcome": "spad", "levels": ["pre", "post"]} for method in ("paired_t", "wilcoxon")],
                          duplicates="drop_exact")
        self.cli("audit-only")
        delta = [0, 2, 1, -1, 4]
        for fit in fits.values():
            self.assertEqual(fit["n"], 5)
            self.assertEqual(fit["direction"], "post minus pre")
            self.assertEqual(fit["members"], [2, 3, 4, 5, 7, 8, 9, 10, 11, 12])
            self.assertEqual(fit["excluded_records"], [6, 13])
            self.assertEqual([row["difference"] for row in fit["pairs"]], delta)
            self.assertNotIn("duplicate_sensitivity", fit)
        self.check_t(fits["paired_t"], np.mean(delta), stats.ttest_1samp(delta, 0))
        self.assertEqual(fits["wilcoxon"]["nonzero_n"], 4)
        self.close(fits["wilcoxon"]["p"], stats.wilcoxon(delta[1:]).pvalue)
        copies = [row for row in read_csv(self.out / "row_quality.csv") if row["rule"] == "exact_copy"]
        self.assertEqual([(row["record"], row["detail"]) for row in copies], [("6", "5")])

    def test_03_integer_roles_are_reviewable_and_explicit_roles_win(self):
        self.table(["cultivar", "age_days", "height"], [
            [i % 3 + 1, (1, 7, 28)[i // 3 % 3], 10 + i % 3 + i // 3 + (i % 4) / 10] for i in range(18)])
        self.cli("inspect")
        digest = (self.work / "trial_digest.md").read_text(encoding="utf8")
        for field in ("cultivar", "age_days"):
            self.assertRegex(digest, rf"(?m)^\| {field} .*integer_levels")
        self.assertRegex(digest, "(?i)编码|codes?")
        self.assertRegex(digest, "(?i)连续|continuous")
        roles = {"cultivar": "factor", "age_days": "numeric", "height": {"role": "numeric", "unit": "cm"}}
        fits = self.build([{"name": "A", "method": "anova", "group": "cultivar", "outcome": "height"},
                           {"name": "C", "method": "pearson", "predictor": "age_days", "outcome": "height"}],
                          column_roles=roles)
        effective = load(self.out / "analysis_evidence.json")["column_roles"]
        self.assertEqual((effective["cultivar"], effective["age_days"]), ("factor", "numeric"))
        self.assertEqual(fits["A"]["sizes"], {"1": 6, "2": 6, "3": 6})
        self.assertEqual((fits["C"]["n"], fits["A"]["unit"]), (18, "cm"))
        self.assertEqual(len(fits["A"]["posthoc"]), 3)
        self.assertIn("eta_squared", fits["A"])
        self.assertIn("Fisher", self.report())

    def test_04_interval_percent_is_not_a_measurement_unit(self):
        self.table(["arm", "yield"], [(a, y) for a, y in zip("AAABBB", [3, 5, 4, 8, 9, 6])])
        fit = self.build([{"name": "mass", "method": "welch_t", "group": "arm", "outcome": "yield"}])["mass"]
        self.assertEqual(fit["unit"], "unit unspecified")
        row = next(line for line in self.report().splitlines() if line.startswith("| mass |"))
        self.assertEqual(row.split("|")[5].strip(), "unit unspecified")

    def test_04b_mixed_units_block_pooling_even_with_a_declared_unit(self):
        for unit_column in ("unit", "yield_unit", "scale", None):
            with self.subTest(unit_column=unit_column):
                values = ["mg/kg", "ug/kg"] if unit_column else ["mg/m3", "ug/m3"]
                rows = [[y, values[y % 2]] if unit_column else [f"{y} {values[y % 2]}"] for y in range(1, 7)]
                self.table(["yield", unit_column] if unit_column else ["yield"], rows)
                question = {"name": "M", "method": "describe", "outcome": "yield"}
                if unit_column == "scale":
                    question["unit_column"] = unit_column
                save(self.plan, {"feed": {"file": "plots.csv"}, "questions": [question],
                                 "column_roles": {"yield": "numeric"}, "units": {"yield": values[0]}})
                errors = self.cli("build", expected=2)
                for phrase in ("检测到多种单位", *values, "统一单位"):
                    self.assertIn(phrase, errors)
                self.assertFalse((self.out / "analysis_evidence.json").exists())

    def test_05_derived_blanks_are_not_raw_missing_values(self):
        self.table(["x", "grain"], [(0, 4), ("", 3), (1, 6), (2, 3), (3, 4), (4, 5)])
        fit = self.build([{"name": "R", "method": "describe", "outcome": "ratio"}],
                         column_roles={"x": "numeric", "grain": "numeric"},
                         derive={"logged": "log(x)", "ratio": "grain / x"})["R"]
        self.assertEqual(fit["n"], 4)
        evidence = load(self.out / "analysis_evidence.json")
        self.assertEqual(evidence["raw_quality_counts"]["missing"], 1)
        self.assertEqual(evidence["derived_quality_counts"]["missing"], 4)
        records = read_csv(self.out / "row_quality.csv")
        raw = [r["column"] for r in records if r["rule"] == "missing_or_censored"]
        derived = [r["column"] for r in records if r["rule"].startswith("derived_missing")]
        self.assertEqual(raw, ["x"])
        self.assertCountEqual(derived, ["logged", "logged", "ratio", "ratio"])

    def test_05b_legacy_derived_audit_precedes_transformation(self):
        self.table(["x (mg/kg)", "mass"], [("0mg/kg", 3), ("", 5), ("1mg/kg", 3), ("2mg/kg", 6),
                                          ("3mg/kg", 7), ("4mg/kg", 9), ("5mg/kg", 6)])
        self.cli("init")
        spec = {"feed": {"file": "plots.csv"},
                "columns": {"x (mg/kg)": {"role": "numeric"}, "mass": {"role": "numeric"}},
                "derive": {"log_x": "log(col('x (mg/kg)'))"},
                "questions": [{"tag": "dose", "kind": "correlation", "predictor": "log_x", "outcome": "mass",
                               "primary": "pearson", "estimand": "Association of log concentration with grain mass"}]}
        save(self.work / "stat_spec.json", spec)
        self.cli("build")
        self.cli("verify")
        result = load(self.out / "result.json")
        self.assertEqual(result["raw_quality_counts"]["missing"], 1)
        self.assertEqual(result["raw_quality_counts"]["mismatches"], 0)
        self.assertEqual(result["derived_quality_counts"]["missing"], 2)
        self.assertEqual(load(self.out / "analysis_spec.json")["columns"]["x (mg/kg)"]["unit"], "mg/kg")
        fit = load(self.out / "estimates.json")["dose"]
        self.assertEqual(fit["n"], 5)
        self.close(fit["r"], stats.pearsonr(np.log(np.arange(1, 6)), [3, 6, 7, 9, 6]).statistic)

    def test_06_default_auto_and_screen_share_one_exploratory_holm_family(self):
        self.table(["cultivar", "grain", "height"], [
            ["ABC"[i % 3], 10 + (7 * i % 13) + (i % 3) * .6, 12 + (5 * i % 17) - (i % 3) * 1.4]
            for i in range(36)])
        for verb in ("build", "screen"):
            with self.subTest(verb=verb):
                self.cli(verb)
                self.cli("verify")
                fits = self.results()
                self.assertEqual(len(fits), 3)
                self.assertTrue(all(f["exploratory"] for f in fits.values()))
                groups = [f for f in fits.values() if f["method"] in ("anova", "welch_anova", "kruskal")]
                self.assertCountEqual([f["outcome"] for f in groups], ["grain", "height"])
                self.assertEqual(sum(f["method"] in ("pearson", "spearman") for f in fits.values()), 1)
                ordered = sorted(fits.values(), key=lambda f: f["p"])
                adjusted = np.minimum(1, np.maximum.accumulate([f["p"] for f in ordered] * np.arange(3, 0, -1)))
                for fit, expected in zip(ordered, adjusted):
                    self.assertEqual(fit["exploratory_family_size"], 3)
                    self.close(fit["exploratory_holm"], expected)
                self.assertIn("探索性筛查", self.report())
                self.assertIn("不可冒充预设验证", self.report())
                for name in ("row_quality.csv", "assumptions.json", "reproduce.py", "posthoc.csv"):
                    self.assertGreater((self.out / name).stat().st_size, 0)
                self.assertEqual(set(load(self.out / "assumptions.json")), set(fits))
                self.assertEqual(len(list((self.out / "figures").glob("*.svg"))), 3)
                self.assertEqual(len(read_csv(self.out / "posthoc.csv")), 6)

    def test_06b_two_sqlite_tables_and_primary_figure_and_caption(self):
        database = self.raw / "harvest.sqlite"
        with closing(sqlite3.connect(database)) as db:
            db.executescript("""
                CREATE TABLE leaves(arm TEXT, spad REAL);
                INSERT INTO leaves VALUES ('T',32),('T',35),('T',33),('C',30),('C',28),('C',29);
                CREATE TABLE grain(dose REAL, mass REAL);
                INSERT INTO grain VALUES (0,111),(1,9),(2,11),(3,10),(4,17),(5,18),(6,22),(7,19);
            """)
        original = database.read_bytes()
        sql = "SELECT dose, mass FROM grain WHERE dose > 0 ORDER BY dose"
        contract = {"figure_svg": "main.svg", "caption": "legend.md", "estimates_csv": "fits.csv"}
        save(self.raw / "case.json", {"case_id": CASE_ID, "output_contract": contract})
        self.cli("inspect")
        questions = [{"name": "Q1", "method": "welch_t", "table": "leaves", "group": "arm",
                      "outcome": "spad", "levels": ["T", "C"], "unit": "SPAD"},
                     {"name": "Q2", "method": "pearson", "sql": sql, "predictor": "dose", "outcome": "mass"}]
        fits = self.build(questions, feed={"file": database.name}, primary_question="Q2")
        self.assertEqual(fits["Q1"]["n"], 6)
        self.assertEqual(fits["Q1"]["unit"], "SPAD")
        self.assertEqual(fits["Q2"]["n"], 7)
        self.close(fits["Q2"]["r"], stats.pearsonr(range(1, 8), [9, 11, 10, 17, 18, 22, 19]).statistic)
        for name, target in (("Q1", "leaves"), ("Q2", sql)):
            for value in (database.name, target):
                self.assertIn(value, str(fits[name]["source"]))
                self.assertIn(value, self.report())
        self.assertEqual(database.read_bytes(), original)
        self.assertEqual((self.out / "main.svg").read_bytes(), (self.out / "figures/trial_02.svg").read_bytes())
        self.assertIn("Q2", (self.out / "main.svg").read_text(encoding="utf8"))
        self.assertIn("Q2", (self.out / "legend.md").read_text(encoding="utf8"))
        rows = {r["question"]: r for r in read_csv(self.out / "fits.csv")}
        self.assertEqual(set(rows), {"Q1", "Q2"})
        self.assertTrue({"method", "n", "estimate", "ci_low", "ci_high", "effect_size", "statistic", "df",
                         "p", "holm_p", "unit", "estimates_json"} <= rows["Q1"].keys())
        self.assertEqual(json.loads(rows["Q1"]["estimates_json"]), fits["Q1"])
        self.close(float(rows["Q1"]["estimate"]), fits["Q1"]["difference"])
        self.close(float(rows["Q2"]["ci_low"]), fits["Q2"]["ci95"][0])

    def test_06c_two_csv_sources_and_question_level_primary(self):
        self.table(["y"], [[1], [3], [5], [7]])
        self.table(["y"], [[4], [6], [7], [10], [13]], file="late.csv")
        save(self.raw / "case.json", {"case_id": CASE_ID, "output_contract": {"figure": "focus.svg",
                                                                           "caption_md": "focus.md"}})
        fits = self.build([{"name": "early", "method": "describe", "outcome": "y",
                            "feed": {"file": "plots.csv"}},
                           {"name": "late", "method": "describe", "source": "late.csv", "outcome": "y",
                            "primary": True}])
        self.assertNotIn("feed", load(self.plan))
        self.assertEqual((fits["early"]["n"], fits["late"]["n"]), (4, 5))
        self.assertIn("late.csv", str(fits["late"]["source"]))
        for path in ("focus.svg", "focus.md"):
            self.assertIn("late", (self.out / path).read_text(encoding="utf8"))

    def test_07_invalid_data_are_local_but_invalid_plans_still_fail(self):
        self.table(["plot_id", "arm", "spad", "pre", "post", "mass", "mass_unit"],
                   [[f"p{i}", "AB"[i % 2], y, i, i, 1 + i, ("mg/kg", "ug/kg")[i % 2]]
                    for i, y in enumerate((4, 9, 3, 12, 6, 7, 2, 11))])
        questions = [{"name": "Q1", "method": "welch_t", "group": "arm", "outcome": "spad"},
                     {"name": "Q2", "method": "wilcoxon", "subject": "plot_id", "before": "pre", "after": "post"},
                     {"name": "Q3", "method": "ols", "predictors": ["pre", "post"], "outcome": "spad"},
                     {"name": "Q4", "method": "describe", "outcome": "mass"}]
        fits = self.build(questions)
        self.cli("audit-only")
        self.check_t(fits["Q1"], -6., stats.ttest_ind([4, 3, 6, 2], [9, 12, 7, 11], equal_var=False))
        self.assertTrue(math.isfinite(fits["Q1"]["hedges_g"]))
        self.assertEqual(fits["Q2"]["n"], 8)
        self.assertEqual(fits["Q2"]["descriptives"]["after minus before"]["n"], 8)
        self.assertEqual(fits["Q2"]["excluded_records"], [])
        self.assertRegex(fits["Q2"]["reason"], "(?i)zero|零")
        self.assertRegex(fits["Q3"]["reason"], "(?i)rank|秩")
        self.assertIn("mg/kg", fits["Q4"]["reason"])
        self.assertIn("ug/kg", fits["Q4"]["reason"])
        self.assertFalse(fits["Q4"].get("descriptives"))
        receipt = load(self.out / "result.json")
        for key in ("Q2", "Q3", "Q4"):
            self.assertEqual(fits[key]["status"], "unavailable")
            self.assertIn(key, str(receipt["warnings"]))
            self.assertIn(key, str(receipt["uncertainty"]))
            self.assertIn(key, self.report())
        self.assertIn("Q1", self.report())
        self.assertRegex(self.report(), "(?i)unavailable|受限|不可估")
        del questions[1]["subject"]
        save(self.plan, {"feed": {"file": "plots.csv"}, "questions": questions})
        self.cli("build", expected=2)

    def test_07b_zero_variance_and_insufficient_sensitivity_are_reported_separately(self):
        self.table(["arm", "mass", "fixed"], [
            ["T", 12, 1], ["T", 130, 1], ["C", 9, 2], ["C", 10, 3], ["C", 11, 4],
            ["C", 12, 3], ["C", 13, 2], ["C", 14, 3]])
        fits = self.build([{"name": key, "method": "welch_t", "outcome": key, "group": "arm", "levels": ["T", "C"]}
                           for key in ("mass", "fixed")], practical_threshold=8)
        ref = stats.ttest_ind([12, 130], [9, 10, 11, 12, 13, 14], equal_var=False)
        self.check_t(fits["mass"], 59.5, ref)
        self.assertEqual(fits["mass"]["practical_threshold"], 8)
        self.assertIn("预设实际意义阈值为 8", self.report())
        alt = fits["mass"]["outlier_sensitivity"]
        self.assertEqual(alt["status"], "unavailable")
        self.assertEqual(alt["removed_records"], [3])
        self.assertEqual(alt["sizes"], {"T": 1, "C": 6})
        self.assertEqual(alt["n"], 7)
        self.assertIsNone(alt.get("p"))
        self.assertRegex(alt["reason"], "(?i)two|at least 2|不足")
        self.assertIn(alt["reason"], self.report())
        limited = fits["fixed"]
        self.assertEqual(limited["status"], "unavailable")
        self.assertEqual(limited["sizes"], {"T": 2, "C": 6})
        self.close(limited["descriptives"]["T"]["sd"], 0)
        self.assertRegex(limited["reason"], "(?i)zero variance|零方差")
        self.assertIn(limited["reason"], self.report())

    def test_08_single_value_edits_are_rejected_and_identified(self):
        fits, *_ = self.dual_trial()
        self.cli("audit-only")
        self.cli("recheck")
        targets = [("interpretation.md", "p"), ("result.json", "p"),
                   ("analysis_evidence.json", "p"), ("analysis_evidence.json", "ci95")]
        for index, (filename, field) in enumerate(targets):
            with self.subTest(filename=filename, field=field):
                copy = self.root / f"copy_{index}"
                shutil.copytree(self.out, copy)
                path = copy / filename
                before = path.read_bytes()
                if filename.endswith(".md"):
                    lines = before.decode("utf8").splitlines(keepends=True)
                    position = next(i for i, line in enumerate(lines) if line.startswith("| G1 |"))
                    cells = lines[position].split("|")
                    col = HEADER.index("Raw p") + 1
                    self.close(float(cells[col]), fits["G1"]["p"])
                    cells[col] = cells[col].replace(cells[col].strip(), "0.987654321")
                    lines[position] = "|".join(cells)
                    path.write_bytes("".join(lines).encode("utf8"))
                else:
                    data = load(path)
                    fit = data["analyses"]["G1"]
                    if field == "p":
                        fit["p"] = 0.987654321
                    else:
                        fit["ci95"][0] += 1.0
                    save(path, data)
                self.assertEqual(len(before.splitlines()), len(path.read_bytes().splitlines()))
                self.assertEqual(sum(a != b for a, b in zip(before.splitlines(), path.read_bytes().splitlines())), 1)
                for verb in ("verify", "audit-only"):
                    with self.subTest(verb=verb):
                        errors = self.cli(verb, out=copy, expected=1)
                        self.assertRegex(errors, r"(?i)\bp\b|p[ _-]?value" if field == "p" else r"(?i)ci95|CI.*low")
        self.cli("verify")

    def test_08b_independent_recheck_requires_report_and_original_case(self):
        self.dual_trial()
        for index, filename in enumerate(("interpretation.md", "analysis_evidence.json", "result.json")):
            with self.subTest(filename=filename):
                copy = self.root / f"independent_{index}"
                shutil.copytree(self.out, copy)
                path = copy / filename
                if filename.endswith(".md"):
                    path.unlink()
                else:
                    obj = load(path)
                    obj["case_id"] = "other-site"
                    save(path, obj)
                message = self.cli("recheck", out=copy, expected=1)
                self.assertIn("interpretation.md" if filename.endswith(".md") else "case_id", message)

    def test_06d_scoped_units_derived_columns_and_first_available_figure(self):
        self.table(["mass", "unit", "spad"], [
            ["-999 mg/kg", "mm", 28], [1, "mg/kg", 30], [2, "ug/kg", 31], [3, "mg/kg", 34]])
        self.table(["grain", "area"], [[20, 2], [30, 3], [4, 0]], file="grain.csv")
        save(self.raw / "case.json", {"case_id": CASE_ID, "output_contract": {"figure_svg": "first.svg"},
                                     "practical_threshold": 4.5})
        fits = self.build([{"name": "mixed", "method": "describe", "outcome": "mass", "unit_column": "unit"},
                           {"name": "leaf", "method": "describe", "outcome": "spad"},
                           {"name": "harvest", "source": "grain.csv", "method": "describe", "outcome": "per_area"}],
                          derive={"per_area": "grain / area"})
        self.assertEqual(fits["mixed"]["status"], "unavailable")
        self.assertNotIn("mm", fits["mixed"]["reason"])
        self.assertEqual((fits["leaf"]["n"], fits["leaf"]["unit"]), (4, "unit unspecified"))
        self.assertEqual(fits["harvest"]["practical_threshold"], 4.5)
        self.assertEqual((fits["harvest"]["n"], fits["harvest"]["mean"]), (2, 10))
        self.assertEqual((self.out / "first.svg").read_bytes(), (self.out / "figures/trial_02.svg").read_bytes())
        evidence = load(self.out / "analysis_evidence.json")
        self.assertEqual(evidence["raw_quality_counts"]["missing"], 1)
        self.assertEqual(evidence["derived_quality_counts"]["missing"], 1)
        self.cli("recheck")

    def test_08c_independent_numeric_audit_before_any_artifact_hash(self):
        self.dual_trial()
        engine = runpy.run_path(str(KIT / "engine" / "trial_tools.py"))
        evidence = load(self.out / "analysis_evidence.json")
        plan = load(self.out / "trial_plan.json")
        for keys in (("G1", "members", 0), ("G1", "statistic"), ("G1", "df"), ("G1", "ci95", 1),
                     ("G1", "hedges_g"), ("G1", "posthoc", 0, "holm"), ("P1", "cohens_dz"),
                     ("P1", "outlier_sensitivity", "difference"), ("P1", "outlier_sensitivity", "p")):
            with self.subTest(field=keys):
                altered = json.loads(json.dumps(evidence["analyses"]))
                target = altered
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] += 0.125
                with self.assertRaisesRegex(ValueError, "Independent check failed"):
                    engine["independent_check"](self.raw, plan, altered, evidence["questions"], evidence["column_roles"])

    def test_09_neutral_runtime_report_and_task_context_mounting(self):
        self.table(["specimen_id", "binder", "strength_mpa"], [
            [f"M{i:02d}", "high" if i < 6 else "low", val]
            for i, val in enumerate([42.1, 44.5, 43.0, 45.2, 41.8, 46.0, 31.2, 33.4, 30.8, 32.5, 34.1, 29.9])])
        fits = self.build(
            [{"name": "binder_effect", "method": "welch_t", "group": "binder", "outcome": "strength_mpa",
              "levels": ["high", "low"], "unit": "MPa",
              "question_text": "Does high binder content increase compressive strength?",
              "narrative": "High-binder mixes averaged over 11 MPa above low-binder mixes."}],
            title="Material Strength Statistical Report",
            study_context="Twelve independent cylinder specimens tested at standard curing age.",
            conclusions=["High binder mixes show higher mean compressive strength than low binder mixes."],
            column_roles={"specimen_id": "identifier", "binder": "factor", "strength_mpa": "numeric"},
        )
        self.assertEqual(fits["binder_effect"]["n"], 12)
        report_text = self.report()
        svg_text = (self.out / "figures/trial_01.svg").read_text(encoding="utf8")
        receipt_text = (self.out / "result.json").read_text(encoding="utf8")
        for forbidden in ("Crop trial", "小区", "植株", "田间", "农艺", "Within-plot"):
            self.assertNotIn(forbidden, report_text)
            self.assertNotIn(forbidden, svg_text)
            self.assertNotIn(forbidden, receipt_text)
        for mounted in ("# Material Strength Statistical Report", "Twelve independent cylinder specimens",
                        "Does high binder content increase compressive strength?",
                        "High-binder mixes averaged over 11 MPa above low-binder mixes.",
                        "## Conclusions"):
            self.assertIn(mounted, report_text)

    def test_10_custom_required_files_autobind_and_partial_fallback(self):
        self.table(["grp", "val"], [["A", 10], ["A", 12], ["A", 11], ["A", 13], ["B", 20], ["B", 22], ["B", 21], ["B", 23]])
        save(self.raw / "case.json", {
            "case_id": CASE_ID,
            "output_contract": {
                "required_fields": ["case_id", "status"],
                "required_files": [
                    "result.json", "analysis_report.md", "cleaned_data.csv",
                    "quality_report.json", "diagnostic_plot.png", "run_analysis.py",
                ],
            },
        })
        save(self.plan, {
            "feed": {"file": "plots.csv"},
            "questions": [{"name": "g1", "method": "welch_t", "group": "grp", "outcome": "val", "levels": ["B", "A"]}],
        })
        self.cli("build")
        self.cli("verify")
        receipt = load(self.out / "result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertIs(receipt["contract_valid"], True)
        for filename in ("analysis_report.md", "cleaned_data.csv", "quality_report.json", "diagnostic_plot.png", "run_analysis.py"):
            self.assertTrue((self.out / filename).is_file(), filename)
            self.assertGreater((self.out / filename).stat().st_size, 0)
        self.assertTrue((self.out / "diagnostic_plot.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        # Test honest partial fallback for an unknown custom required file, then finalize + verify + tamper detection.
        out2 = self.root / "publish_partial"
        work2 = self.root / "review_partial"
        work2.mkdir()
        self.work = work2
        self.plan = work2 / "trial.plan.json"
        save(self.raw / "case.json", {
            "case_id": CASE_ID,
            "output_contract": {
                "required_fields": ["case_id", "status"],
                "required_files": ["result.json", "analysis_report.md", "custom_memo.txt", "mapped_summary.md"],
            },
        })
        save(self.plan, {
            "feed": {"file": "plots.csv"},
            "file_bindings": {"mapped_summary.md": "interpretation.md"},
            "questions": [{"name": "g1", "method": "welch_t", "group": "grp", "outcome": "val", "levels": ["B", "A"]}],
        })
        out_str, err_str = self.cli("build", out=out2, expected=1, capture=True)
        partial = load(out2 / "result.json")
        self.assertEqual(partial["status"], "partial")
        self.assertIs(partial["contract_valid"], False)
        self.assertEqual(partial["output_contract_check"]["missing_files"], ["custom_memo.txt"])
        self.assertTrue((out2 / "mapped_summary.md").is_file())
        self.assertIn("custom_memo.txt", out_str)
        self.assertIn("custom_memo.txt", err_str)
        (out2 / "custom_memo.txt").write_text("Reviewed custom deliverable.\n", encoding="utf8")
        self.cli("finalize", out=out2, expected=0)
        self.cli("verify", out=out2, expected=0)
        completed = load(out2 / "result.json")
        self.assertEqual(completed["status"], "completed")
        self.assertIs(completed["contract_valid"], True)
        self.assertIn("custom_memo.txt", completed["artifacts"])
        (out2 / "custom_memo.txt").write_text("Tampered memo.\n", encoding="utf8")
        self.cli("verify", out=out2, expected=1)

    def test_11_large_ols_compact_receipt_and_non_silent_cli(self):
        ages = [1, 3, 7, 14, 28, 56, 90, 180, 365]
        rows = []
        for i in range(1030):
            x1 = 150.0 + (i * 17) % 350
            x2 = float((i * 13) % 200) if i % 3 else 0.0
            x3 = float((i * 11) % 150) if i % 2 else 0.0
            x4 = 140.0 + (i * 7) % 90
            x5 = ((i * 5) % 25) * 0.5 if i % 4 else 0.0
            x6 = 800.0 + (i * 19) % 300
            x7 = 600.0 + (i * 23) % 300
            x8 = float(ages[i % len(ages)])
            y = round(10.0 + 0.08 * x1 + 0.05 * x2 + 0.03 * x3 - 0.12 * x4 + 0.4 * x5 + 0.06 * x8 + ((i * 29) % 17 - 8) * 0.4, 3)
            if i in (10, 500, 1020):
                y += 180.0
            rows.append([x1, x2, x3, x4, x5, x6, x7, x8, y])
        cols = ["x1", "x2", "x3", "x4", "x5", "x6", "x7", "x8", "y"]
        self.table(cols, rows)
        fits = self.build(
            [{"name": "multi_ols", "method": "ols", "outcome": "y", "predictors": cols[:-1], "unit": "MPa"}],
            column_roles={c: "numeric" for c in cols},
        )
        receipt_bytes = (self.out / "result.json").stat().st_size
        self.assertLess(receipt_bytes, 32768)
        ols = fits["multi_ols"]
        self.assertEqual(ols["n"], 1030)
        self.assertEqual(len(ols["cooks_d"]), 1030)
        self.assertGreater(ols["outlier_sensitivity"]["n"], 1000)
        self.assertIn("refit", ols)
        self.cli("recheck")

        # Non-silent EXIT 1 when required_fields need agent mapping.
        out_m = self.root / "publish_missing_field"
        work_m = self.root / "review_missing_field"
        work_m.mkdir()
        self.work = work_m
        self.plan = work_m / "trial.plan.json"
        save(self.raw / "case.json", {
            "case_id": CASE_ID,
            "output_contract": {"required_fields": ["case_id", "status", "executive_summary"]},
        })
        save(self.plan, {
            "feed": {"file": "plots.csv"},
            "column_roles": {c: "numeric" for c in cols},
            "questions": [{"name": "multi_ols", "method": "ols", "outcome": "y", "predictors": cols[:-1]}],
        })
        stdout_s, stderr_s = self.cli("build", out=out_m, expected=1, capture=True)
        self.assertIn("executive_summary", stdout_s)
        self.assertIn("finalize", stdout_s)
        self.assertIn("executive_summary", stderr_s)

    def test_12_chart_types_png_export_and_matplotlib_fallback(self):
        self.table(["sid", "grp", "cat", "pre", "post", "x", "y"], [
            [f"s{i:02d}", "AB"[i % 2], "YN"[i % 3 == 0], 10 + i % 4, 12 + i % 5 + i % 2, 1.0 + i, 5.0 + 1.8 * i + (i % 3)]
            for i in range(16)])
        save(self.raw / "case.json", {"case_id": CASE_ID, "output_contract": {"required_files": ["result.json", "main_plot.png"]}})
        questions = [
            {"name": "q_grp", "method": "welch_t", "group": "grp", "outcome": "post", "levels": ["A", "B"]},
            {"name": "q_pair", "method": "paired_t", "subject": "sid", "before": "pre", "after": "post"},
            {"name": "q_corr", "method": "pearson", "predictor": "x", "outcome": "y"},
            {"name": "q_ols", "method": "ols", "outcome": "y", "predictors": ["x"]},
            {"name": "q_chi", "method": "chi_square", "group": "grp", "outcome": "cat"},
        ]
        fits = self.build(questions, column_roles={"sid": "identifier", "grp": "factor", "cat": "factor",
                                                   "pre": "numeric", "post": "numeric", "x": "numeric", "y": "numeric"})
        expected_types = {
            "q_grp": "boxplot_jitter_ci",
            "q_pair": "paired_slope_and_diff",
            "q_corr": "scatter_trend",
            "q_ols": "ols_residuals_and_cooks",
            "q_chi": "stacked_contingency",
        }
        report_text = self.report()
        for qname, ctype in expected_types.items():
            self.assertEqual(fits[qname]["chart_type"], ctype)
            self.assertTrue(fits[qname]["chart_rationale"])
            self.assertIn(ctype, report_text)
        self.assertTrue((self.out / "main_plot.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        first_svg = (self.out / "figures/trial_01.svg").read_bytes()
        self.cli("build")
        self.assertEqual((self.out / "figures/trial_01.svg").read_bytes(), first_svg)

        # Fallback pure-SVG path when matplotlib is unavailable.
        out_fb = self.root / "publish_no_mpl"
        work_fb = self.root / "review_no_mpl"
        work_fb.mkdir()
        self.work = work_fb
        self.plan = work_fb / "trial.plan.json"
        save(self.raw / "case.json", {"case_id": CASE_ID})
        save(self.plan, {"feed": {"file": "plots.csv"},
                         "column_roles": {"sid": "identifier", "grp": "factor", "cat": "factor",
                                          "pre": "numeric", "post": "numeric", "x": "numeric", "y": "numeric"},
                         "questions": questions})
        with patch.dict(sys.modules, {"matplotlib": None, "matplotlib.pyplot": None}):
            self.cli("build", out=out_fb, expected=0)
            self.cli("verify", out=out_fb, expected=0)
        self.assertIn("<svg", (out_fb / "figures/trial_01.svg").read_text(encoding="utf8"))

    def test_13_sqlite_view_functions_and_declarative_where_filter(self):
        db_path = self.raw / "lab.sqlite"
        with closing(sqlite3.connect(db_path)) as db:
            db.executescript("""
                CREATE TABLE runs(arm TEXT, age INTEGER, score REAL);
                INSERT INTO runs VALUES
                    ('A', 7, 10.0), ('A', 7, 12.0), ('A', 7, 11.0),
                    ('A', 28, 30.0), ('A', 28, 32.0), ('A', 28, 31.0), ('A', 28, 33.0),
                    ('B', 28, 20.0), ('B', 28, 22.0), ('B', 28, 21.0), ('B', 28, 23.0);
                CREATE VIEW v_day28 AS SELECT arm, age, score FROM runs WHERE age = 28;
            """)
        self.table(["arm", "age", "score"], [
            ["A", 7, 10.0], ["A", 7, 12.0], ["A", 28, 30.0], ["A", 28, 32.0], ["A", 28, 31.0], ["A", 28, 33.0],
            ["B", 7, 5.0], ["B", 28, 20.0], ["B", 28, 22.0], ["B", 28, 21.0], ["B", 28, 23.0],
        ], file="runs.csv")
        sql = "SELECT arm, iif(score >= 25, 'high', 'low') AS band, sqrt(score) AS root_score, score FROM v_day28 ORDER BY arm, score"
        fits = self.build([
            {"name": "sql_view", "method": "welch_t", "feed": {"file": "lab.sqlite", "sql": sql},
             "group": "arm", "outcome": "score", "levels": ["A", "B"]},
            {"name": "csv_where_dict", "method": "welch_t", "source": "runs.csv",
             "group": "arm", "outcome": "score", "levels": ["A", "B"], "where": {"age": 28}},
            {"name": "csv_where_list", "method": "welch_t", "source": "runs.csv",
             "group": "arm", "outcome": "score", "levels": ["A", "B"],
             "where": [{"column": "age", "op": ">=", "value": 28}, {"column": "arm", "op": "in", "value": ["A", "B"]}]},
        ], column_roles={"arm": "factor", "age": "numeric", "score": "numeric", "band": "factor", "root_score": "numeric"})
        self.cli("recheck")
        for key in ("sql_view", "csv_where_dict", "csv_where_list"):
            self.assertEqual(fits[key]["n"], 8)
            self.close(fits[key]["difference"], 10.0)
        self.assertEqual(fits["csv_where_dict"]["filter"], "age == 28")
        self.assertEqual(fits["csv_where_dict"]["filter_excluded_count"], 3)
        self.assertIn("Subset filter:", self.report())

    def test_14_method_aliases_uci_missing_and_dict_table_avoidance(self):
        self.table(["field", "meaning"], [["grp", "group label"], ["val", "reading"]], file="a_dict.csv")
        rows = []
        for i in range(24):
            g = ["none", "treated", "high"][i % 3]
            v = "?" if i == 0 else "MISSING" if i == 1 else (10.0 + (i % 3) * 5.0 + (i % 5))
            rows.append([f"id{i:02d}", g, "AB"[i % 2], "YN"[i % 4 == 0], 5.0 + i, v, 8.0 + i % 6])
        self.table(["sid", "grp3", "grp2", "evt", "x", "val", "pre"], rows, file="measurements.csv")
        stdout_s, _ = self.cli("inspect", capture=True)
        self.assertIn("measurements.csv", stdout_s)
        starter = load(self.work / "trial.starter.json")
        self.assertEqual(starter["feed"]["file"], "measurements.csv")

        fits = self.build([
            {"name": "a1", "method": "t_test", "group": "grp2", "outcome": "val", "levels": ["A", "B"]},
            {"name": "a2", "method": "mann_whitney_u", "group": "grp2", "outcome": "val", "levels": ["A", "B"]},
            {"name": "a3", "method": "oneway_anova", "group": "grp3", "outcome": "val", "levels": ["none", "treated", "high"]},
            {"name": "a4", "method": "kruskal_wallis", "group": "grp3", "outcome": "val", "levels": ["none", "treated", "high"]},
            {"name": "a5", "method": "chi2", "group": "grp3", "outcome": "evt"},
            {"name": "a6", "method": "fisher_exact", "group": "grp2", "outcome": "evt", "event": "Y"},
            {"name": "a7", "method": "linear_regression", "outcome": "val", "predictors": ["x"]},
            {"name": "a8", "method": "paired_t_test", "subject": "sid", "before": "pre", "after": "val"},
        ], feed={"file": "measurements.csv"},
           column_roles={"sid": "identifier", "grp3": "factor", "grp2": "factor", "evt": "factor",
                         "x": "numeric", "val": "numeric", "pre": "numeric"})
        self.assertEqual(fits["a1"]["method"], "welch_t")
        self.assertEqual(fits["a3"]["sizes"]["none"], 7)
        self.assertEqual(fits["a7"]["method"], "ols")
        evidence = load(self.out / "analysis_evidence.json")
        self.assertEqual(evidence["raw_quality_counts"]["missing"], 2)
        self.assertEqual(evidence["raw_quality_counts"]["mismatches"], 0)

        # Unique small integers without repeated group structure should default to numeric.
        raw_s = self.root / "raw_small"
        work_s = self.root / "work_small"
        out_s = self.root / "out_small"
        raw_s.mkdir()
        save(raw_s / "case.json", {"case_id": CASE_ID})
        (raw_s / "task.md").write_text("Analyze.", encoding="utf8")
        (raw_s / "small.csv").write_text("grp,val\nA,1\nA,2\nA,3\nB,5\nB,6\nB,7\n", encoding="utf8")
        self.raw, self.work, self.out = raw_s, work_s, out_s
        self.plan = work_s / "trial.plan.json"
        self.cli("inspect")
        st = load(work_s / "trial.starter.json")
        self.assertEqual(st["column_roles"]["val"], "numeric")
        self.cli("build")
        self.cli("verify")

    def test_15_compact_receipt_tamper_detection(self):
        self.dual_trial()
        for target_field in ("p", "ci95"):
            with self.subTest(target_field=target_field):
                copy = self.root / f"compact_tamper_{target_field}"
                shutil.copytree(self.out, copy)
                receipt = load(copy / "result.json")
                if target_field == "p":
                    receipt["analyses"]["G1"]["p"] = 0.888888
                else:
                    receipt["analyses"]["G1"]["ci95"][0] -= 5.0
                save(copy / "result.json", receipt)
                err = self.cli("verify", out=copy, expected=1)
                self.assertRegex(err, r"(?i)\bp\b|ci95|result fields changed")
