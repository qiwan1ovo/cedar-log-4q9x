# Panicle Talk

Turn a crop science manuscript, trial records and figures into an editable PowerPoint presentation with timed notes, traceable agronomic claims and audited chart values.

## Local installation

Keep the package intact and use a Python 3.9+ environment with the crop trial dependencies available.
From the package directory, install the dependencies from a trusted local package cache where available.
The following commands assume a mounted toolbox or the package directory as the working directory.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B -m pip install python-pptx lxml Pillow PyMuPDF jsonschema
python3 -B "$KIT_HOME/engine/panicle_talk.py" inspect
python3 -B "$KIT_HOME/engine/panicle_talk.py" init
# Save the reviewed plan at /app/work/deck_spec.json
python3 -B "$KIT_HOME/engine/panicle_talk.py" build
python3 -B "$KIT_HOME/engine/panicle_talk.py" verify
python3 -B "$KIT_HOME/engine/panicle_talk.py" finalize
```

Local LibreOffice can export a PDF and slide previews. Set `SOFFICE_TIMEOUT` in seconds to adjust the default 90-second conversion limit. The native presentation audit still runs when no converter is available. A preview explicitly required by the contract remains a required file.

## Input and evidence

Inputs live under `/input`. Provide a case ID in `case.json`, a brief in `task.md` and the trial materials. Use `--source`, `--scratch` and `--publish` after each action to select three disjoint local directories instead of the default paths. The equivalent aliases are `--input`, `--work` and `--output`.

A short plan needs the cited `pages` and their timing. All declared text and quantities still undergo source checks. The engine sums missing total duration from page seconds and infers the deck name from the contract. Missing note sections receive neutral speaking cues. Review them before presenting. Extra annotations can accompany the plan. The case file supplies the authoritative case ID. Omitted `responses` default to an empty object.

Review `paper_index.json` in scratch. Keys such as `e1` identify an evidence record. A record may be a manuscript paragraph, a table row or a text block on a physical PDF page. Figure keys such as `f1` identify extracted crops with source, caption, dimensions and digest. Compare the caption against the original page when two panels share a baseline.

| Path | Purpose |
|---|---|
| `engine/panicle_talk.py` | Main CLI and native presentation checks |
| `engine/talk_evidence.py` | Verified note transcript, source map and replay script |
| `engine/delivery.py` | File safety, evidence digests and field contracts |
| `engine/deck_proof.py` | Optional rendered review and recovery copies |
| `schemas/talk-outline.schema.json` | Plan format and example |
| `/app/work/deck_spec.json` | Reviewed working plan |
| `/app/output/talk.pptx` | Default editable presentation |
| `/app/output/result.json` | Status, required fields, provenance and file checks in an open delivery |

A source index connects slide claims to passages, quantitative table cells and extracted figures. The audit checks each chart’s workbook and cache, the physical slide geometry, the speaker text and the total speaking duration.

## Show a treatment comparison

Use a `table` page with a title, speaking time, page sources and notes as in the guide. For example, two irrigation treatments with separate ledger rows use the following `table` object.

```json
{
  "headers": ["Treatment", "Change (t/ha)"],
  "columns": ["treatment", "change"],
  "rows": [["Drought", "-0.72"], ["Irrigation", "0.25"]],
  "sources": ["e3", "e4"]
}
```

The cited rows must identify the treatment, signed change and unit. Quote values with trailing zeros as strings. The engine checks each row as one observation and reopens the editable PowerPoint table to inspect its three horizontal rules. The slide audit measures authored text against its saved background using WCAG relative luminance. It rejects ratios below 4.5 before rounding. Inspect labels in photographs manually.

An open release includes `speaker_notes.md` with the verified speaking text, `evidence_map.json` with per-slide source locations and hashes, and `reproduce.py` with the approved plan. The replay script checks the original input folder and runs the package again. Supply the same supplemental answers with `--finalize-values` if the original contract required them.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B /app/output/reproduce.py --kit-home "$KIT_HOME" --source /input --scratch /app/replay-work --publish /app/replay-output
```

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

The demo writes a rice drought paper, builds a two-page presentation and reopens its timed notes and 0.72 t/ha yield change.

The six offline synthetic probes exercise empty intake, two domain fault injections, missing or wrongly typed contract values, repeatable correction of computed values, and rejection of tampering. They use disposable local trial records. The success line is `TOOL PROBES: 6/6 passed`. See SUBMISSION.md for the named test cases.

The file reads extractable PDF text and raster figures. Scanned passages, uncaptured vector artwork and unsupported fonts need a source-aware human review. A 300 DPI crop documents the rasterization scale, not the original instrument resolution.
