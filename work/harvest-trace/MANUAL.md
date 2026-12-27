# Harvest Trace operating manual

## Installation and local paths

Use Python 3.9 or later. NumPy and SciPy enable regression and scientific tests. Matplotlib and Pillow enable print PNGs. The standard library can draw SVGs. The optional jsonschema validator checks the study declaration.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/harvest_trace.py` | Scientific entry point |
| `engine/field_tests.py` | Select observations for each question and fit the requested models |
| `engine/field_plots.py` | Render record-linked response and diagnostic figures |
| `engine/analysis_inputs.py` | Read SQLite queries, derive variables and log cleaning |
| `engine/recheck_harvest.py`, `engine/stat_recheck.py` | Audit published evidence and recompute statistics from the sources |
| `engine/reconciliation.py` | Compare SQL aggregates and source mirrors |
| `engine/delivery.py` | Safe paths, contract resolution and file checks |
| `schemas/study-flow.schema.json` | Allowed fields, types and a crop example |
| `specs/` | Methods and recovery procedures |
| `fixtures/` | Synthetic field demonstration |
| `audit/` | Offline adversarial probes |
| `tests/` | Discoverable tests and supporting fixtures |

## Prepare and run

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review /app/work/study_spec.json against the field protocol.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize
```

1. Compare `harvest_digest.md` and `harvest.starter.json` to the study materials.
2. Use `sources.json` to check the inventory. Review `study_spec.json` before building.
3. Inspect the principal output, `findings.md` in this example.
4. Resolve missing scientific answers from the underlying evidence.
5. Supply a JSON object using `--finalize-values /app/work/contract_values.json` when extra answers are due.

| Exit | Action |
|---|---|
| 0 | The requested step succeeded. Review final status and contract validity after verification. |
| 1 | Review scientific evidence, missing files, named values and the release record. |
| 2 | Check arguments, path choices, input types and declarations. |

A verified edition can be finalized repeatedly in the existing output directory. Keep the same source snapshot and approved plan. When a source correction changes a digest, prepare a new working edition.

## Declare endpoints and preserve field replicates

For a single file without plot IDs, put the following study object in `case.json` under `study`, or review it in the working plan after `init`. Replace the source and column names with those shown in the field digest.

```json
{
  "observations": {"file": "canopy.csv"},
  "identity": null,
  "roster": null,
  "reading": null,
  "tests": [
    {"name": "yield", "method": "describe", "reading": "y", "arm": "arm"},
    {"name": "rain", "method": "describe", "reading": "rain_mm"},
    {"name": "trend", "method": "spearman", "x": "rain_mm", "y": "y"},
    {"name": "model", "method": "ols", "reading": "y", "predictors": ["rain_mm", "density"]},
    {"name": "survey", "method": "exploratory"}
  ],
  "plot_test": "trend"
}
```

A stable data-row ID such as `row:1` distinguishes equal records. Confirm that these are independent field replicates. A roster needs a shared business key and a defensible join cardinality. For a two-group contrast without explicit levels, subtract the second group in sorted order from the first. Declare `levels` to fix a protocol-specific order. Each question applies its own completeness rules. Inspect `members.json` and `exclusions.json` before comparing sample sizes. A question with `status` set to `not_estimable` requires review.

## Record cleaning decisions

These optional steps belong in the study object. Use only rules justified by the sampling protocol.

```json
{
  "cleaning_steps": [
    {"action": "filter", "column": "density", "op": ">", "value": 0},
    {"action": "impute", "columns": ["rain_mm"], "strategy": "median"},
    {"action": "winsorize", "column": "density", "quantiles": [0.01, 0.99]},
    {"action": "bin", "column": "density", "thresholds": [100, 200],
     "labels": ["low", "medium", "high"], "output": "density_class"}
  ]
}
```

Derivations precede the ordered cleaning steps. Threshold values enter the higher bin. Check `cleaning_ledger` in `reconciliation.json` for changed cells, distributions and removed source records. The imputation flag for rain is `imputed_rain_mm`. To remove confirmed duplicate entries, explicitly add a `deduplicate` step with a `subset` of identifying columns and a `keep` policy of `first`, `last` or `drop_all`. Use a question's `where` condition for a subset that should leave other questions intact.

## Cross-check a second source

For the yield question above, the following declarations compare the overall and treatment means. Both sources must measure the same eligible plots, units and endpoints. Match the SQL filters to the study's missing codes and exclusions.

```json
{
  "reconcile_checks": [
    {"file": "check.sqlite", "sql": "SELECT AVG(y) AS m FROM t",
     "metrics": {"m": "values.yield_mean"}},
    {"file": "check.sqlite", "sql": "SELECT arm, AVG(y) AS m FROM t GROUP BY arm",
     "group_column": "arm", "metrics": {"m": "contrasts.tests.yield.groups_by_arm.{group}.mean"},
     "required": true}
  ]
}
```

A required mismatch or query error leaves the release partial. Compare the SQL value, study value and difference in the findings. Check group labels, units, source versions and cleaning before rerunning. Optional checks use `"required": false` and report discrepancies as warnings. Confirm `metrics_reconciled`, `contract_valid` and `all_present` before release. Contract filenames such as `tables/cleaned.csv`, `report.md` and `figures/response.svg` can bind automatically to their respective artifacts.

## Read the selected figure

The first question supplies the primary analysis. Set `plot_test` to a named question to display its exact population. Verify its denominator against `contrasts.json`. A figure can legitimately contain fewer records than the primary analysis.

| Question | Reading the figure |
|---|---|
| Group comparison or descriptive summary | Points mark observations. Boxes span the first and third quartiles with a median line. Orange markers show means and available 95% t intervals. Open points identify sensitivity exclusions. |
| Pearson or Spearman | Read the trend on raw values for Pearson and average ranks for Spearman. Check the estimate, p value and calculation method. Spearman uses exact two-sided permutations for 3–9 valid nonconstant pairs. |
| OLS | Compare observed and predicted responses against the 1:1 line. Review R², adjusted R² and RMSE alongside residual order and the normal quantile plot. Red points exceed Cook's D of 4/n. Compare the refit before interpreting a slope. |
| Paired comparison | Each line joins the same unit at both visits. The right panel shows after-minus-before differences and the tested sample's mean change. Signed ranks exclude zero changes. |
| Exploration | The upper triangle shows Pearson r and the lower triangle Spearman rho. The strip encodes the fraction of features present per record. The diagnostic panels center each record's feature count. Check pairwise sample sizes and adjusted p values in the tables. |

The SVG sources contain `observation-<record>`, `order-<record>` and `quantile-<record>` markers. Print PNGs carry the analyzed table's SHA-256 digest. Missing optional rendering dependencies leave the SVGs available and a warning in the release. If the contract requires PNG, the release remains partial until those files can be produced.

## Reproduce a study

Retain the original inputs, delivered `reproduce.py` and this package. Run `python3 -B reproduce.py --kit-home KIT --source SOURCE --scratch NEW_WORK --publish NEW_OUTPUT` from the release directory. Use fresh replay folders so the comparison remains independent.

A lower p value after removing an extreme plot does not justify choosing the filtered analysis. Report any change of direction and retain both sets of identifiers. Check how many plots each contrast actually compared.

## Offline validation

```sh
python3 -B -m unittest discover -s tests -v
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B audit/gain_ablation_bench.py
```

The smoke script creates its own data, checks the result and removes temporary files. The probes print `TOOL PROBES: 6/6 passed` after all six checks succeed. Investigate failures before circulating trial evidence.

The last command records synthetic case results, elapsed times, failures and guard ablations in `audit/gain_ablation_results.json`. The local comparison provides reproducible diagnostics and carries no platform score.
