---
name: lamina-type
description: Repair scientific figure text, apply approved Chinese or bilingual crop glossaries, restore formula glyphs, and edit SVG labels while preserving original plots and data marks.
---

# Lamina Type

Edit one crop-science figure at a time. Keep `/input` read-only and all plans, masks, prompts and diagnostics in `/app/work`. Publish only contract files and `result.json` in `/app/output`.

## 1. Inspect inputs and lock the label plan

```sh
export PYTHONDONTWRITEBYTECODE=1
KIT_HOME=/skills/weekly-skill; [ -f "$KIT_HOME/engine/lamina_type.py" ] || KIT_HOME=.
LT="$KIT_HOME/engine/lamina_type.py"; W=/app/work
python3 -B "$LT" inspect
cat "$W/case_brief.md"
```

Choose `--original FILE` for multiple figures. Set local roots with `--input`, `--work` and `--output` (aliases `--source`, `--scratch`, `--publish`).
Check `case.json`, its declared task, glossary, capability scope, font rules and output contract. Keep credentials out of prompts. Use `grid --step 50` to measure half-open boxes in original pixels.
Copy `labels.starter.json` to `$W/labels_plan.json` (or `labels.plan.json`) and reconcile it with the original.

```json
{
  "target_language": "en",
  "protected_terms": ["NDVI"],
  "labels": [
    {"label_id": "enzyme", "action": "edit", "source_text": "MAPs", "expected_text": "MMPs", "box": [120,64,218,96]},
    {"label_id": "index", "action": "retain", "source_text": "NDVI", "box": [260,64,321,96]},
    {"label_id": "limit", "action": "delete", "source_text": "Threshold < 12", "expected_text": "", "box": [135,138,280,190]},
    {"label_id": "root", "source_text": "Root mass", "not_in_figure": true}
  ]
}
```

Keep the locked edition (`en`, `zh` or `bilingual`). Put Chinese above English unless ordered otherwise. Start each separate edition from the unmarked original.
Keep protected terms in English. For an authorized correction to one protected occurrence, set `override_protected: true` on its anchored edit. Preserve all other occurrences.

## 2. Capability-gated task-type routing

Check `capability_scope` before choosing a route. Run `python3 -B "$LT" prompt` to generate `edit_prompt.md` and `erase_prompt.md`.

- **Dense glossary translation (`glossary_translate`)** — Give every visible occurrence its own `label_id` and `box`. Log exempt English terms as `action: "retain"`. Mark absent terms `not_in_figure: true` for `absent_skip` accounting and omit them from both prompts. Use Route 1. If permitted, repair only failing nodes with `--composite` or clean erase and typesetting. Preserve approved nodes and connectors.
- **Localized precision (`targeted_typo`, `formula_fix`, `long_title_and_delete`)** — Prefer permitted deterministic typesetting or Route 1 with `--composite`. Aim for `outside_changed_pixels == 0`. Preserve exact glyphs (`CO₂`, `10⁻³`, `−`, `μ`), particularly on wide banners. Keep measurements and statistics together when wrapping titles. Remove dangling delimiters with deleted text.
- **`full_canvas_only`** — Use Route 1 with coordinate anchors. Audit every box and outside drift. Allow at most two focused repair rounds.

**Route 1** — Give the image editor the unmarked original and `edit_prompt.md`. Save the full canvas as `$W/edited.png`. Preserve margins, node borders, axes, cultivar IDs, plots and arrows. For permitted localized pasting, add `--composite` to both audit and delivery and check the reported mode.
**Local typesetting** — On textured or line-crossed backgrounds, use `erase_prompt.md` to prepare `clean.png` with the original strokes restored behind the text. Run `python3 -B "$LT" render --clean "$W/clean.png"` for deterministic `typeset.render()`. Use `--uniform-bg` only on provably flat paper. Select `rendered.png` for audit and delivery.
**Editable SVG** — Address each `<text>` or `<tspan>` by `node_id` or unique source text. Avoid overlapping parent and child edits. Run `python3 -B "$LT" svg` and inspect `edited.svg` and `svg_check.json`.

## 3. Blind final readback, repair and delivery

```sh
python3 -B "$LT" audit --candidate "$W/edited.png"
```

1. Inspect `review.png`, `diff_heatmap.png`, `audit_tiles/` and every 3× comparison in `audit_strips/`. Check both margin strips on wide banners (width/height ≥ 1.8). Review drift above 2%. Drift above 5% or `grid_corr < 0.65` stops publication.
2. **Read blind** before consulting the plan. Transcribe edits and retained terms from the final image by ID. Check case, `0/O`, `l/1`, `α/a`, `μ/µ`, `×/x`, `−/-`, `≤/<`, `°C/℃`, subscripts and exponents. Confirm each deletion only after checking for ghost ink and broken connectors. For SVG, read the rendered final SVG.
3. Bind `$W/readback.json` to `figure_sha256` from the audit or use each row’s final `zoom_sha256` from `labels_check.json`. A pre-composite hash, `--verified`, OCR or glyph placement alone cannot confirm the final image.

```json
{"figure_sha256":"<final digest>","rows":{"enzyme":{"observed_text":"MMPs"},"index":{"observed_text":"NDVI"},"limit":{"erased":true}}}
```

4. Repair only failed regions, at most twice. Repeat the audit and blind readback after every change. Use the same candidate and route flags for delivery.

```sh
python3 -B "$LT" deliver --candidate "$W/edited.png" --readback "$W/readback.json"
```

Use `finalize` as an alias and `--finalize-values "$W/contract_values.json"` for extra answers. Review warnings and uncertainty. Finish only with zero `blocking_defects`, true `contract_valid`, `all_verified` and `visual_verified`, and `status = completed` in `result.json`. Keep `needs_review` explicit if any gate remains open.
