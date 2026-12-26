# Furrow Cells operating manual

## Installation and local paths

Use Python 3.9 or later with the standard library. The optional jsonschema package enables the full schema validator. The trial demo draws a disposable SVG using text operations.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/furrow_cells.py` | Scientific entry point |
| `engine/delivery.py` | Safe paths, contract resolution and file checks |
| `schemas/cell-rules.schema.json` | Allowed fields, types and a crop example |
| `specs/` | Methods and recovery procedures |
| `fixtures/` | Synthetic field demonstration |
| `audit/` | Offline adversarial probes |
| `tests/` | Discoverable tests and supporting fixtures |

## Prepare and run

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
python3 -B "$KIT_HOME/engine/furrow_cells.py" init
# Review /app/work/clean_spec.json against the field protocol.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
python3 -B "$KIT_HOME/engine/furrow_cells.py" verify
python3 -B "$KIT_HOME/engine/furrow_cells.py" finalize
```

1. Compare `ledger_digest.md` and `ledger.starter.json` to the study materials.
2. Use `intake.json` to check the inventory. Review `clean_spec.json` before building.
3. Inspect the principal output, `cleaned.csv` in this example.
4. Resolve missing scientific answers from the underlying evidence.
5. Supply a JSON object using `--finalize-values /app/work/contract_values.json` when extra answers are due.

| Exit | Action |
|---|---|
| 0 | The requested step succeeded. Review final status and contract validity after verification. |
| 1 | Review scientific evidence, missing files, named values and the release record. |
| 2 | Check arguments, path choices, input types and declarations. |

A verified edition can be finalized repeatedly in the existing output directory. Keep the same source snapshot and approved plan. When a source correction changes a digest, prepare a new working edition.

## Reproduce a study

Retain the original inputs, delivered `reproduce.py` and this package. Run `python3 -B reproduce.py --kit-home KIT --source SOURCE --scratch NEW_WORK --publish NEW_OUTPUT` from the release directory. Use fresh replay folders so the comparison remains independent.

Review physical line numbers for source records that contain embedded newlines. Published rows count logical CSV records, including the header. A missing output coordinate is expected for an isolated or collapsed row.

## Offline validation

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

The smoke script creates its own data, checks the result and removes temporary files. The probes print `TOOL PROBES: 6/6 passed` after all six checks succeed. Investigate failures before circulating trial evidence.
