# Scion Revision

Revise crop trial PowerPoint slides while protecting untouched XML, measurement signs, speaker notes and styles. Synchronize visible table cells, native charts and embedded spreadsheets.

## Local installation

Keep the package intact and use a Python 3.9+ environment with the crop trial dependencies available.
From the package directory, install the dependencies from a trusted local package cache where available.
The following commands assume a mounted toolbox or the package directory as the working directory.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B -m pip install python-pptx lxml Pillow PyMuPDF jsonschema
python3 -B "$KIT_HOME/engine/scion_revision.py" inspect
python3 -B "$KIT_HOME/engine/scion_revision.py" init
# Save the reviewed plan at /app/work/patch_spec.json
python3 -B "$KIT_HOME/engine/scion_revision.py" build
python3 -B "$KIT_HOME/engine/scion_revision.py" verify
python3 -B "$KIT_HOME/engine/scion_revision.py" finalize
```

Local LibreOffice can export a PDF and slide previews. Set `SOFFICE_TIMEOUT` in seconds to adjust the default 90-second conversion limit. The native presentation audit still runs when no converter is available. A preview explicitly required by the contract remains a required file.

## Input and evidence

Inputs live under `/input`. Provide a case ID in `case.json`, a brief in `task.md` and the trial materials. Use `--source`, `--scratch` and `--publish` after each action to select three disjoint local directories instead of the default paths. The equivalent aliases are `--input`, `--work` and `--output`.

A short work order may contain just `edits` or `add`. The engine uses the locked original deck and contract filename when paths are omitted. Missing action lists are empty and the surviving slides keep their original order unless reordered. A plan must still request a real change. Extra annotations can accompany the plan. The case file supplies the authoritative case ID. Omitted `responses` default to an empty object.

Inspect `slide_inventory.json` for original positions, slide parts, shape IDs, caches and tables. A fixed source copy is stored as `v0.pptx` in scratch. Leave that copy and the original input intact. Set `draft` explicitly in the case when several working presentations are supplied. Use a null draft and approved additions to create a new deck when the task calls for one.

| Path | Purpose |
|---|---|
| `engine/scion_revision.py` | Main CLI and native presentation checks |
| `engine/delivery.py` | File safety, evidence digests and field contracts |
| `engine/deck_proof.py` | Optional rendered review and recovery copies |
| `schemas/slide-delta.schema.json` | Plan format and example |
| `/app/work/patch_spec.json` | Reviewed working plan |
| `/app/output/revised.pptx` | Default editable presentation |
| `/app/output/result.json` | Status, required fields, provenance and file checks in an open delivery |

The working inventory records visible slide order, original XML digests, shapes and measurement ranges. Each requested chart point is read back from the final embedded workbook, even when several points share one chart. Verification compares unchanged slide bytes and protected presentation parts.

## Add editable field results

Use one entry like this in `add`. The three horizontal rules separate the header and bound the table. The chart keeps its own embedded workbook so later edits can address individual points.

```json
{
  "title": "Rice chlorophyll at heading",
  "table": {"headers": ["Line", "SPAD"], "rows": [["001", 37], ["002", 41]]},
  "chart": {"type": "column", "categories": ["001", "002"],
            "series": [{"name": "SPAD", "values": [37, 41]}]},
  "credit": "Rice field book, heading observations",
  "notes": "Compare the two lines within this trial."
}
```

A new page can carry either object or both. Use `column`, `bar` or `line` for `chart.type`. Include at most one caption in `lines` when adding native objects. Keep the order of the field labels identical across series.

`inspect` records slide objects, grouped shapes, bounds, notes, tables, chart ranges, workbook formulas and links in `object_inventory.json` without changing the presentation. `verify` checks every added chart value against its workbook, inspects table rules and computes WCAG contrast from opaque sRGB colors. A measurable contrast below 4.5:1 blocks verification. Review inherited colors listed in `wcag.unresolved` against the source theme.

`evidence_map.json` connects each final slide to an original slide or addition, its XML digest, edits and field evidence. To repeat the correction with the same package and original inputs, run `python3 -B /app/output/reproduce.py --kit-home /skills/weekly-skill --source /input --scratch /app/replay-work --publish /app/replay-output`. The script checks input digests and compares the rebuilt PPTX to the approved hash. Supply `--finalize-values` again for additional contract answers.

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

The demo corrects a rice chlorophyll label, preserves the 41.2 reading and adds a follow-up slide with a new speaker note.

The six offline synthetic probes exercise empty intake, two domain fault injections, missing or wrongly typed contract values, repeatable correction of computed values, and rejection of tampering. They use disposable local trial records. The success line is `TOOL PROBES: 6/6 passed`. See SUBMISSION.md for the named test cases.

Workbook changes require a direct numeric cell with an unambiguous reference. Formula-driven cells, external sheets and shared dependencies need an explicit author-approved source revision. A matching digest cannot establish whether a corrected number was biologically justified.
