---
name: panicle-talk
description: Turn a crop science manuscript, trial records and figures into an editable PowerPoint presentation with timed notes, traceable agronomic claims and audited chart values.
---

# Panicle Talk

Use this package for a field-day briefing, a thesis defense or an agronomy seminar. Identify the crop, experimental unit, treatments, growth stage and comparison before writing a slide.
Read the manuscript alongside its figure captions, treatment ledger and requested speaking time. Keep the direction and printed precision of every observed change.
An author’s prior-work citation does not establish a new observation from the current trial.

## Run the complete field workflow

Use Python 3.9 or newer with the dependencies in README.md. Read `/input/case.json`, `/input/task.md` and the supplied field materials.
Keep sources read-only, reviewed plans in `/app/work` and public files in `/app/output`.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/panicle_talk.py" inspect
# Review /app/work/talk.starter.json and save /app/work/deck_spec.json
python3 -B "$KIT_HOME/engine/panicle_talk.py" build
# When additional computed values are required, append --finalize-values with the reviewed JSON.
python3 -B "$KIT_HOME/engine/panicle_talk.py" finalize --finalize-values /app/work/contract_values.json
```

The `build` command automatically indexes source evidence (`paper_index.json`), builds the editable PPTX, and runs full verification in one step (returning `status: "completed"` and `contract_valid: true`). Explicit `init`, `verify`, and `finalize` subcommands remain available when staged inspection is needed.

Reuse disjoint `--source`, `--scratch`, `--publish` paths after each verb. The aliases are `--input`, `--work`, `--output`.
Inspection writes `talk_digest.md` and `talk.starter.json` in scratch, including for an empty intake.

## Review the plan

Review `paper_index.json` in scratch. Keys such as `e1` identify an evidence record.
A record may be a manuscript paragraph, a table row or a text block on a physical PDF page.
Figure keys such as `f1` identify extracted crops with source, caption, dimensions and digest.
Compare the caption against the original page when two panels share a baseline.
Rotated PDF pages are normalized in memory for 300 DPI RGB crops. The original PDF stays intact.
Check physical page numbers and normalized crop bounds. Review joined PDF line breaks, hyphenation and ligatures against the paper.
Use a source image directly when the paper contains an inaccessible or decorative image layer.
The plan below assumes `e2` reports a loss of 0.72 t/ha. Replace both references with actual evidence.
Save `pages` in `deck_spec.json`. Omit `duration` to sum page seconds. Missing cues receive neutral speaking prompts.

```json
{
  "deck": "talk.pptx",
  "template": null,
  "duration": 90,
  "pages": [
    {"kind": "cover", "title": "Water stress in rice", "seconds": 20,
     "sources": ["e1"], "bullets": ["A field comparison at flowering"],
     "notes": {"explain": "Introduce the trial.", "guide": "Locate flowering.",
               "transition": "Compare water treatments."}},
    {"kind": "claim", "title": "Water stress reduced grain yield", "seconds": 70,
     "sources": ["e2"], "bullets": ["Grain yield fell by 0.72 t/ha."],
     "notes": {"explain": "Describe the yield loss.", "guide": "Read the unit.",
               "transition": "Discuss the scope of the trial."}}
  ],
  "responses": {}
}
```

## Compose and check the briefing

- Use a cover free of case identifiers. Give each subsequent page a finding the source supports.
- Match page seconds to the requested total. Review the explanation, guide and transition for each page.
- Use columns to compare treatments or metrics to show a small set of measured quantities.
- For a native three-rule table use `kind: table`, `table.headers` and `table.rows` with 2–6 columns and 1–8 observations.
- Supply `table.columns` for renamed source fields and `table.sources` for row citations. Preserve written precision and units.
- For a native bar or column chart, supply labeled observations with one shared unit.
- Bind every plotted value to its treatment and evidence key. Preserve negative signs and units.
- Check negative bars against the zero axis, outer labels and category spacing.
- Mark an illustrative root diagram as schematic. Empirical figures need real source pixels.
- Cite external comparisons explicitly and keep their scope separate from observations in this trial.
- Rework an overfull heading or split the claim before accepting a crowded composition.
- Inspect the slide audit for sources, timing, native chart workbooks, crop hashes and template locks.
- Compare speaker notes and source callouts against the paper after the PPTX is reopened.
- Check the saved text, table and chart contrast ratios (WCAG ≥ 4.5). Inspect previews for clipped labels and raster text.

## Contract and delivery

Open delivery includes the PPTX, `slide_audit.json`, `speaker_notes.md`, `evidence_map.json`, `reproduce.py` and `result.json`.
The working directory also holds the evidence index, selected crops and the wireframe review.
Preserve the exact case ID, including its JSON type. Keep that identifier off the cover.
Read required values from JSON Schema `required` and `properties`, nested field descriptors with `type`, `required` and `value`, or explicit `required_fields` and `required_files`.
In `output_contract`, absent or empty `allowed_files` leaves delivery open. A populated list restricts publication.
Supply approved extra answers in `responses` or use a top-level JSON object with `--finalize-values`.
Map only evidence-backed values. Let the engine compute status, provenance and file digests.
Read `output_contract_check.needs_agent_mapping` for unresolved keys and correct their values or types.
Repeat finalization in the same destination and check `contract_valid`, `status` and the required files.
The `result.json` receipt records `sources`, `uncertainty`, `change_record` and `artifacts`.
Review preview `warnings`. LibreOffice uses `SOFFICE_TIMEOUT` in seconds, default 90.
Confirm `completed` after verification and finalization.

| Observation | Action |
|---|---|
| Missing required value | Supply the computed value, then repeat finalization. |
| Source or presentation drift | Reconcile the original field records, rebuild and verify. |
| Optional preview unavailable | Inspect the native checks and disclose the visual limitation. |
| Mandatory file absent | Produce and check the named deliverable before finalizing. |

If the paper lacks usable text, supply authoritative excerpts and preserve the original page references.
Budget 64 rounds or 900 seconds. Reserve time for a final readback in the presentation environment.
Exit 0 indicates a successful action. Exit 1 flags unresolved checks. Exit 2 indicates invalid input or usage.
