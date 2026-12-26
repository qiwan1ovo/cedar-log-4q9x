---
name: plotgrain
description: Draw research figures from crop trial observations, preserve treatment codes and units, and verify each plot against the source table, caption and print files.
---

# Plotgrain for field-trial figures

Read `/input/task.md`, `/input/case.json` and the source dictionary. Identify the experimental unit, endpoint, treatment, sampling stage and units before choosing the axes.

## Inspect and build

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/plotgrain.py" inspect
# Review /app/work/plot_digest.md and edit plot.starter.json into /app/work/viz_spec.json.
python3 -B "$KIT_HOME/engine/plotgrain.py" build --plan /app/work/viz_spec.json
```

Inspection writes a starter from the real CSV, TSV or SQLite columns. An empty source gives an empty plot list. Add the field materials and inspect again. Keep each SQLite snapshot closed and specify its exact table when there is more than one.

Build snapshots the inputs, generates the print set, reopens the files and independently recomputes the plotted series. Check `/app/output/result.json` for `status` equal to `completed`, `contract_valid` equal to true and an empty `output_contract_check.needs_agent_mapping`. Review the figure at print size. To repeat the checks separately, run `python3 -B "$KIT_HOME/engine/plotgrain.py" verify`.

All verbs accept `--input` or `--source`, `--work` or `--scratch`, and `--output` or `--publish`. The default roots are `/input`, `/app/work` and `/app/output`. Keep them disjoint. Use `--spec` as an alias for `--plan`.

## Write the plan

Use the exact source and column names from inspection. This example assumes rice observations with a cultivar code and a leaf chlorophyll reading.

```json
{
  "plots": [{
    "file": "rice.csv", "mode": "strip",
    "x": "cultivar_code", "y": "SPAD",
    "xlabel": "Cultivar", "ylabel": "Leaf chlorophyll (SPAD)",
    "title": "Rice at tillering", "stem": "crop"
  }],
  "responses": {}
}
```

- `file`, `source` and `data` select the feed. For SQLite use `"feed": {"file": "trial.db", "relation": "plots"}` or supply `file` and `table`.
- `x`, `y` and `group` select `horizontal`, `vertical` and `split`. Descriptive keys such as `notes`, `comments` and `case_id` are welcome.
- Use `strip` for individual points and `bar` for means with a zero baseline. Use `scatter` for pairs and `trend` for ordered means. Omit y for `count` and `ecdf`.
- Keep a cultivar code such as 001 categorical. Use days after emergence as ordered coordinates. When a categorical plot includes a group, each observed pair gets its own label.
- Supply N only when confirmed from complete records. The engine recomputes N, preserves measured zeroes and records exclusions. A conflicting N fails verification.
- For bars and trends choose `whiskers` from `none`, `SD`, `SE` and `CI95`. Every uncertainty estimate needs at least two measurements. Defaults are no whiskers and 320 DPI.
- Use a unique stem per panel. Split more than eight groups across panels. Check hatches, markers and line styles in grayscale.

## Delivery and corrections

Each stem produces editable SVG, vector PDF, print PNG, a caption and a points ledger. The contract accepts JSON Schema, typed fields with required flags and values, or a flat map of fields to paths. Standard fields include `figure`, `figure_png`, `figure_svg`, `figure_pdf`, `caption_md`, `report_md` and `summary_json`. Supply custom filenames in the contract or override panel paths under `names` using `svg`, `png`, `pdf`, `caption` and `points`.

A nonempty `allowed_files` limits publication. The full print set stays in scratch for verification. A closed result schema keeps undeclared evidence in `delivery_record.json`. Read `warnings` for optional PDF rendering or edge-ink notices. Missing prints, changed source records and inconsistent measurements require correction.

Use `responses` for additional declared answers. Only if `needs_agent_mapping` lists unanswered fields, create a JSON object with those answers and run `finalize --finalize-values` with its actual path. Do not override computed evidence.

After a plan change, repeat the build in the same output folder. For a changed source, refresh the inventory with `init` and review its new plan. The legacy sequence `init`, bare `build`, then `verify` remains available. Use `run` for a complete build and verification from an approved plan in either workflow.

See README.md for the offline demonstration, fault probes and unit suite.
