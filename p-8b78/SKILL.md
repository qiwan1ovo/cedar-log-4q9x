---
name: lamina-type
description: Correct scientific labels on crop figures, use an approved Chinese or bilingual glossary, restore formula glyphs and edit SVG text while preserving the original data marks.
---

# Lamina Type

Use this workflow for an existing panel, chart, agronomy roadmap or field-trial banner.
Keep the original figure in `/input`, the review files in `/app/work` and the release in `/app/output`.
Use separate directories for each case. Python 3.9+ and Pillow are required.
fontTools improves glyph checks. PyYAML and local Tesseract are optional.

## 1. Inspect the figure and lock the edition

```sh
export PYTHONDONTWRITEBYTECODE=1
KIT_HOME=/skills/weekly-skill
[ -f "$KIT_HOME/engine/lamina_type.py" ] || KIT_HOME=.
LT="$KIT_HOME/engine/lamina_type.py"
W=/app/work
python3 -B "$LT" inspect
cat "$W/case_brief.md"
```

Use `--original wheat.png` to select one panel when the input contains several.
For local paths add `--input DIR --work DIR --output DIR` after any command.
The aliases are `--source`, `--scratch` and `--publish`.
Inspection reads the source without changing it. An empty input produces a brief and an empty starter.
Review `case.json`, `task.md`, `capability_scope.json`, `font_rules.json` and `terms.json` or `terms.csv`.
Check the redacted tool inventory from `/app/environment/resources.yaml` or `/input/environment/resources.yaml`.
Use EDIT for changing pixels and VISION for inspecting them. Keep credentials out of plans and prompts.

Confirm the edition in `labels.starter.json` before writing the plan.
A scope request for `zh` means Chinese even if an older case field says English.
A Chinese instruction to correct an English chart leaves the chart in English.
Respect the specified language order. A list of permitted languages alone does not request two lines.
Keep every `protected_terms` entry in English, including acronyms embedded in a treatment phrase.

## 2. Measure the authorized regions and write the plan

```sh
python3 -B "$LT" grid --step 50
[ -f "$W/labels.plan.json" ] || cp "$W/labels.starter.json" "$W/labels.plan.json"
```

Open `grid.png` next to the unmarked original. For editable SVG skip the grid and use node IDs.
Edit `/app/work/labels.plan.json`. Give repeated occurrences separate IDs.
Measure `[left, top, right, bottom]` in original pixels. The right and bottom edges are exclusive.
`box` contains the new lettering. `erase` covers old strokes and the entire space needed by the new ink.
Omitting `erase` authorizes just `box`. Use several rectangles or a grayscale `mask` for irregular ground.
A mask can match the whole image or the box. Nonzero pixels authorize replacement.
Leave arrowheads, sampling points, error bars and narrow axis spines outside the mask.

```json
{
  "original": "original.png",
  "scenario": "targeted_typo",
  "target_language": "en",
  "protected_terms": ["NDVI", "ABA"],
  "labels": [
    {
      "label_id": "leaf-enzyme",
      "source_text": "MAPs",
      "expected_text": "MMPs",
      "box": [121, 64, 217, 95],
      "erase": [118, 62, 220, 97],
      "font_size": 22,
      "alignment": "center",
      "color": "#21352b"
    }
  ]
}
```

For a bilingual panel set `"target_language":"bilingual"` and `"bilingual_order":["zh","en"]`.
A row may use `"zh":"叶面积指数"` and `"en":"Leaf area index"` in place of `expected_text`.
Use `"not_in_figure":true` for a glossary entry absent from this panel. Never erase it by inference.
Set `"delete":true` only for an explicitly authorized deletion.

| Scenario | Editing rule |
| --- | --- |
| `targeted_typo` | Change only the specified occurrence of MAPs to MMPs. Keep English, cultivar names and panel letters. |
| `glossary_translate` | Translate every visible node using the approved mapping. Check acronyms, arrows and repeated terms in every quadrant. |
| `formula_fix` | Give each of the three fixes its own box. Keep CO₂, 10⁻³ and 10 μm exact. Review both ends of a wide banner. |
| `long_title_and_delete` | Balance the title across two phrases. Remove the obsolete threshold in its own box and check for residual strokes. |

For the roadmap, these two rows illustrate separate permissions for text and deletion.
```json
[
  {"label_id":"title","source_text":"Roadmap","expected_text":"Technical roadmap for wheat canopy responses to water deficit at 10 μm (n = 6)","lines":2,"box":[24,24,776,126]},
  {"label_id":"limit","source_text":"Threshold < 12","delete":true,"box":[135,138,280,190]}
]
```

## 3. Choose the editing route

For either raster route, first generate both numbered instructions.
```sh
python3 -B "$LT" prompt
```

### A. Clean erase and local typesetting

Prefer A for a typo, scientific notation, a precise deletion or a title on a measured background.
Give the image editor the **original unmarked canvas** and `erase_prompt.md` only.
Ask for empty repaired backgrounds with no new lettering. Save the complete return as `clean.png`.
Inspect the crop for old ink before typesetting, especially along the threshold baseline.

```sh
python3 -B "$LT" render --clean "$W/clean.png"
C="$W/rendered.png"
```

If no editor is available and the background is flat, substitute `render --uniform-bg`.
A variable border ring calls for a cleaned image. Do not paint a white rectangle over a textured leaf.
The renderer resizes the cleaned base and restores all pixels outside the authorized masks.
Check `typesetting.json` for `outside_changed_pixels` equal to zero, line breaks, fonts and ink bounds.
Set `font_path` for a supplied typeface. Noto Sans CJK collections default to SC index 2.
Use `font_index` to choose a face explicitly, including 0. Missing glyph coverage requires another face.
Use `rotation` of 0, 90 or 270 and `alignment` of left, center or right.
Keep 10 μm, p < 0.05, (n = 6) and chemical formulas intact at line breaks.

### B. Direct full-canvas editing

Prefer B for dense flowcharts. Give the editor the complete original and `edit_prompt.md`.
Save the returned canvas at `/app/work/edited.png`. Keep the requested width and height.
```sh
C="$W/edited.png"
```

For local changes covering at most 45%, the audit tests shifts up to four pixels per axis.
It matches color on patch borders, extends changed regions by 10 pixels and feathers over 3 pixels.
Glossary work and larger changes retain the complete candidate at the original dimensions.
Review the restored image because it can differ from the editor's return.

### C. Editable SVG

Use `node_id` to address a `<text>` or `<tspan>`. A unique source string also works.
Choose one level of a nested label. Editing the parent and its child together would overlap.
```sh
python3 -B "$LT" svg
C="$W/edited.svg"
```
The command reparses the XML and checks exact text. Review `svg_check.json` and open the SVG in a viewer.
Check line spacing, clipped glyphs and inherited transforms. Continue with delivery below.

## 4. Inspect the result and deliver

For raster images, review the proposed release before publishing.
```sh
python3 -B "$LT" audit --candidate "$C"
```

Inspect `review.png`, `diff_heatmap.png` and all four `audit_tiles/` quadrants.
Read `audit_strips/` at 3×. Each pair shows the source above the proposed release.
Follow the strip index in `figure_audit.json`. Inspect every label and all protected terms.
For a wide banner compare both margins, the axis baseline and the full aspect ratio.
Distinguish µ from μ, − from -, CO₂ from CO2, and °C from ℃. Check ±, ≤ and Δ.
For a defect, make one or two focused repairs, preserve accepted areas, then audit the new candidate.
Structural correlation below 0.65 or aspect drift above 5% requires a new canvas.
Edge ink and small color differences are review warnings.

Only record lettering actually read on the proposed release. Never copy the plan as visual evidence.
For example, after reading a title and confirming a clean deletion, `readback.json` can contain
```json
{"rows":{"title":{"observed_text":"Technical roadmap for wheat canopy\nresponses to water deficit at 10 μm (n = 6)"},"limit":{"erased":true}}}
```

A list, `labels` or `checks` also works. Omit unread labels. Hashes are optional.
A stale supplied hash marks evidence unverified. Repeat the reading on the current image.
Local glyph placement and SVG text checks are distinct from visual confirmation.
Use `--ocr` for optional local readings. Missing OCR leaves native labels available for manual review.

```sh
python3 -B "$LT" deliver --candidate "$C"
```

`finalize` is an alias. Default files are `figure.png` or `figure.svg`, `labels_check.json` and `result.json`.
Follow the case contract for custom names. Put required extra files at their relative paths in work.
For additional fields, save reviewed values such as `{"station":"North plot"}` in `contract_values.json`.
Rerun with `--finalize-values "$W/contract_values.json"`. Computed evidence stays authoritative.
Check `contract_valid`, `all_present`, `verified_count`, `visual_verified` and `warnings` independently.
Open the delivered figure once more and report any remaining uncertainty.
