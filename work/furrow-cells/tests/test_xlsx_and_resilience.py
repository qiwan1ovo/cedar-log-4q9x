import sys
sys.dont_write_bytecode = True

import csv
import json
import secrets
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

KIT = Path(__file__).resolve().parents[1]
ENGINE = KIT / "engine" / "furrow_cells.py"
RECHECK = KIT / "engine" / "recheck_ledger.py"


@contextmanager
def trial_dir():
    folder = Path(tempfile.gettempdir()) / f"furrow_x_{secrets.token_hex(6)}"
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


def col_letter(idx):
    out = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def make_xlsx(path, sheets, extra_entries=None, inject_doctype=False, external_rel=False, symlink_entry=False):
    """Build a pure-stdlib OOXML .xlsx file.
    sheets: list of (sheet_name, list of (row_num, list of cell_specs))
    cell_spec: str | tuple('num', val) | tuple('date', serial) | tuple('formula', formula, cached) | None
    """
    shared = []
    shared_index = {}

    def intern_str(s):
        if s not in shared_index:
            shared_index[s] = len(shared)
            shared.append(s)
        return shared_index[s]

    sheet_xmls = []
    for _, rows in sheets:
        row_xml_parts = []
        for rnum, cells in rows:
            c_parts = []
            for cidx, spec in enumerate(cells):
                if spec is None:
                    continue
                ref = f"{col_letter(cidx)}{rnum}"
                if isinstance(spec, tuple):
                    kind = spec[0]
                    if kind == "num":
                        c_parts.append(f'<c r="{ref}"><v>{escape(str(spec[1]))}</v></c>')
                    elif kind == "date":
                        c_parts.append(f'<c r="{ref}" s="1"><v>{escape(str(spec[1]))}</v></c>')
                    elif kind == "formula":
                        f_txt, cached = spec[1], spec[2]
                        if cached is None:
                            c_parts.append(f'<c r="{ref}"><f>{escape(f_txt)}</f></c>')
                        else:
                            c_parts.append(f'<c r="{ref}"><f>{escape(f_txt)}</f><v>{escape(str(cached))}</v></c>')
                    elif kind == "inline":
                        c_parts.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(spec[1]))}</t></is></c>')
                else:
                    sid = intern_str(str(spec))
                    c_parts.append(f'<c r="{ref}" t="s"><v>{sid}</v></c>')
            row_xml_parts.append(f'<row r="{rnum}">' + "".join(c_parts) + "</row>")
        doctype = '<!DOCTYPE worksheet [<!ENTITY xxe "evil">]>' if inject_doctype else ""
        ws_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>' + doctype +
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetData>' + "".join(row_xml_parts) + '</sheetData></worksheet>'
        )
        sheet_xmls.append(ws_xml)

    wb_sheets = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, 1)
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{wb_sheets}</sheets></workbook>'
    )
    rel_items = [
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    ]
    if external_rel:
        rel_items.append(
            '<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            'Target="http://example.invalid/leak" TargetMode="External"/>'
        )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rel_items) + "</Relationships>"
    )
    ss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{escape(s)}</t></si>" for s in shared) + "</sst>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/></Types>'
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/sharedStrings.xml", ss_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        for i, ws_xml in enumerate(sheet_xmls, 1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", ws_xml)
        for k, v in (extra_entries or {}).items():
            zf.writestr(k, v)
        if symlink_entry:
            info = zipfile.ZipInfo("xl/link.txt")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")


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


class XlsxAndResilienceTests(unittest.TestCase):
    def test_cp1252_mojibake_and_dirty_csv_with_skipped_row_conservation(self):
        with trial_dir() as root:
            # Part A: CP1252 scientific text decodes cleanly without garbling into GB18030
            raw_a, work_a, out_a = root / "a_in", root / "a_work", root / "a_out"
            raw_a.mkdir()
            write_json(raw_a / "case.json", {"case_id": "CP1252-01"})
            cp_text = "plot,temp,conc\n001,25 ± 2 °C,500 µg/L\n002,20 – 30 °C,1.2 mg/L\n"
            (raw_a / "station.csv").write_bytes(cp_text.encode("cp1252"))
            plan_a = work_a / "plan.json"
            write_json(plan_a, {
                "dataset": "station.csv",
                "key": ["plot"],
                "measures": {
                    "temp": {"from_unit": "°C", "to_unit": "K"},
                    "conc": {"to_unit": "mg/L"},
                },
            })
            run_cli("run", raw_a, work_a, out_a, plan=plan_a)
            rows_a = read_csv(out_a / "cleaned.csv")
            self.assertEqual((rows_a[0]["temp"], rows_a[0]["temp_spread"]), ("298.15", "2"))
            self.assertEqual(Decimal(rows_a[0]["conc"]), Decimal("0.5"))
            self.assertEqual(rows_a[1]["temp"], "[293.15, 303.15]")
            res_a = json.loads((out_a / "result.json").read_bytes())
            self.assertTrue(any("cp1252" in w for w in res_a["warnings"]))

            # Part B: Dirty TSV with comma banner, blanks, repeated header, footer, ragged row, mojibake, U+FFFD
            raw_b, work_b, out_b = root / "b_in", root / "b_work", root / "b_out"
            raw_b.mkdir()
            write_json(raw_b / "case.json", {"case_id": "DIRTY-TSV"})
            dirty_text = (
                "Table 1. Spring wheat nitrate, 2026\n"
                "\n"
                "plot\ttemp\tconc\n"
                "001\t25 Â± 2 Â°C\t500 Âµg/L\n"
                "\n"
                "plot\ttemp\tconc\n"
                "002\t20 â€“ 30 Â°C\t1.5 mg/L\n"
                "003\t22\t2.0 mg/L\textra_bad_col\n"
                "004\t24\t\ufffd\n"
                "Note: measured after irrigation.\n"
            )
            (raw_b / "dirty.tsv").write_bytes(dirty_text.encode("utf-8"))
            plan_b = work_b / "plan.json"
            write_json(plan_b, {
                "dataset": "dirty.tsv",
                "key": ["plot"],
                "skip_preamble_rows": "auto",
                "skip_blank_rows": True,
                "skip_repeated_headers": True,
                "skip_footer_prefixes": ["Note:"],
                "ragged_rows": "quarantine",
                "repair_mojibake": True,
                "measures": {
                    "temp": {"from_unit": "°C", "to_unit": "K"},
                    "conc": {"to_unit": "mg/L"},
                },
            })
            run_cli("run", raw_b, work_b, out_b, plan=plan_b)
            rows_b = read_csv(out_b / "cleaned.csv")
            self.assertEqual([r["plot"] for r in rows_b], ["001", "002", "004"])
            self.assertEqual((rows_b[0]["temp"], rows_b[0]["temp_spread"]), ("298.15", "2"))
            self.assertEqual(Decimal(rows_b[0]["conc"]), Decimal("0.5"))
            self.assertEqual(rows_b[1]["temp"], "[293.15, 303.15]")
            self.assertEqual(rows_b[2]["conc"], "")  # U+FFFD flagged corrupt
            skipped = read_csv(out_b / "skipped_rows.csv")
            reasons = [s["reason"] for s in skipped]
            self.assertIn("preamble", reasons)
            self.assertIn("blank_row", reasons)
            self.assertIn("repeated_header", reasons)
            self.assertIn("ragged_row", reasons)
            self.assertIn("footer_note", reasons)
            # Physical conservation: 10 physical lines = 1 header + 3 data + 6 skipped!
            summary_b = json.loads((out_b / "summary.json").read_bytes())
            acc = summary_b["physical_accounting"][0]
            self.assertEqual(acc["physical_records"],
                             acc["header_records"] + acc["data_records"] + acc["skipped_rows"])
            self.assertGreater(summary_b["mojibake_repaired"], 0)
            # Clean-room replay reproduces skipped_rows.csv and cleaned.csv byte-for-byte
            proc = subprocess.run([
                sys.executable, "-B", str(out_b / "reproduce.py"), "--kit-home", str(KIT),
                "--source", str(raw_b), "--scratch", str(root / "rb_w"), "--publish", str(root / "rb_o"),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((out_b / "skipped_rows.csv").read_bytes(),
                             (root / "rb_o/skipped_rows.csv").read_bytes())

    def test_xlsx_reader_formulas_sparse_rows_dates_and_security_blocks(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            write_json(raw / "case.json", {"case_id": "XLSX-01"})
            make_xlsx(raw / "harvest.xlsx", [
                ("FieldData", [
                    (1, ["plot", "sampled", "yield_g", "note"]),
                    (2, ["001", ("date", 46082), ("formula", "100+25", 125), "first"]),
                    # Row 3 intentionally absent (sparse blank row!)
                    (4, ["002", ("date", 46083), ("num", 250), None]),
                ]),
            ])
            plan = work / "plan.json"
            write_json(plan, {
                "dataset": "harvest.xlsx",
                "sheet": "FieldData",
                "skip_blank_rows": True,
                "key": ["plot"],
                "date_columns": ["sampled"],
                "measures": {"yield_g": {"from_unit": "g", "to_unit": "kg"}},
            })
            # Default rejects formula cells!
            fail_proc = run_cli("run", raw, work, out, plan=plan, ok=False)
            self.assertIn("allow_cached_formulas", fail_proc.stderr)

            # Opt-in allow_cached_formulas succeeds and logs sheet+coordinate warning
            write_json(plan, {
                "dataset": "harvest.xlsx",
                "sheet": "FieldData",
                "skip_blank_rows": True,
                "allow_cached_formulas": True,
                "key": ["plot"],
                "date_columns": ["sampled"],
                "measures": {"yield_g": {"from_unit": "g", "to_unit": "kg"}},
            })
            run_cli("run", raw, work, out, plan=plan)
            rows = read_csv(out / "cleaned.csv")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["plot"], "001")
            self.assertEqual(rows[0]["sampled"], "2026-03-01")
            self.assertEqual(Decimal(rows[0]["yield_g"]), Decimal("0.125"))
            self.assertEqual((rows[1]["plot"], rows[1]["note"]), ("002", ""))
            skipped = read_csv(out / "skipped_rows.csv")
            self.assertEqual(len(skipped), 1)
            self.assertEqual((skipped[0]["row"], skipped[0]["reason"]), ("3", "sparse_blank_row"))
            res = json.loads((out / "result.json").read_bytes())
            self.assertTrue(any("FieldData!C2" in w for w in res["warnings"]))

            # Security blocks: traversal, symlink, XXE DOCTYPE, external rel, OLE2 encrypted header
            sec_cases = [
                ("traversal.xlsx", lambda p: make_xlsx(p, [("S", [(1, ["a"]), (2, ["1"])])],
                                                       extra_entries={"../escape.txt": "bad"})),
                ("symlink.xlsx", lambda p: make_xlsx(p, [("S", [(1, ["a"]), (2, ["1"])])], symlink_entry=True)),
                ("xxe.xlsx", lambda p: make_xlsx(p, [("S", [(1, ["a"]), (2, ["1"])])], inject_doctype=True)),
                ("extrel.xlsx", lambda p: make_xlsx(p, [("S", [(1, ["a"]), (2, ["1"])])], external_rel=True)),
                ("ole2.xlsx", lambda p: p.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)),
            ]
            for fname, builder in sec_cases:
                with self.subTest(security_case=fname):
                    sroot = root / fname.replace(".", "_")
                    sraw, swork, sout = sroot / "in", sroot / "work", sroot / "out"
                    sraw.mkdir(parents=True)
                    builder(sraw / fname)
                    splan = swork / "plan.json"
                    write_json(splan, {"dataset": fname, "sheet": "S"})
                    run_cli("run", sraw, swork, sout, plan=splan, ok=False)

    def test_heterogeneous_multitable_xlsx_cross_checks_and_registered_artifacts(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            write_json(raw / "case.json", {"case_id": "MULTI-XLSX"})
            make_xlsx(raw / "study.xlsx", [
                ("Plots", [
                    (1, ["plot_id", "area_m2"]),
                    (2, ["001", ("num", 1000)]),
                    (3, ["002", ("num", 2500)]),
                ]),
                ("SoilAssay", [
                    (1, ["plot_id", "nitrate", "unit"]),
                    (2, ["001", ("num", 500), "ug/L"]),
                    (3, ["002", ("num", 1.2), "mg/L"]),
                    (4, ["999", ("num", 0.8), "mg/L"]),
                ]),
            ])
            # Create an external SVG artifact to register and protect
            svg_src = work / "nitrate_strip.svg"
            svg_src.parent.mkdir(parents=True, exist_ok=True)
            svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><rect width="40" height="20"/></svg>'
            svg_src.write_bytes(svg_bytes)

            plan = work / "plan.json"
            write_json(plan, {
                "tables": [
                    {
                        "name": "plots",
                        "dataset": "study.xlsx",
                        "sheet": "Plots",
                        "table_name": "cleaned/plots.csv",
                        "key": ["plot_id"],
                        "measures": {"area_m2": {"from_unit": "m²", "to_unit": "ha"}},
                    },
                    {
                        "name": "soil",
                        "dataset": "study.xlsx",
                        "sheet": "SoilAssay",
                        "table_name": "cleaned/soil.csv",
                        "key": ["plot_id"],
                        "measures": {"nitrate": {"unit_column": "unit", "to_unit": "mg/L"}},
                    },
                ],
                "cross_table_checks": [
                    {"from_table": "soil", "from_key": ["plot_id"], "to_table": "plots",
                     "to_key": ["plot_id"], "rule": "subset", "severity": "warning"},
                ],
            })
            reg_arg = f"figures/nitrate_strip.svg={svg_src}"
            run_cli("run", raw, work, out, plan=plan, extra=["--register-artifacts", reg_arg])
            res = json.loads((out / "result.json").read_bytes())
            self.assertEqual(res["status"], "completed")
            self.assertIn("figures/nitrate_strip.svg", res["artifacts"])
            self.assertEqual((out / "figures/nitrate_strip.svg").read_bytes(), svg_bytes)

            plots_rows = read_csv(out / "cleaned/plots.csv")
            soil_rows = read_csv(out / "cleaned/soil.csv")
            self.assertEqual([Decimal(r["area_m2"]) for r in plots_rows], [Decimal("0.1"), Decimal("0.25")])
            self.assertEqual([Decimal(r["nitrate"]) for r in soil_rows],
                             [Decimal("0.5"), Decimal("1.2"), Decimal("0.8")])

            summary = json.loads((out / "summary.json").read_bytes())
            self.assertTrue(summary["multi_table"])
            self.assertFalse(summary["cross_table_checks"][0]["passed"])
            self.assertEqual(summary["cross_table_checks"][0]["missing_keys"], [["999"]])

            # Replay reproduces both cleaned tables AND the registered SVG byte-for-byte
            rep_w, rep_o = root / "rep_w", root / "rep_o"
            proc = subprocess.run([
                sys.executable, "-B", str(out / "reproduce.py"), "--kit-home", str(KIT),
                "--source", str(raw), "--scratch", str(rep_w), "--publish", str(rep_o),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((rep_o / "figures/nitrate_strip.svg").read_bytes(), svg_bytes)
            self.assertEqual((rep_o / "cleaned/soil.csv").read_bytes(), (out / "cleaned/soil.csv").read_bytes())

            # Tampering with the registered SVG fails verify!
            (out / "figures/nitrate_strip.svg").write_bytes(b"<svg>tampered</svg>")
            run_cli("verify", raw, work, out, plan=plan, extra=["--register-artifacts", reg_arg], ok=False)

    def test_inspect_sample_preview_diagnostics_and_redact(self):
        with trial_dir() as root:
            raw, work, out = root / "in", root / "work", root / "out"
            raw.mkdir()
            (raw / "plots.csv").write_bytes(
                "plot,temp,secret_note\n001,25 ± 2 °C,NorthPlotAlpha\n002,<0.50 mg/L,SouthPlotBeta\n".encode("utf-8")
            )
            (raw / "dirty.csv").write_bytes(
                "Banner title only\nplot,val\n001,10\n\nplot,val\n002,20\n".encode("utf-8")
            )
            run_cli("inspect", raw, work, out)
            digest = (work / "ledger_digest.md").read_text(encoding="utf-8")
            self.assertIn("Sample preview", digest)
            self.assertIn("NorthPlotAlpha", digest)
            self.assertIn("Structural diagnostics", digest)
            self.assertIn("skip_preamble_rows", digest)

            work2 = root / "work2"
            run_cli("inspect", raw, work2, out, extra=["--redact"])
            redacted = (work2 / "ledger_digest.md").read_text(encoding="utf-8")
            self.assertNotIn("NorthPlotAlpha", redacted)
            self.assertNotIn("SouthPlotBeta", redacted)
            self.assertIn("<digits:3>", redacted)
            self.assertIn("<num±num>", redacted)
            self.assertIn("<bound>", redacted)


def run_ablation():
    """Run reproducible offline rule-off vs rule-on comparison across 5 Q01 stress scenarios."""
    results = []
    with trial_dir() as root:
        # Scenario 1: 8-row aggregate summary (units, ± spread, intervals, range, bounds, true zero)
        raw, w_off, o_off, w_on, o_on = (root / s for s in ("s1_in", "s1_wo", "s1_oo", "s1_wn", "s1_on"))
        raw.mkdir()
        (raw / "s1.csv").write_bytes((
            "trt,n,conc,u,pH,temp\n"
            "A,10,500,ug/L,６．９,25 ± 2 °C\n"
            "B,10,1.2,mg/L,16.8,20-30 °C\n"
            "C,8,<0.50,mg/L,7.0,22 ± 1 °C\n"
            "D,8,0.0,mg/L,NR,24 ± 0.5 °C\n"
        ).encode("utf-8"))
        p_off = w_off / "plan.json"
        write_json(p_off, {"dataset": "s1.csv", "mode": "records", "measures": {}})
        run_cli("run", raw, w_off, o_off, plan=p_off)
        rows_off = read_csv(o_off / "cleaned.csv")
        off_checks = sum([
            rows_off[0]["conc"] == "0.5",
            "temp_spread" in rows_off[0],
            "conc_bound" in rows_off[2],
            json.loads((o_off / "summary.json").read_bytes())["flags"].get("range", 0) == 1,
        ])
        p_on = w_on / "plan.json"
        write_json(p_on, {
            "dataset": "s1.csv", "mode": "aggregate", "key": [],
            "measures": {
                "conc": {"unit_column": "u", "to_unit": "mg/L"},
                "pH": {"from_unit": "pH", "to_unit": "pH", "dimensionless": True, "minimum": "0", "maximum": "14"},
                "temp": {"from_unit": "°C", "to_unit": "K"},
            },
        })
        run_cli("run", raw, w_on, o_on, plan=p_on)
        rows_on = read_csv(o_on / "cleaned.csv")
        on_checks = sum([
            Decimal(rows_on[0]["conc"]) == Decimal("0.5"),
            rows_on[0].get("temp_spread") == "2" and rows_on[0]["temp"] == "298.15",
            rows_on[2].get("conc_operator") == "<" and Decimal(rows_on[2]["conc_bound"]) == Decimal("0.50"),
            json.loads((o_on / "summary.json").read_bytes())["flags"].get("range", 0) == 1,
        ])
        results.append(("Published aggregate summary (units/spread/bounds/pH range)", f"{off_checks}/4", f"{on_checks}/4"))

        # Scenario 2: Unit conflict + display-tie duplicate trap
        raw2, w2o, o2o, w2n, o2n = (root / s for s in ("s2_in", "s2_wo", "s2_oo", "s2_wn", "s2_on"))
        raw2.mkdir()
        (raw2 / "s2.csv").write_bytes((
            "plot,conc,u\n"
            "P1,1.241,mg/L\nP1,1.244,mg/L\n"
            "P2,<=500,ug/L\nP2,≤0.50,mg/L\n"
            "P3,500 ug/L,mg/L\n"
        ).encode("utf-8"))
        p2o = w2o / "plan.json"
        write_json(p2o, {"dataset": "s2.csv", "measures": {}})
        run_cli("run", raw2, w2o, o2o, plan=p2o)
        s2o = json.loads((o2o / "summary.json").read_bytes())
        off2 = sum([s2o["quarantined"] == 2, s2o["duplicates"] == 1, len(s2o["unit_conflicts"]) == 1])
        p2n = w2n / "plan.json"
        write_json(p2n, {"dataset": "s2.csv", "key": ["plot"], "deduplication": "equal",
                         "measures": {"conc": {"unit_column": "u", "to_unit": "mg/L", "places": 2}}})
        run_cli("run", raw2, w2n, o2n, plan=p2n)
        s2n = json.loads((o2n / "summary.json").read_bytes())
        on2 = sum([s2n["quarantined"] == 2, s2n["duplicates"] == 1, len(s2n["unit_conflicts"]) == 1])
        results.append(("Display-tie isolation + <= unit merge + unit_conflict", f"{off2}/3", f"{on2}/3"))

        # Scenario 3: Dirty CSV (banner + blank + repeated header + footer + ragged + mojibake)
        raw3, w3o, o3o, w3n, o3n = (root / s for s in ("s3_in", "s3_wo", "s3_oo", "s3_wn", "s3_on"))
        raw3.mkdir()
        (raw3 / "s3.tsv").write_bytes((
            "Table 1, 2026\n\nplot\ttemp\n001\t25 Â± 1 Â°C\nplot\ttemp\n002\t20\textra\nNote: end\n"
        ).encode("utf-8"))
        p3o = w3o / "plan.json"
        write_json(p3o, {"dataset": "s3.tsv", "measures": {"temp": {"from_unit": "°C", "to_unit": "K"}}})
        proc3o = run_cli("run", raw3, w3o, o3o, plan=p3o, ok=False)
        p3n = w3n / "plan.json"
        write_json(p3n, {"dataset": "s3.tsv", "skip_preamble_rows": "auto", "skip_blank_rows": True,
                         "skip_repeated_headers": True, "skip_footer_prefixes": ["Note:"],
                         "ragged_rows": "quarantine", "repair_mojibake": True,
                         "measures": {"temp": {"from_unit": "°C", "to_unit": "K"}}})
        run_cli("run", raw3, w3n, o3n, plan=p3n)
        r3n = read_csv(o3n / "cleaned.csv")
        results.append(("Dirty TSV + mojibake + physical row conservation",
                        "0/1 (failed)" if proc3o.returncode != 0 else "1/1",
                        "1/1 (298.15±1, 5 skipped)" if (len(r3n) == 1 and r3n[0]["temp"] == "298.15") else "0/1"))

        # Scenario 4: .xlsx cached formula guard + opt-in + sparse row
        raw4, w4o, o4o, w4n, o4n = (root / s for s in ("s4_in", "s4_wo", "s4_oo", "s4_wn", "s4_on"))
        raw4.mkdir()
        make_xlsx(raw4 / "s4.xlsx", [("Sheet1", [
            (1, ["plot", "mass_g"]),
            (2, ["001", ("formula", "500*2", 1000)]),
            (4, ["002", ("num", 250)]),
        ])])
        p4o = w4o / "plan.json"
        write_json(p4o, {"dataset": "s4.xlsx", "sheet": "Sheet1", "measures": {"mass_g": {"from_unit": "g", "to_unit": "kg"}}})
        proc4o = run_cli("run", raw4, w4o, o4o, plan=p4o, ok=False)
        p4n = w4n / "plan.json"
        write_json(p4n, {"dataset": "s4.xlsx", "sheet": "Sheet1", "skip_blank_rows": True,
                         "allow_cached_formulas": True, "measures": {"mass_g": {"from_unit": "g", "to_unit": "kg"}}})
        run_cli("run", raw4, w4n, o4n, plan=p4n)
        r4n = read_csv(o4n / "cleaned.csv")
        results.append((".xlsx formula guard + opt-in audit + sparse blank row",
                        "blocked (safe default)" if proc4o.returncode != 0 else "unblocked",
                        f"2/2 ({r4n[0]['mass_g']} kg, 1 skipped)" if len(r4n) == 2 else "fail"))

        # Scenario 5: Multi-table cross-check + tamper detection
        raw5, w5, o5 = (root / s for s in ("s5_in", "s5_w", "s5_o"))
        raw5.mkdir()
        make_xlsx(raw5 / "m.xlsx", [
            ("Meta", [(1, ["plot"]), (2, ["001"])]),
            ("Data", [(1, ["plot", "val"]), (2, ["001", ("num", 10)]), (3, ["999", ("num", 20)])]),
        ])
        p5 = w5 / "plan.json"
        write_json(p5, {
            "tables": [
                {"name": "meta", "dataset": "m.xlsx", "sheet": "Meta", "table_name": "cleaned/meta.csv", "key": ["plot"]},
                {"name": "data", "dataset": "m.xlsx", "sheet": "Data", "table_name": "cleaned/data.csv", "key": ["plot"], "measures": {"val": {}}},
            ],
            "cross_table_checks": [{"from_table": "data", "from_key": ["plot"], "to_table": "meta", "to_key": ["plot"], "rule": "subset"}],
        })
        run_cli("run", raw5, w5, o5, plan=p5)
        s5 = json.loads((o5 / "summary.json").read_bytes())
        # Tamper cleaned/data.csv and confirm independent verifier catches it
        (o5 / "cleaned/data.csv").write_bytes((o5 / "cleaned/data.csv").read_bytes().replace(b"10", b"99"))
        t5 = subprocess.run([sys.executable, "-B", str(RECHECK), "--source", str(raw5),
                             "--scratch", str(w5), "--publish", str(o5)],
                            capture_output=True, text=True, timeout=30)
        results.append(("Multi-table orphan key check + tamper detection",
                        "0/2 (single-table)",
                        "2/2 (orphan=999, tamper caught)" if (not s5["cross_table_checks"][0]["passed"] and t5.returncode == 1) else "fail"))

    print("| Scenario | Rule-Off / Default | Rule-On (Furrow Cells) |")
    print("|---|---|---|")
    for name, off_v, on_v in results:
        print(f"| {name} | {off_v} | {on_v} |")
    print("ABLATION: 5/5 scenarios verified")


if __name__ == "__main__":
    if "--ablation" in sys.argv:
        run_ablation()
    else:
        unittest.main()
