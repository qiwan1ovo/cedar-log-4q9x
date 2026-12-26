---
name: trellis-layout
description: Move an editable agronomy presentation into a faculty PowerPoint template while preserving field data, crop photographs, chart values, speaker notes and protected template parts.
---

# Trellis Layout

Use this package to adapt a crop trial deck to an institutional master or conference theme. Identify the study draft and the target layout before reflowing its text and figures.
Record growth stages, treatment labels, numbers and image crops that must survive the transfer. Keep the page sequence and the relationship between each observation and its supporting chart.
A slide template defines presentation geometry. The study draft supplies the agronomic evidence.

## Run the complete field workflow

Use Python 3.9 or newer with the dependencies in README.md. Read `/input/case.json`, `/input/task.md` and the supplied field materials.
Keep sources read-only, reviewed plans in `/app/work` and public files in `/app/output`.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/trellis_layout.py" inspect
python3 -B "$KIT_HOME/engine/trellis_layout.py" init
# Review and save /app/work/adapt_spec.json
python3 -B "$KIT_HOME/engine/trellis_layout.py" build
python3 -B "$KIT_HOME/engine/trellis_layout.py" verify
python3 -B "$KIT_HOME/engine/trellis_layout.py" finalize
# When additional computed values are required, repeat finalization with the reviewed JSON.
python3 -B "$KIT_HOME/engine/trellis_layout.py" finalize --finalize-values /app/work/contract_values.json
```

For disjoint local roots, pass the same `--source`, `--scratch` and `--publish` paths after every verb.
Inspection writes `layout_digest.md` and `layout.starter.json` in scratch, including for an empty intake.

## Review the plan

Review `template_inventory.json` for the canvas, layout number, slots and protected artwork.
Set `draft` and `template` in the case when several presentations might play the same role.
The draft is a PPTX. The target may be a PPTX master deck or an Office POTX template.
Discovery uses template, master and theme hints and distinguishes source or draft filenames.
Templates are opened in memory. The input file remains unchanged throughout the migration.
Choose one one-based layout number for each source page and preserve page order.
Use a cover layout for the trial title and a content layout for the first comparison.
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
Read required values from JSON Schema `required` and `properties`, nested field descriptors with `type`, `required` and `value`, or explicit `required_fields` and `required_files`.
In `output_contract`, absent or empty `allowed_files` leaves delivery open. A populated list restricts publication.
Supply approved extra answers in `responses` or use a top-level JSON object with `--finalize-values`.
Map only evidence-backed values. Let the engine compute status, provenance and file digests.
Read `output_contract_check.needs_agent_mapping` for unresolved keys and correct their values or types.
Repeat finalization in the same destination and check `contract_valid`, `status` and the required files.
The `result.json` receipt records `sources`, `uncertainty`, `change_record` and `artifacts`.
Check `warnings` for optional renderer availability and other review notes.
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
