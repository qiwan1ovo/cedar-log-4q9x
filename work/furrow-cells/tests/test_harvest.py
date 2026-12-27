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

import csv
import json
import sqlite3
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "furrow_cells.py"


def store(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(document, str):
        document = json.dumps(document, ensure_ascii=False)
    path.write_bytes(document.encode("utf-8"))


def fetch(path):
    return json.loads(path.read_bytes())


def records(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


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


class HarvestChecks(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [temp / name for name in ("field", "desk", "tables")]
        self.result = self.out / "result.json"
        self.spec = self.work / "clean_spec.json"
        self.cleaned = self.out / "cleaned.csv"
        self.log = self.out / "cell_lineage.csv"
        self.divergent = self.out / "conflicts.csv"
        self.descriptor = {"case_id": "谷-001-A", "output_contract": {
            "required_files": ["cleaned.csv", "cell_lineage.csv", "conflicts.csv"]}}
        store(self.raw / "case.json", self.descriptor)
        store(self.raw / "task.md", "Clean the drought assay using the approved measurement rules.")

    def cli(self, action, code=0):
        run = run_engine(ENTRY, action, self.raw, self.work, self.out)
        details = fetch(self.result) if self.result.exists() else {}
        self.assertEqual(run.returncode, code, (action, run.stdout, run.stderr, details))
        if code:
            self.assertNotEqual(details.get("status"), "completed")

    def begin(self, text, filename="rice.csv", **orders):
        store(self.raw / filename, text)
        if orders:
            store(self.raw / "workorder.json", orders)
        self.cli("init")
        self.assertEqual(fetch(self.result)["status"], "partial")
        self.assertEqual(fetch(self.spec)["dataset"], filename)

    def adjust(self, **updates):
        lock = fetch(self.spec)
        lock.update(updates)
        store(self.spec, lock)

    def finish(self):
        self.cli("build")
        self.assertEqual(fetch(self.result)["status"], "partial")
        self.cli("verify")
        self.assertEqual(fetch(self.result)["status"], "completed")

    def snapshot(self):
        return {f.relative_to(self.raw): f.read_bytes() for f in self.raw.rglob("*") if f.is_file()}

    def test_concise_field_order_preserves_plot_rows_and_tolerates_annotations(self):
        self.begin("plot_id,leaf_mg\n001,1250\n001,900\n")
        order = {"dataset": "rice.csv", "case_id": "not-the-contract-id",
                 "measures": {"leaf_mg": {"from_unit": "mg", "to_unit": "g", "note": "oven dried"}},
                 "review": {"stage": "flowering"}}
        store(self.spec, order)
        self.finish()
        self.assertEqual(fetch(self.spec), order)
        self.assertEqual([row["leaf_mg"] for row in records(self.cleaned)], ["1.25", "0.9"])
        self.assertEqual(fetch(self.result)["case_id"], self.descriptor["case_id"])
        self.assertEqual(fetch(self.result)["accounting"]["mode"], "records")
        run = subprocess.run([sys.executable, "-B", ENTRY.with_name("recheck_ledger.py"),
                              "--input", self.raw, "--work", self.work, "--output", self.out],
                             capture_output=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_width_cleanup_power_case_and_interval_offsets(self):
        self.begin("\u200b样方\t灯功率\t温度\t备注\n００１\t２．５\t[２７３．１５, ２９８．１５)\tＮＤ\n"
                   "002\t0\t273.15 ± 4\tCO₂\n003\t-999\t305–293\tNH₄⁺\n"
                   "004\tＮＤ\t[ND,300]\t稻\u200b田\n", filename="光照.tsv",
                   key=["样方"], measures={"灯功率": {"from_unit": "mW", "to_unit": "MW"},
                                        "温度": {"from_unit": "K", "to_unit": "°C"}})
        self.finish()
        rows = records(self.cleaned)
        self.assertEqual(rows[0]["样方"], "001")
        self.assertEqual(rows[0]["灯功率"], "0.0000000025")
        self.assertEqual(rows[0]["温度"], "[0, 25)")
        self.assertEqual((rows[1]["温度"], rows[1]["温度_spread"]), ("0", "4"))
        self.assertEqual([r["备注"] for r in rows], ["ND", "CO₂", "NH₄⁺", "稻田"])
        self.assertEqual([r["温度"] for r in rows[2:]], ["", ""])
        log = records(self.log)
        self.assertEqual((log[0]["raw"], log[0]["raw_field"]), ("００１", "\u200b样方"))
        self.assertEqual([x["flag"] for x in log if x["field"] == "温度"][-2:],
                         ["reversed_interval", "incomplete_interval"])

    def test_key_order_does_not_choose_a_winner_in_a_conflict(self):
        rows = ["００１,水稻,2", "001,水稻,5", "010,小麦,8", "010,小麦,８"]
        for run in (rows, list(reversed(rows))):
            self.begin("编号,品种,叶绿素\n" + "\n".join(run), key=["编号"], measures={"叶绿素": {}})
            self.finish()
            self.assertEqual(records(self.cleaned), [{"编号": "010", "品种": "小麦", "叶绿素": "8"}])
            self.assertEqual({r["叶绿素"] for r in records(self.divergent)}, {"2", "5"})
            self.assertEqual(fetch(self.result)["accounting"]["duplicates"], 1)

    def test_utf16_output_contract_and_deleted_export(self):
        self.descriptor["output_contract"] = {
            "artifacts": {"table": {"path": "/app/output/cleaned.csv"}, "map": "cell_lineage.csv",
                          "extra": {"filename": "optional.csv", "required": False}},
            "result_schema": {"required": ["provenance", "uncertainty", "all_present"]}}
        (self.raw / "case.json").write_bytes(json.dumps(self.descriptor, ensure_ascii=False).encode("utf-16"))
        (self.raw / "task.md").write_bytes("核查编号和叶片氮。".encode("utf-16"))
        self.begin("Plot No.,nitrate (mg/kg)\n001,0\n", measures={"nitrate (mg/kg)": {}})
        self.assertFalse(fetch(self.result)["all_present"])
        self.finish()
        final = fetch(self.result)
        self.assertTrue(final["all_present"])
        self.assertEqual(final["missing_files"], [])
        self.assertIn("rice.csv", final["provenance"]["source_sha256"])
        self.log.write_bytes(b"")
        self.cli("verify", 1)
        self.assertFalse(fetch(self.result)["all_present"])
        self.assertIn("cell_lineage.csv", fetch(self.result)["missing_files"])
        self.assertTrue(fetch(self.result)["uncertainty"])

    def test_thousand_rows_unusual_headings_and_independent_recomputation(self):
        rows = [f"{i:05d}\t{i % 3 + 1}\t{i % 50}.25" for i in range(1200)]
        self.begin("Plot #\tCultivar code\tN (mg/kg)\n" + "\n".join(rows), filename="稻田.tsv",
                   key=["Plot #"], measures={"N (mg/kg)": {"from_unit": "mg/kg", "to_unit": "g/kg"}})
        self.finish()
        cleaned = records(self.cleaned)
        self.assertEqual(len(cleaned), 1200)
        self.assertEqual(cleaned[-1]["N (mg/kg)"], "0.04925")
        self.assertEqual(cleaned[0]["Plot #"], "00000")
        self.assertEqual(len(records(self.log)), 3600)
        checker = ENTRY.with_name("recheck_ledger.py")
        for file in (self.cleaned, self.log):
            file.write_bytes(file.read_bytes().replace(b"0.04925", b"0.04935"))
        outcome = subprocess.run([sys.executable, "-B", checker, "--source", self.raw,
                                  "--scratch", self.work, "--publish", self.out],
                                 capture_output=True, timeout=30)
        self.assertEqual(outcome.returncode, 1)
        self.assertIn(b"Incorrect converted value", outcome.stderr)

    def test_explicit_utf8_accepts_a_matching_bom_in_both_readers(self):
        self.begin("\ufeff编号,小麦氮\n0003,0\n", encoding="utf-8", measures={"小麦氮": {}})
        self.finish()
        self.assertEqual(records(self.cleaned), [{"编号": "0003", "小麦氮": "0"}])

    def test_cli_help_without_case(self):
        for args in ([], ["init"], ["build"], ["verify"]):
            run = subprocess.run([sys.executable, "-B", ENTRY, *args, "--help"],
                                 capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn(b"usage", run.stdout.lower())

    def test_bom_tsv_and_case_contract(self):
        self.descriptor["case_id"] = 701
        self.descriptor["output_contract"]["required_fields"] = ["nursery", "tray_code"]
        store(self.raw / "case.json", self.descriptor)
        self.begin("\ufeffplot_id\tcultivar_code\tspad\t备注\r\n"
                   "0009\t1\t37.2\t旱稻\r\n0010\t2\t41.5\t小麦\r\n0011\t3\t0\t水稻\r\n",
                   filename="chamber.tsv", measures={"spad": {}})
        initial = fetch(self.result)
        self.assertIs(type(initial["case_id"]), int)
        self.assertEqual(initial["case_id"], 701)
        self.assertTrue({"nursery", "tray_code"} <= initial.keys())
        before = self.snapshot()
        self.adjust(responses={"nursery": "北圃", "tray_code": "008"})
        self.finish()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(fetch(self.result)["tray_code"], "008")
        self.assertEqual(fetch(self.result)["nursery"], "北圃")
        out = records(self.cleaned)
        self.assertEqual([(r["plot_id"], r["cultivar_code"], r["备注"]) for r in out],
                         [("0009", "1", "旱稻"), ("0010", "2", "小麦"), ("0011", "3", "水稻")])
        for path in (self.cleaned, self.log, self.divergent, self.result, self.spec):
            data = path.read_bytes()
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", data)

    def test_distinguish_zero_censoring_and_corruption_by_coordinate(self):
        values = ["0", "ND", "<LOD", "<0.05", "NA", "-999", "4O.2", "", "NaN", "∞", "12.50"]
        flags = ["valid", "not_detected", "below_limit", "below_limit", "missing",
                 "sentinel", "corrupt", "empty", "corrupt", "corrupt", "valid"]
        self.begin("plot_id,soil\n" + "".join(f"{i:03},{v}\n" for i, v in enumerate(values)),
                   measures={"soil": {"from_unit": "mg/kg", "to_unit": "g/kg"}})
        self.finish()
        table = records(self.cleaned)
        self.assertEqual(len(table), len(values))
        self.assertEqual(Decimal(table[0]["soil"]), 0)
        self.assertTrue(all(row["soil"] == "" for row in table[1:-1]))
        self.assertEqual(Decimal(table[-1]["soil"]), Decimal("0.0125"))
        cells = records(self.log)
        self.assertEqual(len(cells), 2 * len(values))
        by_location = {(int(c["row"]), c["field"]): c for c in cells}
        self.assertEqual(len(by_location), len(cells))
        for index, (raw, flag) in enumerate(zip(values, flags)):
            row = by_location[index + 2, "soil"]
            self.assertEqual((row["raw"], row["flag"]), (raw, flag))
            self.assertEqual(row["value"], table[index]["soil"])
            self.assertEqual(by_location[index + 2, "plot_id"]["raw"], f"{index:03}")

    def test_offset_never_applied_to_temperature_spread(self):
        self.begin("plot_id,temp,soil\n003,298.15 ± 0.37,123456789012345.6789012 ± 0.0123\n"
                   "004,273.15 ± 0.01,0 ± 0\n", measures={
                       "temp": {"from_unit": "K", "to_unit": "°C", "spread": "temp_sd", "places": 2},
                       "soil": {"from_unit": "mg/kg", "to_unit": "g/kg", "spread": "soil_sd"}})
        self.finish()
        first, second = records(self.cleaned)
        self.assertEqual((first["temp"], first["temp_sd"]), ("25.00", "0.37"))
        self.assertEqual((second["temp"], second["temp_sd"]), ("0.00", "0.01"))
        self.assertEqual(Decimal(first["soil"]), Decimal("123456789012.3456789012"))
        self.assertEqual(Decimal(first["soil_sd"]), Decimal("0.0000123"))
        self.assertEqual(len(records(self.log)), 6)

    def test_molar_mass_required_before_nitrate_conversion(self):
        self.begin("plot_id,nitrate\n0001,0.025\n0002,1.20\n")
        recipe = {"from_unit": "mmol/L", "to_unit": "mg/L"}
        self.adjust(measures={"nitrate": recipe})
        self.cli("build", 2)
        self.assertFalse(self.cleaned.exists())
        recipe["molar_mass"] = "62.00"
        self.adjust(measures={"nitrate": recipe})
        self.finish()
        self.assertEqual([Decimal(r["nitrate"]) for r in records(self.cleaned)],
                         [Decimal("1.55"), Decimal("74.40")])

    def test_distinct_batches_survive_and_conflict_group_is_wholly_isolated(self):
        self.begin("plot_id,batch,cultivar_code,spad\n"
                   "004,A,1,40\n004,A,1,40\n004,B,1,44\n"
                   "005,A,2,39\n005,A,2,45\n005,B,2,38\n006,B,3,0\n",
                   key=["plot_id"], measures={"spad": {}})
        self.finish()
        self.assertCountEqual([(r["plot_id"], r["batch"], Decimal(r["spad"]))
                               for r in records(self.cleaned)],
                              [("004", "A", 40), ("004", "B", 44), ("005", "B", 38), ("006", "B", 0)])
        faults = records(self.divergent)
        self.assertCountEqual([(r["plot_id"], r["batch"], r["spad"]) for r in faults],
                              [("005", "A", "39"), ("005", "A", "45")])
        self.assertTrue(all(r["reason"] for r in faults))
        cells = records(self.log)
        self.assertEqual(len(cells), 28)
        spad = {int(c["row"]): c["disposition"] for c in cells if c["field"] == "spad"}
        self.assertNotEqual(spad[2], spad[3])
        self.assertEqual(spad[5], spad[6])
        self.assertNotEqual(spad[4], spad[5])

    def test_censored_and_missing_are_not_duplicate_blank_cells(self):
        self.begin("plot_id,batch,soil\n0004,T1,ND\n0004,T1,NA\n0005,T1,0\n",
                   key=["plot_id"], measures={"soil": {}})
        self.finish()
        self.assertEqual([r["plot_id"] for r in records(self.cleaned)], ["0005"])
        self.assertCountEqual([r["soil"] for r in records(self.divergent)], ["ND", "NA"])

    def test_aggregate_without_key_preserves_replicated_summaries(self):
        self.begin("cultivar_code,n,spad\n1,8,36.2 ± 1.1\n1,8,36.2 ± 1.1\n2,6,ND\n",
                   mode="aggregate", key=[], measures={"spad": {"spread": "reported_sd"}})
        self.finish()
        table = records(self.cleaned)
        self.assertEqual(len(table), 3)
        self.assertEqual(table[0], table[1])
        self.assertEqual(table[0]["n"], "8")
        self.assertEqual(Decimal(table[0]["reported_sd"]), Decimal("1.1"))
        self.assertEqual(table[2]["spad"], "")
        self.assertEqual(table[2]["reported_sd"], "")
        self.assertFalse({"population_mean", "population_sd", "p_value"} & table[0].keys())
        self.assertFalse(records(self.divergent))

    def test_invalid_workorder_rejected_before_any_cleaned_output(self):
        self.begin("plot_id,spad\n001,33.8\n")
        self.adjust(measures={"spad": {"places": -2}})
        self.cli("build", 2)
        self.assertFalse(self.cleaned.exists())

    def test_measurement_units_must_be_dimensionally_compatible(self):
        self.begin("plot_id,soil\n001,12\n")
        self.adjust(measures={"soil": {"from_unit": "mg/kg", "to_unit": "°C"}})
        self.cli("build", 2)
        self.assertFalse(self.cleaned.exists())

    def test_reopen_catches_edited_output_value(self):
        self.begin("plot_id,spad\n001,37.25\n002,25.13\n", measures={"spad": {}})
        self.finish()
        data = self.cleaned.read_bytes()
        self.assertIn(b"37.25", data)
        self.cleaned.write_bytes(data.replace(b"37.25", b"27.35", 1))
        self.cli("verify", 1)

    def test_reopen_catches_reassigned_cell_coordinates(self):
        self.begin("plot_id,spad\n011,40\n012,40\n", measures={"spad": {}})
        self.cli("build")
        audit = records(self.log)
        target = next(r for r in audit if r["row"] == "2" and r["field"] == "spad")
        target["row"] = "3"
        with self.log.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=list(audit[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(audit)
        self.cli("verify", 1)

    def test_verify_detects_source_drift_even_after_a_clean_run(self):
        self.begin("plot_id,spad\n010,38\n", measures={"spad": {}})
        self.finish()
        store(self.raw / "rice.csv", "plot_id,spad\n010,39\n")
        self.cli("verify", 1)
        self.assertEqual(Decimal(records(self.cleaned)[0]["spad"]), Decimal("38"))

    def test_long_decimal_and_rounding_do_not_collapse_distinct_keys(self):
        huge = "1" + "0" * 85 + "1"
        self.begin("plot_id,spad,reading\n"
                   f"0001,1.245,{huge}\n0002,1.241,1\n0002,1.242,1\n",
                   key=["plot_id"], measures={"spad": {"places": 2}, "reading": {"places": 100}})
        self.finish()
        self.assertEqual(records(self.cleaned), [{"plot_id": "0001", "spad": "1.24",
                                                  "reading": huge + "." + "0" * 100}])
        self.assertEqual(len(records(self.divergent)), 2)

    def test_components_keep_their_own_flags(self):
        self.begin("plot_id,spad\n001,0 ± -999\n002,ND ± 1.5\n003,37 ± -2\n004,38 ± NA\n",
                   measures={"spad": {"spread": "err"}})
        self.finish()
        rows = records(self.cleaned)
        self.assertEqual([(r["spad"], r["err"]) for r in rows],
                         [("0", ""), ("", "1.5"), ("37", ""), ("38", "")])
        checked = [r for r in records(self.log) if r["field"] == "spad"]
        self.assertEqual([(r["flag"], r["spread_flag"]) for r in checked],
                         [("valid", "sentinel"), ("not_detected", "valid"),
                          ("valid", "corrupt"), ("valid", "missing")])

    def test_local_decimal_and_mojibake_profile(self):
        self.begin("plot_id;soil;notes\n001;0,0;Ã©\n002;-888;ok\n003;-999,0;ok\n004;1,5 ± 0,3;ok\n",
                   measures={"soil": {"decimal_mark": ",", "sentinels": ["-888"]}})
        summary = fetch(self.work / "intake.json")["tables"][0]
        self.assertEqual(summary["separator"], ";")
        self.assertGreater(summary["mojibake_suspects"], 0)
        self.assertEqual(summary["fields"]["soil"]["zero_count"], 1)
        self.assertEqual(summary["fields"]["soil"]["tokens"]["sentinel"], 2)
        self.finish()
        self.assertEqual([r["soil"] for r in records(self.cleaned)], ["0", "", "", "1.5"])
        self.assertEqual(records(self.cleaned)[3]["soil_spread"], "0.3")

    def test_quoted_multiline_text_and_incomplete_keys(self):
        self.begin('plot_id,batch_name,comment,spad\n001,spring,"rain\nthen sun",23\n'
                   '001,summer,good,24\n,summer,unknown,0\n', key=["plot_id"], measures={"spad": {}})
        self.finish()
        self.assertEqual([r["batch_name"] for r in records(self.cleaned)], ["spring", "summer"])
        self.assertEqual(records(self.cleaned)[0]["comment"], "rain\nthen sun")
        self.assertEqual(records(self.divergent)[0]["reason"], "incomplete_key")
        self.assertEqual([(r["row"], r["line_end"]) for r in records(self.log) if r["field"] == "spad"],
                         [("2", "3"), ("4", "4"), ("5", "5")])

    def test_utf16_sqlite_and_explicit_source_selection(self):
        table = 'soil "K"'
        path = self.raw / "soil #1.sqlite"
        db = sqlite3.connect(path)
        try:
            db.execute('CREATE TABLE "soil ""K""" ("group" TEXT, temp TEXT)')
            db.executemany('INSERT INTO "soil ""K""" VALUES(?, ?)', [("007", "25"), ("008", None)])
            db.commit()
        finally:
            db.close()
        (self.raw / "backup.tsv").write_bytes("group\ttemp\n007\t25\n".encode("utf-16"))
        original = self.snapshot()
        self.cli("init")
        self.assertIsNone(fetch(self.spec)["dataset"])
        profile = fetch(self.work / "intake.json")["tables"]
        self.assertTrue(any(r["encoding"] == "utf-16" and r["bom"] for r in profile))
        self.cli("build", 1)
        self.adjust(dataset=path.name, relation=table, measures={"temp":{"from_unit":"°C", "to_unit":"K"}})
        self.finish()
        self.assertEqual(records(self.cleaned), [{"group":"007", "temp":"298.15"}, {"group":"008", "temp":""}])
        self.assertEqual(records(self.log)[-1]["flag"], "sql_null")
        self.assertEqual(self.snapshot(), original)

    def test_reverse_molar_mass_and_range_are_auditable(self):
        self.begin("plot_id,no3\n002,62 ± 6.2\n003,124\n", measures={
            "no3":{"from_unit":"mg/L", "to_unit":"mmol/L", "molar_mass":"62", "maximum":"1.5"}})
        self.finish()
        rows = records(self.cleaned)
        self.assertEqual((rows[0]["no3"], rows[0]["no3_spread"], rows[1]["no3"]), ("1","0.1","2"))
        self.assertEqual(records(self.log)[-1]["flag"], "range")

    def test_protect_zero_sentinel_and_block_unsafe_destination(self):
        self.begin("plot_id,nitrate\n0001,0\n")
        self.adjust(measures={"nitrate": {"sentinels": [0, "0.0"]}})
        self.finish()
        self.assertEqual(records(self.cleaned)[0]["nitrate"], "0")
        self.assertTrue(any("true zero" in w for w in fetch(self.result)["warnings"]))
        self.adjust(measures={"nitrate": {}}, table_name="../bad.csv")
        self.cli("build", 2)
        self.assertFalse((self.out.parent / "bad.csv").exists())

    def test_power_density_censored_limits_and_ambiguous_date(self):
        self.begin("plot_id,light,count,area,when,t\n"
                   "001,1.20×10⁻³ mW,2 cm⁻²,3 m²,０３/０４/２４,25 ± 1 °C\n"
                   "002,<LOD,>ULOQ,0,2025-01-02,<0\n",
                   date_columns=["when"], measures={
                       "light": {"from_unit": "mW", "to_unit": "W", "lod": 0.5},
                       "count": {"from_unit": "cm⁻²", "to_unit": "m⁻²", "uloq": "10"},
                       "area": {"from_unit": "m²", "to_unit": "cm²"},
                       "t": {"from_unit": "°C", "to_unit": "K"}})
        self.finish()
        a, b = records(self.cleaned)
        self.assertEqual(Decimal(a["light"]), Decimal("0.0000012"))
        self.assertEqual([a[k] for k in ("count", "area", "when", "t", "t_spread")],
                         ["20000", "30000", "０３/０４/２４", "298.15", "1"])
        self.assertEqual([b[k] for k in ("light", "light_bound", "count", "count_bound", "t_bound")],
                         ["", "0.0005", "", "100000", "273.15"])
        self.assertTrue(any("ambiguous date" in w for w in fetch(self.result)["warnings"]))
        self.assertEqual(len(records(self.out / "row_lineage.csv")), 2)

    def test_all_duplicate_policies_and_decisions(self):
        self.begin("plot_id,lab,mass,root\n1,A,3,\n1,B,2,4\n2,A,1,1\n2,A,1,1\n",
                   key=["plot_id"], measures={"mass": {}, "root": {}})
        for mode, labs in (("equal", ["A"]), ("most_complete", ["B", "A"]),
                           ("authoritative", ["A", "A"]), ("keep_conflicts", ["A", "B", "A"])):
            with self.subTest(mode=mode):
                self.adjust(deduplication=mode, authority_field="lab", authority_order=["A", "B"])
                self.finish()
                self.assertEqual([r["lab"] for r in records(self.cleaned)], labs)
                self.assertEqual(len(records(self.out / "row_lineage.csv")), 4)

    def test_most_complete_ties_do_not_follow_input_order(self):
        for rows in ("1,B,3\n1,A,2\n", "1,A,2\n1,B,3\n"):
            self.begin("plot_id,lab,mass\n" + rows, key=["plot_id"], deduplication="most_complete")
            self.finish()
            self.assertEqual(records(self.cleaned)[0]["lab"], "A")

    def test_publish_subset_recomputed_from_raw(self):
        self.result = self.work / "result.json"
        self.descriptor["output_contract"] = {"required_files": ["cleaned.csv"],
                                              "allowed_files": ["cleaned.csv"]}
        store(self.raw / "case.json", self.descriptor)
        self.begin("plot_id,mass\n01,4\n", measures={"mass": {}})
        self.finish()
        self.assertEqual({f.name for f in self.out.iterdir()}, {"cleaned.csv"})
        store(self.cleaned, "plot_id,mass\n01,5\n")
        self.cli("verify", 1)

    def test_four_independent_quality_ledgers_and_reviewed_extreme(self):
        self.begin("plot_id,mass\n001,1\n002,2\n003,3\n004,4\n005,99\n006,ND\n007,bad\n001,1\n",
                   measures={"mass": {}}, key=["plot_id"])
        self.finish()
        for ledger, count in (("duplicates", 2), ("missing", 1), ("invalid", 1), ("outliers", 1)):
            self.assertEqual(len(records(self.out / (ledger + ".csv"))), count)
        self.assertEqual(records(self.out / "outliers.csv")[0]["value"], "99")
        self.assertIn("99", [row["mass"] for row in records(self.cleaned)])
        self.assertTrue(fetch(self.result)["warnings"])
        store(self.out / "outliers.csv", "no flags")
        self.cli("verify", 1)
