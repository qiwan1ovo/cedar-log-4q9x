---
name: lamina-type
description: Edit crop-science figure lettering, translate approved glossary terms, repair scientific notation, remove obsolete labels and verify raster or editable SVG figures.
---

# Lamina Type

Edit one crop figure per run. Keep `/input` read-only, drafts in `/app/work` and contract files in `/app/output`.
Use Python 3.9+ and Pillow. Override the three roots with `--input`, `--work` and `--output`.

```sh
export PYTHONDONTWRITEBYTECODE=1
KIT_HOME=/skills/weekly-skill; [ -f "$KIT_HOME/engine/lamina_type.py" ] || KIT_HOME=.
LT="$KIT_HOME/engine/lamina_type.py"
W=/app/work
python3 -B "$LT" inspect
```

## Lock the task and plan each occurrence

- Read `case.json`, the actual `task_file`, `capability_scope`, `font_rules`, glossary, output contract and original.
  Check `$W/case_brief.md` against them. Keep credentials out of prompts and logs.
- Lock the requested edition. Chinese instructions do not authorize translation of an English-locked figure.
  Produce only requested editions. Start each separate edition from the unmarked original in a fresh work area.
- Review `$W/labels.starter.json` and save `$W/labels.plan.json`. Give each occurrence a unique `label_id`,
  `source_text`, `action` (`edit`, `retain`, `delete`) and the approved `expected_text` for edits.
- Use `grid --step 50` for measurement only. Mark each raster `box` as `[left, top, right, bottom]` in original
  pixels from the upper left. Distinguish repeated words by node, color and arrow endpoints.
- Mark missing terms `not_in_figure: true` (`absent_skip`). Never add them to the art or model prompt.
  Retain protected names such as SPAD, LAI, NDVI and ABA. Set `override_protected: true` only for an
  explicitly authorized occurrence. Preserve all other instances.

## Fit the lettering

Match the original face, weight, ink and baseline. Preserve the reading direction of vertical and rotated axes.
Unless specified otherwise, center Chinese above English as one block. Set the secondary line 1–2 pt smaller
or lighter. Preserve every condition, including `(n = 6)`, `p < 0.05` and `10 μm`. Resolve crowding in order.

1. Use safe adjacent whitespace after subtracting borders, ticks, curves, leaders and arrows.
2. Wrap at phrase boundaries. Keep formulas, statistics and value–unit pairs intact. Space values and units
   (`10 μm`, `25 °C`) except for percent and angular degrees (`35%`, `45°`).
3. Use about 1.2× line spacing, then reduce sibling labels uniformly to no less than 8 pt at publication size.
4. Document any remaining trade-off. Never stretch glyphs, drop qualifiers or overlap plots and arrows.

See [Typography rules](references/typography-rules.md) for the glyph table and deletion checks.

## Route 1 · Direct image-editing model for every raster task

For a single typo, flowchart translation, wide-banner formulas or a long title with deletion, always invoke
the environment’s actual image-editing model on the **unmarked original** first. Save the complete edit as
`$W/edited.png`. Never skip the model by painting flat Pillow boxes or deliver an unedited copy as finished.

Run `python3 -B "$LT" prompt` for `edit_prompt.md` and `erase_prompt.md`. Fill this prompt for the direct edit.
Repeat the relevant action line per occurrence and remove unused lines and example characters.

```text
Edit the attached original in place. Keep <width> × <height> px, aspect ratio, crop and margins fixed.
Freeze plots, bars, curves, axes, scales, arrow paths and tips, colors, textures and all non-target text.
Use only <edition and line order>. Keep <protected terms and cultivar IDs> verbatim at <locations>.
At <panel, node, box, adjacent arrow>, find <old text> in <ink, weight, angle and baseline>.
Replace only that occurrence with <verbatim new text> on <line breaks>, aligned to <anchor>.
Check <0/O, 1/l, μ/µ, −/-, ×/x, CO₂, 10⁻³> against the supplied string. Preserve other occurrences.
At <position and appearance>, erase <old tag> and its dangling separator. Restore the local background
and every crossing line, including thickness and endpoints. Leave no halo, patch or residual lettering.
Return the complete figure. Add no instructions, reference glyphs, IDs, numbers, quotes or watermarks.
```

### Localized composite guard

If the model got the wording and deletions right but visibly shifted non-target content, check `capability_scope`.
For a permitted localized edit (≤45% changed area), box every target and add `--composite` to **both** `audit`
and `deliver`. Confirm `composition.mode` is `localized` and `outside_changed_pixels == 0` on a lossless release.
A JPEG export can change pixels again. Inspect the decoded release.

### Clean erase and precision typesetting

Only if scope permits and the model repeatedly fails `CO₂`, `10⁻³`, `−`, `μ`, script baselines or tight wrapping,
send the original and `erase_prompt.md` to the image-editing model. Inspect its text-free patches in `$W/clean.png`.

```sh
python3 -B "$LT" render --clean "$W/clean.png"
```

Audit and deliver `$W/rendered.png`. Omit `color` to sample original ink. Use `--uniform-bg` only on proven
flat paper when the model is unavailable or in offline self-tests. `full_canvas_only` excludes both fallbacks.

## Route 2 · Editable SVG

For an editable `.svg`, use `python3 -B "$LT" svg` first. Address each `<text>` or `<tspan>` by ID or unique text.
Avoid overlapping parent and child edits. Preserve unrelated XML. Inspect the rendered `$W/edited.svg` visually.

## Audit, read and deliver

Budget 900 s and 64 requests. Inspect and plan quickly. Produce one complete edit early and reserve time for
blind reading, at most two focused repairs and delivery. See [Edit and fallback](references/edit-and-fallback.md).

```sh
C="$W/edited.png"
python3 -B "$LT" audit --candidate "$C"
cp "$W/readback.template.json" "$W/readback.json"
```

- Substitute the chosen candidate and repeat any `--composite` flag on delivery. Hide the plan and answer key.
  Read `review.png` and the lower half of each 3× pair in `audit_strips/`. Check both wide-banner margins,
  `diff_heatmap.png`, connectors, protected terms and deleted areas. For SVG, inspect the rendered file.
- Fill only `observed_text` or `erased` in the copy. Use `false` for remnants and leave uncertain readings null.
  Preserve the generated hashes. Hash-free transcriptions are accepted. Stale hashes and unread labels block
  completion. Neither `--verified` nor `verified: true` supplies a reading.
- Compare against the plan. Repair failed regions only, then audit and reread all labels after each change.
  For missing tools, blurry text, conflicting instructions or unresolved faults, identify affected IDs and
  report `needs_review`. Never invent a reading or claim success after a failed command.

```sh
python3 -B "$LT" deliver --candidate "$C" --readback "$W/readback.json"
```

Keep only the contracted figure, requested reports and result in output. Check `status == "completed"`,
no `blocking_defects`, and true `contract_valid`, `all_present`, `all_verified` and `visual_verified`.
