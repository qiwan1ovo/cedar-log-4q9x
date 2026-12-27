---
name: harvest-trace
description: Run multi-step scientific analyses of CSV, TSV and SQLite data. Clean and join observations, compare groups and pairs, fit regressions, explore correlations, reconcile SQL summaries and deliver figures and reproducible reports with record-level provenance rooted in crop-trial audits.
---

# Harvest Trace · Multi-step scientific analysis

Harvest Trace grew out of crop-trial audits. Use it for materials, chemistry, plant measurements and other research tables as well as field trials. A result links back to the source records, cleaning decisions, statistical method and figures for that question.

## Quick start in two steps

Put the original tables, `task.md` and `case.json` with its `case_id` and `output_contract` in `/input`. Keep scratch evidence in `/app/work` and published files in `/app/output`. Each command accepts `--source/--input`, `--scratch/--work` and `--publish/--output` for disjoint local roots.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
# Review harvest_digest.md and save the approved plan as /app/work/study_spec.json.
python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json
```

1. **Inspect.** Compare `harvest.starter.json` with the protocol. Check source types, missing codes, duplicate records, leading zeros, measurement units, group order and quality flags. An empty inventory produces an empty starter. Preserve business IDs as text. Confirm the independent unit, especially when several leaves share one randomized plot.
2. **Run.** The engine freezes `sources.json` if needed, checks the snapshot, locks the plan and runs `build`, `verify` and `finalize`. Add `--report-template /app/work/report_template.md` for a custom report and `--finalize-values /app/work/contract_values.json` for extra contract answers. Both flags are optional.

Read the single JSON object on stdout. Check `status`, `contract_valid`, `metrics_reconciled`, `N`, `cleaned_rows` and the `cleaned_columns` list. Each named entry in `tests` gives `method`, `n`, `p` and `figure`. Review `needs_agent_mapping`, `missing_files`, `artifacts`, `warnings` and `issues`. Required SQL discrepancies and incomplete contracts return nonzero with the available evidence preserved.

### Five commands for staged review

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review sources.json and edit /app/work/study_spec.json before building.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize
```

Add `--finalize-values FILE` to `finalize` when additional answers are due. Use a JSON object with the requested types. Preserve the plan, sources and five immutable checkpoints for independent review.

## Working plan

This rice trial uses one row per plot and two SPAD visits. Only records marked pass qualify.
The paired mean and signed-rank plot can legitimately use different numbers of plots.

```json
{
  "observations": {"file": "rice.csv", "table": null},
  "roster": null,
  "identity": "plot_id",
  "arm": "treatment",
  "reading": "SPAD",
  "unit": "SPAD",
  "quality": "qc",
  "pass_values": ["pass"],
  "fence": 1.5,
  "tests": [
    {"method": "paired_t", "before": "baseline", "after": "SPAD"},
    {"method": "wilcoxon", "before": "baseline", "after": "SPAD"}
  ],
  "plot_test": "wilcoxon",
  "narrative": "The paired analysis includes {{primary_n}} plots.",
  "responses": {}
}
```

## Independent observations without business keys

Use a null identity only when each row is a distinct observation. The engine preserves equal rows and assigns stable identifiers in the original data order. A CSV with a header starts at physical record 2 and experimental unit `row:1`. Confirm that repeated readings are independent before interpreting a test. A roster, separate follow-up or long visit table requires a real key.

In this field example `yield_g` and `rain_mm` each use all their available measurements. The regression additionally requires `density`. The first question supplies the headline count. The rank plot can use a smaller population.

```json
{
  "observations": {"file": "field.csv"},
  "identity": null,
  "roster": null,
  "reading": null,
  "cleaning_steps": [
    {"action": "filter", "column": "density", "op": ">", "value": 0},
    {"action": "bin", "column": "density", "thresholds": [100, 200],
     "labels": ["low", "middle", "high"], "output": "density_band"}
  ],
  "tests": [
    {"name": "grain", "method": "describe", "reading": "yield_g", "arm": "treatment"},
    {"name": "rain", "method": "describe", "reading": "rain_mm"},
    {"name": "rank", "method": "spearman", "x": "rain_mm", "y": "yield_g"},
    {"name": "linear", "method": "pearson", "x": "density", "y": "yield_g"},
    {"name": "fit", "method": "ols", "reading": "yield_g", "predictors": ["rain_mm", "density"]},
    {"name": "scan", "method": "exploratory"}
  ],
  "plot_test": "rank",
  "narrative": "Grain mean {{grain_mean}}. Model fit {{fit_r_squared}} and RMSE {{fit_rmse}}.",
  "reconcile_checks": [
    {"file": "station.sqlite", "sql": "SELECT AVG(yield_g) AS m FROM field WHERE density > 0",
     "metrics": {"m": "values.grain_mean"}},
    {"file": "station.sqlite", "sql": "SELECT treatment, AVG(yield_g) AS m FROM field WHERE density > 0 GROUP BY treatment",
     "group_column": "treatment", "metrics": {"m": "contrasts.tests.grain.groups_by_arm.{group}.mean"},
     "required": true}
  ]
}
```

Match the SQL rows to the same experimental units, quality rules and units. The example assumes numeric SQL values and genuine NULLs. Omit the checks when there is no independent snapshot. A mandatory discrepancy preserves statistics with `partial` status. A check explicitly marked `"required": false` records an advisory warning.

## Join and screen the observations

- Set `observations` on the left and `roster` on the right. Use `join_key` for a shared parent key.
- Declare `cardinality` as `1:1`, `m:1` or `1:m`. Raw counts are checked before quality exclusions.
- For `m:1`, each observed child points to one roster parent. For `1:m`, measure the roster children.
- Give children a distinct `identity`. A shared key repeated on both sides would multiply records.
- Review unmatched keys on both sides, duplicate visits, failed quality flags and omitted outcomes.
- Use `derive` for ordered arithmetic, such as `{"yield_kg":"mass_g / 1000"}`. Missing inputs stay missing.
- Supply a single read-only SELECT or WITH query in `sql`. Use a closed database snapshot.
- Apply `cleaning_steps` after derivation. Review every rule, changed cell, removed record and distribution in `cleaning_ledger`. Use explicit `deduplicate`, `impute` and `winsorize` only with protocol support. A test-specific `where` leaves other endpoints untouched.

## Match each estimate to its population

- Read `source_columns`, `original_n`, `n`, `primary_statistic_label`, `primary_p_value` and `contrast_direction` together. Check each `not_estimable` warning.
- Use exact two-sided rank permutations for 3–9 nonconstant Spearman pairs, including ties. From ten pairs the engine uses the asymptotic t reference. Fisher-z intervals need at least four pairs.
- Inspect all pairwise denominators and Holm and BH adjustments in an exploratory scan. Confirm that numeric codes represent quantities.
- In OLS the first predictor supplies the headline slope test. Check the model F test, VIF, HC3, Cook distances, sensitivity refit, RESET and residuals before interpreting that slope.

- For wide pairs select `before` and `after` columns. For long pairs, add `time` and supply visit labels.
- Use `after_source` for a separate follow-up table. Match by object key regardless of row order.
- `paired_t` estimates the mean after-minus-before difference among complete pairs.
- Compare marginal visit means separately. A plot measured at one visit contributes to just that margin.
- `wilcoxon` omits zero differences from signed ranks. Its plot uses the nonzero pairs.
- `categorical` shows event rates with Wilson intervals by group. Choose a prespecified binary test for inference.
- `fisher` and `chi_square` use the stated `levels` and binary `event` and `non_event` labels.
- Review risk difference and odds ratio orientation. Sparse counts may preclude an estimate.
- `ols` uses complete cases for the named `predictors` and outcome.
- Choose `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova` or `kruskal` for independent groups.
- With an arm and no explicit method or tests, examine both the primary comparison and the within-group tail sensitivity.
- Name repeated methods individually. The first test supplies the headline N. Choose `plot_test` for the main response and diagnostic panels.

## Trace a reported claim

Start with `cleaned_data.csv`. It retains one row per eligible source observation, business fields, joined columns, derived values, imputation flags and bins. Without a key, use the stable `source_record` column or its collision-safe variant. For explicit questions, a test-specific subset or missing predictor affects that question alone. In default group comparisons, the wide table follows the primary population.

Compare `analyzed.csv`, `members.json` and the exclusions with `reconciliation.json`. A record can appear in several questions in `analyzed.csv`. Check intervals, direction and uncertainty in `contrasts.json`. The verifier independently reconstructs the cleaned rows, tested members, statistics and figure populations from the sources.

For multiple tests, inspect `figures/<name>.svg` and the 320 DPI PNG for each question. `response.svg`, `response.png` and the two `diagnostics` figures follow `plot_test`. The report embeds available plots with captions. With no rendering libraries the vector figures remain available.

## Write the report in the language of task.md

Use only flat `{{metric_key}}` tokens from `values.json` in `narrative`. Unbound digits, unknown names and stray braces fail validation. For numbered sections, study-design constants and tables, set `"report_template": "report_template.md"` relative to scratch or pass `--report-template FILE` to `run`. Save the locked Markdown as UTF-8 with LF line endings and no BOM. Put each measured claim in a token. For the field example above, a template can include the following passage when treatment A and the requested SVG exist.

```md
## 1. 数据清洗与回归（28 天，α = 0.05）

主分析纳入 {{primary_n}} 条观测。A 组均值为 {{contrasts.tests.grain.groups_by_arm.A.mean}}。
回归 R² 为 {{values.fit_r_squared:.4f}}，秩相关 p 值为 {{rank_p}}。
跨源指标是否一致为 {{reconciliation.metrics_reconciled}}。

![回归实测值与预测值](figures/fit.svg)
```

A fixed-point format that would erase a nonzero value falls back to six significant digits. Reference generated images relative to the report. The engine appends the source, cleaning, statistical, reconciliation and figure evidence. It binds the template to `05-report` and restores it during `reproduce.py` replay. Source names, headings and units guide neutral or agronomic wording.

## Review the release

A missing or empty `allowed_files` keeps the full evidence set. A nonempty list limits publication.
Use `required_files` for mandatory outputs. Required aliases bind automatically. `tables/cleaned.csv` copies the wide `cleaned` table. `tested.csv` copies the `analyzed` members. Use `figures/*.svg`, `figures/*.png` or `figures/fit.*` in `allowed_files` to permit question figures. List any main response and diagnostic files separately. Each copy receives its own SHA-256 entry. Verify `metrics_reconciled` before relying on a claim. Provide the extra contract values in `responses` or at finalization.
Read `result.json` in the output directory, or in scratch when a whitelist excludes the receipt.
Check `contract_valid` and resolve `output_contract_check.needs_agent_mapping` against the study records.
Confirm `status` is `completed` and compare `sources`, `artifacts`, `change_record` and `uncertainty`.

| Finding | Action |
|---|---|
| Many-to-many linkage or conflicting mirrors | Reconcile the key and choose the actual measurement side. |
| Optional figure dependency absent | Review the native SVGs. A required PNG keeps the edition partial until a renderer is available. |
| Changed p value, membership or interval | Recover the original ledger and repeat independent verification. |

See [methods](specs/methods.md), [contract examples](specs/contracts.md) and [local setup](MANUAL.md).
