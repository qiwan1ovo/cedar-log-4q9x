---
name: furrow-cells
description: Clean wide, long, aggregate, multi-file or multi-table crop trial tables from CSV, TSV, OOXML .xlsx or SQLite. Preserve true zeros, convert units with exact rational arithmetic, detect unit conflicts, recover dirty tables, prove duplicate merges and trace every cell to its source sheet.
---

# Clean field trial tables with cell-level lineage

Read `/input/task.md`, `/input/case.json`, the field codebook and any unit policy before modifying a table.
Keep `/input` read-only, draft specs in `/app/work` and verified releases in `/app/output`.
Every verb accepts `--input/--source`, `--work/--scratch` and `--output/--publish`.
Keep plot numbers, block IDs and cultivar codes as text, preserving leading zeros.

## 1. Inspect real sources

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
```

- Safe on empty sources (`exit 0`); writes `/app/work/ledger_digest.md`, `ledger.starter.json` and `intake.json`.
- Scans CSV, TSV, PSV, OOXML `.xlsx` worksheets and read-only SQLite tables; prints detected encoding (`UTF-8`, `UTF-16`, `GB18030`, `CP1252`), delimiter/sheet, layout (`records`, `long`, `aggregate`), first 5 sample rows (pass `--redact` to mask raw cell values into shapes) and structural diagnostics (preamble banners, blank rows, repeated headers, ragged rows, mojibake or Excel formulas).
- Confirm whether each row is an individual plot visit or an already aggregated treatment summary. Never fabricate synthetic individuals from means or counts.

## 2. Write `/app/work/clean_spec.json`

Never submit an unreviewed starter. Write `/app/work/clean_spec.json` from the real columns, units, limits and duplicate policy in `/input/task.md` (aliases like `file`/`source`, `sheet`, `keys`, `dedup`, `measurements` are accepted):

```json
{
  "dataset": "wheat_summary.csv",
  "mode": "aggregate",
  "key": [],
  "measures": {
    "leachate_no3": {"unit_column": "no3_unit", "to_unit": "mg/L", "lod": "0.1"},
    "soil_pH": {"from_unit": "pH", "to_unit": "pH", "dimensionless": true, "minimum": "0", "maximum": "14"},
    "canopy_temp": {"from_unit": "°C", "to_unit": "K", "spread": "canopy_temp_sd"},
    "temp_sd": {"unit_column": "temp_unit", "to_unit": "K", "scale_only": true}
  }
}
```

- **Wide records & mixed inline units**: set `"mode": "records"` and `"key": ["plot_id"]` (auto-detected batch columns stay in the effective key). For columns with mixed inline units (e.g. `500 ug/L` alongside `1.2 mg/L`), omit `from_unit` (`{"to_unit": "mg/L"}`) or set `"allow_inline_units": true`; genuine conflicts (`unit_column` vs inline unit, or incompatible dimensions) leave the value blank as `corrupt` with `unit_conflict` logged in `cell_lineage.csv`, `invalid.csv` and `report.md`.
- **Long format**: set `"analyte"`, `"value"`, `"unit_column"`, per-analyte `"to": {"N": "g/kg", "temp": "K"}` and optional `"dispersion_column": "stat_type"` (so `SD`/`SE` rows scale linearly without temperature offsets and never collide with means).
- **Dirty CSV / `.xlsx` intake switches** (all opt-in, per-source or top-level): `sheet` (select `.xlsx` worksheet), `skip_preamble_rows` (`int` or `"auto"`), `skip_blank_rows: true`, `skip_repeated_headers: true`, `skip_footer_prefixes: ["Note:"]`, `ragged_rows: "quarantine"|"pad"`, `repair_mojibake: true`, `allow_cached_formulas: true` (formulas are rejected by default and warned with `Sheet!Cell` coordinates when enabled). Skipped physical rows are audited in `skipped_rows.csv` with row conservation.
- **Multi-file & multi-table**: use `"sources": [{"dataset": "site_a.csv"}, {"dataset": "site_b.csv"}]` for identical headers, or `"tables": [{"name": "plots", "dataset": "study.xlsx", "sheet": "Plots", "table_name": "cleaned/plots.csv", ...}, ...]` with optional `"cross_table_checks"` (`subset`, `exact_match`, `disjoint`, `row_count_equal`) for heterogeneous sheets or files.

## 3. Build, verify and publish in one pass

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
```

`build` (alias `run`) runs intake verification, cleaning, exact rational recomputation, duplicate-merge proof and atomic publication. Pass `--register-artifacts rel/fig.svg=/app/work/fig.svg` (or `extra_artifacts` in spec) to hash, protect and replay downstream figures or derived tables. Legacy `init`, `verify` and `finalize` remain available.

### Scientific value, precision & duplicate safeguards
- **True zeros & censoring**: preserve measured `0` / `0.0` unless the codebook authorizes `allow_zero_as_missing: true`. Separate blanks, missing codes (`NA`/`NR`/`—`), sentinels, `ND`, `<`/`<=`/`≤` (`<LOD`, `<DL`, `<MDL`, `<LOQ`, `<MQL`, `BDL`, `BLQ`) and `>`/`>=`/`≥` (`>ULOQ`, `>ULOD`); store converted bounds in `_bound` + normalized `_operator` without substituting half-LOD.
- **Exact units, custom affine & precision**: supports SI mass/amount/volume (`dL`/`mL`/`µL`), length/area, time (`s`/`min`/`h`/`d`), energy (`J`/`kJ`/`MJ`), pressure (`Pa`/`kPa`/`bar`/`atm`), `ppm`/`ppb`/`ppt`/`‰`/`%`, `dimensionless: true`, and custom affine `"conversions": {"mV": {"factor": "-2", "offset": "10"}}` (negative slopes reverse interval endpoints/brackets and flip inequalities). Supports `places` or `significant_digits`, thousands commas (`1,250.5`), no-space ranges (`20-30 °C`), repeated-unit ranges (`20 °C – 30 °C`) and unambiguous `date_columns` normalization while keeping ambiguous dates (`03/04/24`) verbatim.
- **Reversibility & merge proof**: every numeric lineage row records `conversion_exact`, `display_rounded` and `recoverable_from_display` (`false` whenever rounded). Duplicate strategies (`equal`, `exact`, `most_complete`, `authoritative`, `keep_conflicts`, optional `normalize_keys: true`) compare exact unrounded rationals/bounds/operators (`1.241` vs `1.244` at `places=2` never merge; `<=500 ug/L` and `≤0.50 mg/L` merge order-invariantly) and are independently re-proved by `recheck_ledger.py`. `report.md` includes a per-field quality breakdown with explicit observation denominators `N`.

## 4. Reconcile contract & optional computed fields

Standard contract deliverables (`cleaned_csv`, `summary_csv`, `report_md`, `row_lineage_csv`, `cell_lineage_csv`, `duplicates_csv`, `conflicts_csv`, `missing_csv`, `invalid_numeric_csv`, `outliers_csv`, `skipped_rows_csv`) across JSON Schema, nested and flat contracts resolve automatically.

Check `/app/output/result.json` for `status: "completed"`, `contract_valid: true`, `sources`, `artifacts` and `warnings[]`. Soft advisories remain in `warnings[]` without downgrading a valid build. Only if `output_contract_check.needs_agent_mapping` lists extra computed fields, write them to `/app/work/contract_values.json` and run:

```sh
python3 -B "$KIT_HOME/engine/furrow_cells.py" finalize --finalize-values /app/work/contract_values.json
python3 -B "$KIT_HOME/engine/furrow_cells.py" verify
```

Budget 64 rounds / 900 seconds; reserve 180 seconds for raw-source reconciliation. See [methods](specs/methods.md), [contracts](specs/contracts.md) and [manual](MANUAL.md).
