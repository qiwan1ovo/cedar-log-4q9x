import sys; sys.dont_write_bytecode = True

import hashlib
import importlib.util
import json
import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
ENGINE = KIT / "engine" / "panicle_talk.py"
TRIAL = "WHEAT-07-panicle-talk"
CHECKS = ['test_delivery.TalkDelivery.test_disk_geometry_notes_and_numeric_tampering', 'test_native.NativeCropCharts.test_signed_workbook_edit_fails_even_with_unchanged_chart_cache']

FIELD_PROBES = [
    ("correct_treatment_records", "exact wheat treatment readings accepted"),
    ("fabricated_quote_or_key", "fabricated quotations and keys rejected"),
    ("wrong_page_or_record", "real quotation with wrong page or record rejected"),
    ("uncited_body_or_conclusion", "missing body and conclusion citations rejected"),
    ("altered_title_or_body", "altered title, body and notes values rejected"),
    ("altered_units", "t/ha to kg/ha, min to h and Celsius to kelvin rejected"),
    ("treatment_swap_without_claims", "English, Chinese and TSV treatment swaps rejected"),
    ("polarity_significance_and_single_plot", "scope, significance and single-plot reversals rejected"),
    ("verified_difference_and_relative_gain", "verified yield gap and relative gain accepted"),
    ("wrong_math_forged_baseline_and_doubling", "wrong arithmetic, forged baseline and false doubling rejected"),
]


def demand(ok, why):
    if not ok:
        raise AssertionError(why)


def dump(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def domain_fault(test):
    """Reuse one named synthetic experiment with its full independent scientific assertions."""
    filename, suite, method = test.split(".")
    path = KIT / "tests" / (filename + ".py")
    spec = importlib.util.spec_from_file_location(filename, path)
    trial = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trial)
    result = unittest.TestResult()
    unittest.TestSuite([getattr(trial, suite)(method)]).run(result)
    demand(result.testsRun == 1 and result.wasSuccessful() and not result.skipped,
           str(result.errors + result.failures + result.skipped))


def main():
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(parents=True, exist_ok=True)
    passed = []

    def check(label):
        passed.append(label)
        print(f"{len(passed)}. PASS {label}")

    try:
        raw, work, out = (folder / name for name in ("field", "review", "output"))
        raw.mkdir()
        out.mkdir()

        def run(verb, *args, success=True):
            cmd = [sys.executable, "-B", ENGINE, verb, "--source", raw, "--scratch", work, "--publish", out, *args]
            completed = subprocess.run(cmd, capture_output=True, timeout=90)
            demand((completed.returncode == 0) == success,
                   str(cmd) + " " + completed.stderr.decode("utf-8", "replace"))
            return json.loads(receipt.read_bytes()) if receipt.is_file() else {}

        receipt = out / "result.json"
        run("inspect")
        run("init")
        demand(not list(raw.iterdir()) and not list(out.iterdir()), "Intake changed field sources or publication")
        demand(any(work.glob("*_digest.md")) and any(work.glob("*.starter.json")), "No intake evidence")
        check("empty field inventory is read-only")

        for probe in CHECKS:
            domain_fault(probe)
            check(probe.rsplit(".", 1)[1].removeprefix("test_").replace("_", " "))

        # An external agronomist provides the quality ledger and its computed field count.
        field = raw / "plots.csv"
        field.write_bytes(b"plot_id,SPAD\n001,30\n002,36\n")
        case = {"case_id": TRIAL, "output_contract": {
            "allowed_files": [], "required_files": ["field_ledger.csv"],
            "required_fields": ["count"], "required": ["mean_SPAD"],
            "properties": {"mean_SPAD": {"type": "number", "minimum": 0}},
            "station": {"type": "string", "required": True},
            "crop": {"type": "string", "required": True, "value": "wheat"},
            "extra_note": {"type": "string", "required": False}}}
        dump(raw / "case.json", case)
        (raw / "task.md").write_bytes(b"Report the wheat trial's unrounded mean SPAD and count.")
        ledger = out / "field_ledger.csv"
        ledger.write_bytes(field.read_bytes())
        partial = run("finalize", success=False)
        demand(partial["status"] == "partial" and not partial["contract_valid"], "Missing answers passed")
        demand(set(partial["output_contract_check"]["needs_agent_mapping"]) ==
               {"count", "mean_SPAD", "station"}, "Unresolved field list differs")
        values = work / "contract_values.json"
        dump(values, {"count": 2, "mean_SPAD": "33", "station": "Field 7"})
        wrong = run("finalize", "--finalize-values", values, success=False)
        demand("mean_SPAD" in wrong["output_contract_check"]["invalid_fields"], "A string passed as a mean")
        check("open field contract rejects missing and mistyped measurements")

        readings = [float(line.split(",")[1]) for line in field.read_text().splitlines()[1:]]
        dump(values, {"count": len(readings), "mean_SPAD": sum(readings) / len(readings),
                      "station": "Field 7", "replicate_ids": ["001", "002"]})
        valid = run("finalize", "--finalize-values", values)
        baseline = receipt.read_bytes()
        repeat = run("finalize", "--finalize-values", values)
        demand(repeat == valid and receipt.read_bytes() == baseline, "Repeat changed the verified edition")
        demand(valid["status"] == "completed" and valid["contract_valid"] and
               not valid["output_contract_check"]["needs_agent_mapping"], "Incomplete final mapping")
        demand(valid["sources"]["plots.csv"] == hashlib.sha256(field.read_bytes()).hexdigest() and
               valid["artifacts"][ledger.name] == hashlib.sha256(ledger.read_bytes()).hexdigest() and
               valid["crop"] == "wheat" and valid["count"] == 2 and valid["mean_SPAD"] == 33 and
               valid["change_record"] and valid["uncertainty"], "Source or audit evidence drift")
        check("computed contract values survive an atomic rerun")

        dump(values, {"status": "completed", "contract_valid": True})
        run("finalize", "--finalize-values", values, success=False)
        run("finalize", "--finalize-values", work / ".." / "review" / values.name, success=False)
        demand(receipt.read_bytes() == baseline, "Rejected overlay modified a valid result")
        ledger.write_bytes(b"plot_id,SPAD\n001,300\n002,36\n")
        run("finalize", success=False)
        check("protected fields, path traversal and edited field evidence are rejected")

        for method, description in FIELD_PROBES:
            domain_fault("test_field_facts.FieldAdversaries.test_" + method)
            check(description)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    demand(not folder.exists() and len(passed) == 16, "Unexpected residual data or incomplete checks")
    print(f"TOOL PROBES: {len(passed)}/16 passed")


if __name__ == "__main__":
    main()
