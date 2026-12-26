# Canopy Ink operating manual

## Installation and local paths

Use Python 3.9 or later. Install Pillow for image checks and a supported local renderer for required PNG proofs. The optional jsonschema validator checks the declared drawing plan. Complex browser-dependent layouts may need Playwright with a locally installed Chromium.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/canopy_ink.py` | Scientific entry point |
| `engine/delivery.py` | Safe paths, contract resolution and file checks |
| `schemas/panel-lock.schema.json` | Allowed fields, types and a crop example |
| `specs/` | Methods and recovery procedures |
| `fixtures/` | Synthetic field demonstration |
| `audit/` | Offline adversarial probes |
| `tests/` | Discoverable tests and supporting fixtures |

## Prepare and run

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/canopy_ink.py" inspect
# Review /app/work/series.starter.json and save the approved plan as /app/work/spec.json.
python3 -B "$KIT_HOME/engine/canopy_ink.py" build
```

1. Compare `series_digest.md` and `series.starter.json` to the study materials.
2. Direct builds create `intake.json` and verify all exports. An explicit `init` preserves the staged build and verify workflow. Use `run` to complete either workflow in one command.
3. Inspect the principal output, `rice.svg` in this example.
4. Resolve missing scientific answers from the underlying evidence.
5. If `output_contract_check.needs_agent_mapping` lists fields, supply their computed values using `finalize --finalize-values PATH` with an existing JSON object.

| Exit | Action |
|---|---|
| 0 | The requested step succeeded. Review final status and contract validity after verification. |
| 1 | Review scientific evidence, missing files, named values and the release record. |
| 2 | Check arguments, path choices, input types and declarations. |

A verified edition can be finalized repeatedly in the existing output directory. Keep the same source snapshot and approved plan. When a source correction changes a digest, prepare a new working edition.

## Reproduce a study

Retain the original inputs, delivered `reproduce.py` and this package. Run `python3 -B reproduce.py --kit KIT --source SOURCE --scratch NEW_WORK --publish NEW_OUTPUT` from the release directory. Use fresh replay folders so the comparison remains independent.

Magnify the panel around node edges, arrowheads, unit exponents and subscript baselines. A missing preview carries an explicit warning when the contract only requires vectors. Mandatory bitmaps need actual render evidence.

## Offline validation

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

The smoke script creates its own data, checks the result and removes temporary files. The probes print `TOOL PROBES: 6/6 passed` after all six checks succeed. Investigate failures before circulating trial evidence.
