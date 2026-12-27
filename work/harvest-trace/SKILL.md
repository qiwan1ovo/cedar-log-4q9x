---
name: harvest-trace
description: Audit agronomic CSV, TSV and SQLite observations, clean and reconcile plot records, run descriptive, group, paired, binary, correlation, exploratory and OLS analyses, and replay the evidence for each claim.
---

# Audit a multi-step crop trial

Establish the unit of randomization. Repeated leaf readings within a plot can share a single treatment assignment.
Choose an outcome, physical unit, treatment direction and quality rule from the protocol.
Preserve plot numbers as text. Reconcile CSV and database mirrors before counting observations.
Keep an immutable source snapshot and use deterministic ordering for any SQL projection.

## Run the field workflow

Keep originals in `/input`, working evidence in `/app/work` and published files in `/app/output`.
Supply `case.json` with the original `case_id` and `output_contract`, plus `task.md` with the study brief.
Use disjoint roots. Each verb accepts `--source/--input`, `--scratch/--work` and `--publish/--output`.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review harvest_digest.md and sources.json. Edit /app/work/study_spec.json.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize --finalize-values /app/work/contract_values.json
```

Inspection writes `harvest_digest.md` and `harvest.starter.json` in scratch, including for an empty source.
The digest lists all readable tables, types, candidate units, missing and unique values, leading zeros and duplicate rows. An empty inventory produces an empty object. Compare the suggested fields with the protocol before approving a plan. Check treatment and QC columns, accepted QC codes and the default 1.5 IQR fence.
Use a JSON object for extra computed answers. Omit `--finalize-values` when all answers are present.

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
## Independent plots without business keys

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
- `fisher` and `chi_square` use the stated `levels` and binary `event` and `non_event` labels.
- Review risk difference and odds ratio orientation. Sparse counts may preclude an estimate.
- `ols` uses complete cases for the named `predictors` and outcome.
- Choose `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova` or `kruskal` for independent groups.
- With an arm and no explicit method or tests, examine both the primary comparison and the within-group tail sensitivity.
- Name repeated methods individually. The first test supplies the headline N. Choose `plot_test` for graphics.
## Trace a reported claim

Check `members.json`, `analyzed.csv` and the CSV and JSON exclusions against `reconciliation.json`.
Review `contrasts.json` for intervals, group totals and effect direction.
Use `{{metric_key}}` in `narrative`. Supply each number from `values.json` and inspect `findings.md`.
Open `response.svg` and `response.png` alongside `diagnostics.svg` and `diagnostics.png`.
Check residual order and normal quantiles against the selected analysis population.
The verifier recomputes membership, test probabilities, interval half-widths and denominators from raw data.
Preserve the approved study plan and `reproduce.py` alongside the report.
## Review the release

A missing or empty `allowed_files` keeps the full evidence set. A nonempty list limits publication.
Use `required_files` for mandatory outputs. Recognized aliases such as `report.md`, `tables/cleaned.csv`, `metrics.json` and `figures/comparison.svg` bind automatically. Each copy receives its own SHA-256 entry. Verify `metrics_reconciled` before relying on a claim. Provide the extra contract values in `responses` or at finalization.
Read `result.json` in the output directory, or in scratch when a whitelist excludes the receipt.
Check `contract_valid` and resolve `output_contract_check.needs_agent_mapping` against the study records.
Confirm `status` is `completed` and compare `sources`, `artifacts`, `change_record` and `uncertainty`.

| Finding | Action |
|---|---|
| Many-to-many linkage or conflicting mirrors | Reconcile the key and choose the actual measurement side. |
| Optional figure dependency absent | Review the native SVGs. A required PNG keeps the edition partial until a renderer is available. |
| Changed p value, membership or interval | Recover the original ledger and repeat independent verification. |

See [methods](specs/methods.md), [contract examples](specs/contracts.md) and [local setup](MANUAL.md).
