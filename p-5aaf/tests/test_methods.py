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


import argparse
import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "engine" / "harvest_trace.py"
MODULE = importlib.util.spec_from_file_location("harvest_trace", ENTRY)
engine = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(engine)
audit = engine.companion("recheck_harvest")
ESSENTIAL = ["analyzed.csv", "members.json", "exclusions.json", "contrasts.json", "values.json", "findings.md"]
RICE = ("plot_id,treatment,pre,post,infection,rain,qc\n"
        "001,A,20,22,1,3,pass\n002,A,31,35,1,4,pass\n003,A,10,10,0,7,pass\n"
        "004,B,50,NA,0,9,pass\n005,B,NA,12,1,4,pass\n006,B,14,15,0,6,pass\n"
        "007,B,33,38,0,5,fail\n008,B,17,20,2,NA,pass\n")


def dump(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


class HarvestMethods(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        box = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [box / part for part in ("raw", "scratch", "publication")]
        self.raw.mkdir()
        self.trial = self.raw / "rice.csv"
        self.trial.write_bytes(RICE.encode("utf-8"))
        (self.raw / "task.md").write_bytes("按田间小区复核水稻苗期与分蘖期读数。".encode("utf-8"))
        self.study = {"observations": {"file": "rice.csv", "table": None}, "roster": None,
                      "identity": "plot_id", "reading": "post", "quality": "qc", "arm": "treatment"}
        self.rules = {"allowed_files": ESSENTIAL}

    def step(self, stage):
        with patch.dict(os.environ):
            code = engine.run(argparse.Namespace(source=self.raw, scratch=self.work, publish=self.out, stage=stage))
        self.assertEqual(code, 0)
        return self.read("result.json")

    def read(self, name):
        folder = self.work if name == "result.json" and not (self.out / name).exists() else self.out
        return json.loads((folder / name).read_bytes())

    def start(self, **updates):
        self.study.update(updates)
        dump(self.raw / "case.json", {"case_id": "杨稻-020", "study": self.study, "output_contract": self.rules})
        self.step("init")
        self.step("build")
        finished = self.step("verify")
        self.assertEqual(finished["status"], "completed")
        return self.read("contrasts.json").get("tests", {})

    def test_complete_pairs_vs_marginals_and_plot(self):
        self.rules = {"fields": ["paired_t_n", "wilcoxon_n"]}
        results = self.start(tests=[{"method": method, "before": "pre", "after": "post"}
                                   for method in ("paired_t", "wilcoxon")], plot_test="wilcoxon")
        paired = results["paired_t"]
        self.assertEqual(paired["members"], ["001","002","003","006","008"])
        self.assertEqual((paired["n"], paired["before_n"], paired["after_n"]), (5,6,6))
        self.assertAlmostEqual(paired["mean_difference"], 2)
        self.assertAlmostEqual(paired["marginal_difference"], -28/6)
        self.assertEqual(results["wilcoxon"]["members"], ["001","002","006","008"])
        self.assertEqual(self.read("result.json")["wilcoxon_n"], 4)
        self.assertTrue((self.out / "reproduce.py").is_file())
        chart = self.out / "response.svg"
        tree = ET.parse(chart)
        marks = [r for r in tree.iter() if r.get("id", "").startswith("observation-")]
        self.assertEqual(len(marks), 4)
        marks[0].set("id","observation-999")
        tree.write(chart, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Figure"):
            audit.verify(self.raw, self.work, self.out)

    def test_independent_recheck_rejects_p_ci_and_denominator_without_hashes(self):
        self.start(tests=[{"method":"paired_t","before":"pre","after":"post"},
                          {"method":"fisher","reading":"infection"}])
        file = self.out / "contrasts.json"
        pristine = file.read_bytes()
        for method, key, value in (("paired_t","p",.871), ("paired_t","ci_half_width",99),
                                   ("fisher","denominators",[3,7]), ("fisher","odds_ratio",18)):
            with self.subTest(key=key):
                altered = json.loads(pristine)
                altered["tests"][method][key] = value
                dump(file, altered)
                with self.assertRaises(ValueError):
                    audit.verify(self.raw, self.work, self.out)
        self.assertEqual({f.name for f in self.out.iterdir()}, set(ESSENTIAL))
        self.assertTrue((self.work / "result.json").is_file())

    def test_cross_table_shuffled_keys_and_duplicate_followup(self):
        (self.raw / "second.csv").write_bytes(
            b"plot_id,pre,qc\n006,28,pass\n002,31,pass\n001,23,pass\n003,50,pass\n003,60,pass\n009,70,pass\n")
        case = self.start(method="paired_t", before="pre", after="pre",
                          after_source={"file":"second.csv","table":None})["paired_t"]
        self.assertEqual(case["members"], ["001","002","006"])
        self.assertAlmostEqual(case["mean_difference"], 17/3)
        self.assertIn("duplicate_visit", {r["reason"] for r in self.read("exclusions.json")})

    def test_long_pairs_never_zip_by_row_number(self):
        self.trial.write_bytes(b"plot_id,visit,post,qc\n01,B,36,pass\n02,A,21,pass\n"
                               b"01,A,18,pass\n02,B,23,pass\n03,B,54,pass\n03,A,50,pass\n04,A,1,pass\n")
        test = self.start(method="paired_t", arm=None, time="visit", before="A", after="B")["paired_t"]
        self.assertEqual(test["members"], ["02","01","03"])
        self.assertEqual(test["mean_difference"], 8)
        self.assertEqual((test["before_n"],test["after_n"]), (4,3))

    def test_fisher_and_sparse_chi_square_have_distinct_stopping_rules(self):
        results = self.start(reading="infection", tests=[{"method":"fisher"},{"method":"chi_square"}])
        self.assertEqual(results["fisher"]["table"], [[2,1],[1,2]])
        self.assertAlmostEqual(results["fisher"]["risk_difference"], 1/3)
        self.assertAlmostEqual(results["fisher"]["odds_ratio"], 4)
        self.assertIsNotNone(results["fisher"]["p"])
        self.assertIsNone(results["chi_square"]["p"])
        self.assertTrue(self.read("result.json")["warnings"])
        self.assertTrue(any(x["id"] == "008" for x in self.read("exclusions.json")))

    def test_dense_counts_and_explicit_event_order(self):
        rows = ["plot_id,treatment,infection,qc"]
        for group, total in (("wet",14),("dry",6)):
            rows.extend(f"{group}{i},{group},{int(i < total)},pass" for i in range(20))
        self.trial.write_bytes(("\n".join(rows) + "\n").encode("utf-8"))
        study = self.start(method="chi_square", levels=["wet","dry"], reading="infection")["chi_square"]
        self.assertAlmostEqual(study["statistic"], 6.4)
        self.assertAlmostEqual(study["p"], .0114120364)
        self.assertAlmostEqual(study["risk_difference"], .4)

    def test_sql_derive_and_regression_complete_cases(self):
        db = self.raw / "plots.sqlite"
        with closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TABLE p(plot_id TEXT, treatment TEXT, pre, post, infection, rain, qc)")
            con.executemany("INSERT INTO p VALUES (?,?,?,?,?,?,?)", [s.split(",") for s in RICE.splitlines()[1:]])
            con.commit()
        results = self.start(observations={"file":"plots.sqlite","table":None},
            sql="WITH field AS (SELECT * FROM p WHERE qc='pass') SELECT * FROM field ORDER BY plot_id",
            derive={"rain_cm":"rain / 10", "available":"rain_cm + 2"}, tests=[
                {"method":"ols","predictors":["available"]},{"method":"paired_t","before":"pre","after":"post"}])
        self.assertEqual(results["ols"]["members"],["001","002","003","005","006"])
        self.assertIn("008", results["paired_t"]["members"])
        self.assertNotIn("{'", (self.out / "findings.md").read_text(encoding="utf-8"))
        self.assertTrue(any(r["reason"] == "missing_predictor" for r in self.read("exclusions.json")))

    def test_many_to_one_joins_preserve_child_keys_and_metric_source(self):
        self.trial.write_bytes(b"plot_id,field,post,qc\n001,F1,21,pass\n002,F1,23,pass\n"
                               b"003,F2,27,pass\n004,F2,29,pass\n005,F2,30,pass\n")
        (self.raw / "farm.csv").write_bytes(b"field,treatment\nF1,A\nF2,B\n")
        self.rules = {"allowed_files": ESSENTIAL + ["reconciliation.json", "diagnostics.svg", "diagnostics.png"]}
        results = self.start(roster={"file": "farm.csv"}, join_key="field", cardinality="m:1",
                             method="welch_t", narrative="Accepted plots = {{primary_n}}.")
        self.assertEqual(results["welch_t"]["members"], ["001", "002", "003", "004", "005"])
        self.assertEqual(self.read("reconciliation.json")["join"]["measurement_side"], "observations")
        text = (self.out / "findings.md").read_text(encoding="utf8")
        self.assertIn(f'Accepted plots = {self.read("values.json")["primary_n"]}.', text)
        self.assertNotIn("{{", text)
        diag = self.out / "diagnostics.svg"
        self.assertEqual(diag.read_bytes().count(b'<circle '), 10)
        self.assertTrue((self.out / "diagnostics.png").read_bytes().startswith(b"\x89PNG"))
        diag.write_bytes(diag.read_bytes().replace(b'order-2"', b'order-22"'))
        with self.assertRaisesRegex(ValueError, "Diagnostic figure"):
            audit.verify(self.raw, self.work, self.out)

    def test_one_to_many_keeps_child_responses_and_default_group_analysis(self):
        self.trial.write_bytes(b"field,treatment\nF1,A\nF2,B\n")
        (self.raw / "plots.csv").write_bytes(b"plot_id,field,post,qc\n001,F1,21,pass\n002,F1,23,pass\n"
                                             b"003,F2,27,pass\n004,F2,29,pass\n005,F2,30,pass\n")
        self.rules = {"allowed_files": ESSENTIAL + ["reconciliation.json"]}
        self.start(roster={"file":"plots.csv"}, join_key="field", cardinality="1:m")
        keys = self.read("members.json")["primary_welch"]
        self.assertEqual(keys, ["001", "002", "003", "004", "005"])
        self.assertEqual(self.read("values.json")["input_n"], 5)
        self.assertEqual(self.read("reconciliation.json")["join"]["measurement_side"], "roster")

    def test_declared_one_to_one_rejects_duplicates_before_qc(self):
        self.trial.write_bytes(b"plot_id,post,qc\n001,19,pass\n001,23,fail\n002,24,pass\n")
        (self.raw / "farm.csv").write_bytes(b"plot_id,treatment\n001,A\n002,B\n")
        self.study.update(roster={"file":"farm.csv"}, cardinality="1:1", method="welch_t")
        dump(self.raw / "case.json", {"case_id": "rice", "study": self.study, "output_contract": self.rules})
        self.step("init")
        with self.assertRaisesRegex(ValueError, "cardinality"):
            self.step("build")
        self.assertFalse((self.out / "contrasts.json").exists())

    def test_many_to_many_always_blocks_before_expansion(self):
        observed = [(2, {"plot_id":"01", "post":"23"}), (3, {"plot_id":"01", "post":"31"})]
        roster = [(2, {"plot_id":"01", "treatment":"dry"}), (3, {"plot_id":"01", "treatment":"wet"})]
        for how in ("1:1", "1:m", "m:1"):
            spec = dict(self.study, cardinality=how, roster={"file":"farm.csv"})
            with self.subTest(how=how), self.assertRaisesRegex(ValueError, "m:m"):
                engine.field.linked_units(observed, roster, spec, engine.missing)
            with self.assertRaisesRegex(ValueError, "m:m"):
                audit.audit_linkage(observed, roster, spec, self.out, {})

    def test_unavailable_optional_renderer_is_only_a_warning(self):
        self.rules = {}
        with patch.object(engine, "plot", side_effect=ImportError("no local renderer")):
            self.start(method="welch_t")
        result = self.read("result.json")
        self.assertTrue(result["all_present"])
        self.assertIn("no local renderer", result["warnings"])
        self.assertFalse((self.out / "response.png").exists())

    def test_matching_contract_requires_missing_png(self):
        self.rules = {"required_files":["response.png"]}
        self.study.update(method="welch_t")
        dump(self.raw / "case.json", {"case_id":"Q04", "study":self.study, "output_contract":self.rules})
        self.step("init")
        with patch.object(engine, "plot", side_effect=ImportError("offline")):
            with self.assertRaises(AssertionError):
                self.step("build")
        self.assertEqual(self.read("result.json")["status"], "partial")
        self.assertIn("response.png", self.read("result.json")["missing_files"])


if __name__ == "__main__":
    unittest.main()
