---
name: trellis-layout
description: Move an editable agronomy presentation into a faculty PowerPoint template while preserving field data, crop photographs, chart values, speaker notes and protected template parts.
---

# Trellis Layout

Use this package to adapt a crop trial deck to an institutional master or conference theme. Identify the study draft and the target layout before reflowing its text and figures.
Record growth stages, treatment labels, numbers and image crops that must survive the transfer. Keep the page sequence and the relationship between each observation and its supporting chart.
A slide template defines presentation geometry. The study draft supplies the agronomic evidence.

## Inspect, write the plan, then build

Read `/input/case.json` and `/input/task.md`. Keep originals read-only. Use the Python dependencies in README.md.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/trellis_layout.py" inspect
# Review /app/work/layout.starter.json and save your plan as /app/work/adapt_spec.json
python3 -B "$KIT_HOME/engine/trellis_layout.py" build
```

Check the draft and master in `layout_digest.md`. Use the discovered layout numbers or unambiguous layout names.
The build freezes the originals, creates the editable deck, reopens it, checks the contract and publishes the verified result. Read `/app/output/result.json` and confirm `status` is `completed` and `contract_valid` is true. Use `verify` for an independent readback after delivery. Rebuild in place after changing the plan.

All commands accept `--input`, `--work` and `--output` or `--source`, `--scratch` and `--publish`. Keep the paths disjoint. Use `run --plan FILE` to complete all stages with another plan file. An explicit `init` selects the legacy staged workflow, where `build` leaves the checkpoint pending until `verify`.

Use `source` or `file` for the study draft, `master` for the template and `layout_names` for `layouts`. A CSV/TSV object also accepts `op`, `feed` or `source`, and `fields` for its type, file and columns. Comments may accompany the plan.

## Review the plan

Review `template_inventory.json` for the canvas, layout number, slots and protected artwork.
Set `draft` and `template` in the case when several presentations might play the same role.
The draft is a PPTX. The target may be a PPTX master deck or an Office POTX template.
Discovery uses template, master and theme hints and distinguishes source or draft filenames.
Templates are opened in memory. The input file remains unchanged throughout the migration.
Omit `layouts` to match every source slide in order, or give one one-based layout number per slide.
Default font sizes are 18 pt for body and 28 pt for title. The usual floor is 14 pt and the reduction step is 2 pt.
This two-page example assumes that both layout numbers exist in the faculty template.
Save the plan as `adapt_spec.json` using `schemas/layout-transfer.schema.json`.

```json
{
  "draft": "rice.pptx",
  "template": "faculty.pptx",
  "deliver": "adapted.pptx",
  "layouts": [
    1, 2
  ],
  "body_pt": 18,
  "title_pt": 28,
  "min_pt": 14,
  "step_pt": 2,
  "responses": {}
}
```

## Place the original research objects

- Use two-dimensional header and footer bounds to preserve logos, page fields and institutional bands.
- Keep dynamic numbering separate from nearby static measurements and sample counts.
- Filled text placeholders retain their layout index and receive explicit position and extent.
- Remove unused slots and empty title prompts. Keep an actual crop trial heading on the cover.
- Wrap long titles, vertically center the text and select a legible size between 14 and 28 points.
- Body text receives one bounded reduction if it improves the estimated fit.
- A failed reduction restores the preceding size. Review every residual overflow advisory.
- Maintain picture cropping, aspect locks and visible proportions within two percent.
- For transparent tables, compare text with the actual background and check contrast of at least 4.5.
- Use a known solid background when the template cannot establish the surface behind the text.
- Tables use editable cells with a top rule, header separator and closing rule. Charts retain their embedded workbooks.
- Optional plan `objects` accept `{"slide":2,"type":"chart","chart_type":"column","file":"plots.csv","columns":["line","SPAD"]}`.
- Use `table` with the same fields and omit `chart_type`. The first field is the category. Charts accept column, bar or line.
- Inspect chart values, repeated numbers, table entries and speaker notes after reopening the deck.
- Compare protected theme, master, layout, relationship and linked artwork hashes against the template.
- Check the final canvas for edge clipping or collisions before presenting field observations.

## Contract and delivery

Open delivery includes the deck, `transfer_audit.json`, `speaker_notes.md`, `evidence_map.json`, `reproduce.py` and the receipt.
The evidence map links each draft shape or field table to its final slide. The speaker copy flags suggested cues when notes were absent.
Read each page’s fit, contrast, picture, number, chart and placeholder checks in the transfer audit.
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

If two plausible templates remain, bind the source and target explicitly and rebuild the inventory.
Budget 64 rounds or 900 seconds. Reserve time for a final readback in the presentation environment.
Exit 0 indicates a successful action. Exit 1 flags unresolved checks. Exit 2 indicates invalid input or usage.
