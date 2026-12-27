# Edit and fallback playbook

## Allocate 900 s and 64 requests

| Phase | Seconds | Requests | Finish with |
| --- | ---: | ---: | --- |
| Inspect and plan | 90 | 8 | Edition, scope, contract and one row per occurrence |
| First complete edit | 270 | 18 | A real full-canvas candidate by 360 s |
| Audit and read | 180 | 14 | Independent transcription and a list of defects |
| Focused repairs | 270 | 18 | At most two rounds, including repeat checks |
| Deliver | 90 | 6 | Checked files and an honest status |

Treat these as allocations. Save unused requests for verification. Stop early when checks pass.

## Build the first prompt

Run `inspect`, check `case_brief.md` and save the reviewed plan as `$W/labels.plan.json`.
Run `prompt` and attach the **unmarked original** to the actual image-editing model.
Use `edit_prompt.md` to lock dimensions, aspect, plots, colors, protected terms and language.
For each change give a spatial anchor, ink style and baseline. Exclude instructions and IDs from the art.

| Task | Add to the prompt |
| --- | --- |
| Single typo | Change only the green upper-left node from `SPDA` to `SPAD`. Keep the matching footer untouched. |
| Flowchart translation | Identify each node by arrow endpoints. Apply only present glossary entries in the approved order. |
| Wide-banner formulas | Copy `CO₂` and `10⁻³` exactly, preserving script positions, both end margins and axes. |
| Long title and deletion | Break the complete title at a phrase boundary. Erase the old tag and separator, restoring fill and crossing lines. |

## Choose a repair

- Save the full edit as `$W/edited.png`. For editable SVG, use `svg` with the target XML IDs instead.
- If lettering and deletions are correct but other pixels visibly drift, check `capability_scope`.
  For permitted edits covering ≤45% of the canvas, box every target and pass `--composite`
  to both `audit` and `deliver`. Check for `localized` mode and zero outside changes on a lossless release.
- If the model repeatedly misses signs, scripts or wraps and local typesetting is allowed,
  use `erase_prompt.md` with the model and original to make `$W/clean.png`. Check crossing lines.
  Run `python3 -B "$LT" render --clean "$W/clean.png"` and audit `$W/rendered.png`.
  Omit `color` to sample source ink. A `full_canvas_only` policy excludes both local routes.
- Reserve `--uniform-bg` for flat-paper offline tests or the no-model case below.

## Read the final figure without the answer key

1. Run `python3 -B "$LT" audit --candidate "$W/edited.png"` with the chosen file and flags.
2. Copy `$W/readback.template.json` to `$W/readback.json`. Preserve the figure and zoom hashes.
   Hide the plan and expected text. Read the **lower** half of each 3× pair in `audit_strips/`.
3. Fill `observed_text` for edits and retained labels. For deletion, set `erased` to true only
   if clean, false for remnants, or leave null if uncertain. Never copy intended text as evidence.
4. Compare against the plan. Check `review.png`, both margins, arrow tips and `diff_heatmap.png`.
   Repair failed regions only. After each change, repeat the audit and reread every label.
5. Run `deliver` with the same candidate and flags. Check the reported status and contract.

## Handle failure

| Finding | Action |
| --- | --- |
| No model | Use `--uniform-bg` only if the paper is provably flat and scope allows it. Otherwise report the tool gap and `needs_review`. |
| Blurry label or missing glyph | Keep uncertain readings null. Record the affected ID and request clearer evidence. |
| Task, glossary or scope conflict | Stop the disputed edit and identify the conflicting requirements. |
| Stale hash or changed export | Audit the final file again and fill a fresh template from the current strips. |
| Unsafe layout or failed second repair | Report `needs_review` with the unresolved IDs. Never pass off the original as an edit. |
