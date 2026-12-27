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
from functools import lru_cache
from unittest.mock import patch

import csv
import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "harvest_trace.py"
TRIAL = ("plot_id,cultivar_code,SPAD,qc\n"
         "001,1,30,pass\n002,1,32,pass\n003,1,31,pass\n004,1,33,pass\n005,1,95,pass\n"
         "006,2,39,pass\n007,2,41,pass\n008,2,38,pass\n009,2,40,pass\n010,2,42,pass\n"
         "011,2,72,fail\n012,1,ND,pass\n")


def emit(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    path.write_bytes(text.encode("utf-8"))


def receive(path):
    return json.loads(path.read_bytes())


def rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@lru_cache(maxsize=2)
def cli_entry(entry):
    """Share the parsed program but use fresh arguments and trial directories on each call."""
    return runpy.run_path(str(entry))["main"]


def run_engine(entry, step, raw, work, out):
    args = [str(entry), step, "--source", str(raw), "--scratch", str(work), "--publish", str(out)]
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", args), patch.dict(os.environ), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = cli_entry(entry)()
    return subprocess.CompletedProcess(args, code, stdout.getvalue(), stderr.getvalue())


class StudyChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        sandbox = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [sandbox / d for d in ("trial", "steps", "article")]
        self.lock = self.work / "study_spec.json"
        self.report = self.out / "result.json"
        self.table = self.raw / "rice.csv"
        self.case = {"case_id":"旱稻-0007", "output_contract":{}}
        emit(self.raw / "case.json", self.case)
        emit(self.raw / "task.md", "Compare the SPAD observations by cultivar, with and without flagged tails.")
        emit(self.table, TRIAL)

    def call(self, stage, expected=0):
        run = run_engine(ENGINE, stage, self.raw, self.work, self.out)
        result = receive(self.report)
        self.assertEqual(run.returncode, expected, (stage, run.stderr, result))
        self.assertEqual(result["status"], "completed" if stage == "verify" and not expected else "partial")
        return result

    def data_only(self):
        """Exercise the real tabular contract without starting an unused print render."""
        self.case["output_contract"]["allowed_files"] = [
            "result.json", "analyzed.csv", "exclusions.csv", "exclusions.json", "members.json",
            "reconciliation.json", "contrasts.json", "values.json", "findings.md",
            "study_spec.json", "reproduce.py"]
        emit(self.raw / "case.json", self.case)

    def modify(self, **changes):
        spec = receive(self.lock)
        spec.update(changes)
        emit(self.lock, spec)

    def test_concise_plan_uses_field_qc_and_ignores_output_annotations(self):
        self.data_only()
        self.call("init")
        plan = {"observations": {"file": "rice.csv", "note": "tillering"}, "identity": "plot_id",
                "reading": "SPAD", "case_id": "supplement", "outputs": {"note": {"review": True}}}
        emit(self.lock, plan)
        self.call("build")
        result = self.call("verify")
        self.assertEqual(result["case_id"], self.case["case_id"])
        self.assertEqual(result["N"], 10)
        self.assertEqual(receive(self.lock), plan)
        effective = receive(self.out / "study_spec.json")
        self.assertEqual((effective["quality"], effective["arm"], effective["unit"]), ("qc", "cultivar_code", "SPAD"))
        self.assertEqual((effective["responses"], effective["fence"], effective["roster"]), ({}, 1.5, None))
        self.assertFalse((self.out / "note").exists())

    def digest_input(self):
        return {p.relative_to(self.raw): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.raw.rglob("*") if p.is_file()}

    def mirror(self, differ=False):
        db = self.raw / "stations" / "田 #2.sqlite"
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute('CREATE TABLE "试验""Gas" (qc TEXT, SPAD, cultivar_code INTEGER, plot_id TEXT)')
            items = list(csv.DictReader(TRIAL.splitlines()))
            if differ:
                items[3]["SPAD"] = "34"
            for item in reversed(items):
                value = float(item["SPAD"]) if item["SPAD"].isdigit() else item["SPAD"]
                conn.execute('INSERT INTO "试验""Gas" VALUES(?,?,?,?)',
                             (item["qc"], value, item["cultivar_code"], item["plot_id"]))
            conn.commit()
        return db

    def test_mirror_provenance_sensitive_contrast_and_print(self):
        self.mirror()
        before = self.digest_input()
        self.call("init")
        self.call("build")
        completed = self.call("verify")
        self.assertEqual(completed["N"], 10)
        self.assertEqual(self.digest_input(), before)
        intake = receive(self.out / "reconciliation.json")
        self.assertEqual(intake["measurement_rows"], 12)
        self.assertEqual(len(intake["mirrors"]), 1)
        self.assertTrue(intake["mirrors"][0]["identical"])
        ledger = rows(self.out / "exclusions.csv")
        self.assertCountEqual([(e["id"], e["reason"]) for e in ledger],
                              [("011","qc_fail"),("012","missing_reading")])
        data = rows(self.out / "analyzed.csv")
        self.assertEqual([r["id"] for r in data if r["tail"] == "True"], ["005"])
        analysis = receive(self.out / "contrasts.json")
        full, reduced = analysis["primary"], analysis["sensitivity"]
        self.assertEqual((full["n"], reduced["n"]), (10, 9))
        self.assertAlmostEqual(full["welch"]["difference"], 4.2)
        self.assertAlmostEqual(reduced["welch"]["difference"], -8.5)
        self.assertLess(reduced["welch"]["p"], .001)
        self.assertGreater(full["welch"]["p"], .05)
        self.assertEqual(analysis["stability"]["welch"], "crossed threshold")
        change = analysis["contrast_shifts"][0]
        self.assertEqual(change["direction"], "reversed")
        self.assertAlmostEqual(change["change"], -12.7)
        self.assertEqual(full["rank"]["method"], "Mann–Whitney U")
        self.assertEqual(analysis["sensitivity_omissions"][0]["id"], "005")
        svg = ET.parse(self.out / "response.svg")
        text = [n.text for n in svg.iter() if n.tag.endswith("}text")]
        self.assertIn("SPAD", text)
        self.assertIn("N = 10", text)
        self.assertEqual(sum(n.get("id", "").startswith("observation-") for n in svg.iter()), 10)
        if Image is None:
            self.fail("Pillow is required to inspect publication images")
        with Image.open(self.out / "response.png") as image:
            self.assertGreaterEqual(min(image.info["dpi"]), 300)
            self.assertEqual(image.info["Description"], analysis["table_sha256"])
            self.assertGreater(image.width, 2000)
        manuscript = (self.out / "findings.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", manuscript)
        self.assertIn("crossed threshold", manuscript)
        self.assertIn("Direction was reversed", manuscript)
        self.assertIn("cannot establish equivalence", manuscript)

    def test_sqlite_as_primary_and_numeric_case_contract(self):
        db = self.mirror()
        self.table.unlink()
        self.case.update(case_id=101, output_contract={
            "required_files":["appendix/paper.md","plate.png","plate.svg"],
            "result_schema":{"required":["station","primary_n","sensitivity_n"]}})
        emit(self.raw / "case.json", self.case)
        emit(self.raw / "narrative.md", "Retained {{primary_n}} observations. Welch p = {{primary_welch_p}}.")
        before = self.digest_input()
        result = self.call("init")
        self.assertEqual(result["case_id"], 101)
        self.assertIsNone(result["station"])
        origin = receive(self.lock)["observations"]
        self.assertEqual(origin, {"file":db.relative_to(self.raw).as_posix(), "table":'试验"Gas'})
        self.modify(responses={"station":"W-01"})
        self.call("build")
        result = self.call("verify")
        self.assertEqual((result["station"],result["primary_n"],result["sensitivity_n"]), ("W-01",10,9))
        self.assertEqual(self.digest_input(), before)
        self.assertTrue((self.out / "plate.png").is_file())
        self.assertIn("Retained 10 observations.", (self.out / "appendix/paper.md").read_text(encoding="utf-8"))

    def test_diverging_mirror_blocks_release(self):
        self.mirror(differ=True)
        self.call("init")
        self.call("build", 1)
        detail = receive(self.work / "alignment.json")["mirrors"][0]
        self.assertEqual(detail["different_ids"], ["004"])
        self.assertFalse((self.out / "analyzed.csv").exists())

    def test_real_sqlite_sentinel_equivalence_and_unicode_minus(self):
        self.data_only()
        source = TRIAL + "013,1,-999,pass\n014,2,−999.00,pass\n015,2,−0.2,pass\n"
        emit(self.table, source)
        db = self.raw / "snapshot.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE readings(plot_id TEXT, cultivar_code INTEGER, SPAD REAL, qc TEXT)")
            for key, arm, value, flag in list(csv.reader(source.splitlines()))[1:]:
                conn.execute("INSERT INTO readings VALUES(?,?,?,?)", (key,arm,value.replace("−","-"),flag))
            conn.commit()
            self.assertEqual(conn.execute("SELECT typeof(SPAD) FROM readings WHERE plot_id='013'").fetchone()[0],
                             "real")
        before = self.digest_input()
        self.call("init")
        self.modify(observations={"file":db.name,"table":"readings"})
        self.call("build")
        self.call("verify")
        self.assertEqual(self.digest_input(), before)
        audit = receive(self.out / "reconciliation.json")
        self.assertTrue(audit["mirrors"][0]["identical"])
        missing = {r["id"] for r in rows(self.out / "exclusions.csv") if r["reason"] == "missing_reading"}
        self.assertEqual(missing, {"012","013","014"})
        self.assertEqual([float(r["value"]) for r in rows(self.out / "analyzed.csv") if r["id"] == "015"], [-.2])
        emit(self.table, source.replace("003,1,31,pass", "003,1,31,fail"))
        self.assertIn("Source changed", str(self.call("verify",1)["issues"]))

    def test_join_logs_both_unmatched_sides_and_qc(self):
        emit(self.table, "plot_id,nitrate\n001,0\n002,3\n003,5\n004,2\n005,4\n006,ND\n007,8\n008,9\n")
        emit(self.raw / "map.tsv", "plot_id\ttreatment\tqc\n"
             "001\tdry\tpass\n002\tdry\tpass\n003\twet\tpass\n004\twet\tpass\n"
             "006\twet\tfail\n007\twet\tpass\n008\twet\tpass\n009\tdry\tpass\n")
        self.call("init")
        self.modify(unit="mg/kg")
        self.call("build")
        self.call("verify")
        reasons = [(r["id"],r["side"],r["reason"]) for r in rows(self.out / "exclusions.csv")]
        self.assertCountEqual(reasons, [("005","observation","unmatched"),("009","roster","unmatched"),
                                        ("006","observation","qc_fail"),("006","observation","missing_reading")])
        self.assertEqual(receive(self.out / "values.json")["excluded_n"], 2)
        record = rows(self.out / "analyzed.csv")[0]
        self.assertEqual((record["id"],record["arm"],float(record["value"])), ("001","dry",0))
        self.assertIn("nitrate (mg/kg)", (self.out / "response.svg").read_text(encoding="utf-8"))

    def test_three_arms_and_holm(self):
        self.data_only()
        emit(self.table, TRIAL + "013,3,48,pass\n014,3,47,pass\n015,3,46,pass\n")
        self.call("init")
        self.call("build")
        self.call("verify")
        stats = receive(self.out / "contrasts.json")["primary"]
        self.assertEqual(stats["welch"]["method"], "Welch ANOVA")
        self.assertEqual(stats["rank"]["method"], "Kruskal–Wallis")
        self.assertGreater(stats["welch"]["df"][1], 0)
        comparisons = sorted(stats["pairs"], key=lambda p:p["p"])
        self.assertEqual(len(comparisons), 3)
        self.assertAlmostEqual(comparisons[0]["holm"], min(1, 3*comparisons[0]["p"]))
        self.assertTrue(all(c["p"] <= c["holm"] <= 1 and c["p"] <= c["bh"] <= 1 for c in comparisons))
        self.assertIsNotNone(stats["levene_p"])
        self.assertTrue(all(g["shapiro_p"] is not None for g in stats["groups"]))

    def test_repeated_ids_not_double_counted(self):
        self.data_only()
        emit(self.table, TRIAL + "001,1,31,pass\n013,1,bad,pass\n,1,25,pass\n")
        self.call("init")
        self.call("build")
        self.call("verify")
        dropped = rows(self.out / "exclusions.csv")
        self.assertEqual(sum(r["reason"] == "duplicate_id" for r in dropped), 2)
        self.assertTrue({"missing_id","invalid_reading"} <= {r["reason"] for r in dropped})
        self.assertFalse(any(r["id"] == "001" for r in rows(self.out / "analyzed.csv")))

    def test_diagnostics_do_not_invent_significance(self):
        self.data_only()
        emit(self.table,"plot_id,cultivar_code,SPAD\n001,1,20\n002,1,20\n003,2,20\n004,2,20\n")
        self.call("init")
        self.call("build")
        self.call("verify")
        metrics = receive(self.out / "values.json")
        self.assertIsNone(metrics["primary_welch_p"])
        self.assertEqual(metrics["welch_stability"],"unavailable")
        self.assertIsNone(metrics["primary_levene_p"])
        self.assertNotIn("NaN", (self.out / "contrasts.json").read_text(encoding="utf-8"))

    def test_source_drift_in_nondata_file(self):
        self.data_only()
        self.call("init")
        self.call("build")
        emit(self.raw / "task.md", "Now use a different estimation strategy.")
        failure = self.call("verify",1)
        self.assertIn("Source changed", str(failure["issues"]))

    def test_edited_report_data_ledger_and_signed_figure(self):
        self.call("init")
        self.call("build")
        original_receipt = self.report.read_bytes()
        for file in ("findings.md","contrasts.json","values.json","response.svg","exclusions.csv"):
            with self.subTest(file=file):
                path = self.out / file
                original = path.read_bytes()
                if file == "findings.md":
                    path.write_bytes(original.replace(b"N = 10", b"N = 12"))
                else:
                    path.write_bytes(original[:len(original)//2])
                self.assertIn(file, str(self.call("verify",1)["issues"]))
                path.write_bytes(original)
                self.report.write_bytes(original_receipt)

    def test_reject_unbound_tokens_and_numeric_literals(self):
        self.data_only()
        self.call("init")
        for phrase in ("Sample {{not_a_metric}}", "Retained 999 plants.", "{{primary_n}", "{{ primary_n }}"):
            with self.subTest(phrase=phrase):
                self.modify(narrative=phrase)
                self.call("build", 1)
                self.assertFalse((self.out / "findings.md").exists())

    def test_prevent_bogus_configuration(self):
        self.call("init")
        pristine = receive(self.lock)
        for change in ({"fence":-1},{"fence":0},{"outputs":{"findings":"../escape.md"}},
                       {"reading":"cultivar_code"},{"quality":"SPAD"}, {"pass_values":["NA"]}):
            with self.subTest(change=change):
                emit(self.lock,dict(pristine, **change))
                self.call("build",2)
                self.assertFalse((self.out / "analyzed.csv").exists())

    def test_insufficient_post_qc_evidence(self):
        emit(self.table, "plot_id,treatment,SPAD,qc\n01,wet,4,pass\n02,wet,3,fail\n03,dry,7,pass\n04,dry,5,pass\n")
        self.call("init")
        self.call("build",1)
        self.assertEqual(rows(self.work / "qc-review.csv")[0]["id"],"02")

    def test_five_replay_checkpoints_are_never_repaired_by_verification(self):
        self.data_only()
        self.call("init")
        built = self.call("build")
        checkpoints = sorted((self.work / "checkpoints").glob("*/*.json"))
        self.assertEqual([p.name[:2] for p in checkpoints], ["01", "02", "03", "04", "05"])
        initial = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in checkpoints}
        for earlier, later in zip(checkpoints, checkpoints[1:]):
            self.assertEqual(receive(later)["previous_sha256"], hashlib.sha256(earlier.read_bytes()).hexdigest())
        self.assertEqual(built["checkpoint_sha256"], hashlib.sha256(checkpoints[-1].read_bytes()).hexdigest())
        self.call("verify")
        self.call("build")
        self.assertEqual(initial, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in checkpoints})
        checkpoints[2].write_bytes(b"{}")
        failure = self.call("verify", 1)
        self.assertIn("03-analysis", str(failure["issues"]))
        self.assertEqual(checkpoints[2].read_bytes(), b"{}")
        self.assertIn("03-analysis", str(self.call("build", 1)["issues"]))

    def test_nonstandard_utf16_headers_and_gb18030_narrative(self):
        raw = TRIAL.replace("plot_id,cultivar_code,SPAD,qc", "小区号,处理,SPAD (leaf),QC flag")
        self.table.write_bytes(raw.encode("utf-16"))
        self.case["study"] = {"observations": {"file": "rice.csv", "table": None}, "identity": "小区号",
                              "arm": "处理", "reading": "SPAD (leaf)", "quality": "QC flag"}
        emit(self.raw / "case.json", self.case)
        (self.raw / "narrative.md").write_bytes("合格小区 {{primary_n}} 个。".encode("gb18030"))
        before = self.digest_input()
        self.raw.chmod(0o555)
        self.table.chmod(0o444)
        try:
            self.call("init")
            spec = receive(self.lock)
            self.assertEqual(spec["reading"], "SPAD (leaf)")
            self.assertIn("合格小区", spec["narrative"])
            proc = subprocess.run([sys.executable, "-B", "-S", ENGINE, "build", "--source", self.raw,
                                   "--scratch", self.work, "--publish", self.out], capture_output=True, timeout=45)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            result = receive(self.report)
            self.assertEqual(result["N"], 10)
            self.assertFalse(result["all_present"])
            self.assertIn("SciPy", result["uncertainty"])
            self.assertIsNone(receive(self.out / "values.json")["primary_welch_p"])
            self.assertIn("合格小区 10 个。", (self.out / "findings.md").read_text(encoding="utf-8"))
            self.assertEqual(self.digest_input(), before)
        finally:
            self.raw.chmod(0o755)
            self.table.chmod(0o644)

    def test_standalone_check_reconstructs_qc_and_nominal_ids(self):
        self.call("init")
        self.call("build")
        cmd = [sys.executable, "-B", ENGINE.with_name("recheck_harvest.py"), "--source", self.raw,
               "--scratch", self.work, "--publish", self.out]
        audit = subprocess.run(cmd, capture_output=True, timeout=45)
        self.assertEqual(audit.returncode, 0, audit.stderr)
        table = self.out / "analyzed.csv"
        table.write_bytes(table.read_bytes().replace(b"001,", b"1,"))
        # Apply the same standalone parser to a fresh read after the ledger is changed.
        stderr = io.StringIO()
        with patch.object(sys, "argv", [str(arg) for arg in cmd[2:]]), contextlib.redirect_stderr(stderr):
            self.assertEqual(cli_entry(cmd[2])(), 1, stderr.getvalue())
        self.assertIn("Raw record changed", stderr.getvalue())

    def test_help_and_invalid_intake_checkpoint(self):
        for suffix in ([], ["init"], ["build"], ["verify"]):
            process = subprocess.run([sys.executable,"-B",ENGINE,*suffix,"--help"],capture_output=True)
            self.assertEqual(process.returncode,0,process.stderr)
            self.assertIn(b"usage",process.stdout)
        emit(self.table,"plot_id,SPAD,SPAD\n01,31,32\n")
        checkpoint = self.call("init",2)
        self.assertEqual(checkpoint["case_id"],"旱稻-0007")
