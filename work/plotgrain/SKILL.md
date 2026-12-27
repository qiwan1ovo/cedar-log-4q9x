---
name: plotgrain
description: Draw and independently verify crop trial figures from CSV, TSV or SQLite, including treatment comparisons, time courses, distributions and matrix summaries.
---

# Plotgrain for field trials

## Confirm the question before choosing a chart

1. Read `/input/task.md`, `/input/case.json` and the data dictionary. Identify the crop, treatment, stage and experimental unit.
2. Run the inventory below. Read `/app/work/plot_digest.md` before writing `/app/work/viz_spec.json`. Keep the source files read-only.
3. Match the target file, SQLite relation, response variable, grouping and units to the brief. Check whether rows are plots, plants, dates or repeat readings of the same unit.
4. Confirm the requested chart, missing codes, line-break rule, sample counts and interval type. Check required files, field types, paths and `allowed_files`.
5. For multiple tables, multiple measures or a prescribed chart, **never build directly from an unchanged `plot.starter.json`**. Write the approved plan explicitly. Resolve ambiguous units or replication before plotting.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/plotgrain.py" inspect
```

The digest lists task files, hashes, column roles, observed values, zeros and missing markers. A starter uses the first usable table and early columns.
`init` still creates a staged plan. Inspect its choices before `build`, then run `verify`. Keep input, scratch and publication directories disjoint.

## Write the field plan

Use exact source names. Derive `expectations` from the task independently of the chosen channels. Root assertions apply to every plot. Plot assertions add requirements.

```json
{
  "plots": [{
    "file": "rice.csv", "stem": "water", "mode": "trend",
    "x": "date", "y": "water_mm", "group": "treatment",
    "xlabel": "Sampling date", "ylabel": "Water (mm)",
    "title": "Rice at tillering", "whiskers": "none",
    "missing_tokens": ["MISSING"], "gap_policy": "break_missing",
    "expectations": {
      "expected_source": "rice.csv", "expected_columns": {"y": "water_mm"},
      "expected_groups": ["CK", "T1"], "preserve_measured_zero": true,
      "require_gap_breaks": [{"group": "CK", "x": "2025-06-03"}]
    }
  }],
  "responses": {}
}
```

- Use `file`, `source` or `data`. For a closed SQLite snapshot, specify `table` or `relation`. Keep cultivar codes such as `001` categorical.
- Choose `strip` (`dot`), `bar`, `count`, `scatter`, `trend` (`line`), `ecdf`, `box` (`boxplot`), `violin`, `hist` (`histogram`), `heatmap` or `stacked`.
- Map `x`/`horizontal`, `y`/`vertical` and `group`/`hue`/`split`. Omit `y` for counts, histograms and ECDFs. Use `value`/`z` for heatmap measurements.
- For wide data use `"y_cols":["CK","T1","T2"]`, optionally `series_name` and `value_name`, in place of `y` and `group`. Check source rows and columns in the ledger.
- Use `fit: "ols"` for scatter, `bins` for histograms and `agg` of `mean`, `sum` or `count` for heatmaps and stacks. Supply `annotations` or `significance` only from checked tests.
- Use numeric or ISO date/time axes for trends and scatter. A measured zero contributes to estimates and N. A sampled row with a missing or invalid measurement is `sampled_missing`. A group with no row at a shared x is `absent`.
- Default missing codes are blank, `NA`, `N/A`, `NAN`, `NULL`, `ND`, `<LOD` and `-999`. Append case codes in `missing_tokens`. Never fill missing values with zero.
- `break_missing` breaks trends where all sampled values at x are invalid. `break_shared_x` also breaks at absent coordinates. Use `connect` only when the task explicitly warrants bridging.
- Omit `N` to compute complete observations. For bars and trends, `SD`, `SE` and `CI95` need at least two independent observations per estimate. Otherwise use `whiskers: "none"` or a strip plot.
- Pin total N with `exact_valid_n` or `min_valid_n`. Use `expected_whiskers` and `require_zero_baseline` as needed. Check dense labels for 9–16 categories and split larger comparisons.

## Build, verify and finalize

```sh
python3 -B "$KIT_HOME/engine/plotgrain.py" build --plan /app/work/viz_spec.json
python3 -B "$KIT_HOME/engine/plotgrain.py" verify
python3 -B "$KIT_HOME/engine/recheck_series.py"
```

`run` builds and verifies. All stages accept `--input`/`--source`, `--work`/`--scratch` and `--output`/`--publish`. `--spec` aliases `--plan`.
Inspect the SVG, vector PDF, print PNG, bilingual caption and `.points.json`. Compare units, group n, exclusions, zero counts, intervals and gaps against the source.
The independent checker rereads raw observations and exported geometry. When `allowed_files` hides evidence, use `verify` to check both the public files and the complete staged edition.
Open contracts also export `report.md` and `reproduce.py`. Review font warnings and confirm biological independence manually.

Check `result.json` for `status == "completed"`, `contract_valid == true` and an empty `output_contract_check.needs_agent_mapping`. Closed schemas retain private evidence in `delivery_record.json`.
For unresolved fields, put supported answers in `responses` before building or supply a JSON object after review. Never override status, hashes, counts or plotted evidence.

```sh
python3 -B "$KIT_HOME/engine/plotgrain.py" finalize --finalize-values /app/work/contract_values.json
python3 -B "$KIT_HOME/engine/plotgrain.py" verify
```

See README.md for fresh-directory replay and offline fault checks.
