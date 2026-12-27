import sys
sys.dont_write_bytecode = True

import csv
import json
import secrets
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
ENGINE = KIT / "engine" / "furrow_cells.py"
RECHECK = KIT / "engine" / "recheck_ledger.py"


@contextmanager
def trial_dir():
    folder = Path(tempfile.gettempdir()) / f"furrow_u_{secrets.token_hex(6)}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def read_csv(path):
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def run_cli(verb, raw, work, out, plan=None, extra=(), ok=True):
    cmd = [sys.executable, "-B", str(ENGINE), verb, "--source", str(raw),
           "--scratch", str(work), "--publish", str(out)]
    if plan is not None:
        cmd.extend(["--plan", str(plan)])
    cmd.extend(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if ok and proc.returncode != 0:
        raise AssertionError(f"{verb} failed ({proc.returncode}): {proc.stdout}\n{proc.stderr}")
    if not ok and proc.returncode == 0:
        raise AssertionError(f"{verb} unexpectedly succeeded: {proc.stdout}")
    return proc


class SummaryAndUnitsTests(unittest.TestCase):
    def test_published_eight_row_field_summary_and_replay(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            write_json(raw / "case.json", {
                "case_id": "SUMMARY-08",
                "output_contract": {"required_files": [
                    "cleaned.csv", "summary.csv", "cell_lineage.csv", "report.md", "summary.json"
                ]},
            })
            csv_text = (
                "treatment,n,leachate_no3,no3_unit,soil_pH,canopy_temp,temp_mean,temp_sd,temp_unit\n"
                "T1,12,500,ug/L,６．９,25 ± 2 °C,25,1.8,°C\n"
                "T2,12,\"1,250.5\",mg/L,16.8,20 – 30 °C,68,3.6,°F\n"
                "T3,10,<0.50,mg/L,7.1,20 °C – 30 °C,20,0.9,°C\n"
                "T4,10,<=500,ug/L,NR,20-30 °C,298.15,1.2,K\n"
                "T5,8,>100,mg/L,—,25 °C ± 2 °C,22,1.1,°C\n"
                "T6,8,ND,mg/L,6.5,\"[20, 30] °C\",21,0.8,°C\n"
                "T7,6,BDL,mg/L,7.0,24 ± 1 °C,24,1.0,°C\n"
                "T8,6,0.0,mg/L,6.8,26 ± 0.5 °C,26,0.5,°C\n"
            )
            (raw / "published_summary.csv").write_bytes(csv_text.encode("utf-8"))
            plan = work / "plan.json"
            write_json(plan, {
                "dataset": "published_summary.csv",
                "mode": "aggregate",
                "key": [],
                "measures": {
                    "leachate_no3": {"unit_column": "no3_unit", "to_unit": "mg/L", "lod": "0.1"},
                    "soil_pH": {"from_unit": "pH", "to_unit": "pH", "dimensionless": True,
                                "minimum": "0", "maximum": "14"},
                    "canopy_temp": {"from_unit": "°C", "to_unit": "K", "spread": "canopy_temp_sd"},
                    "temp_mean": {"unit_column": "temp_unit", "to_unit": "K"},
                    "temp_sd": {"unit_column": "temp_unit", "to_unit": "K", "scale_only": True},
                },
            })
            run_cli("run", raw, work, out, plan=plan)
            result = json.loads((out / "result.json").read_bytes())
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["contract_valid"])

            rows = read_csv(out / "cleaned.csv")
            self.assertEqual(len(rows), 8)
            self.assertEqual((out / "summary.csv").read_bytes(), (out / "cleaned.csv").read_bytes())
            # Row 1: 500 ug/L -> 0.5 mg/L, fullwidth 6.9, 25 ± 2 °C -> 298.15 ± 2 K, temp_sd scale_only 1.8
            self.assertEqual(Decimal(rows[0]["leachate_no3"]), Decimal("0.5"))
            self.assertEqual(rows[0]["no3_unit"], "mg/L")
            self.assertEqual(rows[0]["soil_pH"], "6.9")
            self.assertEqual((rows[0]["canopy_temp"], rows[0]["canopy_temp_sd"]), ("298.15", "2"))
            self.assertEqual((rows[0]["temp_mean"], rows[0]["temp_sd"], rows[0]["temp_unit"]),
                             ("298.15", "1.8", "K"))
            # Row 2: 1,250.5 thousands comma, pH 16.8 retained with range flag, 68 °F -> 293.15 K, SD 3.6 °F -> 2 K
            self.assertEqual(rows[1]["leachate_no3"], "1250.5")
            self.assertEqual(rows[1]["soil_pH"], "16.8")
            self.assertEqual(rows[1]["canopy_temp"], "[293.15, 303.15]")
            self.assertEqual((rows[1]["temp_mean"], rows[1]["temp_sd"]), ("293.15", "2"))
            # Row 3-5: bounds (<0.50, <=500 ug/L -> 0.5, >100) and NR/— missing pH
            self.assertEqual((rows[2]["leachate_no3"], rows[2]["leachate_no3_operator"],
                              Decimal(rows[2]["leachate_no3_bound"])), ("", "<", Decimal("0.50")))
            self.assertEqual((rows[3]["leachate_no3"], rows[3]["leachate_no3_operator"],
                              Decimal(rows[3]["leachate_no3_bound"])), ("", "<=", Decimal("0.5")))
            self.assertEqual((rows[4]["leachate_no3"], rows[4]["leachate_no3_operator"],
                              Decimal(rows[4]["leachate_no3_bound"])), ("", ">", Decimal("100")))
            self.assertEqual((rows[3]["soil_pH"], rows[4]["soil_pH"]), ("", ""))
            # Repeated-unit and no-space intervals all convert to [293.15, 303.15]
            for idx in (2, 3, 5):
                self.assertEqual(rows[idx]["canopy_temp"], "[293.15, 303.15]")
            self.assertEqual((rows[4]["canopy_temp"], rows[4]["canopy_temp_sd"]), ("298.15", "2"))
            # Row 7: BDL -> <0.1; Row 8: true zero 0.0 preserved
            self.assertEqual((rows[6]["leachate_no3_operator"], Decimal(rows[6]["leachate_no3_bound"])),
                             ("<", Decimal("0.1")))
            self.assertEqual(Decimal(rows[7]["leachate_no3"]), Decimal("0"))

            # Per-field quality summary and report check
            summary = json.loads((out / "summary.json").read_bytes())
            fq = summary["field_quality"]
            self.assertEqual(fq["soil_pH"]["observations"], 8)
            self.assertEqual(fq["soil_pH"]["range_flagged"], 1)
            self.assertEqual(fq["soil_pH"]["missing_or_empty"], 2)
            self.assertEqual(fq["leachate_no3"]["true_zero"], 1)
            self.assertEqual(fq["leachate_no3"]["left_censored"], 3)
            self.assertEqual(fq["leachate_no3"]["right_censored"], 1)
            report_text = (out / "report.md").read_text(encoding="utf-8")
            self.assertIn("Per-field quality summary", report_text)
            self.assertIn("soil_pH", report_text)

            # Clean-room replay reproduces every artifact byte-for-byte
            replay_work, replay_out = root / "r_work", root / "r_out"
            proc = subprocess.run([
                sys.executable, "-B", str(out / "reproduce.py"), "--kit-home", str(KIT),
                "--source", str(raw), "--scratch", str(replay_work), "--publish", str(replay_out),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((out / "cleaned.csv").read_bytes(), (replay_out / "cleaned.csv").read_bytes())
            self.assertEqual((out / "cell_lineage.csv").read_bytes(), (replay_out / "cell_lineage.csv").read_bytes())

    def test_mixed_inline_units_auto_convert_and_unit_conflict_audit(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            write_json(raw / "case.json", {"case_id": "UNIT-CONFLICT"})
            csv_text = (
                "plot,conc,conc_unit,mixed_col,header_col (mg/L)\n"
                "001,500,ug/L,500 ug/L,1.2\n"
                "002,500 ug/L,µg/L,1.2 mg/L,500 ug/L\n"
                "003,500 ug/L,mg/L,25 °C,2.0\n"
                "004,500 ug/L,,<0.50 mg/L,3.0\n"
                "005,500,,<=500 ug/L,4.0\n"
                "006,ND,mg/L,ND,ND\n"
            )
            (raw / "assay.csv").write_bytes(csv_text.encode("utf-8"))
            plan = work / "plan.json"
            write_json(plan, {
                "dataset": "assay.csv",
                "key": ["plot"],
                "measures": {
                    "conc": {"unit_column": "conc_unit", "to_unit": "mg/L"},
                    "mixed_col": {"to_unit": "mg/L"},
                    "header_col (mg/L)": {"to_unit": "mg/L"},
                },
            })
            run_cli("run", raw, work, out, plan=plan)
            rows = read_csv(out / "cleaned.csv")
            # Plot 001 & 002: valid ug/L -> 0.5 mg/L, conc_unit updated to mg/L
            self.assertEqual((Decimal(rows[0]["conc"]), rows[0]["conc_unit"]), (Decimal("0.5"), "mg/L"))
            self.assertEqual((Decimal(rows[1]["conc"]), rows[1]["conc_unit"]), (Decimal("0.5"), "mg/L"))
            # Plot 003: inline ug/L conflicts with conc_unit mg/L -> blanked as corrupt, unit_conflict logged!
            self.assertEqual(rows[2]["conc"], "")
            self.assertEqual(rows[2]["conc_unit"], "mg/L")
            self.assertEqual(rows[2]["mixed_col"], "")  # 25 °C incompatible with mg/L
            # Plot 004: empty conc_unit uses inline ug/L -> 0.5 mg/L
            self.assertEqual(Decimal(rows[3]["conc"]), Decimal("0.5"))
            self.assertEqual((rows[3]["mixed_col_operator"], Decimal(rows[3]["mixed_col_bound"])),
                             ("<", Decimal("0.50")))
            # Plot 005: empty conc_unit + bare 500 -> missing source unit conflict!
            self.assertEqual(rows[4]["conc"], "")
            self.assertEqual((rows[4]["mixed_col_operator"], Decimal(rows[4]["mixed_col_bound"])),
                             ("<=", Decimal("0.5")))
            # Plot 006: ND with mg/L is NOT a unit conflict
            self.assertEqual(rows[5]["conc"], "")
            # header_col (mg/L): bare 1.2 uses header unit, inline 500 ug/L auto-converts to 0.5!
            self.assertEqual(Decimal(rows[0]["header_col (mg/L)"]), Decimal("1.2"))
            self.assertEqual(Decimal(rows[1]["header_col (mg/L)"]), Decimal("0.5"))

            summary = json.loads((out / "summary.json").read_bytes())
            self.assertEqual(len(summary["unit_conflicts"]), 3)
            self.assertEqual(summary["field_quality"]["conc"]["unit_conflicts"], 2)
            self.assertEqual(summary["field_quality"]["mixed_col"]["unit_conflicts"], 1)
            self.assertIn("Unit conflicts", (out / "report.md").read_text(encoding="utf-8"))
            inv = read_csv(out / "invalid.csv")
            self.assertTrue(all(r["unit_conflict"] for r in inv))

    def test_exact_merge_proof_reversibility_and_tamper_rejection(self):
        with trial_dir() as root:
            # Verify order-invariant merging of <=500 ug/L vs ≤0.50 mg/L,
            # non-merging of 1.241 vs 1.244 (places=2), <0.50 vs <0.80, and <0.50 vs <=0.50.
            data_rows = [
                "P1,1.241,mg/L",
                "P1,1.244,mg/L",
                "P2,<=500,ug/L",
                "P2,≤0.50,mg/L",
                "P3,<0.50,mg/L",
                "P3,<0.80,mg/L",
                "P4,<0.50,mg/L",
                "P4,<=0.50,mg/L",
                "P5,1.20,mg/L",
                "P6,1,mg/L",
            ]
            for label, ordered in (("fwd", data_rows), ("rev", list(reversed(data_rows)))):
                sub = root / label
                raw, work, out = sub / "in", sub / "work", sub / "out"
                raw.mkdir(parents=True)
                write_json(raw / "case.json", {"case_id": "PROOF-" + label})
                (raw / "dups.csv").write_bytes(("plot,conc,unit\n" + "\n".join(ordered) + "\n").encode("utf-8"))
                plan = work / "plan.json"
                write_json(plan, {
                    "dataset": "dups.csv",
                    "key": ["plot"],
                    "deduplication": "equal",
                    "measures": {
                        "conc": {"unit_column": "unit", "to_unit": "mg/L", "places": 2},
                    },
                })
                run_cli("run", raw, work, out, plan=plan)
                cleaned = read_csv(out / "cleaned.csv")
                kept_plots = sorted(r["plot"] for r in cleaned)
                # P2 merged (1 kept), P5 & P6 kept; P1 (display tie), P3 (diff bound), P4 (< vs <=) quarantined!
                self.assertEqual(kept_plots, ["P2", "P5", "P6"])
                conflicts = read_csv(out / "conflicts.csv")
                self.assertEqual({r["plot"] for r in conflicts}, {"P1", "P3", "P4"})
                self.assertEqual(len(conflicts), 6)

                # Check three-state reversibility flags
                lineage = read_csv(out / "cell_lineage.csv")
                p1_cells = [c for c in lineage if c["field"] == "conc" and c["raw"] in ("1.241", "1.244")]
                for c in p1_cells:
                    self.assertEqual((c["conversion_exact"], c["display_rounded"], c["recoverable_from_display"]),
                                     ("true", "true", "false"))
                p5_cell = next(c for c in lineage if c["field"] == "conc" and c["raw"] == "1.20")
                self.assertEqual((p5_cell["conversion_exact"], p5_cell["display_rounded"], p5_cell["recoverable_from_display"]),
                                 ("true", "false", "true"))

            # Adversarial tamper 1: forge recoverable_from_display=true on rounded cell 1.241 -> 1.24
            fwd_raw, fwd_work, fwd_out = root / "fwd/in", root / "fwd/work", root / "fwd/out"
            cl_path = fwd_out / "cell_lineage.csv"
            original_cl = cl_path.read_bytes()
            rows_cl = read_csv(cl_path)
            for r in rows_cl:
                if r["field"] == "conc" and r["raw"] == "1.241":
                    r["recoverable_from_display"] = "true"
            with cl_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows_cl[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(rows_cl)
            tamper1 = subprocess.run([sys.executable, "-B", str(RECHECK), "--source", str(fwd_raw),
                                      "--scratch", str(fwd_work), "--publish", str(fwd_out)],
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(tamper1.returncode, 1)
            self.assertIn("recoverable_from_display", tamper1.stderr)
            cl_path.write_bytes(original_cl)

            # Adversarial tamper 2: forge a display-tie duplicate merge between 1.241 and 1.244!
            rl_path = fwd_out / "row_lineage.csv"
            cleaned_path = fwd_out / "cleaned.csv"
            cleaned_rows = read_csv(cleaned_path)
            cleaned_rows.append({"plot": "P1", "conc": "1.24", "unit": "mg/L", "conc_bound": "", "conc_operator": ""})
            new_out_row = str(len(cleaned_rows) + 1)
            with cleaned_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(cleaned_rows[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(cleaned_rows)
            rl_rows = read_csv(rl_path)
            for r in rl_rows:
                if r["row"] == "2":  # P1 1.241
                    r.update(disposition="kept", reason="equivalent", selected_dataset="dups.csv",
                             selected_relation="", selected_source_row="2", output_row=new_out_row)
                elif r["row"] == "3":  # P1 1.244 forged as duplicate of row 2
                    r.update(disposition="duplicate", reason="equivalent", selected_dataset="dups.csv",
                             selected_relation="", selected_source_row="2", output_row="")
            with rl_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rl_rows[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(rl_rows)
            cl_rows = read_csv(cl_path)
            for c in cl_rows:
                if c["row"] == "2":
                    c.update(disposition="kept", output_row=new_out_row)
                elif c["row"] == "3":
                    c.update(disposition="duplicate", output_row="")
            with cl_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(cl_rows[0]), lineterminator="\n")
                w.writeheader()
                w.writerows(cl_rows)
            tamper2 = subprocess.run([sys.executable, "-B", str(RECHECK), "--source", str(fwd_raw),
                                      "--scratch", str(fwd_work), "--publish", str(fwd_out)],
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(tamper2.returncode, 1)
            self.assertIn("Forged duplicate merge", tamper2.stderr)

    def test_extended_units_custom_affine_negative_slope_and_sigfigs(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            write_json(raw / "case.json", {"case_id": "UNITS-EXT"})
            csv_text = (
                "plot,trace_ppm,blood_gluc,dur_h,press_bar,wind,probe,sig_val\n"
                "01,500,100,0.5,1.5,36,3 ± 0.5,0.9996\n"
                "02,2000,180,2,2.0,18,\"(1, 4]\",1234.56\n"
                "03,100,90,1,1.0,72,<3,0.0012345\n"
                "04,50,110,0.25,0.5,54,<=3,1.245\n"
            )
            (raw / "ext.csv").write_bytes(csv_text.encode("utf-8"))
            plan = work / "plan.json"
            write_json(plan, {
                "dataset": "ext.csv",
                "key": ["plot"],
                "measures": {
                    "trace_ppm": {"from_unit": "ppm", "to_unit": "g/kg"},
                    "blood_gluc": {"from_unit": "mg/dL", "to_unit": "g/L"},
                    "dur_h": {"from_unit": "h", "to_unit": "s"},
                    "press_bar": {"from_unit": "bar", "to_unit": "kPa"},
                    "wind": {"from_unit": "km/h", "to_unit": "m/s"},
                    "probe": {"from_unit": "mV", "to_unit": "idx",
                              "conversions": {"mV": {"factor": "-2", "offset": "10"}},
                              "spread": "probe_sd"},
                    "sig_val": {"significant_digits": 3},
                },
            })
            run_cli("run", raw, work, out, plan=plan)
            rows = read_csv(out / "cleaned.csv")
            # 500 ppm = 0.5 g/kg; 100 mg/dL = 1 g/L; 0.5 h = 1800 s; 1.5 bar = 150 kPa; 36 km/h = 10 m/s
            self.assertEqual(Decimal(rows[0]["trace_ppm"]), Decimal("0.5"))
            self.assertEqual(Decimal(rows[0]["blood_gluc"]), Decimal("1"))
            self.assertEqual(Decimal(rows[0]["dur_h"]), Decimal("1800"))
            self.assertEqual(Decimal(rows[0]["press_bar"]), Decimal("150"))
            self.assertEqual(Decimal(rows[0]["wind"]), Decimal("10"))
            # Negative slope: 3 ± 0.5 -> 4 ± 1; (1, 4] -> [2, 8); <3 -> >4; <=3 -> >=4
            self.assertEqual((rows[0]["probe"], rows[0]["probe_sd"]), ("4", "1"))
            self.assertEqual(rows[1]["probe"], "[2, 8)")
            self.assertEqual((rows[2]["probe_operator"], rows[2]["probe_bound"]), (">", "4"))
            self.assertEqual((rows[3]["probe_operator"], rows[3]["probe_bound"]), (">=", "4"))
            # Significant digits: 0.9996->1.00, 1234.56->1230, 0.0012345->0.00123, 1.245->1.24 (half-even)
            self.assertEqual([r["sig_val"] for r in rows], ["1.00", "1230", "0.00123", "1.24"])

    def test_dates_approximate_keys_long_dispersion_and_duplicate_invalid_rows(self):
        with trial_dir() as root:
            # Part A: Dates, normalize_keys, and duplicate invalid rows
            raw, work, out = root / "a_in", root / "a_work", root / "a_out"
            raw.mkdir()
            write_json(raw / "case.json", {"case_id": "DATES-KEYS"})
            csv_text = (
                "plot,sampled,reading\n"
                "Plot-01,2026/03/25,12.5\n"
                "plot-01,25-Mar-2026,12.5\n"
                "Plot-02,04/05/24,bad\n"
                "plot-02,04/05/24,bad\n"
                "Plot-03,2026-02-30,10.0\n"
                "Plot-04,2026年3月5日,9.0\n"
            )
            (raw / "dates.csv").write_bytes(csv_text.encode("utf-8"))
            plan = work / "plan.json"
            write_json(plan, {
                "dataset": "dates.csv",
                "key": ["plot"],
                "date_columns": ["sampled"],
                "normalize_keys": True,
                "measures": {"reading": {}},
            })
            run_cli("run", raw, work, out, plan=plan)
            rows = read_csv(out / "cleaned.csv")
            self.assertEqual(len(rows), 4)
            by_plot = {r["plot"].lower(): r for r in rows}
            self.assertEqual(by_plot["plot-01"]["sampled"], "2026-03-25")
            self.assertEqual(by_plot["plot-02"]["sampled"], "04/05/24")
            self.assertEqual(by_plot["plot-02"]["reading"], "")  # Duplicate invalid rows merged safely!
            self.assertEqual(by_plot["plot-03"]["sampled"], "")  # 2026-02-30 rejected as corrupt
            self.assertEqual(by_plot["plot-04"]["sampled"], "2026-03-05")

            # Part B: Long-mode dispersion_column (SD rows scale_only without offset)
            raw_b, work_b, out_b = root / "b_in", root / "b_work", root / "b_out"
            raw_b.mkdir()
            write_json(raw_b / "case.json", {"case_id": "LONG-DISP"})
            long_csv = (
                "plot,analyte,stat_type,value,unit\n"
                "001,temp,mean,25,°C\n"
                "001,temp,SD,1.5,°C\n"
                "002,temp,mean,68,°F\n"
                "002,temp,SE,3.6,°F\n"
                "003,temp,SD,-0.5,°C\n"
            )
            (raw_b / "long_stats.csv").write_bytes(long_csv.encode("utf-8"))
            plan_b = work_b / "plan.json"
            write_json(plan_b, {
                "dataset": "long_stats.csv",
                "mode": "long",
                "key": ["plot"],
                "analyte": "analyte",
                "value": "value",
                "unit_column": "unit",
                "dispersion_column": "stat_type",
                "to": {"temp": "K"},
            })
            run_cli("run", raw_b, work_b, out_b, plan=plan_b)
            rows_b = read_csv(out_b / "cleaned.csv")
            self.assertEqual(len(rows_b), 5)
            self.assertEqual([r["value"] for r in rows_b], ["298.15", "1.5", "293.15", "2", ""])
            inv_b = read_csv(out_b / "invalid.csv")
            self.assertEqual(len(inv_b), 1)
            self.assertEqual(inv_b[0]["raw"], "-0.5")


if __name__ == "__main__":
    unittest.main()
