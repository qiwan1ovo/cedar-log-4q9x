"""Synthetic plot trials with known denominators, effect directions and replay evidence."""
import sys
sys.dont_write_bytecode = True

import csv
import importlib.util
import io
import json
import math
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "harvest_trace.py"
module = importlib.util.spec_from_file_location("workflow", ENTRY)
engine = importlib.util.module_from_spec(module)
module.loader.exec_module(engine)
auditor = engine.companion("recheck_harvest")
TABLES = [v for k, v in engine.DEFAULTS.items() if not k.endswith(("png", "svg"))] + ["result.json"]


def put(path, payload):
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    path.write_bytes(payload.encode("utf-8"))


def model_rows():
    # Balanced independent signs. b = 20a + c makes VIF = Var(b) / Var(c) = 401.
    for i in range(240):
        a, c, e = (1 if not i & flag else -1 for flag in (1, 2, 4))
        b = 20*a + c
        yield (a, b, 4 + 3*a + .1*b + e + (16 if i == 0 else 0))


class FieldWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=KIT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / "field"
        self.source.mkdir()
        self.table = self.source / "grain.csv"
        put(self.source / "task.md", "Check each endpoint against the original plot measurements.")

    def read(self, name):
        return json.loads((self.out / name).read_bytes())

    def setup_edition(self, label, study, contract=None):
        self.work, self.out = [self.base / label / sub for sub in ("work", "out")]
        self.plan = {"observations": {"file": self.table.name}, "identity": None, **study}
        put(self.source / "case.json", {"case_id": "FIELD", "study": self.plan,
            "output_contract": {"allowed_files": TABLES} if contract is None else contract})
        self.args = ["--source", str(self.source), "--scratch", str(self.work), "--publish", str(self.out)]

    def analyze(self, label, study, graphics=False):
        self.setup_edition(label, study, {} if graphics else None)
        for stage in ("init", "build", "verify"):
            err = io.StringIO()
            with patch.object(sys, "argv", [str(ENTRY), stage, *self.args]), redirect_stderr(err):
                code = engine.main()
            self.assertEqual(code, 0, (stage, err.getvalue()))
        receipt = self.read("result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue(receipt["contract_valid"])
        return self.read("contrasts.json")["tests"]

    def test_each_endpoint_uses_its_own_denominator_and_alias(self):
        put(self.table, "id,x,y\n1,1,10\n2,1,10\n3,2,13\n4,2,18\n5,3,20\n6,4,\n")
        for i, top_level in enumerate(({}, {"reading": "y"}, {"reading": None})):
            with self.subTest(reading=top_level):
                fits = self.analyze(str(i), {"identity": "id", **top_level, "tests": [
                    {"type": "Describe", "name": "grain", "outcome": "y"},
                    {"method": "describe", "name": "soil", "metric": "x"},
                    {"method": "describe", "name": "subset", "value": "x",
                     "where": {"column": "id", "op": "in", "value": ["1", "6"]}},
                    {"method": "pearson", "x": "x", "y": "y",
                     "where": {"column": "x", "op": "==", "value": 1}}]})
                self.assertEqual((fits["grain"]["n"], fits["grain"]["mean"]), (5, 14.2))
                self.assertEqual((fits["soil"]["n"], fits["soil"]["mean"]), (6, 13/6))
                self.assertEqual(fits["grain"]["original_n"], 6)
                self.assertEqual([r["id"] for r in fits["grain"]["exclusions"]], ["6"])
                self.assertEqual(fits["subset"]["members"], ["1", "6"])
                self.assertEqual(fits["pearson"]["status"], "not_estimable")
                self.assertTrue(fits["pearson"]["warning"])

    def test_isolate_unavailable_endpoint_and_keep_per_question_units(self):
        put(self.table, "x,y\n1,1\n2,2\n3,3\n")
        fits = self.analyze("isolated", {"tests": [
            {"method":"describe", "reading":"unmeasured"},
            {"method":"describe", "name":"height", "reading":"y", "unit":"cm"},
            {"method":"ols", "reading":"y", "predictors":["x","absent"]}]})
        self.assertEqual(fits["describe"]["status"], "not_estimable")
        self.assertEqual(fits["ols"]["unavailable_columns"], ["absent"])
        self.assertEqual(fits["height"]["mean"], 2)
        self.assertEqual(self.read("values.json")["height_unit"], "cm")
        self.assertIn("Unit • cm", (self.out / "findings.md").read_text("utf8"))

    def test_exact_spearman_with_and_without_ties_and_t_boundary(self):
        for count in (5, 9, 10):
            put(self.table, "x,y,tie\n" + "".join(f"{i},{i*i},{(i+1)//2}\n" for i in range(1, count+1)))
            fits = self.analyze("r" + str(count), {"tests": [
                {"method": "Spearman", "x_col": "x", "y_col": "y"},
                {"name": "tied", "type": "spearman", "x": "tie", "y": "y"},
                {"method": "Pearson", "x": "x", "y": "y"}]}, count == 5)
            main = fits["spearman"]
            self.assertEqual((main["estimate"], main["statistic"]), (1., 1.))
            for row in (main, fits["tied"]):
                self.assertEqual(row["p_method"], "exact_permutation" if count < 10 else "asymptotic_t")
            if count < 10:
                self.assertEqual(main["p"], 2 / math.factorial(count))
                self.assertEqual(fits["tied"]["p"], 2 * 2**(count//2) / math.factorial(count))
            if count == 5:
                self.assertEqual(main["p"], 0.016666666666666666)
                self.assertIn("exact_permutation", (self.out / "response.svg").read_text("utf8"))
                altered = self.read("contrasts.json")
                altered["tests"]["spearman"]["p"] = 0.
                put(self.out / "contrasts.json", altered)
                with self.assertRaises(ValueError):
                    auditor.verify(self.source, self.work, self.out)
            self.assertEqual(fits["pearson"]["primary_statistic_label"], "r")
            self.assertEqual(main["source_columns"], ["x", "y"])

    def test_join_then_quality_funnel_and_records(self):
        put(self.table, "id,y\n1,1\n2,2\n3,3\n4,4\n5,<LOQ\n6,6\n")
        put(self.source / "roster.tsv", "id\tarm\n1\tA\n2\tA\n3\tB\n4\tB\n5\tB\n")
        fit = self.analyze("linked", {"identity": "id", "roster": {"file": "roster.tsv"},
                          "reading": "y", "method": "describe", "arm": "arm"})["describe"]
        self.assertEqual((fit["original_n"], fit["n"]), (6, 4))
        flow = self.read("reconciliation.json")["funnels"]["describe"]
        self.assertEqual([(x["before_n"], x["after_n"], x["removed_records"]) for x in flow],
                         [(6, 5, [7]), (5, 4, [6])])
        self.assertEqual({row["id"] for row in self.read("exclusions.json")}, {"5", "6"})
        self.assertIn("6 → 5 → 4", (self.out / "findings.md").read_text(encoding="utf-8"))

    def test_cleaning_order_edits_flags_and_immutable_ledger(self):
        put(self.table, "x,y\n1,10\n1,10\n2,NONE\n3,30\n4,1000\n5,40\n")
        plan = {"derive": {"area": "x * 2"}, "cleaning_steps": [
            {"action": "filter", "column": "area", "op": "<=", "value": 8},
            {"type": "deduplicate", "keep": "last"},
            {"step": "impute", "columns": ["y"], "strategy": "median"},
            {"action": "winsorize", "columns": ["y"], "quantiles": [0, .75]},
            {"action": "bin", "column": "x", "thresholds": [3], "labels": ["dry", "wet"], "output": "soil"}],
            "tests": [{"method": "describe", "reading": "y", "by": "soil"}]}
        trial = self.analyze("clean", plan)["describe"]
        self.assertEqual(trial["members"], ["row:2", "row:3", "row:4", "row:5"])
        self.assertEqual(trial["groups_by_arm"]["dry"]["mean"], 20)
        evidence = self.read("reconciliation.json")
        steps = evidence["cleaning_ledger"]
        self.assertEqual([(step["before_n"], step["after_n"]) for step in steps], [(6,5), (5,4)] + [(4,4)]*3)
        self.assertEqual([r["record"] for r in self.read("exclusions.json")], [7, 2])
        self.assertEqual((steps[2]["imputed_n"], steps[2]["modified_records"]), (1, [4]))
        self.assertEqual(steps[2]["distributions"]["y"]["after"]["mean"], 267.5)
        self.assertEqual(steps[3]["changes"][0]["before"], "1000")
        self.assertEqual(float(steps[3]["changes"][0]["after"]), 272.5)
        with (self.out / "analyzed.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["imputed_y"] for r in rows], ["0", "1", "0", "0"])
        self.assertEqual([r["soil"] for r in rows], ["dry", "dry", "wet", "wet"])
        self.assertIn("5 → 4", (self.out / "findings.md").read_text("utf8"))
        steps[2]["imputed_n"] = 0
        put(self.out / "reconciliation.json", evidence)
        with self.assertRaisesRegex(ValueError, "cleaning"):
            auditor.verify(self.source, self.work, self.out)

    def test_cleaning_policies_and_filter_vocabulary(self):
        inputs = engine.inputs
        source = [(i, {"a": str(i//2), "b": v}) for i, v in enumerate(["1", "ND", "3", "99", "5"], 2)]
        for policy, expected in (("first", [2,4,6]), ("last", [3,5,6]), ("drop_all", [6])):
            rule = {"action": "deduplicate", "subset": ["a"], "keep": policy}
            cleaned, _, _ = inputs.clean(source, {"identity": None, "cleaning_steps": [rule]})
            self.assertEqual([i for i, _ in cleaned], expected)
        for strategy, value in (("constant", 0), ("mean", 27)):
            cleaned, steps, _ = inputs.clean(source, {"identity": None, "cleaning_steps": [
                {"action": "impute", "columns": ["b"], "strategy": strategy, "value": 0},
                {"action": "winsorize", "column": "b", "strategy": "iqr"}]})
            self.assertEqual(float(cleaned[1][1]["b"]), value)
            self.assertTrue(steps[1]["modified_records"])
        for op, value in (("==", 3), ("!=", 2), (">", 1), (">=", 3), ("<", 4), ("<=", 3),
                          ("in", [3, 4]), ("not_in", [1]), ("not_missing", None)):
            self.assertTrue(inputs.matches({"a":"3"}, {"column":"a", "op":op, "value":value}))
        self.assertEqual(source[1][1]["b"], "ND")

    def test_collinear_regression_robust_inference_and_figures(self):
        put(self.table, "a,b,y\n" + "".join(f"{a},{b},{y}\n" for a,b,y in model_rows()))
        fit = self.analyze("model", {"method": "ols", "predictors": ["a","b"], "reading": "y",
            "narrative": "Model fit {{ols_r_squared}}, adjusted {{ols_adj_r_squared}}, "
                         "error {{ols_rmse}}, model p {{ols_f_p}}."}, True)["ols"]
        self.assertEqual((fit["n"], fit["df"]), (240, 237))
        self.assertAlmostEqual(fit["r_squared"], .9215842530979799, places=12)
        self.assertAlmostEqual(fit["rmse"], 1.4787382008545888, places=12)
        self.assertAlmostEqual(fit["vif"]["a"], 401, places=8)
        self.assertAlmostEqual(fit["vif"]["b"], 401, places=8)
        self.assertEqual(fit["influential_ids"], ["row:1"])
        self.assertEqual(fit["refit"]["n"], 239)
        self.assertEqual(fit["reset_2"]["status"], "estimated")
        self.assertEqual(len(fit["cooks_d"]), 240)
        self.assertAlmostEqual(fit["cook_threshold"], 4/240)
        self.assertTrue(all(v > 0 for v in fit["hc3_se"].values()))
        for key in ("adj_r_squared", "r_squared", "f_statistic", "f_p_value", "rmse", "residual_shapiro_p"):
            self.assertTrue(math.isfinite(fit[key]))
        self.assertIn("reference-1-to-1", (self.out / "response.svg").read_text("utf8"))
        self.assertIn("row:1", (self.out / "diagnostics.svg").read_text("utf8"))
        self.assertIn(engine.display(fit["r_squared"]), (self.out / "findings.md").read_text("utf8"))
        edited = self.read("contrasts.json")
        edited["tests"]["ols"]["vif"]["a"] = 1
        put(self.out / "contrasts.json", edited)
        with self.assertRaisesRegex(ValueError, "VIF"):
            auditor.verify(self.source, self.work, self.out)

    def test_all_thirteen_features_long_group_labels_and_families(self):
        columns = ["f" + str(i) for i in range(13)]
        labels = ["treatment-" + str(i) + "-long-label-" * 9 for i in range(3)]
        data = [[labels[i % 3], "low" if i % 2 else "high", "south"] +
                [str(i*(j+1) + (i*i + j) % 7) for j in range(13)] for i in range(36)]
        data.append(data[0])
        put(self.table, "\n".join(",".join(r) for r in [["arm", "plot", "region"] + columns, *data]) + "\n")
        for plotted in ("exploratory", "anova"):
            tests = self.analyze(plotted, {"tests": [{"method": "exploratory"},
                {"method": "anova", "group_col": "arm", "reading": "f0"},
                {"method": "kruskal", "group": "arm", "reading": "f1"}], "plot_test": plotted}, True)
            matrix = tests["exploratory"]
            self.assertEqual(matrix["columns"], columns)
            self.assertEqual(matrix["n"], 37)
            for method in ("pearson", "spearman"):
                self.assertEqual(len(matrix[method]), 78)
                self.assertEqual([len(row) for row in matrix[method + "_matrix"]], [13]*13)
                self.assertTrue(all(p["bh"] is not None and p["holm"] is not None for p in matrix[method]))
            for mode, effect in (("anova", "eta_squared"), ("kruskal", "epsilon_squared")):
                fit = tests[mode]
                self.assertEqual(len(fit["posthoc"]), 3)
                self.assertIsNotNone(fit[effect])
                self.assertTrue(all(r["shapiro_p"] is not None for r in fit["groups"]))
                self.assertIsNotNone(fit["assumptions"]["levene_p"])
                self.assertTrue(all(r["holm"] is not None and r["bh"] is not None for r in fit["posthoc"]))
            svg = (self.out / "response.svg").read_text("utf8")
            self.assertEqual(svg.count('id="observation-'), 37)
            if plotted == "exploratory":
                self.assertIn("Feature correlations", svg)

    def test_direction_and_tiny_mean_survive_row_and_column_permutation(self):
        original = ["A,1,0.0001", "A,2,0.0002", "A,4,0.0003", "B,5,0.0007", "B,6,0.0008", "B,10,0.0009"]
        results = []
        for i, rows in enumerate((["arm,y,tiny", *original],
                                   [",".join(line.split(",")[::-1]) for line in ["arm,y,tiny", *reversed(original)]])):
            put(self.table, "\n".join(rows) + "\n")
            tests = self.analyze(str(i), {"tests": [{"method": "welch_t", "arm": "arm", "reading": "y"},
                {"method": "describe", "reading": "tiny"}]})
            comp = tests["welch_t"]
            self.assertEqual(comp["contrast_direction"], "A - B")
            self.assertIn("A - B", (self.out / "findings.md").read_text("utf8"))
            results.append((comp["groups_by_arm"], comp["difference"], comp["p"], comp["hedges_g"]))
            self.assertEqual(self.read("values.json")["describe_mean"], .0005)
            self.assertIn("Mean = 0.0005,", (self.out / "findings.md").read_text("utf8"))
        self.assertEqual(results[0], results[1])

    def test_fresh_directory_replays_complete_edition_byte_for_byte(self):
        put(self.table, "x,y\n1,1\n2,4\n3,9\n4,16\n5,25\n6,NA\n7,49\n")
        with closing(sqlite3.connect(self.source / "archive.db")) as conn:
            conn.execute("CREATE TABLE crop(y REAL)")
            conn.executemany("INSERT INTO crop VALUES(?)", [(i*i,) for i in range(1,6)])
            conn.commit()
        tests = self.analyze("issued", {"cleaning_steps": [{"action": "filter", "column": "x", "op": "<=", "value": 6}],
            "tests": [{"method":"describe", "name":"yield_x", "reading":"x"},
                      {"method":"describe", "name":"yield_y", "reading":"y"},
                      {"method":"Spearman","x_col":"x","y_col":"y"}], "plot_test": "spearman",
            "reconcile_checks":[{"file":"archive.db", "sql":"SELECT AVG(y) AS m FROM crop",
                                 "metrics":{"m":"values.yield_y_mean"}}]}, True)
        self.assertEqual((tests["yield_x"]["n"], tests["yield_y"]["n"], tests["spearman"]["p"]), (6,5,2/120))
        fresh = self.base / "empty"
        fresh.mkdir()
        process = subprocess.run([sys.executable, "-B", self.out / "reproduce.py", "--kit-home", KIT,
                                  "--source", self.source, "--scratch", fresh/"work", "--publish", fresh/"out"],
                                 cwd=fresh, capture_output=True, timeout=120)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(engine.snapshot(self.out), engine.snapshot(fresh/"out"))
        self.assertEqual(engine.snapshot(self.work / "checkpoints"), engine.snapshot(fresh / "work" / "checkpoints"))

    def test_secondary_sqlite_snapshot_guard_does_not_erase_eligible_plots(self):
        put(self.table, "y\n1\n2\n3\n")
        archive = self.source / "archive.sqlite"
        with closing(sqlite3.connect(archive)) as conn:
            conn.executescript("CREATE TABLE t (y REAL); INSERT INTO t VALUES (1), (2), (3);")
        labels, records = engine.inputs.select_rows(archive,
            "SELECT printf('%.1f', avg(y)) AS m, group_concat(iif(y>1,sign(y),0)) AS g, "
            "instr('wheat', 'a') AS i, abs(round(-2.13)) AS a FROM t")
        self.assertEqual(labels, ["m","g","i","a"])
        self.assertEqual(records[0][1], ["2.0", "0,1,1", "4", "2.0"])
        put(self.source / "archive.sqlite-wal", "pending")
        plan = {"method":"describe", "reading":"y", "sql_checks":[{"file":"archive.sqlite",
                "sql":"SELECT AVG(y) m FROM t","metrics":{"m":"values.describe_mean"},"required":False}]}
        self.assertEqual(self.analyze("advisory", plan)["describe"]["n"], 3)
        result = self.read("result.json")
        self.assertEqual(result["reconciliation_checks"][0]["status"], "error")
        self.assertIn("WAL", str(result["warnings"]))

    def test_empty_single_table_and_invalid_keyed_join_schema(self):
        with self.assertRaises(ValueError):
            engine.validate({"observations":{"file":"grain.csv"}, "roster":{"file":"other.csv"},
                             "identity":None,"reading":"y"})
        with self.assertRaises(ValueError):
            engine.validate({"observations":{"file":"grain.csv"}, "identity":None,"reading":None})
        put(self.table, "id,y\n,1\n,2\n")
        tables = engine.catalog(self.source, ["grain.csv"])
        draft = engine.propose(tables, engine.survey(tables), {}, self.source)
        self.assertIsNone(draft["identity"])

    def test_standard_library_svg_and_required_png(self):
        put(self.table, "x,y\n1,1\n2,4\n3,9\n4,16\n5,25\n")
        for mandatory in (False, True):
            self.setup_edition(str(mandatory), {"method": "spearman", "x": "x", "y": "y"},
                               {"required_files": ["figures/comparison.png"]} if mandatory else {})
            for stage in ("init", "build", "verify"):
                proc = subprocess.run([sys.executable, "-B", "-S", ENTRY, stage, *self.args],
                                      capture_output=True, timeout=45)
                if mandatory and stage != "init":
                    self.assertNotEqual(proc.returncode, 0)
                else:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
            result = self.read("result.json")
            self.assertTrue(result["warnings"])
            if mandatory:
                self.assertIn("figures/comparison.png", str(result["issues"]))
            self.assertEqual(result["status"], "partial" if mandatory else "completed")
            for filename, prefixes in (("response.svg", ["observation-"]), ("diagnostics.svg", ["order-", "quantile-"])):
                root = ET.parse(self.out / filename)
                for prefix in prefixes:
                    self.assertEqual(sum(n.get("id", "").startswith(prefix) for n in root.iter()), 5)
                self.assertIn("N = 5", "".join(root.getroot().itertext()))


if __name__ == "__main__":
    unittest.main()
