# Trellis Layout

Move an editable agronomy presentation into a faculty PowerPoint template while preserving field data, crop photographs, chart values, speaker notes and protected template parts.

## Local installation

Keep the package intact and use a Python 3.9+ environment with the crop trial dependencies available.
From the package directory, install the dependencies from a trusted local package cache where available.
The following commands assume a mounted toolbox or the package directory as the working directory.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B -m pip install python-pptx lxml Pillow PyMuPDF jsonschema
python3 -B "$KIT_HOME/engine/trellis_layout.py" inspect
python3 -B "$KIT_HOME/engine/trellis_layout.py" init
# Save the reviewed plan at /app/work/adapt_spec.json
python3 -B "$KIT_HOME/engine/trellis_layout.py" build
python3 -B "$KIT_HOME/engine/trellis_layout.py" verify
python3 -B "$KIT_HOME/engine/trellis_layout.py" finalize
```

Local LibreOffice can export a PDF and slide previews. Set `SOFFICE_TIMEOUT` in seconds to adjust the default 90-second conversion limit. The native presentation audit still runs when no converter is available. A preview explicitly required by the contract remains a required file.

## Input and evidence

Inputs live under `/input`. Provide a case ID in `case.json`, a brief in `task.md` and the trial materials. Use `--source`, `--scratch` and `--publish` after each action to select three disjoint local directories instead of the default paths. The equivalent aliases are `--input`, `--work` and `--output`.

The engine can use the draft and template discovered during intake. With absent or empty `layouts`, it selects one master layout for every draft slide using cover type, available content slots and the source layout name. Reusing a layout is supported even when the template has fewer sample slides. An explicit list must cover the whole draft. Defaults are 18 pt body, 28 pt title and 2 pt steps with a floor of 14 pt or the smaller starting size. Extra annotations can accompany the plan. The case file supplies the authoritative case ID. Omitted `responses` default to an empty object.

Review `template_inventory.json` for the canvas, layout number, slots and protected artwork. Set `draft` and `template` in the case when several presentations might play the same role. The draft is a PPTX. The target may be a PPTX master deck or an Office POTX template. Discovery uses template, master and theme hints and distinguishes source or draft filenames.

| Path | Purpose |
|---|---|
| `engine/trellis_layout.py` | Main CLI and native presentation checks |
| `engine/delivery.py` | File safety, evidence digests and field contracts |
| `engine/deck_proof.py` | Optional rendered review and recovery copies |
| `schemas/layout-transfer.schema.json` | Plan format and example |
| `/app/work/adapt_spec.json` | Reviewed working plan |
| `/app/output/adapted.pptx` | Default editable presentation |
| `/app/output/result.json` | Status, required fields, provenance and file checks in an open delivery |

The inventory records draft and template roles, protected artwork and native slots. Verification compares each saved placeholder with its chosen layout, checks data and notes against the draft, and compares protected template parts byte for byte.

## Native evidence and replay

A source table retains its cells, including merged and multi-line entries. Three horizontal rules separate the header and body. An editable chart retains its series, labels and embedded workbook bytes. Formula cells remain intact. A slide requiring additional observations can use an `objects` array in the plan. For example, these two items show the same field register as a table and a comparison chart.

```json
[
  {"slide":2,"type":"table","file":"plots.csv","columns":["line","wet_SPAD","dry_SPAD"]},
  {"slide":2,"type":"chart","chart_type":"bar","file":"plots.csv","columns":["line","wet_SPAD","dry_SPAD"]}
]
```

Use a CSV or TSV with unique headers. A chart requires distinct category labels in the first column and finite numerical values in the other columns. Missing values require a reviewed source correction. A zero stays a measured zero. Keep the measurement unit consistent across series.

Read `evidence_map.json` for slide and object links, source hashes, number counts and the workbook digest. The `speaker_notes.md` handout quotes supplied notes. Suggested cues on slides without notes are explicitly labeled. Verification regenerates these files and compares their bytes. The embedded plan in `reproduce.py` uses the full original input inventory. Replay to disjoint directories with `python3 -B /app/output/reproduce.py --kit-home /skills/weekly-skill --source /input --scratch /app/check-work --publish /app/check-output`. Supply the same optional `--finalize-values` file when the contract needs additional answers.

## Finish the contract

The contract accepts JSON Schema properties and required keys, nested descriptors with type, required flag and value, or explicit field and file lists. An empty or absent `allowed_files` leaves delivery open. Include every required file when restricting publication. The result records source hashes, artifact hashes, the change record and uncertainty.

Use `output_contract_check.needs_agent_mapping` to identify missing or mistyped answers. Supply a top-level JSON object with computed field values. For example, a trial station can be supplied as `{"station":"North wheat field"}` when the study records support it. Rerun `finalize` with `--finalize-values /app/work/contract_values.json` and check the completed receipt. Repeated valid runs can use the same output directory.

## Offline verification

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/fixtures/smoke_check.py"
python3 -B "$KIT_HOME/audit/tool_probes.py"
python3 -B -m unittest discover -s "$KIT_HOME/tests" -v
```

The demo creates a wheat maturity draft and a separate faculty master, migrates the slides and reopens the 6.3 t/ha observation and explicit title geometry.

The six offline synthetic probes exercise empty intake, two domain fault injections, missing or wrongly typed contract values, repeatable correction of computed values, and rejection of tampering. They use disposable local trial records. The success line is `TOOL PROBES: 6/6 passed`. See SUBMISSION.md for the named test cases.

Text fit is a geometric estimate and depends on installed fonts. Closely spaced chart labels, ornate backgrounds and grouped art require visual review. Source artwork with groups should be ungrouped in an approved working copy before migration.
