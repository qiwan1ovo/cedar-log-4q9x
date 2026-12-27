import sys; sys.dont_write_bytecode = True

import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
module = importlib.util.spec_from_file_location("plotgrain", KIT / "engine" / "plotgrain.py")
pg = importlib.util.module_from_spec(module)
module.loader.exec_module(pg)


class FieldRules(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=KIT)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.raw, self.work, self.out = (root / part for part in ("raw", "work", "output"))
        self.raw.mkdir()
        pg.store_bytes(self.raw / "case.json", {"case_id": "Wheat"})
        (self.raw / "task.md").write_bytes(b"Check response to irrigation by stage.")
        self.csv = self.raw / "field.csv"

    def invoke(self, verb, plan=None, expected=0):
        args = ["plotgrain", verb, "--input", self.raw, "--work", self.work, "--output", self.out]
        if plan:
            path = self.work / "approved.json"
            pg.store_bytes(path, plan)
            args.extend(["--spec", path])
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", list(map(str, args))), patch.dict(os.environ), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(pg.main(), expected, stderr.getvalue())
        self.assertLessEqual(len(stdout.getvalue().splitlines()), 35)
        return stdout.getvalue() if verb == "inspect" else pg.read(self.out / "result.json")

    def test_starter_warning_and_selected_endpoint(self):
        self.csv.write_bytes(b"treatment,water,grain\nA,1,0\nB,2,ND\nC,3,7\n")
        self.assertIn("task.md", self.invoke("inspect"))
        digest = (self.work / "plot_digest.md").read_text(encoding="utf8")
        self.assertIn("|grain|numeric|2|1|ND|1|2|", digest)
        for result in (self.invoke("run"), self.invoke("verify")):
            self.assertTrue(any("Automatic draft" in w and "task.md" in w for w in result["warnings"]))
        panel = dict(file="field.csv", mode="strip", x="treatment", y="grain")
        result = self.invoke("run", dict(plots=[panel], expectations={"expected_columns": {"y": "grain"}}))
        self.assertEqual(result["N"], 2)
        self.assertFalse(any("Automatic draft" in w for w in result["warnings"]))

    def test_shared_x_custom_codes_and_valid_replicates(self):
        self.csv.write_bytes(b"day,group,SPAD\n0,A,ND\n1,A,0\n1,A,2\n2,A,lost\n3,A,4\n3,A,6\n"
                             b"3,A,bad\n4,A,7\n4,A,9\n1,B,1\n1,B,3\n3,B,4\n3,B,6\n4,B,5\n4,B,7\n")
        panel = dict(file="field.csv", mode="trend", x="day", group="group", y="SPAD",
                     missing_tokens=["LOST"], whiskers="SE")
        for policy in ("break_missing", "break_shared_x", "connect"):
            panel["gap_policy"] = policy
            if policy == "break_shared_x":
                panel["expectations"] = {"require_gap_breaks": [{"x": 2, "group": "B"}]}
            else:
                panel.pop("expectations", None)
            self.invoke("run", dict(plots=[panel]))
            data = pg.read(self.out / "crop.points.json")
            a, b = data["bands"]
            self.assertEqual((a["n"], a["raw_records"], a["measured_zero_count"]), (6, 9, 1))
            self.assertEqual(a["excluded_summary"], {"missing": 2, "invalid_number": 1})
            self.assertEqual([g["x"] for g in a["gaps"]], [] if policy == "connect" else [0, 2])
            self.assertEqual(b["absent"], [0, 2])
            self.assertEqual([g["reason"] for g in b["gaps"]], ["absent"]*2 if policy == "break_shared_x" else [])
            self.assertEqual(data["excluded"][1]["state"], "sampled_missing")
            self.assertEqual(data["excluded"][1]["record"], 5)
            self.assertEqual(a["glyphs"][0], [1, 1, 1, 2])

    def test_wide_timestamp_scatter_and_font_warning(self):
        self.csv.write_bytes("日期,处理1,T1\n2024/03/04,0,2\n2024-03-05 10:30,3,4\n"
                             "2024-03-05 10:31:01,5,-888\n-888,2,2\n".encode())
        panel = dict(file="field.csv", mode="scatter", x="日期", y_cols=["处理1", "T1"], missing_tokens=["-888"])
        with patch.object(pg, "CJK_FACES", ()):
            result = self.invoke("run", dict(plots=[panel], expectations={"exact_valid_n": 5}))
        self.assertIn("cjk_font_fallback", str(result["warnings"]))
        data = pg.read(self.out / "crop.points.json")
        self.assertEqual([v for _, v in data["date_ticks"]], ["2024-03-04", "2024-03-05 10:30:00", "2024-03-05 10:31:01"])
        self.assertEqual(data["excluded"][0]["source_column"], "T1")
        self.assertEqual(data["excluded"][0]["causes"]["T1"]["token"], "-888")

    def test_top_level_required_answer_and_fresh_replay(self):
        import subprocess
        pg.store_bytes(self.raw / "case.json", {"case_id": "Wheat", "required_fields": ["station"]})
        self.csv.write_bytes(b"treatment,grain\nA,2\nB,3\n")
        self.invoke("inspect")
        self.assertIn("station", (self.work / "plot_digest.md").read_text(encoding="utf8"))
        self.assertEqual(self.invoke("run", expected=1)["output_contract_check"]["needs_agent_mapping"], ["station"])
        answers = self.work / "answers.json"
        pg.store_bytes(answers, {"station": "north"})
        destination = self.work.parent / "redraw"
        common = ["--source", self.raw, "--finalize-values", answers]
        for command in ([KIT / "engine" / "plotgrain.py", "finalize", "--scratch", self.work, "--publish", self.out],
                        [self.out / "reproduce.py", "--kit-home", KIT, "--scratch", self.work.parent / "blank",
                         "--publish", destination]):
            proc = subprocess.run([sys.executable, "-B", *command, *common], cwd=self.raw.parent,
                                  capture_output=True, timeout=45)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        for output in (self.out, destination):
            result = pg.read(output / "result.json")
            self.assertEqual((result["status"], result["station"]), ("completed", "north"))

    def test_sixteen_categories_and_group_diagnostics(self):
        panel = dict(file="field.csv", mode="strip", x="cultivar", y="SPAD")
        trial = "cultivar,SPAD\n" + "".join(f"C{i},{i + 20}\n" for i in range(16))
        self.csv.write_bytes(trial.encode())
        result = self.invoke("run", dict(plots=[panel]))
        self.assertEqual(result["plots"][0]["checks"]["distinct_geometries"], 16)
        self.assertIn("readability", str(result["warnings"]))
        self.csv.write_bytes((trial + "C16,36\n").encode())
        self.invoke("init")
        self.assertIn("Facet", str(self.invoke("run", dict(plots=[panel]), 2)["issues"]))
        self.csv.write_bytes(b"cultivar,SPAD\nCK,5\nCK,7\nT1,8\n")
        self.invoke("init")
        for kind in ("SD", "SE", "CI95"):
            failed = self.invoke("run", dict(plots=[dict(panel, mode="bar", whiskers=kind)]), 2)
            for term in ("T1", "n=1", 'whiskers="none"', "strip"):
                self.assertIn(term, str(failed["issues"]))

    def test_fallback_break_and_zero_guard(self):
        self.csv.write_bytes(b"day,SPAD\n1,0\n2,5\n3,ND\n4,7\n5,6\n")
        panel = dict(file="field.csv", mode="trend", x="day", y="SPAD")
        tables = pg.survey(self.raw, pg.inventory(self.raw))
        spec = pg.complete_plan(dict(plots=[panel]), tables)["plots"][0]
        points = pg.derive(spec, tables["field.csv", None], "trial")
        svg = ET.fromstring(pg.proof.draft_svg(spec, points))
        lines = [e for e in svg if e.tag.endswith("}line") and e.get("stroke") == pg.COLORS[0]]
        self.assertEqual(len(lines), 2)
        self.assertEqual(len([e for e in svg if e.tag.endswith("}polygon")]), 4)
        with self.assertRaisesRegex(ValueError, "measured zero"):
            pg.derive(dict(spec, missing_tokens=["-0.0"]), tables["field.csv", None], "trial")
