# Furrow Cells operating manual

## Installation and local paths

Use Python 3.9 or later with the standard library. No third-party packages are needed to read CSV, TSV, PSV, OOXML `.xlsx` or SQLite inputs. The optional `jsonschema` package enables the full schema validator.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/furrow_cells.py` | Scientific entry point (single-table, multi-file and heterogeneous `tables[]`) |
| `engine/workbook_io.py` | Pure-stdlib secure OOXML `.xlsx` reader, mojibake repair and dirty-row filter |
| `engine/recheck_ledger.py` | Independent raw-source rational verifier, reversibility check and merge prover |
| `engine/delivery.py` | Safe paths, contract resolution, file checks and replay packaging |
| `schemas/cell-rules.schema.json` | Allowed work-order fields, types and a crop example |
| `specs/` | Methods and delivery contract procedures |
| `fixtures/` | Synthetic field demonstration (`smoke_check.py`) |
| `audit/` | Offline adversarial probes (`tool_probes.py`) |
| `tests/` | Discoverable unit tests and `--ablation` offline benchmark |

## Prepare and run

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
# Review /app/work/ledger_digest.md (use --redact to mask sample rows),
# ledger.starter.json and intake.json, then write /app/work/clean_spec.json.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build --plan /app/work/clean_spec.json
```

1. Compare `ledger_digest.md` (including the 5-row sample preview and structural diagnostics) and `ledger.starter.json` against the study protocol.
2. Review and write `/app/work/clean_spec.json` — enabling dirty-table options (`skip_preamble_rows`, `skip_blank_rows`, `skip_repeated_headers`, `skip_footer_prefixes`, `ragged_rows`, `repair_mojibake`, `allow_cached_formulas`) only when evidenced in the raw files.
3. Run `build` (or `run`) to clean, independently verify via `recheck_ledger.py` and publish atomically. Pass `--register-artifacts rel/path.svg=/app/work/path.svg` when protecting downstream figures or derived artifacts.
4. Inspect `cleaned.csv` (or `tables[]` outputs), `report.md` (per-field quality breakdown with observation denominators `N`), `summary.json`, `skipped_rows.csv` (when physical lines were skipped) and `result.json`.
5. If `output_contract_check.needs_agent_mapping` lists extra computed fields, write them to `/app/work/contract_values.json` and run `finalize --finalize-values /app/work/contract_values.json` followed by `verify`.

| Exit | Action |
|---|---|
| 0 | The requested step succeeded. Review final status and contract validity after verification. |
| 1 | Review scientific evidence, missing files, named values, tamper errors and the release record. |
| 2 | Check arguments, path choices, input types, `.xlsx` formula/security blocks and declarations. |

A verified edition can be finalized repeatedly in the existing output directory. Keep the same source snapshot and approved plan. When a source correction changes a digest, prepare a new working edition.

## Reproduce a study

Retain the original inputs, delivered `reproduce.py` and this package. Run `python3 -B reproduce.py --kit-home KIT --source SOURCE --scratch NEW_WORK --publish NEW_OUTPUT` from the release directory. Use fresh replay folders so the comparison remains independent; registered extra artifacts are restored automatically and verified byte-for-byte.

Review physical line numbers for source records that contain embedded newlines or skipped banners/blank lines. Published rows count logical CSV records, including the header. A missing output coordinate is expected for an isolated or collapsed row.

## Offline validation

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B tests/test_xlsx_and_resilience.py --ablation
python3 -B -m unittest discover -s tests -v
```

The smoke script creates its own data, checks the result, replays cleanly and removes temporary files. The probes print `TOOL PROBES: 6/6 passed`, the ablation harness prints `ABLATION: 5/5 scenarios verified`, and the full unit suite verifies all 69 tests. Investigate failures before circulating trial evidence.
