---
name: landrace-inference
description: Profile CSV, TSV and read-only SQLite research datasets, verify variable roles and units, run group, paired, categorical, correlation and HC3 OLS analyses with diagnostic figures, and independently audit all published outputs.
---

# Landrace Inference — General Scientific Statistical Analysis

Originally built for replicated agronomic trials and generalized for any scientific tabular or SQLite dataset. Always ground titles, units, labels and conclusions strictly in `/input/case.json`, `/input/task.md`, data dictionaries and raw source files; never inject unrelated domain labels. Keep source (`/input`), scratch (`/app/work`) and publish (`/app/output`) directories disjoint. Requires Python 3.9+, NumPy, SciPy (Matplotlib optional for diagnostic figures).

## Standard Workflow

Follow `inspect → edit trial.plan.json → build --plan → [finalize --plan] → verify --plan`. Each command prints a compact operational summary to stdout.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
ENGINE="$KIT_HOME/engine/landrace_inference.py"
PLAN=/app/work/trial.plan.json
python3 -B "$ENGINE" inspect
# Read /app/work/trial_digest.md, copy trial.starter.json to trial.plan.json, edit and save.
python3 -B "$ENGINE" build --plan "$PLAN"
python3 -B "$ENGINE" verify --plan "$PLAN"
```

Override defaults consistently after the verb with `--source/--input`, `--scratch/--work`, `--publish/--output`.
If `build` exits with code `1`, read the printed `missing_fields`, `invalid_fields` or `missing_files` summary: write any custom required files to `/app/output` and/or save computed JSON answers to `/app/work/contract_values.json`, then run:

```sh
python3 -B "$ENGINE" finalize --plan "$PLAN" --finalize-values /app/work/contract_values.json
python3 -B "$ENGINE" verify --plan "$PLAN"
```

## Pre-Execution 6-Point Checklist

1. **Read actual inputs first**: inspect `case.json` (`case_id`, `output_contract`), `task.md`, data dictionaries and every CSV/TSV/SQLite table or view (`inspect` auto-selects the primary numeric data table over metadata dictionaries).
2. **Verify roles & physical units**: explicitly set `factor` vs `numeric` in `column_roles` for 2–6 distinct integers (e.g., coded classes vs numeric `age_days`). Never guess units from prose like “95% CI”; unknown units stay `unit unspecified`. Mixed units (e.g. `mg/kg` + `ug/kg`) block pooling on the affected question.
3. **Bind every question accurately**: declare one entry per question in `task.md` with its `source`/`table`/`sql`, optional `where` subset filter, contrast order (`levels[0] minus levels[1]`; paired `after minus before`) and `primary_question`.
4. **Mount task context cleanly**: set optional `title`, `study_context`, `conclusions` and per-question `question_text`/`narrative` inside `trial.plan.json` so the generated report directly answers the task while remaining verifiable.
5. **Audit sensitivity, diagnostics & limits**: inspect raw vs derived quality counts, assumption tests (Shapiro–Wilk, Levene, RESET-2, sparse cells), outlier/duplicate sensitivity (OLS uses Cook's D > 4/N `refit` plus outcome outlier sensitivity) and `practical_threshold`. Partial data limitations mark only affected questions `unavailable` while delivering all estimable questions.
6. **Verify final delivery**: confirm `result.json` is compact and reports original `case_id`, `status="completed"`, `contract_valid=true`, `needs_agent_mapping=[]`, and passes `verify --plan` across report, evidence JSON and receipt.

## Example Plan (`trial.plan.json`)

```json
{
  "title": "Dataset statistical analysis report",
  "study_context": "Independent observations summarized from the provided source table.",
  "feed": {"file": "measurements.csv"},
  "column_roles": {
    "sample_id": "identifier",
    "group": "factor",
    "age_days": {"role": "numeric", "unit": "day"},
    "response": {"role": "numeric", "unit": "MPa"}
  },
  "duplicates": "keep",
  "derive": {},
  "primary_question": "G1",
  "questions": [
    {"name":"G1","method":"welch_t","group":"group","outcome":"response","levels":["treated","control"],"where":{"age_days":28}},
    {"name":"P1","method":"paired_t","subject":"sample_id","before":"baseline","after":"response"}
  ],
  "conclusions": ["Summarize each prespecified question with estimate, 95% CI, effect size and caveats."],
  "file_bindings": {},
  "responses": {}
}
```

## Capabilities, Methods & Contracts

- **Sources & filtering**: CSV, TSV, closed SQLite tables and read-only SQLite `VIEW`s; single read-only `SELECT`/`WITH` (with safe aggregate/window/math/date functions including `IIF`, `GROUP_CONCAT`, `SQRT`, `POW`, `LOG`) or metadata `PRAGMA`s. Per-question `where` accepts `{"col": val}` or `[{"column": col, "op": ">=", "value": v}]` (`==`, `!=`, `>`, `>=`, `<`, `<=`, `in`, `not_in`).
- **Methods & aliases**: `welch_t` (`t_test`), `student_t`, `mann_whitney` (`mann_whitney_u`), `anova` (`oneway_anova`), `welch_anova`, `kruskal` (`kruskal_wallis`), `paired_t`, `wilcoxon`, `pearson`, `spearman`, `chi_square` (`chi2`), `fisher` (`fisher_exact`), `ols` (`linear_regression`), `describe`, `auto`, and `screen`.
- **Denominators & multiplicity**: `duplicates="keep"` preserves identical-value independent IDs; Wilcoxon keeps all complete pairs in `n`, mean/median difference and CI while computing signed ranks on `nonzero_n` nonzero differences. Post-hoc comparisons use per-question Holm; prespecified correlations share one Holm family; exploratory `auto`/`screen` (up to 24 tests) share one exploratory Holm family and are clearly flagged as exploratory.
- **Visualizations & artifacts**: deterministic per-question figures (`boxplot_jitter_ci`, `paired_slope_and_diff`, `scatter_trend`, `ols_residuals_and_cooks`, `stacked_contingency`) with documented chart rationale; SVG by default and native PNG/PDF via Matplotlib when requested. Full row-level arrays live in `analysis_evidence.json`; `result.json` stays compact for fast inspection.
- **Contract flexibility**: common required filenames (`analysis_report.md`, `cleaned_data.csv`, `quality_report.json`, `diagnostic_plot.png`, `run_analysis.py`, etc.) auto-bind safely; use `file_bindings` for custom mappings or write custom files to `/app/output` and run `finalize`.
- **Exit codes & legacy path**: `0` = verified & contract-valid; `1` = drift or incomplete contract (follow stdout `finalize` instructions); `2` = invalid CLI/plan/role/path. Legacy `init` + `stat_spec.json` remains supported in separate scratch space (note its paired order is `levels[0] minus levels[1]`). See [MANUAL.md](MANUAL.md), [specs/methods.md](specs/methods.md), [specs/contracts.md](specs/contracts.md).
