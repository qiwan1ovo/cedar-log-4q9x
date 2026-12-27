"""Offline comparison against a short listwise CSV analysis and six fault injections."""
import sys
sys.dont_write_bytecode = True

import csv
import hashlib
import importlib.util
import io
import json
import math
import os
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "harvest_trace.py"
MODULE = importlib.util.spec_from_file_location("harvest_trace", ENTRY)
engine = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(engine)

REQUIRED = ["values.json", "findings.md", "analyzed.csv"]
EVIDENCE = REQUIRED + ["cleaned_data.csv", "result.json", "contrasts.json", "reconciliation.json", "members.json",
                       "exclusions.json", "exclusions.csv", "study_spec.json", "reproduce.py"]
STAGES = ("inspect", "init", "build", "verify", "finalize")
QUICK_STAGES = ("inspect", "run")
NOTICE = "仅本机合成对照，不替代平台正式对照"


def write(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8"))


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


def describe(name, column, **extra):
    return dict(name=name, method="describe", reading=column, **extra)


def fixture(name, fields, rows, tests, oracle, required=None, database=None, **study):
    required = required or REQUIRED
    config = {"observations": {"file": "plots.csv"}, "roster": None,
              "identity": "id" if "id" in fields else None, "reading": None, "tests": tests, **study}
    contract = {"required_files": required, "allowed_files": sorted(set(required + EVIDENCE))}
    case = {"case_id": name, "study": config, "output_contract": contract}
    return {"name": name, "fields": fields, "rows": rows, "case": case,
            "oracle": oracle, "required": required, "database": database}


def fixtures():
    xy = [(1, 1, 10), (2, 1, 10), (3, 2, 13), (4, 2, 18), (5, 3, 20), (6, 4, "")]
    yield fixture("per_endpoint", ["id", "x", "y"], xy, [describe("y", "y"), describe("x", "x")],
                  {"y_n": 5, "y_mean": 14.2, "x_n": 6, "x_mean": 13/6}, reading="y")
    headings = ["arm", "x", "y"]
    plots = [("A", 1, 10), ("A", 1, 10), ("B", 2, 13), ("B", 2, 18), ("C", 3, 20), ("C", 4, 25)]
    yield fixture("replicate_rows", headings, plots, [describe("yield", "y")],
                  {"yield_n": 6, "yield_mean": 16.})
    yield fixture("rank_five", ["x", "y"], [(i, i*i) for i in range(1, 6)],
                  [{"method": "spearman", "name": "rank", "x": "x", "y": "y"}],
                  {"rank_n": 5, "rank_estimate": 1., "rank_p": 2/120, "rank_p_method": "exact_permutation"})
    yield fixture("contract_aliases", ["x", "y"], [(1, 10), (2, 12), (3, 14)],
                  [describe("yield", "y")], {"yield_n": 3, "yield_mean": 12.},
                  required=["report.md", "analysis-report.md", "tables/cleaned.csv", "metrics.json",
                            "figures/comparison.svg"])
    for name, grouped, changed, required in (
        ("sql_match", False, False, True), ("sql_block", False, True, True),
        ("sql_optional", False, True, False), ("group_match", True, False, True),
        ("group_block", True, True, True)):
        db = [(a, y) for a, _, y in plots]
        if changed:
            db[-1] = ("C", 31)
        check = {"file": "stations.sqlite", "sql": "SELECT AVG(y) AS m FROM t",
                 "metrics": {"m": "values.yield_mean"}, "required": required}
        if grouped:
            check.update(sql="SELECT arm, AVG(y) AS m FROM t GROUP BY arm", group_column="arm",
                         metrics={"m": "contrasts.tests.yield.groups_by_arm.{group}.mean"})
        oracle = {"yield_mean": 16., "checks": 3 if grouped else 1,
                  "differences": ({"A": 0., "B": 0., "C": 3. if changed else 0.} if grouped
                                  else {"overall": 1. if changed else 0.}),
                  "metrics_reconciled": not (changed and required)}
        if not required:
            oracle["warning"] = True
        # Unique plot IDs isolate the SQL check from the duplicate-row experiment.
        keyed = [(i, *row) for i, row in enumerate(plots, 1)]
        yield fixture(name, ["id", *headings], keyed, [describe("yield", "y", arm="arm")], oracle,
                      database=db, reconcile_checks=[check])
    # Orthogonal binary factors with balanced replicates. z = x + t/20,
    # y = 5 + 2x - z + e/10. Explained variance is 1 + 1/400.
    rows = []
    for i in range(1000):
        x, t, e = [1 if i & bit else -1 for bit in (1, 2, 4)]
        z = x + .05*t
        rows.append((i+1, x, z, 5+2*x-z+.1*e))
    yield fixture("ols_1000", ["id", "x", "z", "y"], rows,
                  [{"method": "ols", "name": "fit", "reading": "y", "predictors": ["x", "z"]}],
                  {"fit_n": 1000, "fit_estimate": 2., "fit_r_squared": 1.0025/1.0125, "vif_x": 401.})
    columns = [f"trait_{j}" for j in range(1, 14)] + ["arm", "soil", "season"]
    features = [[(i*(j+3)+i*i+j*j)%101 for j in range(13)] +
                ["ABC"[i%3], ["clay", "silt"][i%2], "early" if i<15 else "late"] for i in range(30)]
    yield fixture("matrix_13", columns, features + [features[0]], [{"name": "scan", "method": "exploratory"}],
                  {"scan_n": 31, "columns": 13, "pearson_pairs": 78, "spearman_pairs": 78})
    groups = [("A", y) for y in (4, 6, 8)] + [("B", y) for y in (10, 11, 12)]
    for reverse in (False, True):
        fields, rows = (["y", "arm"], [r[::-1] for r in groups[::-1]]) if reverse else (["arm", "y"], groups)
        yield fixture("order_reversed" if reverse else "order_original", fields, rows,
                      [{"name": "arms", "method": "welch_t", "arm": "arm", "reading": "y"}],
                      {"arms_difference": -5., "arms_contrast_direction": "A - B"})
    yield fixture("precision", ["y"], [(0.0004,), (0.0006,)], [describe("yield", "y")],
                  {"yield_mean": .0005, "printed_0.0005": True})
    yield fixture("cleaning", ["plot", "x", "y"],
                  [("a", 1, 10), ("a", 1, 10), ("b", 2, 20), ("c", "", 30), ("d", 4, 40), ("e", 5, -1)],
                  [describe("x", "x")], {"x_n": 4, "x_mean": 2.25, "funnel": [6, 5, 4, 4, 4]},
                  cleaning_steps=[{"action": "filter", "column": "y", "op": ">", "value": 0},
                                  {"action": "deduplicate", "subset": ["plot"], "keep": "first"},
                                  {"action": "impute", "columns": ["x"], "strategy": "median"},
                                  {"action": "bin", "column": "x", "thresholds": [2], "output": "band"}])


def prepare(root, job):
    raw = root / "input"
    raw.mkdir(parents=True)
    write(raw / "case.json", job["case"])
    (raw / "task.md").write_bytes(b"Check the prespecified field endpoints and deliver the named files.")
    with (raw / "plots.csv").open("w", newline="\n", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(job["fields"])
        writer.writerows(job["rows"])
    if job["database"] is not None:
        with closing(sqlite3.connect(raw / "stations.sqlite")) as db:
            db.execute("CREATE TABLE t(arm TEXT, y REAL)")
            db.executemany("INSERT INTO t VALUES (?, ?)", job["database"])
            db.commit()
    return raw


def baseline(raw, out):
    """Fixed-name CSV script with one global complete-case set and encounter-order contrasts."""
    study = read(raw / "case.json")["study"]
    with (raw / "plots.csv").open(newline="", encoding="utf-8") as stream:
        rows = [dict(items) for items in dict.fromkeys(tuple(row.items()) for row in csv.DictReader(stream)
                                                      if all(row.values()))]
    values = {}
    for q in study["tests"]:
        key, method = q["name"] + "_", q["method"]
        values[key+"n"] = len(rows)
        y = [float(r[q["reading"]]) for r in rows] if "reading" in q else []
        if method == "describe":
            values[key+"mean"] = statistics.fmean(y)
        elif method == "spearman":
            from scipy.stats import spearmanr
            estimate, p = spearmanr(*[[float(r[q[c]]) for r in rows] for c in ("x", "y")])
            values.update({key+"estimate": float(estimate), key+"p": float(p), key+"p_method": "asymptotic_t"})
        elif method == "welch_t":
            from scipy.stats import ttest_ind
            levels = list(dict.fromkeys(r[q["arm"]] for r in rows))
            a, b = [[v for v, r in zip(y, rows) if r[q["arm"]] == g] for g in levels]
            values[key+"p"] = float(ttest_ind(a, b, equal_var=False).pvalue)
            values[key+"difference"] = statistics.fmean(a) - statistics.fmean(b)
            values[key+"contrast_direction"] = " - ".join(levels)
        elif method == "ols":
            import numpy as np
            x = np.array([[float(r[c]) for c in q["predictors"]] for r in rows])
            design = np.column_stack((np.ones(len(rows)), x))
            beta = np.linalg.lstsq(design, y, rcond=None)[0]
            values[key+"estimate"] = float(beta[1])
            values[key+"r_squared"] = 1-float(np.sum((y-design@beta)**2)/np.sum((y-np.mean(y))**2))
            values["vif_x"] = float(np.linalg.inv(np.corrcoef(x.T))[0, 0])
        elif method == "exploratory":
            import numpy as np
            from scipy.stats import spearmanr
            columns = []
            for c in rows[0]:
                try:
                    columns.append([float(r[c]) for r in rows])
                except ValueError:
                    continue
            values["columns"] = len(columns)
            for label, mat in (("pearson", np.corrcoef(columns)), ("spearman", spearmanr(columns, axis=1)[0])):
                values[label+"_pairs"] = int(np.isfinite(mat[np.triu_indices(len(mat), 1)]).sum())
    out.mkdir()
    write(out / "values.json", values)
    findings = "\n".join(f"{k} = {v:.2f}" if isinstance(v, float) else f"{k} = {v}"
                         for k, v in values.items())
    (out / "findings.md").write_bytes(findings.encode("utf-8"))
    with (out / "analyzed.csv").open("w", newline="\n", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    write(out / "result.json", {"status": "completed"})
    return {}, {}


def pipeline(raw, out, stages, timings):
    work = out.parent / (out.name + "_review")
    codes, messages = {}, {}
    for stage in stages:
        args = [str(ENTRY), stage, "--source", str(raw), "--scratch", str(work), "--publish", str(out)]
        log, stdout = io.StringIO(), io.StringIO()
        started = time.perf_counter()
        with patch.object(sys, "argv", args), patch.dict(os.environ), redirect_stderr(log), redirect_stdout(stdout):
            codes[stage] = engine.main()
        if timings is not None:
            timings[stage] = round(time.perf_counter() - started, 6)
        if stage == "run":
            report = json.loads(stdout.getvalue())
            receipt = read(out / "result.json")
            for key in ("status", "contract_valid", "metrics_reconciled", "N", "missing_files"):
                if report[key] != receipt[key]:
                    raise ValueError("run summary differs from receipt: " + key)
            if sorted(report["artifacts"]) != sorted(receipt["artifacts"]):
                raise ValueError("run summary has a different publication list")
            with (out / "cleaned_data.csv").open(encoding="utf-8", newline="") as stream:
                table = csv.DictReader(stream)
                if table.fieldnames != report["cleaned_columns"] or len(list(table)) != report["cleaned_rows"]:
                    raise ValueError("run summary has different wide-table dimensions")
            tests = read(out / "contrasts.json")["tests"]
            if set(report["tests"]) != set(tests) or any(
                    report["tests"][name][key] != test[key] for name, test in tests.items()
                    for key in ("method", "n", "p")):
                raise ValueError("run summary has different question statistics")
            if codes[stage]:
                log.write(" ".join(map(str, report["issues"])))
        elif codes[stage]:
            log.write(stdout.getvalue())
        if codes[stage]:
            messages[stage] = log.getvalue().replace(str(out.parent), "<fixture>").strip()
            if stage in ("inspect", "init") or stage == "build" and not (work / "study-edition.json").exists():
                break
    return codes, messages


def complete(raw, out, timings=None):
    return pipeline(raw, out, STAGES, timings)


def quick(raw, out, timings=None):
    return pipeline(raw, out, QUICK_STAGES, timings)


def check_wide(job, out, receipt):
    """Compare every row to the fixture, independently of the member table and engine cleaning code."""
    path = out / "cleaned_data.csv"
    if not path.is_file():
        return None, ["Missing cleaned_data.csv"]
    data = path.read_bytes()
    errors = []
    if b"\r" in data or data.startswith(b"\xef\xbb\xbf"):
        errors.append("Wide table must use plain UTF-8 and LF")
    table = csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""))
    actual = list(table)
    columns = list(job["fields"])
    expected = [dict(zip(columns, map(str, row))) for row in job["rows"]]
    if job["case"]["study"]["identity"] is None:
        for record, row in enumerate(expected, 2):
            row["source_record"] = str(record)
        columns.append("source_record")
    if job["name"] == "cleaning":
        # Positive y, first specimen per plot, median replacement, then split at x = 2.
        expected = [expected[i] for i in (0, 2, 3, 4)]
        columns[-1:-1] = ["imputed_x", "band"]
        for row in expected:
            row["imputed_x"] = "0" if row["x"] else "1"
            row["x"] = row["x"] or "2.0"
            row["band"] = "1" if float(row["x"]) >= 2 else "0"
    if table.fieldnames != columns:
        errors.append("Wide-table source or derived columns differ")
    if actual != expected:
        errors.append(f"Wide-table values or row order differ (expected {len(expected)}, found {len(actual)})")
    if receipt.get("artifacts", {}).get(path.name) != hashlib.sha256(data).hexdigest():
        errors.append("Wide-table hash differs from receipt")
    if "tables/cleaned.csv" in job["required"]:
        alias = out / "tables/cleaned.csv"
        if not alias.is_file() or alias.read_bytes() != data:
            errors.append("Cleaned alias differs from wide table")
    return len(actual), errors


# One replacement per run. The source, approved plan, independent verifier and
# scoring function are held constant. Overrides never enter the released engine.
ABLATIONS = {
    "replicate_rows": "Collapse identical source rows without a key.",
    "per_endpoint": "Discard globally incomplete rows before selecting either endpoint.",
    "rank_five": "Use the asymptotic t tail even for five ranked pairs.",
    "sql_block": "Ignore the required SQL release flag, retaining the recorded discrepancy.",
    "contract_aliases": "Disable automatic inference of published roles.",
    "cleaning": "Bypass all declared cleaning operations."
}


@contextmanager
def disabled(name):
    clean, select = engine.inputs.clean, engine.field.selection
    correlation, reconcile = engine.field.correlation, engine.crosscheck.evaluate

    def collapse(records, spec):
        seen = {}
        for pos, row in records:
            seen.setdefault(tuple(row.items()), (pos, row))
        return clean(list(seen.values()), spec)

    def listwise(spec, plan, observed, *args):
        complete_rows = [(i, r) for i, r in observed if all(not engine.inputs.is_missing(v) for v in r.values())]
        return select(spec, plan, complete_rows, *args)

    def asymptotic(xs, ys, mode, stats):
        result = correlation(engine.field.rank_scores(xs), engine.field.rank_scores(ys), "pearson", stats)
        return dict(result, p_method="asymptotic_t")

    def bypass(*args, **kwargs):
        return dict(reconcile(*args, **kwargs), metrics_reconciled=True)

    replacements = {
        "replicate_rows": (engine.inputs, "clean", collapse),
        "per_endpoint": (engine.field, "selection", listwise),
        "rank_five": (engine.field, "correlation", asymptotic),
        "sql_block": (engine.crosscheck, "evaluate", bypass),
        "contract_aliases": (engine.delivery, "infer_role", lambda _: None),
        "cleaning": (engine.inputs, "clean", lambda records, spec: clean(records, dict(spec, cleaning_steps=[])))
    }
    with patch.object(*replacements[name]):
        yield


def measured(out, keys):
    values = read(out / "values.json")
    tests = read(out / "contrasts.json").get("tests", {})
    sheet = read(out / "reconciliation.json")
    if "fit" in tests:
        values["vif_x"] = tests["fit"].get("vif", {}).get("x")
    if "scan" in tests:
        scan = tests["scan"]
        values["columns"] = len(scan.get("columns", []))
        for mode in ("pearson", "spearman"):
            values[mode+"_pairs"] = sum(pair.get("estimate") is not None for pair in scan.get(mode, []))
    if "reconciliation_checks" in sheet:
        checks = sheet["reconciliation_checks"]
        values.update(checks=len(checks), differences={c.get("group") or "overall": c.get("difference") for c in checks},
                      metrics_reconciled=sheet["metrics_reconciled"])
    if sheet.get("cleaning_ledger"):
        steps = sheet["cleaning_ledger"]
        values["funnel"] = [steps[0]["before_n"]] + [s["after_n"] for s in steps]
    report = out / "findings.md"
    values["printed_0.0005"] = report.exists() and "0.0005" in report.read_text(encoding="utf-8")
    values["warning"] = bool(read(out / "result.json").get("warnings"))
    return {key: values.get(key) for key in keys}


def same(expected, actual):
    if type(expected) in (float, int):
        return type(actual) in (float, int) and math.isclose(expected, actual, rel_tol=1e-9, abs_tol=1e-12)
    return expected == actual


def evaluate(job, raw, out, procedure):
    timings = {}
    started = time.perf_counter()
    try:
        codes, messages = (procedure(raw, out, timings) if procedure in (complete, quick)
                           else procedure(raw, out))
    except Exception as exc:
        codes, messages = {"runtime": 1}, {"runtime": f"{type(exc).__name__} {exc}"}
    elapsed = sum(timings.values()) if timings else time.perf_counter()-started
    oracle = job["oracle"]
    actual = measured(out, oracle)
    wrong = [{"metric": key, "expected": v, "observed": actual[key]} for key, v in oracle.items()
             if not same(v, actual[key])]
    receipt = read(out / "result.json")
    status = receipt.get("status", "no receipt")
    blocked = oracle.get("metrics_reconciled") is False
    target = "partial" if blocked else "completed"
    missing = [n for n in job["required"] if not (out / n).is_file() or not (out / n).stat().st_size]
    integrity = []
    if procedure in (complete, quick):
        for name in set(job["required"]) - set(missing):
            if hashlib.sha256((out / name).read_bytes()).hexdigest() != receipt.get("artifacts", {}).get(name):
                integrity.append(name)
    errors = []
    if status != target:
        errors.append(f"Expected {target}, found {status}")
    cleaned_rows, wide_errors = None, []
    if procedure in (complete, quick):
        cleaned_rows, wide_errors = check_wide(job, out, receipt)
        errors.extend(wide_errors)
        if receipt.get("contract_valid") is not (not blocked) or receipt.get("all_present") is not True:
            errors.append("Contract decision or file presence differs from the oracle")
        if "metrics_reconciled" in oracle and receipt.get("metrics_reconciled") != oracle["metrics_reconciled"]:
            errors.append("Release metric gate differs from the source comparison")
        stages = QUICK_STAGES if procedure == quick else STAGES
        if not all(stage in codes and bool(codes[stage]) == (blocked and stage in ("verify", "finalize", "run"))
                   for stage in stages):
            errors.append("Unexpected command exit codes")
    failures = bool(wrong or missing or errors or integrity)
    return {"observed": actual, "status": status, "primary_correct": not wrong,
            "cleaned_rows": cleaned_rows, "wide_table_valid": cleaned_rows is not None and not wide_errors,
            "stage_seconds": timings,
            "required_n": len(job["required"]), "present_n": len(job["required"])-len(missing),
            "false_completed": status == "completed" and failures,
            "manual_rewrite_steps": int(bool(wrong)) + len(missing) + len(integrity) + int(bool(errors)),
            "elapsed_seconds": round(elapsed, 6), "exit_codes": codes, "command_diagnostics": messages,
            "failures": {"metrics": wrong, "missing_files": missing, "binding_errors": sorted(integrity),
                         "release": errors}, "passed": not failures}


def reproduced(name, off):
    """An unrelated crash cannot count as reproducing a field error."""
    if off["passed"] or "runtime" in off["exit_codes"]:
        return False
    checks = {
        "replicate_rows": {"yield_n": 5, "yield_mean": 17.2},
        "per_endpoint": {"x_n": 5, "x_mean": 1.8, "y_n": 5},
        "rank_five": {"rank_p": 0., "rank_p_method": "asymptotic_t"},
        "sql_block": {"metrics_reconciled": True, "differences": {"overall": 1.}},
        "cleaning": {"x_n": 5, "x_mean": 2.6, "funnel": None},
    }
    if name == "contract_aliases":
        return (off["present_n"] == 0 and "Assign output names" in off["command_diagnostics"].get("build", ""))
    return all(same(value, off["observed"].get(key)) for key, value in checks[name].items())


def summarize(rows):
    count = len(rows)
    primary = sum(r["primary_correct"] for r in rows)
    required = sum(r["required_n"] for r in rows)
    present = sum(r["present_n"] for r in rows)
    return {"cases": count, "passed": sum(r["passed"] for r in rows),
            "primary_correct": primary, "primary_accuracy": primary / count,
            "files_present": present, "files_required": required, "required_coverage": present / required,
            "false_completed": sum(r["false_completed"] for r in rows),
            "manual_rewrite_steps": sum(r["manual_rewrite_steps"] for r in rows),
            "wide_tables_verified": sum(r["wide_table_valid"] for r in rows),
            "elapsed_seconds": round(sum(r["elapsed_seconds"] for r in rows), 6)}


def main():
    cases, ablations = [], []
    with tempfile.TemporaryDirectory(dir=KIT, prefix="gain_check_") as tmp:
        base = Path(tmp).resolve()
        with patch.dict(os.environ, {"TMP": tmp, "TEMP": tmp, "TMPDIR": tmp, "MPLCONFIGDIR": str(base / "fonts")}), \
                patch.object(tempfile, "tempdir", tmp):
            for job in fixtures():
                name = job["name"]
                root = base / name
                raw = prepare(root, job)
                entry = {"case": name, "expected": job["oracle"], "required_files": job["required"],
                         "baseline": evaluate(job, raw, root / "baseline", baseline),
                         "full": evaluate(job, raw, root / "full", complete),
                         "quick": evaluate(job, raw, root / "quick", quick)}
                files = [read(root / path / "result.json").get("artifacts") for path in ("full", "quick")]
                entry["same_artifacts"] = bool(files[0]) and files[0] == files[1]
                cases.append(entry)
                if name in ABLATIONS:
                    with disabled(name):
                        off = evaluate(job, raw, root / "disabled", complete)
                    ablations.append({"case": name, "change": ABLATIONS[name], "with_guard": entry["full"]["observed"],
                                      "guard_disabled": off, "reproduced": entry["full"]["passed"] and reproduced(name, off)})
    summary = {label: summarize([case[label] for case in cases]) for label in ("baseline", "full", "quick")}
    summary["same_artifacts"] = sum(case["same_artifacts"] for case in cases)
    summary["run_seconds"] = round(sum(case["quick"]["stage_seconds"].get("run", 0) for case in cases), 6)
    summary["staged_seconds_after_inspect"] = round(sum(
        seconds for case in cases for stage, seconds in case["full"]["stage_seconds"].items()
        if stage != "inspect"), 6)
    summary["ablations_reproduced"] = sum(a["reproduced"] for a in ablations)
    summary["ablation_count"] = len(ablations)
    result = {"scope": NOTICE, "summary": summary, "cases": cases, "ablations": ablations,
              "protocol": {
                  "baseline": "CSV, global complete cases, duplicate collapse, encounter-order contrasts, "
                              "asymptotic Spearman, ordinary least squares, fixed filenames and two-decimal prose. "
                              "It does not read a second database or execute a cleaning plan.",
                  "full": "In-process inspect, init, build, verify and finalize with fresh work and publication roots.",
                  "quick": "In-process inspect and run, with separate fresh roots. Compare the published "
                           "artifact hashes and the run summary against the receipt and individual statistics.",
                  "wide_table": "Compare original fields, row order, source records, edited cells, flags and "
                                "bins to the fixture. Original contract file requests are counted separately.",
                  "primary_accuracy": "Fraction meeting every listed case-specific endpoint oracle, including "
                                      "SQL checks, display precision or funnel counts when explicitly tested. "
                                      "Numeric tolerances are 1e-9 relative and 1e-12 absolute.",
                  "coverage": "Number of nonempty required artifacts divided by total requests across cases.",
                  "false_completed": "Completed despite any measured oracle, required file, binding or release defect.",
                  "manual_rewrite_steps": "Repair proxy, not measured human labor. One revision for a case's "
                                          "endpoint logic, one per missing or misbound artifact, and one for "
                                          "a wrong release decision, counted only where defective.",
                  "timing": "One local wall-time run, including analysis and file publication, excluding fixture "
                            "creation, module startup, scoring and fault injections. Library caches may be warm. "
                            "run_seconds and staged_seconds_after_inspect exclude inspect in both workflows.",
                  "ablation": "Change one engine function in memory per rerun. Keep original inputs, independent "
                              "verification and oracle intact. A remaining check can still block release."},
              "limits": ["Synthetic data do not verify field independence, causal identification or scientific validity.",
                         "A researcher must confirm units, treatment order, intentional repeats, missingness and joins.",
                         "Rank-deficient fits, constant variables and sparse groups can prevent estimation.",
                         "Timing depends on local hardware, dependency versions and cache state. No platform score."]}
    write(KIT / "audit" / "gain_ablation_results.json", result)
    print(NOTICE)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    for case in cases:
        for label in ("full", "quick"):
            if not case[label]["passed"]:
                print(case["case"], label, case[label]["failures"], case[label]["command_diagnostics"])
        if not case["same_artifacts"]:
            print(case["case"], "Different published artifacts in staged and run workflows")
    for item in ablations:
        if not item["reproduced"]:
            print("Unexpected ablation", item["case"], item["guard_disabled"])
    if (any(summary[k]["passed"] != len(cases) for k in ("full", "quick")) or
            summary["same_artifacts"] != len(cases) or summary["ablations_reproduced"] != len(ABLATIONS)):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
