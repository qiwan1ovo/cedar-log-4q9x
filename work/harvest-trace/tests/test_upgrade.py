"""End-to-end checks for unstacked data, bound manuscripts, per-question figures and run."""
import sys
sys.dont_write_bytecode = True

import csv
import hashlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "harvest_trace.py"


def module(name, path):
    loader = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(result)
    return result


core = module("upgrade_workflow", ENTRY)
auditor = core.companion("recheck_harvest")
TABLES = ["result.json", "findings.md", "cleaned_data.csv", "analyzed.csv", "members.json",
          "exclusions.csv", "exclusions.json", "reconciliation.json", "values.json", "contrasts.json"]
FIELDS = ["batch", "x", "z", "strength", "tiny", "lot"]
SUMMARY = {"status", "contract_valid", "metrics_reconciled", "N", "cleaned_rows", "cleaned_columns",
           "tests", "needs_agent_mapping", "missing_files", "artifacts", "warnings", "issues"}


def put(path, data):
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, allow_nan=False)
    path.write_bytes(data.encode("utf-8"))


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ResearchUpgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=KIT, prefix="research validation ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        here = str(self.base)
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        contexts.enter_context(patch.dict(os.environ, {"TEMP": here, "TMP": here, "TMPDIR": here,
                                                        "MPLCONFIGDIR": str(self.base / "fonts")}))
        contexts.enter_context(patch.object(tempfile, "tempdir", here))
        self.edition("original")

    def edition(self, name):
        self.raw, self.work, self.out = [self.base / name / d for d in ("source", "work", "output")]
        self.raw.mkdir(parents=True)
        self.work.mkdir()
        put(self.raw / "task.md", "比较材料样本，说明清洗、效应与模型诊断。")
        self.args = ["--source", str(self.raw), "--scratch", str(self.work), "--publish", str(self.out)]

    def materials(self, scan=False):
        data = [",".join(FIELDS)]
        for i in range(1, 31):
            z = (i * i + 3 * i) % 13 + 1
            strength = 13 + 2*i + z + (i*11) % 7
            data.append(f"{'ABC'[i % 3]},{i},{z},{strength},{.0004 if i % 2 else .0006},lot-{i:03d}")
        put(self.raw / "materials.csv", "\n".join(data) + "\n")
        tests = [{"name": "grain", "method": "describe", "reading": "strength", "arm": "batch"},
                 {"name": "rank", "method": "spearman", "x": "x", "y": "strength"},
                 {"name": "spread", "method": "anova", "arm": "batch", "reading": "strength"},
                 {"name": "fit", "method": "ols", "reading": "strength", "predictors": ["x", "z"]}]
        if scan:
            tests.append({"name": "scan", "method": "exploratory"})
        return {"observations": {"file": "materials.csv"}, "identity": None, "unit": "MPa",
                "derive": {"scaled": "x * 2"}, "tests": tests, "plot_test": "fit",
                "cleaning_steps": [{"action": "filter", "column": "x", "op": ">", "value": 4},
                                   {"action": "bin", "column": "x", "thresholds": [16],
                                    "labels": ["low", "high"], "output": "band"}]}

    def case(self, study=None, **contract):
        case = {"case_id": "strength-study", "output_contract": contract}
        if study is not None:
            case["study"] = study
        put(self.raw / "case.json", case)

    def command(self, stage, *options, success=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = [str(ENTRY), stage, *self.args, *map(str, options)]
        with patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = core.main()
        self.assertEqual(code == 0, success, (stage, code, stdout.getvalue(), stderr.getvalue()))
        if stage == "run":
            summary = json.loads(stdout.getvalue())
            self.assertTrue(SUMMARY <= summary.keys(), summary)
            self.assertIsInstance(summary["artifacts"], list)
            if success:
                self.assertEqual(summary["status"], "completed", summary)
                self.assertIs(summary["contract_valid"], True)
            return summary

    def test_cleaned_table_does_not_stack_tests_or_discard_features(self):
        study = self.materials()
        self.case(study, required_files=["cleaned_table.csv"], allowed_files=TABLES + ["cleaned_table.csv"])
        summary = self.command("run")
        wide = self.out / "cleaned_data.csv"
        self.assertEqual(wide.read_bytes(), (self.out / "cleaned_table.csv").read_bytes())
        clean = rows(wide)
        self.assertEqual(len(clean), 26)
        self.assertEqual(summary["cleaned_rows"], 26)
        self.assertEqual(summary["cleaned_columns"], list(clean[0]))
        generated = set(clean[0]) - {*FIELDS, "scaled", "band"}
        self.assertEqual(len(generated), 1)
        self.assertEqual(len({r[next(iter(generated))] for r in clean}), 26)
        for i, (original, row) in enumerate(zip(rows(self.raw / "materials.csv")[4:], clean), 5):
            self.assertEqual({c: row[c] for c in FIELDS}, original)
            self.assertEqual(float(row["scaled"]), i * 2)
            self.assertEqual(row["band"], "low" if i < 16 else "high")
        analyzed = rows(self.out / "analyzed.csv")
        self.assertEqual(len(analyzed), 4 * len(clean))
        self.assertEqual(list(analyzed[0])[:10], "test record after_record id arm before after value x tail".split())
        for test in study["tests"]:
            result = summary["tests"][test["name"]]
            self.assertTrue({"method", "n", "p", "figure"} <= result.keys())
            self.assertEqual((result["method"], result["n"]), (test["method"], 26))
            self.assertEqual([r["record"] for r in analyzed if r["test"] == test["name"]],
                             [str(i) for i in range(6, 32)])
        self.assertIn(sha(wide), next((self.work / "checkpoints").rglob("02-screening.json")).read_text("utf8"))
        self.assertEqual(read(self.out / "result.json")["artifacts"]["cleaned_data.csv"], sha(wide))
        auditor.verify(self.raw, self.work, self.out)
        # Edit a business column unused by every fit. Identical aliases alone must never certify it.
        damaged = wide.read_bytes().replace(b"lot-005", b"lot-905", 1)
        self.assertNotEqual(damaged, wide.read_bytes())
        wide.write_bytes(damaged)
        with self.assertRaises(ValueError):
            auditor.verify(self.raw, self.work, self.out)
        (self.out / "cleaned_table.csv").write_bytes(damaged)
        seal = read(self.work / "study-edition.json")
        for path in ("cleaned_data.csv", "cleaned_table.csv"):
            seal["artifacts"][path] = sha(wide)
        put(self.work / "study-edition.json", seal)
        with self.assertRaises(ValueError):
            auditor.verify(self.raw, self.work, self.out)

    def test_legacy_wide_table_preserves_join_qc_and_edits(self):
        put(self.raw / "material.csv", "id,strength\n01,10\n02,NA\n03,14\n04,20\n05,22\n06,25\n"
                                       "07,2000\n08,33\n09,40\n09,40\n")
        put(self.raw / "roster.tsv", "id\tbatch\tQC\tsite\n" + "".join(
            f"{i:02d}\t{'A' if i < 4 else 'B'}\t{'fail' if i == 8 else 'pass'}\tS{i}\n"
            for i in range(1, 9)))
        self.case({"observations": {"file": "material.csv"}, "roster": {"file": "roster.tsv"},
                   "identity": "id", "reading": "strength", "arm": "batch", "quality": "QC",
                   "cleaning_steps": [{"action": "deduplicate", "subset": ["id"]},
                                      {"action": "impute", "column": "strength", "strategy": "median"},
                                      {"action": "winsorize", "column": "strength", "quantiles": [0, .75]}]},
                  allowed_files=TABLES)
        self.assertEqual(self.command("run")["cleaned_rows"], 7)
        clean = rows(self.out / "cleaned_data.csv")
        self.assertEqual([r["id"] for r in clean], [f"{i:02d}" for i in range(1, 8)])
        self.assertEqual([r["site"] for r in clean], [f"S{i}" for i in range(1, 8)])
        self.assertEqual([r["imputed_strength"] for r in clean], list("0100000"))
        self.assertEqual([float(r["strength"]) for r in clean], [10, 23.5, 14, 20, 22, 25, 33])
        auditor.verify(self.raw, self.work, self.out)

    def test_template_values_precision_appendix_lock_and_byte_replay(self):
        study = self.materials()
        study["tests"].append({"name": "tiny", "method": "describe", "reading": "tiny"})
        self.case(allowed_files=TABLES + ["reproduce.py", "figures/fit.svg"])
        requested = self.work / "study_spec.json"
        put(requested, study)
        template = self.work / "manuscript.md"
        title = "## 1. 数据清洗（28 天龄期，α = 0.05）"
        put(template, title + "\nR={{values.fit_r_squared}}；F={{fit_r_squared:.4f}}；"
            "A={{contrasts.tests.grain.groups_by_arm.A.mean}}；微量={{tiny_mean:.2f}}；"
            "P={{rank_p}}；对账={{reconciliation.metrics_reconciled}}\n![拟合](figures/fit.svg)\n")
        self.command("run", "--spec", requested, "--report-template", template)
        locked = self.work / read(requested)["report_template"]
        self.assertEqual(locked.read_bytes(), template.read_bytes())
        report = (self.out / "findings.md").read_text("utf8")
        values = read(self.out / "values.json")
        mean = read(self.out / "contrasts.json")["tests"]["grain"]["groups_by_arm"]["A"]["mean"]
        self.assertAlmostEqual(values["tiny_mean"], .0005)
        self.assertIn(title, report)
        self.assertIn(f"F={values['fit_r_squared']:.4f}", report)
        self.assertIn("微量=0.0005", report)
        self.assertIn("对账=true", report)
        self.assertIn("Statistics, assumptions and effect sizes", report)
        for label, expected in (("R", values["fit_r_squared"]), ("A", mean), ("P", values["rank_p"])):
            number = re.search(r"\b" + label + r"=([^；]+)", report)[1]
            self.assertAlmostEqual(float(number) / expected, 1, places=5)
        self.assertNotRegex(report, r"\{\{|\}\}")
        self.assertIn("![拟合](figures/fit.svg)", report)
        self.assertIn("机器统计与溯源附录", report)
        self.assertIn("Figure inventory", report)
        self.assertIn("materials.csv", report)
        self.assertTrue((self.out / "figures/fit.svg").is_file())
        auditor.verify(self.raw, self.work, self.out)
        fresh = self.base / "replayed"
        fresh.mkdir()
        process = subprocess.run([sys.executable, "-B", self.out / "reproduce.py", "--kit-home", KIT,
                                  "--source", self.raw, "--scratch", fresh/"work", "--publish", fresh/"out"],
                                 cwd=fresh, capture_output=True, timeout=180)
        self.assertEqual(process.returncode, 0, (process.stderr, process.stdout))
        self.assertEqual(core.snapshot(self.out), core.snapshot(fresh / "out"))
        self.assertEqual(core.snapshot(self.work / "checkpoints"), core.snapshot(fresh / "work" / "checkpoints"))
        self.assertEqual(locked.read_bytes(), (fresh / "work" / locked.relative_to(self.work)).read_bytes())
        locked.write_bytes(locked.read_bytes() + b"edited\n")
        with self.assertRaises(ValueError):
            auditor.verify(self.raw, self.work, self.out)

    def test_malformed_templates_unreleased_images_and_legacy_digits_are_rejected(self):
        for i, body in enumerate(("{{no_such_key}}", "{broken", "{{grain_mean}}}", "![bad](figures/ghost.svg)",
                                  "![unpublished](figures/fit.svg)", None)):
            with self.subTest(body=body):
                self.edition("invalid" + str(i))
                study = self.materials()
                if body is None:
                    study["narrative"] = "Retained 999 plants."
                else:
                    put(self.work / "draft.md", body)
                    study["report_template"] = "draft.md"
                self.case(study, allowed_files=TABLES)
                answer = self.command("run", success=False)
                self.assertFalse(answer["contract_valid"])
                self.assertTrue(answer["issues"])
                reason = ("no_such_key", "braces", "braces", "figures/ghost.svg",
                          "figures/fit.svg", "metric tokens")[i]
                self.assertIn(reason, str(answer["issues"]))

    def test_scientific_terms_switch_only_for_agronomic_inputs(self):
        for crop, table, col in ((False, "materials.csv", "strength"), (True, "rice.csv", "SPAD")):
            with self.subTest(crop=crop):
                self.edition(table)
                put(self.raw / table, col + "\n20\n23\n24\n27\n36\n")
                self.case({"observations": {"file": table}, "identity": None,
                           "tests": [{"method": "describe", "reading": col}]},
                          allowed_files=TABLES + ["response.svg", "diagnostics.svg"])
                self.command("run")
                report = (self.out / "findings.md").read_text("utf8")
                figures = " ".join((self.out / n).read_text("utf8") for n in ("response.svg", "diagnostics.svg"))
                if crop:
                    self.assertIn("Field trial results", report)
                    self.assertIn("Crop trial residuals", figures)
                else:
                    self.assertIn("Scientific analysis report", report)
                    self.assertIn("Residual diagnostics", figures)
                    for phrase in ("field trial results", "crop trial residuals", "eligible plots", "flagged plots"):
                        self.assertNotIn(phrase, (report + figures).casefold())

    def test_per_question_figures_are_signed_and_match_actual_populations(self):
        from PIL import Image

        study = self.materials(scan=True)
        # Exercise the full heatmap beyond the legacy ten-feature limit.
        study["derive"].update({f"mix_{i}": f"x + {i} * z" for i in range(1, 9)})
        # Give rank its own population so that a copied primary image cannot pass.
        study["tests"][1]["where"] = {"column": "x", "op": "<=", "value": 22}
        self.case(study)
        summary = self.command("run")
        receipt = read(self.out / "result.json")
        report = (self.out / "findings.md").read_text("utf8")
        table_hash = sha(self.out / "analyzed.csv")
        members = rows(self.out / "analyzed.csv")
        for name in ("response", "diagnostics"):
            for suffix in ("svg", "png"):
                self.assertTrue((self.out / f"{name}.{suffix}").is_file())
        for question in study["tests"]:
            name = question["name"]
            with self.subTest(test=name):
                records = [r["record"] for r in members if r["test"] == name]
                self.assertEqual(len(records), 18 if name == "rank" else 26)
                base = "figures/" + name
                self.assertRegex(report, r"!\[[^]]*\]\(" + base + r"\.(?:svg|png)\)")
                self.assertIn(summary["tests"][name]["figure"], (base + ".svg", base + ".png"))
                for suffix in (".svg", ".png"):
                    filename = base + suffix
                    self.assertIn(filename, summary["artifacts"])
                    self.assertEqual(receipt["artifacts"][filename], sha(self.out / filename))
                root = ET.parse(self.out / (base + ".svg")).getroot()
                self.assertEqual(root.get("data-table-sha256"), table_hash)
                self.assertEqual(root.get("data-population"), str(len(records)))
                self.assertIn(f"N = {len(records)}", root.itertext())
                self.assertCountEqual([tag.get("id") for tag in root.iter()
                                       if tag.get("id", "").startswith("observation-")],
                                      ["observation-" + r for r in records])
                if name == "scan":
                    self.assertEqual(int(root.get("data-feature-count")), 13)
                with Image.open(self.out / (base + ".png")) as png:
                    self.assertGreaterEqual(min(png.info["dpi"]), 300)
                    self.assertEqual(png.info["Description"], table_hash)
                    self.assertEqual(png.info["Population"], str(len(records)))
                    self.assertEqual(json.loads(png.info["ObservationRecords"]), records)
                    if name == "scan":
                        self.assertEqual(int(png.info["FeatureCount"]), 13)
                    png.verify()
        auditor.verify(self.raw, self.work, self.out)
        for old, new in ((b"observation-6", b"observation-0"), (table_hash.encode(), b"0" * 64)):
            path = self.out / "figures/rank.svg"
            before = path.read_bytes()
            changed = before.replace(old, new)
            self.assertNotEqual(changed, before)
            path.write_bytes(changed)
            with self.assertRaises(ValueError):
                auditor.verify(self.raw, self.work, self.out)
            path.write_bytes(before)

    def test_allowed_files_filter_each_figure_and_wide_table(self):
        for i, (allowed, extra) in enumerate((
                (["result.json", "findings.md", "cleaned_data.csv"], []),
                (["result.json", "findings.md", "figures/rank.*"], ["figures/rank.svg", "figures/rank.png"]),
                (["result.json", "findings.md", "figures/*.svg"],
                 [f"figures/{n}.svg" for n in ("grain", "rank", "spread", "fit", "scan")]))):
            with self.subTest(allowed=allowed):
                self.edition("limit" + str(i))
                self.case(self.materials(scan=True), allowed_files=allowed)
                info = self.command("run")
                expected = {f for f in allowed if "*" not in f} | set(extra)
                self.assertEqual(set(core.snapshot(self.out)), expected)
                self.assertEqual(set(info["artifacts"]), expected - {"result.json"})
                body = (self.out / "findings.md").read_text("utf8")
                pictures = re.findall(r"!\[[^]]*\]\(([^)]+)\)", body)
                self.assertEqual(len(pictures), (0, 1, 5)[i])
                self.assertTrue(set(pictures) <= expected)
                self.assertEqual(info["cleaned_rows"], 26)
                self.assertFalse(info["issues"])
                auditor.verify(self.raw, self.work, self.out)

    def test_inspect_run_missing_mapping_and_finalize_values(self):
        study = self.materials()
        self.case(allowed_files=TABLES, required_fields=["interpretation"])
        self.command("inspect")
        digest = (self.work / "harvest_digest.md").read_text("utf8")
        self.assertIn("inspect", digest)
        self.assertRegex(digest, r"\brun\b")
        self.assertIn("{{", digest)
        plan = self.work / "study_spec.json"
        put(plan, study)
        answer = self.command("run", "--spec", plan, success=False)
        self.assertEqual(answer["status"], "partial")
        self.assertFalse(answer["contract_valid"])
        self.assertIn("interpretation", answer["needs_agent_mapping"])
        self.assertEqual(answer["N"], 26)
        self.assertTrue((self.out / "values.json").is_file())
        extra = self.work / "contract_values.json"
        put(extra, {"interpretation": "Strength increased with load."})
        answer = self.command("run", "--spec", plan, "--finalize-values", extra)
        self.assertTrue(answer["metrics_reconciled"])
        self.assertEqual(answer["needs_agent_mapping"], [])
        self.assertEqual(answer["missing_files"], [])
        self.assertEqual(answer["N"], 26)
        self.assertEqual(read(self.out / "result.json")["interpretation"], read(extra)["interpretation"])
        self.assertEqual(read(self.work / "sources.json")["sha256"], core.snapshot(self.raw))
        self.assertEqual(read(plan)["tests"], study["tests"])
        put(self.raw / "task.md", "changed after the freeze")
        refused = self.command("run", success=False)
        self.assertFalse(refused["contract_valid"])
        self.assertTrue(refused["issues"])
        self.assertNotEqual(read(self.work / "sources.json")["sha256"], core.snapshot(self.raw))

    def test_run_required_sql_mismatch_keeps_verified_statistics_and_figure(self):
        put(self.raw / "materials.csv", "strength\n10\n20\n30\n40\n")
        with closing(sqlite3.connect(self.raw / "assay.sqlite")) as db:
            db.executescript("CREATE TABLE ref(v REAL); INSERT INTO ref VALUES (10),(20),(30),(44);")
        study = {"observations": {"file": "materials.csv"}, "identity": None,
                 "tests": [{"name": "strength", "method": "describe", "reading": "strength"}],
                 "sql_checks": [{"file": "assay.sqlite", "sql": "SELECT AVG(v) AS measured FROM ref",
                                 "metrics": {"measured": "values.strength_mean"}, "required": True}]}
        self.case(study, allowed_files=TABLES + ["response.svg"])
        self.command("inspect")
        answer = self.command("run", success=False)
        self.assertEqual(answer["status"], "partial")
        self.assertFalse(answer["metrics_reconciled"])
        self.assertFalse(answer["contract_valid"])
        self.assertEqual(answer["N"], 4)
        for token in ("assay.sqlite", "strength_mean", "difference=1.0"):
            self.assertIn(token, str(answer["issues"]))
        self.assertEqual(read(self.out / "values.json")["strength_mean"], 25)
        self.assertIn("response.svg", answer["artifacts"])
        self.assertEqual(sha(self.out / "response.svg"), read(self.out / "result.json")["artifacts"]["response.svg"])
        auditor.verify(self.raw, self.work, self.out)

    def test_categorical_rates_and_rendered_wilson_intervals(self):
        put(self.raw / "materials.csv", "batch,passed,x\nA,yes,1\nA,no,2\nB,no,3\nB,no,4\nC,yes,5\nC,yes,6\n")
        self.case({"observations": {"file": "materials.csv"}, "identity": None, "tests": [
            {"name": "rates", "method": "categorical", "reading": "passed", "arm": "batch",
             "event": "yes", "non_event": "no"}, {"method": "describe", "reading": "x"}]},
            allowed_files=TABLES + ["figures/rates.*"])
        answer = self.command("run")
        self.assertEqual(answer["tests"]["rates"]["n"], 6)
        rates = read(self.out / "contrasts.json")["tests"]["rates"]
        self.assertIsNone(rates["p"])
        self.assertEqual(rates["event_counts"], [1, 0, 2])
        self.assertAlmostEqual(rates["groups_by_arm"]["A"]["interval"][0], .09453120573423)
        self.assertIn("95% Wilson", (self.out / "figures/rates.svg").read_text("utf8"))
        auditor.verify(self.raw, self.work, self.out)

    def test_run_preserves_evidence_for_missing_files_and_blocks_metric_override(self):
        self.case(self.materials(), allowed_files=TABLES, required_files=["cleaned_table.csv", "external.xlsx"])
        result = self.command("run", success=False)
        self.assertEqual(result["missing_files"], ["cleaned_table.csv", "external.xlsx"])
        self.assertEqual(result["N"], 26)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["metrics_reconciled"])
        self.assertFalse(result["contract_valid"])
        self.assertEqual(result["tests"]["fit"]["n"], 26)
        auditor.verify(self.raw, self.work, self.out)
        before = core.snapshot(self.out)
        for field in ("N", "fit_r_squared"):
            extra = self.work / "contract_values.json"
            put(extra, {field: 999})
            result = self.command("run", "--finalize-values", extra, success=False)
            self.assertIn("Metric override", str(result["issues"]))
            self.assertEqual(core.snapshot(self.out), before)

    def test_run_mapping_and_spec_only_allowlist_replay(self):
        study = self.materials()
        study["allowed_files"] = ["findings.md", "cleaned_data.csv", "reproduce.py"]
        self.case(required_fields=["interpretation"])
        plan, answers = self.work / "study_spec.json", self.work / "answers.json"
        put(plan, study)
        put(answers, {"interpretation": "本批次的材料强度记录完整。"})
        answer = self.command("run", "--spec", plan, "--finalize-values", answers)
        self.assertEqual(set(answer["artifacts"]), set(study["allowed_files"]))
        self.assertEqual(set(core.snapshot(self.out)), set(study["allowed_files"]))
        replay = self.base / "fresh"
        process = subprocess.run([sys.executable, "-B", self.out / "reproduce.py", "--kit-home", KIT,
                                  "--source", self.raw, "--scratch", replay/"work", "--publish", replay/"out"],
                                 capture_output=True, timeout=120)
        self.assertEqual(process.returncode, 0, (process.stdout, process.stderr))
        self.assertEqual(core.snapshot(replay / "out"), core.snapshot(self.out))
        self.assertEqual((replay / "work/result.json").read_bytes(), (self.work / "result.json").read_bytes())

    def test_standard_library_multitest_svg_then_restrict_same_publication(self):
        plan = self.work / "study_spec.json"
        study = self.materials(scan=True)
        self.case()
        put(plan, study)
        def invoke():
            proc = subprocess.run([sys.executable, "-B", "-S", ENTRY, "run", *self.args, "--spec", plan],
                                  capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            return json.loads(proc.stdout)
        answer = invoke()
        self.assertEqual(len(list((self.out / "figures").glob("*.svg"))), 5)
        self.assertFalse(list(self.out.rglob("*.png")))
        self.assertTrue(all(test["figure"].endswith(".svg") for test in answer["tests"].values()))
        self.assertTrue(any("SVG" in message for message in answer["warnings"]))
        study["allowed_files"] = ["result.json", "findings.md", "cleaned_data.csv"]
        put(plan, study)
        restricted = invoke()
        self.assertEqual(restricted["status"], "completed")
        self.assertEqual(set(core.snapshot(self.out)), set(study["allowed_files"]))
        process = subprocess.run([sys.executable, "-B", "-S", KIT / "engine/recheck_harvest.py", *self.args],
                                 capture_output=True, timeout=90)
        self.assertEqual(process.returncode, 0, (process.stdout, process.stderr))

    def test_noncanonical_cli_paths_recheck_and_offline_benchmark_lf(self):
        self.case(self.materials(), allowed_files=TABLES)
        alternate = self.base
        if os.name == "nt":
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetShortPathNameW(str(self.base), buf, len(buf))
            if 0 < length < len(buf):  # 8.3 aliases may be disabled on this volume.
                alternate = Path(buf.value)
        args = []
        for switch, folder in zip(self.args[::2], (self.raw, self.work, self.out)):
            path = alternate / "original" / "work" / ".." / folder.name
            self.assertEqual(path.resolve(), folder.resolve())
            args.extend([switch, path])
        for invocation in ([ENTRY, "run"], [KIT / "engine" / "recheck_harvest.py"]):
            proc = subprocess.run([sys.executable, "-B", *invocation, *args], cwd=KIT,
                                  capture_output=True, timeout=120)
            self.assertEqual(proc.returncode, 0, (proc.stderr, proc.stdout))
            if invocation[0] == ENTRY:
                info = json.loads(proc.stdout)
                self.assertEqual(info["status"], "completed")
                self.assertEqual(info["cleaned_rows"], 26)
        bench = module("upgrade_benchmark", KIT / "audit" / "gain_ablation_bench.py")
        job = next(j for j in bench.fixtures() if j["name"] == "cleaning")
        root = self.base / "benchmark"
        raw = bench.prepare(root, job)
        measured = {}
        for procedure in (bench.complete, bench.quick):
            result = bench.evaluate(job, raw, root / procedure.__name__, procedure)
            self.assertTrue(result["passed"], result)
            self.assertEqual(result["cleaned_rows"], 4)
            self.assertTrue(result["wide_table_valid"])
            self.assertGreater(result["elapsed_seconds"], 0)
            self.assertGreater(result["stage_seconds"]["run" if procedure == bench.quick else "verify"], 0)
            measured[procedure.__name__] = result
        bench.write(root / "timings.json", measured)
        self.assertEqual(read(root / "timings.json"), measured)
        for p in self.base.rglob("*"):
            if p.suffix in (".csv", ".json", ".md", ".py", ".svg") and p.is_file():
                data = p.read_bytes()
                self.assertNotIn(b"\r\n", data, p)
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), p)
                data.decode("utf-8")


if __name__ == "__main__":
    unittest.main()
