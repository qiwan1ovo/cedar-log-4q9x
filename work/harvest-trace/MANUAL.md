# Harvest Trace operating manual

## Quick start

Harvest Trace analyzes scientific CSV, TSV and SQLite tables. Its crop-trial origins inform the checks on identity, replication, units and join multiplicity. Inputs such as materials tests and chemical measurements receive neutral wording. Agricultural source names, columns and units such as `rice`, `plot_id`, `SPAD` or `品种` retain field terminology.

Place the original measurements, `task.md` and `case.json` in `/input`. A minimal case looks like `{"case_id":"sample-001","output_contract":{}}`. Start in the package directory or use the mounted location.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
# Review /app/work/harvest.starter.json and save /app/work/study_spec.json.
python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json
```

`inspect` lists the real input columns, candidate types, units, identifiers, missing values, required files and useful tokens in `harvest_digest.md`. Check the sampling protocol, study questions and output contract before saving the plan. `run` creates `sources.json` if needed, checks the frozen snapshot, validates the supplied plan and locks it as `study_spec.json` in scratch. It then builds, verifies and finalizes the release. The following version adds both optional inputs.

```sh
python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json \
  --report-template /app/work/report_template.md \
  --finalize-values /app/work/contract_values.json
```

Capture stdout as one JSON object. `N` refers to the first question. `cleaned_rows` is the wide-table record count and `cleaned_columns` lists its headers. `tests` maps each question name to its `method`, `n`, `p` and `figure`. The `artifacts` array lists files. Review `status`, `contract_valid` and `metrics_reconciled` before accepting the release. Inspect `needs_agent_mapping`, `missing_files`, `warnings` and `issues` for remaining work.

## Installation and local paths

Use Python 3.9 or later. NumPy and SciPy enable regression and scientific tests. Matplotlib and Pillow enable print PNGs. The standard library can draw SVGs. The optional jsonschema validator checks the study declaration.

Copy the package to a local directory or mount it at `/skills/weekly-skill`. Keep the source, scratch and output directories separate.
For local runs, append `--source SOURCE --scratch WORK --publish OUTPUT` after each verb. Use direct paths and avoid symbolic links and parent traversal.

| Location | Purpose |
|---|---|
| `engine/harvest_trace.py` | Scientific entry point |
| `engine/field_tests.py` | Select observations for each question and fit the requested models |
| `engine/field_plots.py` | Render record-linked response and diagnostic figures |
| `engine/figure_audit.py` | Check image denominators, members, features and analyzed-table digests |
| `engine/reporting.py` | Resolve report tokens and figure references, then append the statistical evidence |
| `engine/analysis_inputs.py` | Read SQLite queries, derive variables and log cleaning |
| `engine/recheck_harvest.py`, `engine/stat_recheck.py` | Audit published evidence and recompute statistics from the sources |
| `engine/reconciliation.py` | Compare SQL aggregates and source mirrors |
| `engine/delivery.py` | Safe paths, contract resolution and file checks |
| `schemas/study-flow.schema.json` | Allowed fields, types and a crop example |
| `specs/` | Methods and recovery procedures |
| `fixtures/` | Synthetic field demonstration |
| `audit/` | Offline adversarial probes |
| `tests/` | Discoverable tests and supporting fixtures |

## Five separate commands for a staged review

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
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

## Declare endpoints and preserve independent replicates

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

### Compare the two CSV populations

Read `cleaned_data.csv` first. It preserves the raw business fields selected by the source, joined fields, derived values and the actual changes from cleaning. An unkeyed study carries a stable `source_record` or a collision-safe variant. In multi-question studies, source eligibility, cleaning, linkage and QC determine the rows. Each question then applies its own subset and missing-value requirements. In the default group workflow, the wide table follows primary eligibility, including observations flagged for sensitivity analysis.

`analyzed.csv` records the members of each question. If all four questions use all 24 retained observations, the wide table has 24 rows and the member table has 96. For paired tests, follow `record` and `after_record` into the correct visits. Use `exclusions.csv` and `exclusions.json` to explain losses. Required `cleaned_table.csv` and `tables/cleaned.csv` copy the wide table. A required `tested.csv` copies the member table.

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

## Write a bound Markdown report

Use the language and questions in `task.md`. For a short `narrative` use flat `values.json` keys such as `{{primary_n}}` or `{{yield_mean}}`. The renderer rejects literal numbers, unknown tokens and malformed braces in this field.

For numbered sections, constants from the protocol, tables and images, set `"report_template":"report_template.md"` in the plan and place the nonempty UTF-8 file under scratch with LF line endings and no BOM. Alternatively `run --report-template FILE` normalizes the supplied UTF-8 Markdown and copies it into scratch as `report_template.md`. This template fits the example above when the arm label A and model SVG are available.

```md
## 1. 数据清洗（28 天龄期，α = 0.05）

| 指标 | 结果 |
|---|---:|
| 主分析样本量 | {{primary_n}} |
| A 组均值 | {{contrasts.tests.yield.groups_by_arm.A.mean}} |
| 秩相关 p 值 | {{trend_p}} |
| 模型 R² | {{values.model_r_squared:.4f}} |

![实测值和预测值](figures/model.svg)

跨源指标核对结果为 {{reconciliation.metrics_reconciled}}。
```

Prefer bound tokens for every empirical claim. Numeric text supplied by the author is prose and requires review. A fixed-point format that would erase a nonzero result falls back to `.6g`, so `0.0005` with `:.2f` remains `0.0005`. Unknown tokens, stray braces and references to absent local figures fail validation. Use published image paths relative to the report. The engine appends source evidence, cleaning counts, statistical results, assumptions, effects, SQL checks and the figure inventory. Editing the locked template or the generated report invalidates its verification.

## Read each figure

The first question supplies the primary analysis. Set `plot_test` to select the population of `response.svg`, `response.png`, `diagnostics.svg` and `diagnostics.png`. Multiple questions also receive `figures/<name>.svg` and `figures/<name>.png`, subject to publication permissions. The report embeds available figures with their method, sample size and key statistics. Verify its denominator against `contrasts.json`. A figure can legitimately contain fewer records than the primary analysis.

| Question | Reading the figure |
|---|---|
| Ungrouped description | Read the histogram and individual points against the mean, median and IQR. |
| Group comparison or grouped description | Points mark observations. Boxes span the first and third quartiles with a median line. Orange markers show means and available 95% t intervals. Open points identify sensitivity exclusions. |
| Pearson or Spearman | Read the trend on raw values for Pearson and average ranks for Spearman. Check the estimate, p value and calculation method. Spearman uses exact two-sided permutations for 3–9 valid nonconstant pairs. |
| OLS | Compare observed and predicted responses against the 1:1 line. Review R², adjusted R² and RMSE alongside residual order and the normal quantile plot. Red points exceed Cook's D of 4/n. Compare the refit before interpreting a slope. |
| Paired comparison | Each line joins the same unit at both visits. The right panel shows after-minus-before differences and the tested sample's mean change. Signed ranks exclude zero changes. |
| Binary response | Compare event counts and denominators with the event-rate bars and 95% Wilson score intervals. |
| Exploration | The upper triangle shows Pearson r and the lower triangle Spearman rho. The strip encodes the fraction of features present per record. The diagnostic panels center each record's feature count. Check pairwise sample sizes and adjusted p values in the tables. |

The SVG sources contain `observation-<record>`, `order-<record>` and `quantile-<record>` markers. PNG files carry 320 DPI resolution, the population size, record identifiers and the SHA-256 digest of `analyzed.csv`. Heatmaps also carry the full feature count. Missing optional rendering dependencies leave the SVGs available and a warning in the release. If the contract requires PNG, the release remains partial until those files can be produced.

An empty or absent `allowed_files` publishes all available evidence. For a restricted study, list individual paths or allow question charts with `figures/*.svg`, `figures/*.png` or `figures/model.*`. Include the main and diagnostic figures separately if needed. For a table-only contract, `["result.json","findings.md","cleaned_data.csv"]` suppresses image publication and generated image links.

## Recheck and reproduce a study

Run the independent checker against the original inputs, approved work directory and released files.

```sh
python3 -B "$KIT_HOME/engine/recheck_harvest.py" --source /input --scratch /app/work --publish /app/output
```

Review the five immutable stages in scratch. `01-intake` binds sources, `02-screening` binds the wide table, members and exclusions, `03-analysis` binds the estimates, `04-figure` binds chart contents and `05-report` binds the report, template and reconciliation evidence. The independent checker recomputes source membership, cleaned rows and statistics and checks the chart populations and table digests.

Retain the original inputs, delivered `reproduce.py` and this package. Run `python3 -B reproduce.py --kit-home KIT --source SOURCE --scratch NEW_WORK --publish NEW_OUTPUT` from the release directory. Use fresh replay folders so the comparison remains independent. Replay restores the approved plan and template before rebuilding. Keep the same software and font environment for byte-for-byte comparisons.

A lower p value after removing an extreme plot does not justify choosing the filtered analysis. Report any change of direction and retain both sets of identifiers. Check how many plots each contrast actually compared.

## Offline validation

```sh
python3 -B -m unittest discover -s tests -v
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B audit/gain_ablation_bench.py
```

The smoke script creates its own data, checks the result and removes temporary files. The probes print `TOOL PROBES: 6/6 passed` after all six checks succeed. Investigate failures before circulating trial evidence.

The last command records synthetic case results, wide-table checks, staged and one-command elapsed times, failures and guard ablations in `audit/gain_ablation_results.json`. The local comparison provides reproducible diagnostics and carries no platform score.

### Replaying a mapped result

When a run uses `--finalize-values`, the replay script includes the mapping supplied at build time. Later standalone changes to a receipt do not rewrite the locked scientific artifacts. Use `run` with the final mapping for a reproducible release. Keep the same libraries and fonts for byte-identical image output. A repeat run can retire unchanged files from its own earlier release when the plan narrows the allowlist. Unrelated or edited files outside the allowlist block publication.
