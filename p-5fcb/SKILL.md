---
name: furrow-cells
description: Clean wide, long, aggregate or multi-file crop trial tables from CSV, TSV or SQLite. Preserve true zeros, convert units with exact arithmetic, resolve batch/plot duplicates and trace every cell to its source sheet.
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

- Inspection works on empty sources (`exit 0`) and writes `/app/work/ledger_digest.md`, `ledger.starter.json` and `intake.json`.
- Review detected encoding (`UTF-8`, `UTF-16`, `GB18030`), delimiter, table headers, SQLite relations and suggested layout (`records`, `long` or `aggregate`).
- Confirm whether one row represents an individual plot observation or an already aggregated treatment summary. Never fabricate individual replicates from means or counts.

## 2. Write `/app/work/clean_spec.json`

Never submit an unreviewed starter. Write `/app/work/clean_spec.json` from the real columns, units, limits and duplicate policy in `/input/task.md` (extra descriptive keys like `notes` and standard aliases such as `file`/`source`, `keys`, `dedup`, `measurements` are accepted):

```json
{
  "dataset": "wheat.csv",
  "mode": "records",
  "key": ["plot_id"],
  "batches": ["batch"],
  "deduplication": "equal",
  "measures": {
    "soil": {"from_unit": "mg/kg", "to_unit": "g/kg", "lod": "0.2"},
    "temp": {"from_unit": "°C", "to_unit": "K", "spread": "temp_sd"}
  }
}
```

- **Long format**: set `"analyte"`, `"value"`, `"unit_column"` and a per-analyte target unit map `"to": {"N": "g/kg", "P": "g/kg"}` (cross-dimension conversions are blocked).
- **Aggregate summaries**: set `"mode": "aggregate"` to preserve treatment summaries into `summary.csv` without expanding counts into synthetic observations.
- **Multi-file inputs**: supply `"sources": [{"dataset": "site_a.csv"}, {"dataset": "site_b.csv"}]` for files sharing repaired headers (optional per-file `encoding`, `separator` or SQLite `relation`).

## 3. Build, verify and publish in one pass

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
```

`build` (alias `run`) automatically runs intake verification, cleaning, exact fraction recomputation and publication. Legacy `init`, `verify` and `finalize` remain available for staged checks. Rerunning in a non-empty `/app/output` replaces artifacts atomically when `/app/work/clean_spec.json` changes.

### Scientific value & duplicate safeguards
- **True zeros & censoring**: preserve measured `0` / `0.0` unless the codebook explicitly authorizes `allow_zero_as_missing: true`. Separate blanks, sentinels, `ND`, `<LOD`, `<LOQ` and `>ULOQ`; store converted bounds in `_bound` + direction columns without substituting half-LOD as a point estimate.
- **Exact units, spreads & intervals**: parse `1.20×10⁻³`, `value ± spread` (reject negative spread) and `[a, b]`/`(a, b]` intervals (reject inverted bounds). Case-sensitive prefixes distinguish `mW`/`MW` and `m²`/`m⁻²`; temperature offsets apply only to centers/endpoints while `±` spreads scale linearly.
- **Duplicate resolution** (`equal`, `most_complete`, `authoritative` with `authority_field`/`authority_order`, or `keep_conflicts`): compare unrounded values within batch+key, keep `row_lineage.csv`, `cell_lineage.csv` and separate `missing.csv`, `invalid.csv`, `duplicates.csv`, `conflicts.csv` and `outliers.csv` (Tukey `1.5×IQR` + Modified-Z `>3.5`, flagged without auto-deletion).

## 4. Reconcile contract & optional computed fields

Standard Q01 contract deliverables (`cleaned_csv`, `summary_csv`, `report_md`, `row_lineage_csv`, `cell_lineage_csv`, `duplicates_csv`, `conflicts_csv`, `missing_csv`, `outliers_csv`, etc.) across JSON Schema, nested and flat contracts resolve automatically, honoring custom target filenames. An empty or absent `allowed_files` publishes the full evidence bundle; a nonempty list moves unlisted files into `/app/work`.

Check `/app/output/result.json` for `status: "completed"`, `contract_valid: true`, `sources`, `artifacts` and `warnings[]`. Soft advisories (ambiguous dates, range flags, protected zeros, outlier notices) remain in `warnings[]` without downgrading a valid build. Only if `output_contract_check.needs_agent_mapping` lists extra computed fields, write them to `/app/work/contract_values.json` and run:

```sh
python3 -B "$KIT_HOME/engine/furrow_cells.py" finalize --finalize-values /app/work/contract_values.json
python3 -B "$KIT_HOME/engine/furrow_cells.py" verify
```

Budget 64 rounds / 900 seconds; reserve 180 seconds for raw-source reconciliation. See [methods](specs/methods.md), [contracts](specs/contracts.md) and [manual](MANUAL.md).
