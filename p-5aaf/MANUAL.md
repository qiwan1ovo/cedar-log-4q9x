# Harvest Trace operating manual

## Installation and local paths

Use Python 3.9 or later, SciPy and NumPy for inference, plus Matplotlib and Pillow for the full figure workflow. The optional jsonschema validator checks the study declaration.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/harvest_trace.py` | Scientific entry point |
| `engine/delivery.py` | Safe paths, contract resolution and file checks |
| `schemas/study-flow.schema.json` | Allowed fields, types and a crop example |
| `specs/` | Methods and recovery procedures |
| `fixtures/` | Synthetic field demonstration |
| `audit/` | Offline adversarial probes |
| `tests/` | Discoverable tests and supporting fixtures |

## Prepare and run

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review /app/work/study_spec.json against the field protocol.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize
```

1. Compare `harvest_digest.md` and `harvest.starter.json` to the study materials.
2. Use `sources.json` to check the inventory. Review `study_spec.json` before building.
3. Inspect the principal output, `findings.md` in this example.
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

A lower p value after removing an extreme plot does not justify choosing the filtered analysis. Report any change of direction and retain both sets of identifiers. Check how many plots each contrast actually compared.

## Offline validation

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

The smoke script creates its own data, checks the result and removes temporary files. The probes print `TOOL PROBES: 6/6 passed` after all six checks succeed. Investigate failures before circulating trial evidence.
