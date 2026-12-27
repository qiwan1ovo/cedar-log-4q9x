# Furrow Cells

Clean crop trial tables from CSV, TSV, PSV, OOXML `.xlsx` or SQLite: distinguish true zeros from censored observations, convert units with exact rational arithmetic, audit unit conflicts, recover dirty exports, reconcile plot and batch keys, and trace every reported value to its original field sheet.

## Wheat light intensity, summaries and multi-sheet workbooks

A wheat station records plot 001 across harvests, spreadsheets and published summaries. One harvest exports printing-style exponents or Windows-1252 symbols, another includes title banners, cached formulas or mixed `ug/L` and `mg/L` readings, and a summary sheet pairs temperatures with independent `SD` dispersion columns. A defensible cleaning decision keeps exact source coordinates, proves duplicate merges on unrounded rationals and accounts for every physical row.

A field manager supplies measurement definitions. A data steward resolves collisions, skipped rows and unit conflicts. An analyst reviews sensitivity to exclusions before modeling.

## Local use

Use Python 3.9 or later with the standard library. No third-party spreadsheet or dataframe libraries are required. The optional `jsonschema` package enables the full schema validator.

Keep the folder hierarchy intact. Start in the package directory or mount the package at `/skills/weekly-skill`.
Supply a field brief in `/input/task.md`, the case identifier and contract in `/input/case.json`, and the original trial materials.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
# Review /app/work/ledger_digest.md, ledger.starter.json and intake.json,
# then write /app/work/clean_spec.json from the field protocol.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
```

Inspection (`inspect`, optional `--redact`) is safe on empty sources and prints sample rows alongside structural diagnostics for dirty tables, `.xlsx` worksheets and mojibake. `build` (alias `run`) executes cleaning, independent rational verification, duplicate-merge proof and atomic publication in one pass; legacy `init`, `verify` and `finalize` remain available.

Use `--register-artifacts rel/fig.svg=/app/work/fig.svg` to hash, verify and replay externally generated figures or derived tables, and `--finalize-values /app/work/contract_values.json` for additional computed top-level contract answers.

## Evidence to review

The default edition contains cleaned measurements (`cleaned.csv`, plus `summary.csv` for aggregate grain or per-table paths for `tables[]`), quarantined rows (`conflicts.csv`), both lineage tables (`row_lineage.csv`, `cell_lineage.csv` with reversibility and unit-conflict audit columns), four quality ledgers (`missing.csv`, `invalid.csv`, `duplicates.csv`, `outliers.csv`), optional `skipped_rows.csv` for skipped physical lines, a per-field Markdown report (`report.md`), `summary.json`, the approved plan, replay script (`reproduce.py`) and result receipt (`result.json`).

The independent verifier (`engine/recheck_ledger.py`) reopens raw CSV/TSV/SQLite/`.xlsx` inputs, verifies physical row conservation, recomputes exact rational values and reversibility flags, and proves that every equivalent duplicate merge matched before display rounding.

## Offline checks

Run from this package directory.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B tests/test_xlsx_and_resilience.py --ablation
python3 -B -m unittest discover -s tests -v
```

Six offline adversarial probes, the WHEAT-07 smoke replay, the 5-scenario rule ablation benchmark and 69 unit tests validate encoding/mojibake recovery, `.xlsx` security and formula guards, unit conversion and conflict auditing, negative-slope affine rules, exact merge proofs, heterogeneous multi-table cross-checks and clean-room replay.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
