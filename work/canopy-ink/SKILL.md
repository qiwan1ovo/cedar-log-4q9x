---
name: canopy-ink
description: Coordinate colors, typography, labels and reusable SVG motifs across field-trial figures while preserving treatment order, inhibition markers, scientific units and visible asset counts.
---

# Unify a series of crop diagrams

Use this workflow for editable canopy, physiology and crop-treatment panels. Identify the cultivar, rate, light level and units in each treatment. Check which colors distinguish biological processes and which line widths encode magnitudes. Keep the source series unchanged.

## Inventory and approve a plan

Keep the original material, working records and release in three disjoint directories. Supply `case.json` with the original `case_id` and `output_contract`. Include the study brief in `task.md`. The default roots are `/input`, `/app/work` and `/app/output`.

```sh
python3 -B engine/canopy_ink.py inspect --input input --work work --output output
# Review work/series_digest.md and save an approved work/spec.json if needed.
python3 -B engine/canopy_ink.py build --input input --work work --output output
python3 -B engine/canopy_ink.py verify --input input --work work --output output
```

`--inspect` is an alias for the first verb. Inspection writes two identical drafts, `starter.json` and `series.starter.json`, in scratch. Check the source, role, delivery path and hash of each file. With no input the panel list is empty. A source `series_a.svg` can satisfy a request for `figures/series_a.svg` when the filename is unique. Provide explicit paths when several plots have the same basename.

Use `--spec` or `--plan` to select an approved file. Otherwise, the current working plan takes priority over the source plan. Omitted settings come from the source files and then from inference. `--source`, `--scratch` and `--publish` are equivalent to `--input`, `--work` and `--output`.

## Bind treatments, labels and motifs

The example below links two canopy panels to a leaf symbol. Select the relevant panels with `sheets`. Unselected references may stay in the inbox. A library SVG cannot also be a selected treatment.

```json
{
  "sheets": [
    {"source": "series_a.svg", "output": "figures/series_a.svg"},
    {"source": "series_b.svg", "output": "figures/series_b.svg"}
  ],
  "library": {"blade": "leaf.svg"},
  "labels": {"Rice leaf": "blade"},
  "required_counts": {"blade": {"series_a": 1, "series_b": 1}},
  "lexicon": {"Rice leaf": "Flag leaf"},
  "palette": ["#0072B2", "#D55E00"],
  "identity_colors": {"chlorophyll": "#0072B2"},
  "color_remapping": {"#ff6600": "#D55E00"},
  "connector_color": "#364456",
  "connector_width": 2,
  "stroke_width": 1.5,
  "font_family": "Arial",
  "font_sizes": {"title": 18, "label": 16, "note": 10},
  "contact_sheet": true
}
```

A list of source strings and a separate `sheet_targets` map are also accepted. Legacy `ink`, `library` and `lexicon` plans remain valid. Register standalone icons in `assets_map.json`. Provide a view box or usable dimensions. Explicit `labels` take precedence over a library key. Use `data-asset` on the intended shape if several candidates share a group. IDs, class tokens, accessible labels, titles and text also identify slots. In an annotated group only the placeholder geometry changes. Inspect the nested measurement, transform and adjoining edges.

## Check the scientific encoding

- Set `identity_colors`, `role_colors` or `class_colors` for known treatments. Explicit identity wins over an old-color mapping, followed by shared palette assignments and the fallback ink. Use an array or a named palette. Review inferred identities in the exported style.
- Check fill and stroke separately. Omit fixed widths where flux is quantitative. A shared marker with conflicting target colors requires separate marker definitions. Check both arrowheads and inhibition bars.
- A paint alpha of 0.5 and inherited fill opacity of 0.4 export as a six-digit color and `fill-opacity="0.2"`. Object and group opacity remain separate.
- A headed `terms.csv` may include a review column. The longest eligible term wins once across `tspan` fragments. Check that CO, CO₂, COD, plant identifiers, superscripts and units remain distinct.
- Review `required_counts` per panel or across the series. Visible occurrences count individually. A required zero is binding. Use full paths to resolve ambiguous stems.

## Deliver, append and verify

Direct `build` and `run` verify the edition. An explicit `init` starts a staged workflow with separate `build` and `verify`. Review `drawing_tasks.json` for genuinely missing treatments. Map approved vector additions through `generated_svg` or `supplies`. Use `generated_image` for a bitmap-only requirement.

A single Python pipeline handles SVG edits. Verification reopens the files and compares scientific content, slotted symbols, visible counts and export hashes. Review `figure_details.json`, `report.md` and `result.json`. Completion requires `status` equal to `completed` and `contract_valid` equal to true. If extra fields appear in `output_contract_check.needs_agent_mapping`, compute them from the field records and use `finalize --finalize-values PATH`.

A nonempty `allowed_files` restricts publication. The receipt stays in scratch when excluded. For side-by-side review request `contact_sheet` and compare the panel scale, legends, fine indices and spacing at the intended print size. Optional preview failures leave an advisory with the vector. A required PNG still needs a working renderer.

To add treatment C in a clean directory, copy the released `style.json`, `assets_map.json` and `terms.csv` with the new source and case. A local motif takes priority, followed by a verified inline SVG. Prior per-panel rules apply only to matching treatments in the handoff. Declare new counts in the current case or plan. Check the new measurement and visible motif count. Replaying a prior edition with `reproduce.py` requires its original sources.

See [methods](specs/methods.md), [contracts](specs/contracts.md), [local setup](MANUAL.md) and [offline checks](SUBMISSION.md).
