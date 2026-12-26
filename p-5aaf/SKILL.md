---
name: harvest-trace
description: Reconcile field observations and treatment rosters, run group, paired, binary and regression analyses, and trace figures and reported statistics to the exact plots included in each test.
---

# Audit a multi-step crop trial

Establish the unit of randomization. Repeated leaf readings within a plot can share a single treatment assignment.
Choose an outcome, physical unit, treatment direction and quality rule from the protocol.
Preserve plot numbers as text. Reconcile CSV and database mirrors before counting observations.
Keep an immutable source snapshot and use deterministic ordering for any SQL projection.

## Run the field workflow

Keep originals in `/input`, working evidence in `/app/work` and published files in `/app/output`.
Supply `case.json` with the original `case_id` and `output_contract`, plus `task.md` with the study brief.
Use three disjoint directories. For local paths add `--source`, `--scratch` and `--publish` after each verb.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review harvest_digest.md and sources.json. Edit /app/work/study_spec.json.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize --finalize-values /app/work/contract_values.json
```

Inspection writes `harvest_digest.md` and `harvest.starter.json` in scratch, including for an empty source.
Initialization creates the working plan. Build the evidence and verify it from the original materials.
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
## Join and screen the observations

- Set `observations` on the left and `roster` on the right. Use `join_key` for a shared parent key.
- Declare `cardinality` as `1:1`, `m:1` or `1:m`. Raw counts are checked before quality exclusions.
- For `m:1`, each observed child points to one roster parent. For `1:m`, measure the roster children.
- Give children a distinct `identity`. A shared key repeated on both sides would multiply records.
- Review unmatched keys on both sides, duplicate visits, failed quality flags and omitted outcomes.
- Use `derive` for ordered arithmetic, such as `{"yield_kg":"mass_g / 1000"}`. Missing inputs stay missing.
- Supply a single read-only SELECT or WITH query in `sql`. Use a closed database snapshot.
## Match each estimate to its population

- For wide pairs select `before` and `after` columns. For long pairs, add `time` and supply visit labels.
- Use `after_source` for a separate follow-up table. Match by object key regardless of row order.
- `paired_t` estimates the mean after-minus-before difference among complete pairs.
- Compare marginal visit means separately. A plot measured at one visit contributes to just that margin.
- `wilcoxon` omits zero differences from signed ranks. Its plot uses the nonzero pairs.
- `fisher` and `chi_square` use the stated `levels` and binary `event` and `non_event` labels.
- Review risk difference and odds ratio orientation. Sparse counts may preclude an estimate.
- `ols` uses complete cases for the named `predictors` and outcome.
- Choose `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova` or `kruskal` for independent groups.
- With no explicit tests, examine both the primary comparison and the within-group tail sensitivity.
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
Use `required_files` for mandatory outputs. Provide the extra contract values in `responses` or at finalization.
Read `result.json` in the output directory, or in scratch when a whitelist excludes the receipt.
Check `contract_valid` and resolve `output_contract_check.needs_agent_mapping` against the study records.
Confirm `status` is `completed` and compare `sources`, `artifacts`, `change_record` and `uncertainty`.

| Finding | Action |
|---|---|
| Many-to-many linkage or conflicting mirrors | Reconcile the key and choose the actual measurement side. |
| Optional figure dependency absent | Read the warning and review the remaining tables. Required figures still need rendering. |
| Changed p value, membership or interval | Recover the original ledger and repeat independent verification. |

Budget 64 rounds / 900 seconds. Reserve time for independent verification and final contract review.
See [methods](specs/methods.md), [contract examples](specs/contracts.md) and [local setup](MANUAL.md).
