---
name: landrace-inference
description: Inspect field-trial observations, assign crop and treatment roles, estimate group, paired, categorical and regression effects, and independently audit the reported evidence.
---

# Landrace inference for crop trials

Identify the randomized unit before modeling. A dozen leaves from one plot share a treatment assignment.
Keep plot identifiers as text. Record the crop, growth stage, response unit and contrast direction in the study brief.
Use Python 3.9 or later with NumPy and SciPy. Inputs live in `/input`, scratch files in `/app/work` and releases in `/app/output`.
Keep the three roots disjoint. Supply `case.json` with its original case identifier and output contract.
Read `task.md`, the data dictionary and the field protocol before setting the roles or testing a hypothesis.

## Inspect and build

Inspection writes an inventory and a starter to scratch, even with an empty input directory.
Choose the source, columns and comparison from the field protocol. Save your reviewed plan separately.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/landrace_inference.py" inspect
# Read /app/work/trial_digest.md and edit a copy of trial.starter.json as /app/work/trial.plan.json.
python3 -B "$KIT_HOME/engine/landrace_inference.py" build --plan /app/work/trial.plan.json
```

Build reopens the raw data, checks the estimates and verifies the saved artifacts. A reviewed plan can also use `run --plan`.
Check `result.json` for `status: "completed"`, `contract_valid: true` and the expected filenames.
Use `verify --plan /app/work/trial.plan.json` for an independent repeat check. After editing the trial plan, rerun build in place.
Only if `output_contract_check.needs_agent_mapping` lists fields, compute those values and save a JSON object,
then run `finalize --plan /app/work/trial.plan.json --finalize-values /app/work/contract_values.json`.
Override the three roots with `--source/--input`, `--scratch/--work` and `--publish/--output` after each verb.
For prespecified estimands, use `init` in separate scratch space, review `stat_spec.json`, then `build` and `verify` without a plan flag.

## Minimal trial plan

This wheat example compares irrigated and rainfed plots. Each row contains one plot's flag-leaf SPAD reading.
The group order makes the contrast irrigated minus rainfed. Replace the column names and units with the field protocol.

```json
{
  "feed": {"file": "wheat.csv", "table": null},
  "column_roles": {
    "plot_id": "identifier",
    "arm": "factor",
    "SPAD": "numeric"
  },
  "duplicates": "keep",
  "derive": {},
  "questions": [
    {"name":"leaf","method":"welch_t","group":"arm","outcome":"SPAD","levels":["irrigated","rainfed"]}
  ],
  "responses": {}
}
```

## Choose a question and an estimand

- `source`, `file` and `data` also identify the feed. Use `table` for SQLite. Multiple candidates appear in `available_feeds`.
- `y` identifies the outcome. Use `x` for a predictor or treatment group, and `group` or `split` for a grouping variable.
- Contracts may request `estimates` or `results` as objects or file paths, plus `summary_json`, `report_md` and `figure_svg`.
- Figure and caption aliases refer to the first question. PNG and PDF conversion requires PyMuPDF.
- Use `analyze --plan` for a batch of uniquely named questions. Their denominators are independent.
- `describe` summarizes the outcome, optionally by group. `auto` chooses an eligible comparison by data support.
- `screen` explicitly marks exploratory work and scans up to 24 eligible group contrasts and rank associations.
- `student_t` uses a common variance. `welch_t` estimates separate variances. `mann_whitney` compares ranks.
- `anova`, `welch_anova` and `kruskal` compare two or more arms. Review group counts before interpreting p values.
- Group post hoc comparisons report a separate Holm family per question. Rank methods use rank comparisons.
- `paired_t` and `wilcoxon` require a subject key and before and after columns, or time and two visit labels.
- Pair changes are after minus before. Duplicate visits are ambiguous. Signed ranks exclude zero differences.
- `pearson` and `spearman` require predictor and outcome. Review Fisher-z intervals and the joint Holm adjustment.
- `chi_square` accepts an r-by-c table of group and outcome labels and reports Cramér's V and sparse expected counts.
- `fisher` uses two groups and two outcomes. Specify event explicitly to fix the risk and odds directions.
- `ols` accepts predictors as a list. Review HC3 errors, Cook's D above 4/N, the influence refit and RESET-2.
- The 13 inferential methods, describe and auto may share one plan. Exploratory results need independent validation.

## Source rules and evidence

Use CSV, TSV or a closed SQLite snapshot. Choose the table or give one read-only SELECT or WITH in `sql`.
Metadata PRAGMAs allow table and index structure, foreign keys, table and database lists, and query-only state.
Use `derive` for arithmetic, such as `{"dry_kg":"fresh_kg * (1 - moisture_pct / 100)"}`.
Missing operands and invalid expressions have distinct handling. Domain errors yield blanks. Unsupported syntax fails validation.
Choose `drop_exact` only when the protocol identifies copied rows. A repeated identifier can also denote repeated visits.
Two to six distinct integers merit a role review. Confirm low-cardinality measurements explicitly in `column_roles`.
Inspect `raw_snapshot.csv` and `cleaned.csv`. Missing numeric values remain empty and measured zeroes remain zeroes.
`row_quality.csv` identifies missing values, duplicates, mismatches and outliers using Tukey fences and modified Z scores.
`descriptives.csv` and `posthoc.csv` carry the summaries and pairwise comparisons used in the report.
`assumptions.json` records diagnostics. `analysis_evidence.json` includes roles, exclusions, estimates and figure hashes.
Inspect each question's SVG under `figures/`, the Markdown interpretation, replay script and approved plan.
Use `audit-only` to reopen raw observations and compare memberships, effects, saved figures and the prior analysis seal.

## Review and release

| Observation | Action |
|---|---|
| Low-cardinality integer, sparse cell or influence alert | Review warnings, retain the evidence and verify the plan |
| Missing required response | Calculate the value from reviewed data and finalize with the mapped JSON object |
| Source or publication drift | Reconcile against the original evidence and rebuild in a fresh workspace |
| Contract conflict or invalid model | Correct the mapping or model, rerun verification and inspect the receipt |

An absent or empty allowed_files list keeps all evidence. A nonempty list restricts published files.
Review `result.json` for the original case ID, sources, artifacts, uncertainty and change record.
Confirm `contract_valid` and an empty `output_contract_check.needs_agent_mapping` before release.
Within 64 rounds and 900 seconds, reserve time for the raw-data audit, figure review and final contract check.
