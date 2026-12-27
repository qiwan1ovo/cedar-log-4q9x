import sys; sys.dont_write_bytecode = True

"""Paired offline field trials. OFF uses first choices, zero fill and hashes alone."""
import csv
import hashlib
import io
import json
import os
import re
import runpy
import sqlite3
import statistics
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
SVG = "{http://www.w3.org/2000/svg}"


def require(ok, detail):
    if not ok:
        raise AssertionError(detail)


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_bytes((json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode())


def cli(root, verb, *options, edition="on", failure=None):
    checker = verb == "recheck"
    script = KIT / "engine" / ("recheck_series.py" if checker else "plotgrain.py")
    args = [script, *([] if checker else [verb]), "--source", root / "input",
            "--scratch", root / edition / "work", "--publish", root / edition / "out", *options]
    out, err = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", list(map(str, args))), patch.dict(os.environ), \
            redirect_stdout(out), redirect_stderr(err):
        try:
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as stop:
            code = stop.code
    log = out.getvalue() + err.getvalue()
    require(code == 0 if failure is None else code == 1 and failure in log, (verb, code, failure, log))
    return out.getvalue()


def trial(raw):
    raw.mkdir()
    write(raw / "case.json", {"case_id": "FIELD-09", "output_contract": {"required_fields": ["station", "season"]}})
    (raw / "task.md").write_bytes(b"North, spring. Plot water gaps, grain by treatment (CI95) and cultivar strips.")
    (raw / "dictionary.txt").write_bytes(b"grain.csv: grain (g/plot); canopy.csv: water (mm), ND = missing.")
    (raw / "a_scout.csv").write_bytes(b"treatment,moisture,height\nC,22,64\nD,24,78\n")
    (raw / "grain.csv").write_bytes(b"treatment,grain\nA,73\nA,75\nA,76\nA,75.6\n"
                                    b"B,80\nB,81\nB,82\nB,83\nB,85.5\nB,ND\n")
    (raw / "canopy.csv").write_bytes(("日期,water\n" + "".join(
        f"2024-04-0{i},{v}\n" for i, v in enumerate([0, 5, "ND", 7, 6], 1))).encode())
    cultivars = list("ABCDEFGHI")
    with closing(sqlite3.connect(raw / "plots.db")) as db:
        db.executescript(f"CREATE TABLE wide(生育期 TEXT,{','.join(cultivars)});"
                         "INSERT INTO wide VALUES('W',31,32,34,33,36,35,37,39,38),"
                         "('W',33,34,35,37,38,39,40,41,42);"
                         "CREATE TABLE soil(depth REAL); INSERT INTO soil VALUES(15);")
    return [
        dict(stem="water", file="canopy.csv", mode="trend", x="日期", y="water", ylabel="Water (mm)",
             expectations=dict(require_gap_breaks=["2024-04-03"], preserve_measured_zero=True, exact_valid_n=4)),
        dict(stem="grain", file="grain.csv", mode="bar", x="treatment", y="grain", whiskers="CI95",
             expectations=dict(expected_source="grain.csv", expected_columns=["treatment", "grain"],
                               expected_groups=["A", "B"], require_zero_baseline=True, expected_whiskers="CI95")),
        dict(stem="wide", file="plots.db", table="wide", mode="strip", x="生育期", y_cols=cultivars,
             series_name="cultivar", value_name="SPAD", expectations=dict(min_valid_n=18)),
    ]


def layer(svg):
    return svg.find(".//*[@id='grain-band-0']")


def commands(svg):
    return "".join(re.findall("[ML]", layer(svg).find(SVG + "path").get("d")))


def refresh(stamp, file):
    """The OFF gate checks only the updated print manifest."""
    out = file.parent
    manifest = read(stamp)
    manifest["prints"][file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
    write(stamp, manifest)
    require(all(hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
                for name, digest in read(stamp)["prints"].items()), "Hash-only baseline failed")


def faults(root, work, out):
    stamp, receipt = work / "print-run.json", out / "result.json"
    originals = stamp.read_bytes(), receipt.read_bytes()
    detected = []
    for fault, detail in (("bridge", "trend path"), ("marker", "marker count/position"),
                          ("baseline", "bar baseline/height")):
        file = out / ("grain.svg" if fault == "baseline" else "water.svg")
        saved = file.read_bytes()
        svg = ET.fromstring(saved)
        group = layer(svg)
        path = group.find(SVG + "path")
        if fault == "bridge":
            path.set("d", path.get("d")[0] + path.get("d")[1:].replace("M", "L"))
            require(commands(svg) == "MLLL", "Missing injected bridge")
        elif fault == "marker":
            mark = next(group.iter(SVG + "use"))
            mark.set("y", str(float(mark.get("y")) + 9))
        else:
            # Move both bottom vertices, keeping a plausible rectangular bar.
            coords = path.get("d").split()
            require(coords[2] == coords[5], "Unexpected bar winding")
            coords[2] = coords[5] = str(float(coords[2]) - 9)
            path.set("d", " ".join(coords))
        file.write_bytes(ET.tostring(svg))
        refresh(stamp, file)
        for step in ("verify", "recheck"):
            cli(root, step, failure=detail)
        detected.append(fault)
        file.write_bytes(saved)
        stamp.write_bytes(originals[0])
        receipt.write_bytes(originals[1])
    return detected


def baseline(root, trend, bars):
    summary = cli(root, "inspect", edition="off")
    draft = root / "off/work"
    digest = (draft / "plot_digest.md").read_text(encoding="utf8")
    require("WARNING" in summary and "task.md" in summary and len(summary.splitlines()) <= 35, summary)
    require(all(word in digest for word in ("WARNING", "dictionary.txt", "日期", "date", "生育期",
            "canopy.csv", "grain.csv", "a_scout.csv", "plots.db", "wide", "soil", "depth", "ND")), digest)

    # Challenge run/verify with a real connected line before testing each rule in isolation.
    blind = read(draft / "plot.starter.json")["plots"][0]
    require((blind["feed"]["file"], blind["vertical"]) == ("a_scout.csv", "moisture"), blind)
    connected = dict(trend, gap_policy="connect")
    bad = {"plots": [blind, connected]}
    lock = draft / "viz_spec.json"
    write(lock, bad)
    cli(root, "run", edition="off", failure="require_gap_breaks")
    rejected = read(root / "off/out/result.json")
    missing = rejected["output_contract_check"]["missing_fields"]
    require(sorted(missing) == ["season", "station"] and not rejected["contract_valid"], rejected)
    before = commands(ET.parse(root / "off/out/water.svg"))
    del connected["expectations"]
    write(lock, bad)
    cli(root, "recheck", edition="off")
    # Add one external constraint at a time to the otherwise self-consistent wrong edition.
    violations = []
    for index, key in [(0, "expected_source"), (0, "expected_columns"), (0, "expected_groups"),
                       (1, "require_gap_breaks")]:
        panel = bad["plots"][index]
        panel["expectations"] = {key: (bars, trend)[index]["expectations"][key]}
        write(lock, bad)
        cli(root, "recheck", edition="off", failure="Expectation failed: " + key)
        violations.append(key)
        del panel["expectations"]

    return before, violations, missing


def evaluate(root):
    raw, work, out = root / "input", root / "on/work", root / "on/out"
    trend, bars, wide = trial(raw)
    plan = root / "approved.json"
    write(plan, {"plots": [trend, bars, wide], "responses": {"station": "North", "season": "spring"}})
    cli(root, "run", "--plan", plan)
    cli(root, "recheck")
    receipt = read(out / "result.json")
    require(receipt["status"] == "completed" and receipt["contract_valid"], receipt)
    replay = root / "replay"
    replay.mkdir()
    # The replay process reads only the immutable sources and the exported script.
    args = [sys.executable, "-B", out / "reproduce.py", "--kit-home", KIT, "--source", raw,
            "--scratch", replay / "work", "--publish", replay / "out"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        redraw = pool.submit(subprocess.run, args, cwd=replay, capture_output=True, timeout=45, env=os.environ.copy())
        before, violations, missing = baseline(root, trend, bars)
        water = read(out / "water.points.json")
        svg = ET.parse(out / "water.svg")
        after = commands(svg)
        markers = len(list(layer(svg).iter(SVG + "use")))
        gap = water["bands"][0]["gaps"]
        require((before, after, markers, water["measured_zero_count"]) == ("MLLL", "MLML", 4, 1)
                and len(gap) == 1 and gap[0]["reason"] == "sampled_missing", water)
        data = read(out / "grain.points.json")
        a, b = [band["glyphs"][0][1] for band in data["bands"]]
        with (raw / "grain.csv").open(encoding="utf8") as stream:
            filled = statistics.fmean(float(r["grain"]) if r["grain"] != "ND" else 0
                                      for r in csv.DictReader(stream) if r["treatment"] == "B")
        means = [round(v, 2) for v in (a, b, filled, filled - a, b - a)]
        require(means == [74.90, 82.30, 68.58, -6.32, 7.40], means)
        caption = (out / "grain.caption.txt").read_text(encoding="utf8")
        require(all(term in caption for term in ("raw_rows = 10", "N = 9", "A (n = 4)", "B (n = 5)",
                "Excluded 1", "missing markers = 1", "Group mean differences alone do not establish statistical significance.",
                "组间均值差异本身不代表统计学显著性")), caption)
        expanded = read(out / "wide.points.json")
        require(len(expanded["bands"]) == 9 and expanded["N"] == 18 and
                len({(p["record"], p["source_column"]) for p in expanded["included"]}) == 18, expanded)
        detected = faults(root, work, out)
        path = out / "grain.points.json"
        saved = path.read_bytes()
        data["bands"][0]["glyphs"][0][2] += 0.5
        write(path, data)
        refresh(work / "print-run.json", path)
        cli(root, "recheck", failure="Error bar drift")
        detected.append("CI95")
        path.write_bytes(saved)
        refresh(work / "print-run.json", path)

        proc = redraw.result()
    require(proc.returncode == 0, (proc.stdout, proc.stderr))
    cli(root, "verify", edition="replay")
    same = [name for name in receipt["artifacts"] if name.endswith((".points.json", ".caption.txt")) and
            (out / name).read_bytes() == (replay / "out" / name).read_bytes()]
    require(len(same) == 6 and read(replay / "out/result.json")["artifacts"].keys() == receipt["artifacts"].keys(), same)
    return dict(paths=[before, after], markers=markers, means=means, caught=detected, violations=violations,
                missing=missing, wide_groups=len(expanded["bands"]), replayed=len(same) // 2)


def measure():
    with tempfile.TemporaryDirectory(prefix="field_ablation_", dir=KIT) as folder:
        return evaluate(Path(folder))


if __name__ == "__main__":
    start = time.perf_counter()
    result = measure()
    off, on = result["paths"]
    a, b, filled, naive, correct = result["means"]
    print("| Offline field trial | OFF | Plotgrain ON |")
    print("|---|---:|---:|")
    print(f"| Trend ({result['markers']} markers) | {off} | {on} |")
    print(f"| False bridges prevented | 0 | {off.count('L') - on.count('L')} |")
    print(f"| B mean (A = {a:.2f}) | {filled:.2f} | {b:.2f} |")
    print(f"| B minus A | {naive:+.2f} | {correct:+.2f} |")
    print(f"| Sign reversals avoided | 0 | {int(naive * correct < 0)} |")
    print(f"| Rehashed SVG marker / baseline faults caught | 0 / 0 | "
          f"{result['caught'].count('marker')} / {result['caught'].count('baseline')} |")
    print(f"| CI95 half-width faults caught | 0 | {result['caught'].count('CI95')} |")
    print(f"| Task deviations / missing fields caught | 0 / 0 | {len(result['violations'])} / {len(result['missing'])} |")
    print(f"| Fresh replay (figures) | not run | {result['replayed']}/3 ({result['replayed'] / 3:.0%}) |")
    print(f"PASS in {time.perf_counter() - start:.2f}s. OFF uses first choices, zero fill and file hashes only.")
    print("Limits: source transcription, independent biological replicates and externally supplied "
          "significance letters require original records and human review.")
