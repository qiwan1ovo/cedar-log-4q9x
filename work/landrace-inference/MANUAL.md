# Field-trial operator manual

## Installation and layout

Use Python 3.9 or newer with NumPy and SciPy. Install dependencies from your approved environment before taking the package offline. JSON Schema support is optional. The smoke example also uses Pillow to inspect a temporary wheat illustration.

| Location | Purpose |
|---|---|
| `engine/landrace_inference.py` | Mounted entry point and detailed estimand workflow |
| `engine/trial_tools.py` | Multi-question analysis, charts, screening and rechecks |
| `engine/analysis_inputs.py` | Read-only queries and constrained derived columns |
| `engine/recheck_trials.py`, `engine/trial_checks.py` | Independent source reads, statistical checks and publication comparisons |
| `engine/trial_report.py` | Domain-neutral summary, diagnostics, sensitivity contrasts and interpretation |
| `engine/trial_charts.py` | Deterministic diagnostic figures (Matplotlib with SVG fallback) and chart rationales |
| `engine/delivery.py` | Contract binding, provenance, atomic publication and CLI dispatch |
| `schemas/estimand-lock.schema.json` | Schema for the detailed estimand specification |
| `audit/`, `fixtures/` and `tests/` | Six probes, temporary example and independent tests |

The default roots are `/input`, `/app/work` and `/app/output`. Override all three consistently with `--source`, `--scratch` and `--publish` after the verb. Choose disjoint real directories. Keep original sources and their names unchanged through verification.

## Multi-question trial

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/landrace_inference.py" inspect
# Confirm trial.starter.json and save the approved version as trial.plan.json.
python3 -B "$KIT_HOME/engine/landrace_inference.py" build --plan /app/work/trial.plan.json
python3 -B "$KIT_HOME/engine/landrace_inference.py" verify --plan /app/work/trial.plan.json
```

Read `trial_digest.md` and `trial_inventory.json` first. Inspection writes a starter without touching the field table or publication. For repeated work, keep the approved plan separate from the generated starter.

Build includes the raw-data and publication checks. Repeat them with `verify --plan`. Rerun build after editing the plan. Only if `needs_agent_mapping` lists unanswered fields, save computed answers in a JSON object and run `finalize --plan /app/work/trial.plan.json --finalize-values /app/work/contract_values.json`. Finalization checks the saved analysis before applying the overlay.

For explicit hypothesis generation, use `screen --plan` with a separate working and output directory. Screening selects supported comparisons and associations. Inspect the exploratory notices before describing a result in a breeding report.

### Read and review a question

Each question may select a CSV or TSV with `"source":"early.csv"` or a SQLite snapshot with `"feed":{"file":"station.sqlite","table":"leaves"}`. When only `table` or `sql` is supplied, it selects a projection from the inherited file. A query must be a single read-only SELECT or WITH statement over ordinary tables or read-only views (including safe aggregate, window, conditional and math functions such as `IIF`, `GROUP_CONCAT` and `SQRT`). Per-question declarative `"where"` filters accept either `{"col": value}` (lists match `in`) or `[{"column": col, "op": ">=", "value": v}]` with `==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `not_in`. Include an ORDER BY that uniquely orders records when row numbers matter. Multiple sources share one publication. The combined CSV files retain the source and original record number. Record numbers are local to each source.

Plans may include optional `"title"`, `"study_context"`, `"conclusions"` and per-question `"question_text"` / `"narrative"` strings so the domain-neutral report directly addresses task prompts while staying under independent verification. Common contract filenames (`analysis_report.md`, `cleaned_data.csv`, `quality_report.json`, `diagnostic_plot.png`, `run_analysis.py`, etc.) bind automatically, or can be mapped via `"file_bindings"`. Unbound custom required files produce an honest `partial` receipt (exit code 1) with actionable stdout guidance rather than aborting with zero output; write the missing file and run `finalize`. Full row-level arrays live in `analysis_evidence.json`, keeping `result.json` compact for rapid inspection.

For numeric columns, either use `"column_roles":{"age_days":"numeric"}` with `"units":{"age_days":"days"}` or declare `{"role":"numeric","unit":"days"}`. A question's `unit` refers to its response. A dictionary can identify a companion column with `"unit_column":{"yield":"yield_scale"}`. Literal `unit`, `units`, field-specific unit columns, recognized suffixes and bracketed units are checked before pooling. Transfer units and thresholds stated in field notes to the plan. A percentage in a confidence level gives no measurement unit. Missing units display as `unit unspecified`. Resolve mixed scales against the dictionary before a new analysis.

Independent contrasts take the first level minus the second. For wide paired data use `subject`, `before` and `after`. Long records require `subject`, `time`, `outcome` and `levels` in chronological order. A plot with ambiguous or incomplete visits cannot enter the main paired comparison. The reported change is **after minus before**. The complete-pair count `n` includes zeros in the mean, median, t interval, descriptives, Shapiro–Wilk and member list. Wilcoxon uses `nonzero_n` only for signed ranks. If every difference is zero the signed-rank test is undefined. 配对差衡量样本内变化，不能替代独立处理组间差。

Inspect the raw and derived quality counts separately. No imputation occurs. Tukey 1.5×IQR and absolute modified Z above 3.5 flag records for a separate refit. A repeated ID can indicate a visit. Only a copy of an entire source row qualifies for duplicate sensitivity under `keep`. Equal readings on distinct plots stay in the analysis. Compare the main and reduced denominators, signs, effect magnitudes and uncertainty. A failed refit retains its reason.

`practical_threshold` is an optional nonnegative magnitude in the scale of the reported point estimate, set per question or as a common default. For regression the summary uses the first named predictor's slope. A confidence interval describes uncertainty in a population parameter. It gives no range for individual plants. Review the agronomic threshold independently of the p value.

A multi-question build can complete with individual results marked `unavailable`. Inspect their reasons and support before release. Invalid roles, missing subject keys, unsafe paths and nonexistent sources stop the build. If every question is inestimable, no inferential edition is published. A single `primary_question` or question-level `primary: true` fixes all single-figure and caption aliases. Otherwise the first usable question supplies them.

### Audit the publication

Run `verify --plan` or `audit-only --plan` with the reviewed data, scratch and publication roots. A separate entry point is `python3 -B engine/recheck_trials.py --plan /app/work/trial.plan.json`. Use the same three root overrides. Check errors for a filename, question, field and interval index. The checker respects a restricted publication contract and the private delivery record. The report rounds numbers for display. JSON and CSV retain the calculated precision.

## Prespecified estimands

Run init with a populated case, then edit `stat_spec.json`. Confirm each column role and each question's primary method, units, level order and estimand. Run build, verify and finalize without `--plan`. The pre-inference record fixes these choices. For a revised question, preserve the old evidence and create a new review directory.

The two workflows encode paired direction differently. The multi-question plan computes after minus before. The detailed plan subtracts the second listed level from the first. State the order in the interpretation.

## Handoff and exit codes

| Code | Read next |
|---|---|
| 0 | Check the current verb's files and the final receipt before releasing |
| 1 | Check evidence drift, unresolved mappings, exclusions or missing outputs |
| 2 | Check argument spelling, input structure, plan roles and model requirements |

A successful inspection has no inferential meaning. A final edition needs `completed`, `contract_valid` true and an empty mapping list. Recover missing answers from original records and rerun the final step in the same publication directory.

For an explicit plan with unrestricted outputs, keep `reproduce.py` next to `trial_plan.json`. Run the replay with `--kit-home`, `--source`, `--scratch` and `--publish` in fresh directories. Compare member keys, raw estimates and hashes before using the new edition. Supply any separately approved contract values through the main entry point.
