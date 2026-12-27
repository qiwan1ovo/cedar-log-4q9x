---
name: trellis-layout
description: Adapt editable research slides to a PPTX or POTX template, or build a presentation from papers and supplied figures. Preserve measurements, chart workbooks, notes and institutional artwork. Agronomy examples apply across disciplines.
---

# Trellis Layout

Use this local workflow for research presentations in any discipline. Wheat yield, crop photographs and SPAD measurements are examples. The study materials supply the evidence. The selected institutional or conference template supplies the visual structure.

## Inspect and build

Keep `/input` read-only. The working and publication directories default to `/app/work` and `/app/output`. All three must be disjoint. Commands accept `--input`, `--work` and `--output` or `--source`, `--scratch` and `--publish`. Dependencies and a complete paper example are in [README.md](README.md).

```sh
KIT_HOME=/skills/weekly-skill
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=/skills/trellis-layout
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/trellis_layout.py" inspect
# Review /app/work/layout.starter.json and save the plan as /app/work/layout_plan.json
python3 -B "$KIT_HOME/engine/trellis_layout.py" build
python3 -B "$KIT_HOME/engine/trellis_layout.py" verify
```

1. Read `task.md` and `case.json` when supplied. Missing task text is treated as empty. A missing case file is treated as an empty object. The ID falls back from `case_id` to `id`, `task_id` and finally `auto-` plus eight hexadecimal digits from the input snapshot. Review the warnings. Invalid JSON and duplicate properties stop processing.
2. Consult `layout_digest.md`, `layout.starter.json` and `template_inventory.json`. Review filenames, hashes, theme colors and typefaces, layout numbers, native slots and artwork. Under `document_sources` check PDF, Markdown, text and TeX headings, captions and quantities against the original. The scanner performs no OCR or TeX execution.
3. Bind ambiguous files explicitly with `draft` and `template`. Use a PPTX draft and a PPTX or POTX template. Without a draft, set `"draft": null` and write `pages[]` using [the schema](schemas/layout-transfer.schema.json). A paper inventory supplies clues for the author to check. Only include scientific claims supported by the supplied material.
4. Use `run --plan FILE` for an explicit plan and automatic verification. A normal `build` also verifies automatically. Selection proceeds from `--plan` or `--spec` to the newest of `adapt_spec.json` and `layout_plan.json`, then `layout.starter.json`. Explicit `init` starts the staged workflow and writes `adapt_spec.json`. Its `build` remains partial until `verify`. An empty input directory permits inventory only.
5. Review `result.json` and the evidence files. Confirm `status` is `completed` and `contract_valid` is true. After changing the plan, rebuild. A changed source snapshot requires a fresh inventory and review.

## Review content placement

- Check `page_plan` for the proposed `role`, `layout_name`, `title_pt` and `body_pt`. Roles are `cover`, `section`, `comparison`, `table`, `chart`, `figure` and `content`. Reserve Section Header for a short standalone heading. Quantities, result statements and body material need a content layout. A custom blank canvas is a last resort. Override `layouts` with one 1-based number or unambiguous layout name per slide.
- Preserve the native geometry of clear title and body placeholders, remove unused prompts and keep dynamic slide numbers. Allow room for banners, logos and footers. Master, layout, theme, notes master and related resource bytes stay locked. Inherited AutoFit is listed separately. Generated slides have AutoFit disabled.
- The default `title_pt` setting of 28 enables template-aware sizing. Covers normally use 36–44 pt with a maximum of 54 pt, subtitles use 18–24 pt and ordinary headings normally use 28–36 pt. Long headings wrap and can shrink to 14 pt. The default body starts at 18 pt with one 2 pt trial reduction. Check any remaining fit warning and title hierarchy anomaly.
- For a paper, use `picture`, `image` or `figures`. A PDF crop needs a 1-based `page` and a `box` of four coordinates in points from the upper left. Set `left` and `right` or use up to two `exhibits` for comparison. Add `metrics` for supplied values and `provenance` for the file, page, figure or table, conditions and uncertainty. Verify reference paths and scientific attribution.
- Retain image hashes, crop proportions within 2%, numerical occurrences, run baselines, native chart data and speaker notes. Groups are blocked by default. Use `"flatten_groups": true` only when independent placement of the children is appropriate. Check the resulting composition against the original.
- Use `objects` for supplementary CSV or TSV tables and charts. A chart example is `{"slide":2,"type":"chart","chart_type":"column","file":"plots.csv","columns":["line","SPAD"]}`. Tables omit `chart_type`. Chart categories must be unique and measurements finite. Preserve leading zeros and measured zero values.
- Tables use compact rows and three explicit horizontal rules. Review merged cells and each cell's final color. Charts use target theme accents, explicit panel and label colors, and unchanged data caches, formulas, units, titles and workbook bytes.

## Inspect evidence and finish

Open publication includes the editable deck, `transfer_audit.json`, `transfer_report.md`, `evidence_map.json`, `speaker_notes.md`, `reproduce.py` and `result.json`. The evidence map links source objects, image crops and references to slides. Suggested speaking cues are labeled when notes are absent. A required `report.md` receives the same report.

When LibreOffice and PyMuPDF are available, check `slides.pdf`, `previews/` and the working `render_review.json`. Exports serialize across processes. `SOFFICE_TIMEOUT` defaults to 90 seconds. Editable text below 4.5:1, overlapping text and edge overflow require correction. Only nonintersecting frozen artwork is advisory. Check local gradients, photographs, complex vectors, font substitutions and unextractable labels visually. At most two targeted repair rounds are permitted. Each requires a fresh native audit, real PDF and identical pixel hashes on every untouched page. Failed trials retain the previous deck when available.

An unavailable optional renderer produces a warning. A required PDF must exist. For nonempty `allowed_files` only the named files are published. Use `output_contract_check.needs_agent_mapping` to identify missing reviewed values. Supply them through `responses` and rebuild, or use `finalize --finalize-values FILE`. The engine owns status, evidence and hashes. Exit 0 indicates success, 1 an unresolved check and 2 invalid input or usage.
