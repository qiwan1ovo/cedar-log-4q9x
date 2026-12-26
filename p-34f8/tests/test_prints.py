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

import copy
import json
import math
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

PROGRAM = Path(__file__).resolve().parents[1] / "engine" / "plotgrain.py"
SVG = "{http://www.w3.org/2000/svg}"
ASSAY = ("cultivar_code,day,SPAD,delta_C\n"
         "001,1,32,-3\n001,1,36,-1\n001,5,40,0\n001,5,44,2\n"
         "002,1,28,1\n002,1,30,2\n002,5,31,3\n002,5,35,6\n")


def unpack(path):
    return json.loads(path.read_bytes())


def emit(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False)
    path.write_bytes(data.encode("utf-8"))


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


class PrintChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        sandbox = Path(stack.enter_context(crop_workspace()))
        home = sandbox
        self.raw, self.work, self.out = [home / p for p in ("source", "scratch", "issue")]
        self.lock = self.work / "viz_spec.json"
        self.result = self.out / "result.json"
        emit(self.raw / "case.json", {"case_id": "稻田-0008", "output_contract": {}})
        emit(self.raw / "task.md", "Plot the greenhouse treatment measurements in their recorded units.")
        emit(self.raw / "a" / "gas.csv", "\ufeff" + ASSAY)

    def call(self, step, code=0):
        proc = run_engine(PROGRAM, step, self.raw, self.work, self.out)
        payload = unpack(self.result) if self.result.exists() else {}
        self.assertEqual(proc.returncode, code, (step, proc.stderr, payload))
        self.assertEqual(payload["status"], "completed" if step == "verify" and code == 0 else "partial")
        return payload


    def test_minimal_field_plan_and_closed_result_round_trip(self):
        emit(self.raw / "case.json", {"case_id": "FIELD-1", "output_contract": {
            "type": "object", "properties": {"case_id": {"type": "string"}, "N": {"type": "integer"}},
            "required": ["case_id", "N"], "additionalProperties": False}})
        plan = {"case_id": "plan-only", "notes": "Daily rice readings",
                "plots": [{"feed": {"file": "a/gas.csv", "units": "SPAD"}, "mode": "strip",
                           "horizontal": "cultivar_code", "vertical": "SPAD", "comment": "Tillering",
                           "names": {"notes": "Keep identifiers as strings"}}]}
        for phase in ("init", "build", "verify", "finalize"):
            if phase == "build":
                emit(self.lock, plan)
            run = run_engine(PROGRAM, phase, self.raw, self.work, self.out)
            self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(unpack(self.result), {"case_id": "FIELD-1", "N": 8})
        self.assertEqual(unpack(self.lock), plan)
        self.assertTrue((self.out / "crop.png").is_file())
        self.assertEqual(unpack(self.out / "crop.points.json")["N"], 8)
        self.assertFalse((self.out / "Keep identifiers as strings").exists())
        check = subprocess.run([sys.executable, "-B", PROGRAM.with_name("recheck_series.py"),
                                "--input", self.raw, "--work", self.work, "--output", self.out],
                               capture_output=True, timeout=20)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_publication_with_signed_bars_and_dynamic_contract(self):
        emit(self.raw / "case.json", {"case_id": 35, "output_contract": {
            "required_files": ["prints/temperature.svg", "prints/temperature.png", "standalone.md"],
            "result_schema": {"required": ["station", "N"]}}})
        checkpoint = self.call("init")
        self.assertEqual(checkpoint["case_id"], 35)
        self.assertIsNone(checkpoint["station"])
        spec = unpack(self.lock)
        spec["responses"]["station"] = "NE-008"
        spec["plots"][0].update(mode="bar", vertical="delta_C", whiskers="SE", dpi=300,
                                headline="Canopy cooling", xlabel="Cultivar",
                                ylabel="Temperature change (°C)")
        emit(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        self.assertEqual((result["N"], result["station"]), (8, "NE-008"))
        audit = result["plots"][0]
        self.assertEqual(audit["groups"], {"001": 4, "002": 4})
        self.assertEqual(audit["checks"]["distinct_geometries"], 2)
        stem = self.out / "prints" / "temperature.svg"
        svg = ET.parse(stem)
        ids = {el.get("id") for el in svg.iter()}
        self.assertTrue({"grain-origin", "grain-error-0", "grain-error-1"} <= ids)
        self.assertEqual(len(svg.findall(".//" + SVG + "pattern")), 2)
        self.assertIn("Temperature change (°C)", [e.text for e in svg.iter(SVG + "text")])
        if Image is None:
            self.fail("Pillow is required for print inspection")
        with Image.open(stem.with_suffix(".png")) as image:
            self.assertGreaterEqual(min(image.info["dpi"]), 300)
            self.assertGreater(image.width, 2200)
        caption = (self.out / "standalone.md").read_text(encoding="utf-8")
        for term in ("N = 8", "standard error (SE)", "001 (n = 4)", "zero baseline"):
            self.assertIn(term, caption)
        data = unpack(self.out / audit["files"]["points"])
        _, mean, error, n = data["bands"][0]["glyphs"][0]
        self.assertEqual((mean, n), (-0.5, 4))
        self.assertAlmostEqual(error, math.sqrt(13 / 3) / 2)

    def test_trend_and_empirical_distribution(self):
        self.call("init")
        spec = unpack(self.lock)
        trend = spec["plots"][0]
        trend.update(stem="timeline", mode="trend", horizontal="day", vertical="SPAD",
                     split="cultivar_code", whiskers="CI95", headline="Leaf response",
                     xlabel="Day", ylabel="Chlorophyll (SPAD)")
        ecdf = dict(trend, stem="cumulative", mode="ecdf", horizontal="SPAD", vertical=None,
                    whiskers="none", xlabel="Chlorophyll (SPAD)", ylabel="Fraction")
        counts = dict(trend, stem="frequency", mode="count", horizontal="cultivar_code",
                      vertical=None, split=None, whiskers="none", xlabel="Cultivar", ylabel="Count")
        spec["plots"] += [ecdf, counts]
        emit(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        self.assertEqual(result["N"], [8, 8, 8])
        t = unpack(self.out / "timeline.points.json")["bands"][0]["glyphs"]
        self.assertEqual([r[0] for r in t], [1, 5])
        self.assertEqual([r[1] for r in t], [34, 42])
        self.assertAlmostEqual(t[0][2], 12.706204736 * 2, places=5)
        c = unpack(self.out / "cumulative.points.json")["bands"][0]["glyphs"]
        self.assertEqual([r[1] for r in c], [.25, .5, .75, 1])
        f = unpack(self.out / "frequency.points.json")["bands"]
        self.assertEqual([cell["glyphs"][0][1] for cell in f], [4, 4])

    def test_reject_inappropriate_marks_and_silent_scale_changes(self):
        self.call("init")
        spec = unpack(self.lock)
        for bad in (dict(mode="pie"), dict(mode="bar", origin=20), dict(dpi=299),
                    dict(palette="rainbow"), dict(whiskers="SD"), dict(mode="bar", whiskers="SEM"),
                    dict(mode="bar", N=7), dict(mode="bar", stem="../escape")):
            with self.subTest(changes=bad):
                changed = copy.deepcopy(spec)
                changed["plots"][0].update(bad)
                emit(self.lock, changed)
                self.call("build", 2)
                self.assertFalse((self.out / "crop.png").exists())

    def test_missing_codes_and_sample_sd(self):
        emit(self.raw / "a" / "gas.csv", "cultivar_code,nitrate_mg_kg\n1,0\n1,16\n2,7\n2,9\n"
             "2,ND\n3,<LOD\n2,NA\n1,-999\n1,ten\n")
        self.call("init")
        spec = unpack(self.lock)
        self.assertEqual(spec["plots"][0]["N"], 4)
        spec["plots"][0].update(mode="bar", whiskers="SD", ylabel="Soil nitrate (mg/kg)")
        emit(self.lock, spec)
        self.call("build")
        self.call("verify")
        data = unpack(self.out / "crop.points.json")
        self.assertEqual(len(data["excluded"]), 5)
        self.assertEqual(data["included"][0]["y"], 0)
        self.assertAlmostEqual(data["bands"][0]["glyphs"][0][2], 8 * math.sqrt(2))

    def test_degenerate_error_group_and_malformed_csv(self):
        emit(self.raw / "a" / "gas.csv", "cultivar_code,SPAD\n3,32\n1,31\n1,29\n")
        self.call("init")
        spec = unpack(self.lock)
        spec["plots"][0].update(mode="bar", whiskers="SE")
        emit(self.lock, spec)
        self.call("build", 2)
        emit(self.raw / "a" / "gas.csv", "cultivar_code,SPAD,SPAD\n1,31,30\n")
        checkpoint = self.call("init", 2)
        self.assertEqual(checkpoint["case_id"], "稻田-0008")
        self.assertIn("headers", str(checkpoint["issues"]))

    def test_eight_cultivars_keep_eight_black_and_white_encodings(self):
        emit(self.raw / "a" / "gas.csv", "cultivar_code,SPAD\n" +
             "".join(f"{v:02d},{27 + v}\n" for v in range(1, 9)))
        self.call("init")
        spec = unpack(self.lock)
        strip = spec["plots"][0]
        spec["plots"].append(dict(strip, mode="count", stem="counts", vertical=None,
                                  ylabel="Frequency", headline="Plant counts"))
        emit(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        for item in result["plots"]:
            self.assertEqual(item["checks"]["distinct_geometries"], 8)
            self.assertEqual(item["checks"]["gray_levels"][-1], 0)

    def test_artifact_substitutions_are_detected(self):
        self.call("init")
        self.call("build")
        for suffix in (".caption.txt", ".points.json", ".svg", ".png"):
            with self.subTest(suffix=suffix):
                file = self.out / ("crop" + suffix)
                original = file.read_bytes()
                file.write_bytes(original[:len(original) // 2])
                receipt = self.call("verify", 1)
                self.assertIn(file.name, str(receipt["issues"]))
                file.write_bytes(original)

    def test_rewritten_plot_and_matching_manifest_cannot_replace_approved_print(self):
        import hashlib
        self.call("init")
        self.call("build")
        path = self.out / "crop.svg"
        altered = path.read_bytes().replace(b"</svg>", b"<!-- unapproved plot revision --></svg>")
        self.assertNotEqual(altered, path.read_bytes())
        path.write_bytes(altered)
        manifest = self.work / "print-run.json"
        record = unpack(manifest)
        record["prints"][path.name] = hashlib.sha256(altered).hexdigest()
        manifest.write_bytes((json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf8"))
        result = self.call("verify", 1)
        self.assertIn("Result fields changed", str(result["issues"]))

    def test_strip_only_offsets_colliding_observations(self):
        emit(self.raw / "a" / "gas.csv",
             "cultivar_code,SPAD\n1,20\n1,40\n1,50\n2,31\n2,31\n2,45\n")
        self.call("init")
        self.call("build")
        self.call("verify")
        first, second = unpack(self.out / "crop.points.json")["bands"]
        self.assertEqual([point[0] for point in first["glyphs"]], [0, 0, 0])
        xs = [point[0] for point in second["glyphs"] if point[1] == 31]
        self.assertEqual(len(set(xs)), 2)
        self.assertAlmostEqual(sum(xs) / 2, 1)

    def test_vector_pdf_bilingual_caption_and_ink_bounds(self):
        emit(self.raw / "case.json", {"case_id": "水稻-02", "output_contract": {
            "required_files": ["/app/output/plots/readings.pdf", "crop.png", "crop.svg"],
            "required_fields": ["N", "all_present", "uncertainty", "provenance"]}})
        self.assertFalse(self.call("init")["all_present"])
        spec = unpack(self.lock)
        spec["plots"][0].update(mode="bar", whiskers="SD", ylabel="Leaf SPAD (SPAD)")
        emit(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        self.assertTrue(result["all_present"])
        self.assertEqual(result["missing_files"], [])
        pdf = self.out / "plots" / "readings.pdf"
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        self.assertNotIn(b"/Subtype /Image", pdf.read_bytes())
        inspection = result["plots"][0]["checks"]
        self.assertIn(inspection["pdf"], ("rendered", "structure only"))
        left, top, right, bottom = inspection["png_ink_bounds"]
        width, height = inspection["dimensions"]
        self.assertGreater(min(left, top, width-right, height-bottom), 1)
        caption = (self.out / "crop.caption.txt").read_text(encoding="utf8")
        for term in ("sample standard deviation", "样本标准差", "有效记录 N = 8", "SPAD", "002 (n = 4)"):
            self.assertIn(term, caption)
        pdf.write_bytes(pdf.read_bytes()[:-100])
        self.assertIn("readings.pdf", str(self.call("verify", 1)["issues"]))

    def test_standard_library_draft_and_student_intervals(self):
        import importlib.util
        loader = importlib.util.spec_from_file_location("check_t", PROGRAM.with_name("plate_review.py"))
        review = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(review)
        for df, reference in [(1, 12.7062047364), (2, 4.3026527297), (10, 2.2281388520), (120, 1.9799304051)]:
            self.assertAlmostEqual(review.t975(df), reference, places=8)
        self.out.mkdir(exist_ok=True)
        old = self.out / "crop.png"
        old.write_bytes(b"older edition")
        for step in ("init", "build", "verify"):
            run = subprocess.run([sys.executable, "-B", "-S", PROGRAM, step, "--source", self.raw,
                                  "--scratch", self.work, "--publish", self.out], capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0 if step == "init" else 1, run.stderr)
            if step == "init":
                spec = unpack(self.lock)
                spec["plots"][0].update(mode="bar", whiskers="CI95")
                emit(self.lock, spec)
        self.assertTrue(ET.parse(self.out / "crop.svg").findall(".//" + SVG + "text"))
        self.assertGreater(unpack(self.out / "crop.points.json")["bands"][0]["glyphs"][0][2], 0)
        result = unpack(self.result)
        self.assertEqual(result["status"], "partial")
        self.assertIn("Matplotlib", result["uncertainty"])
        self.assertFalse(result["all_present"])
        self.assertCountEqual(result["missing_files"], ["crop.pdf", "crop.png"])
        self.assertEqual(old.read_bytes(), b"older edition")

    def test_integer_factor_utf16_sentinel_and_zero_variance(self):
        values = "X1,leaf N (mg/kg)\n1,0\n1,0\n2,18\n2,18\n3,21\n3,21\n1,−999.0\n3,-9.99e2\n"
        (self.raw / "a" / "gas.csv").write_bytes(values.encode("utf-16"))
        self.call("init")
        spec = unpack(self.lock)
        chart = spec["plots"][0]
        self.assertEqual((chart["horizontal"], chart["vertical"], chart["mode"], chart["N"]),
                         ("X1", "leaf N (mg/kg)", "strip", 6))
        chart.update(mode="bar", whiskers="SD")
        emit(self.lock, spec)
        self.call("build")
        self.call("verify")
        points = unpack(self.out / "crop.points.json")
        self.assertEqual(len(points["excluded"]), 2)
        self.assertEqual([b["glyphs"][0][2] for b in points["bands"]], [0, 0, 0])

    def test_large_trial_and_independent_replay_of_sample_counts(self):
        rows = [f"{i % 3 + 1},{30 + (i % 17) / 10}" for i in range(1200)]
        emit(self.raw / "a" / "gas.csv", "Cultivar code,Leaf N (mg/kg)\n" + "\n".join(rows))
        self.call("init")
        spec = unpack(self.lock)
        spec["plots"][0].update(mode="bar", whiskers="SE")
        emit(self.lock, spec)
        self.call("build")
        result = self.call("verify")
        self.assertEqual(result["N"], 1200)
        self.assertEqual(result["plots"][0]["groups"], {"1": 400, "2": 400, "3": 400})
        path = self.out / "crop.points.json"
        data = unpack(path)
        data["bands"][0]["glyphs"][0][1] += .125
        emit(path, data)
        outcome = subprocess.run([sys.executable, "-B", PROGRAM.with_name("recheck_series.py"),
                                  "--source", self.raw, "--scratch", self.work, "--publish", self.out],
                                 capture_output=True, timeout=30)
        self.assertEqual(outcome.returncode, 1)
        self.assertIn(b"Estimate drift", outcome.stderr)

    def test_entrypoint_help(self):
        for args in ([], ["init"], ["build"], ["verify"]):
            cli = subprocess.run([sys.executable, "-B", PROGRAM, *args, "--help"],
                                 capture_output=True, timeout=20)
            self.assertEqual(cli.returncode, 0, cli.stderr)
            self.assertIn(b"usage", cli.stdout.lower())
