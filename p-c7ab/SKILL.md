---
name: canopy-ink
description: Coordinate colors, typography, labels and reusable SVG motifs across field-trial figures while preserving treatment order, inhibition markers, scientific units and visible asset counts.
---

# Unify a series of crop diagrams

Separate treatment panels from source icons before choosing a common style.
Review each nitrogen rate, cultivar label, arrowhead and inhibition bar in the reference figure.
Use a shared palette only when a color has the same scientific meaning in each diagram.
Keep source geometry and original measurements available for comparison.

## Run the field workflow

Keep originals in `/input`, working evidence in `/app/work` and published files in `/app/output`.
Supply `case.json` with the original `case_id` and `output_contract`, plus `task.md` with the study brief.
Keep these directories separate. Every verb accepts `--input` / `--source`, `--work` / `--scratch` and `--output` / `--publish`.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/canopy_ink.py" inspect
# Review /app/work/series_digest.md. Save the edited series.starter.json as /app/work/spec.json.
python3 -B "$KIT_HOME/engine/canopy_ink.py" build
```

Inspection lists the actual SVG panels, motifs and terminology. An empty inbox gives an empty panel list.
Direct `build` records the inputs, renders the edition and verifies the files. Check `result.json` for
`status: completed` and `contract_valid: true`. Edit the plan and rebuild in place for corrections.
Use `verify` to recheck a release at any time. After an explicit `init`, use `run` or the staged `build` then `verify`.

## Working plan

This rice example binds one leaf icon to one visible slot in a treatment panel.
Use empty library and count maps for a series that has no reusable motifs.

```json
{
  "ink": {
    "fill": "#87b69a", "stroke": "#234139", "text": "#172621",
    "family": "Arial", "size": 14, "stroke_width": 1.5,
    "radius": 4, "background": "#ffffff"
  },
  "sheets": ["rice.svg"],
  "library": {"blade": "leaf.svg"},
  "labels": {"Flag leaf": "blade"},
  "required_counts": {"rice.svg": {"blade": 1}},
  "lexicon": {"Rice leaf": "Flag leaf"},
  "generated_svg": {},
  "generated_image": {},
  "supplies": {},
  "answers": {}
}
```
## Identify panels and motifs

- Supply an approved `--spec` to select it explicitly. Keep the same approved settings for subsequent stages.
- A single panel can use `file`, `source`, `feed` or `data`. For several, use `sheets` or `panels` with paths or file records.
- Use `style` for `ink`, `terms` for `lexicon`, and `assets` for `library`. Notes and case metadata are welcome.
- Working `spec.json` precedes input `spec.json`. Omitted colors, size, sheets and asset maps inherit source settings in memory.
- Review the generated `starter.json` and `series.starter.json` before choosing the production specification.
- Discovery reads `style.json`, `assets_map.json` and a two-column `terms.csv` with headers.
- Register standalone icons even when they share the diagram directory. Review ambiguous filenames.
- List each input SVG once as a sheet or a library asset. Supply a valid view box for every motif.
- Bind a slot with `data-asset`, an identifier, a class, an accessible label or a title.
- For unnamed groups, `labels` identifies the nearest group containing a unique candidate shape.
- Check `required_counts` per panel or across the series. Visible symbol instances count separately.
- A required count of zero also constrains the drawing. Review hidden branches and nested uses.
## Protect terms and style

- Read replacement text across `tspan` boundaries. The longest eligible term wins in a single pass.
- Check complete words, plant names, chemical formulas and unit prefixes after substitution.
- Style discovery supports 148 CSS color names, hexadecimal colors, RGB and HSL.
- Preserve inherited paints and opacity. Inspect the combined effect of color, channel and group alpha.
- Set `title_size`, `label_size` and `note_size` to distinguish levels of the figure hierarchy.
- Omit `stroke_width` when widths encode flux. Keep transparent lines and hidden strokes hidden.
- Use `radius` for matching corners or set `rx` and `ry` separately. Use `background` for the page color.
- Check node spacing and connector endpoints at high magnification before accepting a series.
## Supply required new figures

Review `drawing_tasks.json` for missing figure names, treatment references, terms and palette.
Keep approved additions in the working directory. Map each vector destination through `generated_svg`.
For a required bitmap, `generated_image` can point to an approved PNG or JPEG.
An editable SVG deliverable needs vector artwork. Check all returned files against their brief.
The preview chain tries PyMuPDF/fitz, CairoSVG, resvg_py, rsvg-convert and Playwright with Chromium.
When the chain is unavailable, preserve the SVG and note which pixel checks remain unverified.
Check `figure_details.json`, `report.md`, the reusable configuration and `reproduce.py`.
Read the renderer and asset counts in each panel's evidence before finalizing.

## Review the release

A missing or empty `allowed_files` keeps the full evidence set. A nonempty list limits publication.
Use `required_files` for mandatory outputs. JSON Schema properties, typed descriptors and flat path maps are supported.
The first panel supplies `figure`, `figure_svg`, `figure_png` and `figure_pdf` unless `primary_sheet` selects another.
The PDF prints the checked PNG. Supply a `caption` in the plan or review the extracted panel labels.
Use `caption_md`, `report_md` and `summary_json` to name the caption, review and per-panel evidence.
Read `result.json` in the output directory, or in scratch when a whitelist excludes the receipt.
Only if `output_contract_check.needs_agent_mapping` lists fields, compute them from the study records.
Put them in `answers` and rebuild, or write a JSON object and use `finalize --finalize-values PATH` with that existing file.
Confirm `status` is `completed` and compare `sources`, `artifacts`, `change_record` and `uncertainty`.

| Finding | Action |
|---|---|
| Optional preview is unavailable | Keep the SVG and inspect the advisory. |
| Required PNG or new diagram is missing | Supply the named figure or a working renderer, then rebuild. |
| Wrong motif count, broken reference or changed endpoint | Correct the slot binding and compare with the reference panel. |

Budget 64 rounds / 900 seconds. Reserve time for independent verification and final contract review.
See [methods](specs/methods.md), [contract examples](specs/contracts.md) and [local setup](MANUAL.md).
