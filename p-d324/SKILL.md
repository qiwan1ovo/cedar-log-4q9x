---
name: scion-revision
description: Revise crop trial PowerPoint slides while protecting untouched XML, measurement signs, speaker notes and styles. Synchronize visible table cells, native charts and embedded spreadsheets.
---

# Scion Revision

Use this package for a correction, slide reorder or documented addition to a breeding presentation. Establish which observation changed and which slides, tables and charts carry the same measurement.
Read the author’s correction and the original slide inventory before choosing an object. Keep cultivar codes, growth stages, dose units and signed yield differences in their original context.
Use a separate revision plan when corrections come from different experimental snapshots.

## Inspect, write the plan, then build

Read `/input/case.json` and `/input/task.md`. Keep originals read-only. Use the Python dependencies in README.md.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/scion_revision.py" inspect
# Review /app/work/revision.starter.json and save your plan as /app/work/patch_spec.json
python3 -B "$KIT_HOME/engine/scion_revision.py" build
```

Identify the approved edits in `object_inventory.json`. Check each original text, table cell or chart point before changing it.
The build freezes the originals, creates the editable deck, reopens it, checks the contract and publishes the verified result. Read `/app/output/result.json` and confirm `status` is `completed` and `contract_valid` is true. Use `verify` for an independent readback after delivery. Rebuild in place after changing the plan.

All commands accept `--input`, `--work` and `--output` or `--source`, `--scratch` and `--publish`. Keep the paths disjoint. Use `run --plan FILE` to complete all stages with another plan file. An explicit `init` selects the legacy staged workflow, where `build` leaves the checkpoint pending until `verify`.

The plan accepts `source` or `file` for `draft` and `operations` for `edits`. You can use `text` or `replace` for `words`, `table` for `cell` and `chart` for `point`. The same old-value checks apply to `old`/`new`, `shape_id` and `col`. Keep comments and rationale alongside the requested edits.

## Review the plan

Inspect `slide_inventory.json` for original positions, slide parts, shape IDs, caches and tables.
The build stores a fixed source copy as `v0.pptx` in scratch. Leave that copy and the original input intact.
Set `draft` explicitly in the case when several working presentations are supplied.
Use a null draft and approved additions to create a new deck when the task calls for one.
Count visible slides, table rows, columns, chart series and data points from one.
A shape ID comes from the slide inventory. It is independent of the shape’s stacking position.
The example links one rice chlorophyll correction to a chart and its corresponding table.
Confirm that both the source chart and the source cell really show the recorded old value.
Save `patch_spec.json`. Omitted edits, removals and additions default to empty lists. Omit `order` to retain the surviving order.

```json
{
  "draft": "rice.pptx",
  "deliver": "revised.pptx",
  "edits": [
    {"op": "words", "slide": 1, "shape": 2,
     "before": "Leaf SPDA", "after": "Leaf SPAD", "count": 1},
    {"op": "point", "slide": 2, "shape": 3, "series": 1, "point": 1,
     "before": "3.14", "after": "-0.72",
     "mirror": {"slide": 1, "shape": 4, "row": 2, "column": 2}}
  ],
  "remove": [],
  "order": [],
  "add": [],
  "responses": {}
}
```

## Apply the correction and inspect the final package

- Match exact literal text, including the expected number of occurrences.
- Styled runs can share a match. Preserve fields, paragraph boundaries, tabs and line breaks.
- Select the top-left cell of a merged area and give the complete old cell text.
- Use decimal strings for scientific precision and literal text for accession identifiers.
- Confirm the original chart range and cell. Formula cells and array formula ranges are protected.
- Declare each intended point once. Final checks reopen the last workbook after all edits.
- Check whether the revised measurement remains visible on an existing fixed or logarithmic scale.
- List removed slides by original position. An explicit order lists every remaining original once.
- Use one-based final `at` positions for additions. Include a title, credit and either text lines or native objects.
- In `add[]`, use `table` with `headers` and `rows` for a three-rule table. Use `chart` with `categories` and `series` of `name` and `values` for a column, bar or line chart.
- Check `wcag` for text below 4.5:1 and unresolved inherited colors. Use the README example to link a field table and chart.
- Added notes are attached to the new slide. Existing notes and unchanged slide XML remain protected.
- Review modified text and added slides for line wrapping after automatic sizing is removed.
- Open the verified content map and compare its workbook addresses and digests to the final deck.
- Confirm the revision log traces each change to the original page and visible agronomic value.

## Contract and delivery

An open delivery includes the PPTX, `change_log.md`, `content_map.json`, `evidence_map.json`, `reproduce.py` and the compatible `reproduce.sh`.
The content map records `final_workbooks` for chart edits. Recovery copies live in scratch `versions/`.
Preserve the exact case ID, including its JSON type. Keep that identifier off the cover.
Contracts accept JSON Schema, nested `type`/`required`/`value` descriptors, flat filename maps and explicit `required_fields` or `required_files`.
The editable deck binds to `deck`, `pptx`, `output_pptx`, `revised_deck` and `slide_deck`. Use `report_md` for the written report and `summary_json` for the audit. A requested filename such as `{"output_pptx":"review/final.pptx"}` is relative to publication. An optional `deck_pdf` binds only when a real PDF was rendered. A required PDF must exist.
In `output_contract`, absent or empty `allowed_files` leaves delivery open. A populated list restricts publication.
Only if `output_contract_check.needs_agent_mapping` is nonempty, supply the missing evidence-backed answers through `responses` and rebuild, or save a reviewed JSON object and run `finalize --finalize-values FILE` with that existing file. The engine computes status, provenance and artifact digests.
The `result.json` receipt records `sources`, `uncertainty`, `change_record` and `artifacts`.
Review preview `warnings`. LibreOffice uses `SOFFICE_TIMEOUT` in seconds, default 90.
Confirm `completed` after verification and finalization.

| Observation | Action |
|---|---|
| Missing required value | Supply the computed value, then repeat finalization. |
| Source or presentation drift | Reconcile the original field records, rebuild and verify. |
| Optional preview unavailable | Inspect the native checks and disclose the visual limitation. |
| Mandatory file absent | Produce and check the named deliverable before finalizing. |

For an outdated prior value, check the baseline and the cited field record before revising the plan.
Budget 64 rounds or 900 seconds. Reserve time for a final readback in the presentation environment.
Exit 0 indicates a successful action. Exit 1 flags unresolved checks. Exit 2 indicates invalid input or usage.
