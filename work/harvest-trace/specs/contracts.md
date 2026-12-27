# Linking scientific evidence to a publication contract

## Inspect and run

Use `inspect` to review the inputs. Save the reviewed proposal as `/app/work/study_spec.json`, then use `run` to validate the snapshot and publish the edition.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json
```

Add `--report-template FILE` for custom Markdown or `--finalize-values FILE` for extra typed answers. `run` calls `init` when needed and performs `build`, `verify` and `finalize`. The same five separate commands remain available for review between stages. A successful `run` embeds the approved plan, template and any supplied contract values in `reproduce.py` when that script is released. Check that these materials may be shared with the intended audience. Replay checks the source snapshot, checkpoint chain and published artifact hashes in a fresh directory. A nonzero exit calls for checking the summary before releasing any disputed claim.

## Agree on the experimental unit

Place the study brief in `task.md` with `case.json` and the original tables in the source directory. Run `inspect` to inventory every CSV, TSV and ordinary SQLite table. Review the candidate types, units, missing counts, leading zeros and duplicate rows in `harvest_digest.md`. An empty inventory yields an empty `harvest.starter.json`. The starter uses real headers and needs review against the protocol. For staged review, run `init` and check the frozen sources in `sources.json` alongside `study_spec.json`.

For a single table with no plot identifier, set `"identity": null, "roster": null`. Each input observation receives a stable `row:1`, `row:2`, … ID in source order. Two identical measurements can represent two independent plots. An explicit `deduplicate` step requires a scientific reason. A roster or a separate follow-up table needs a business key. Review raw key multiplicities before any exclusions. The engine blocks a many-to-many expansion.

## Select the files

This case publishes a receipt, two identical reports, one table and one figure. The study does not need an `outputs` mapping.

```json
{
  "case_id": "rice-013",
  "output_contract": {
    "required_fields": ["case_id", "status", "N", "metrics_reconciled"],
    "required_files": [
      "result.json", "report.md", "analysis-report.md", "tables/cleaned.csv", "figures/comparison.svg"
    ],
    "allowed_files": [
      "result.json", "report.md", "analysis-report.md", "tables/cleaned.csv", "figures/comparison.svg"
    ]
  },
  "study": {
    "observations": {"file": "plots.csv"},
    "identity": null,
    "roster": null,
    "tests": [{"name": "yield", "method": "describe", "reading": "y", "arm": "arm"}]
  }
}
```

Append mandatory paths to `required_files` in the case or its `output_contract`. The engine combines both lists. An absent or empty `allowed_files` retains the full edition, including each required alias. Nonempty allowlists in the case, contract and study apply together by intersection. Each required path must fit the effective allowlist. If it omits `result.json`, the receipt stays in scratch.

| Role | Default evidence | Automatic names or paths |
|---|---|---|
| `findings` | `findings.md` | `report.md`, `analysis-report.md`, `appendix/paper.md` |
| `cleaned` | `cleaned_data.csv` | `cleaned_table.csv`, `clean.csv`, `processed_data.csv`, `tables/cleaned.csv` |
| `analyzed` | `analyzed.csv` | `member_rows.csv`, `tested.csv`, `analyzed_values.csv` |
| `values` | `values.json` | `metrics.json`, `summary.json` |
| `contrasts` | `contrasts.json` | `stats.json`, `tests.json` |
| `svg`, `png` | `response.svg`, `response.png` | `figures/comparison.svg`, `figures/response.png` |
| `diagnostics_svg`, `diagnostics_png` | `diagnostics.svg`, `diagnostics.png` | `figures/residuals.svg`, `figures/diagnostics.png` |
| `exclusions`, `exclusion_details` | `exclusions.csv`, `exclusions.json` | `tables/rejected.csv`, `audit/omissions.json` |
| `members`, `reconciliation` | `members.json`, `reconciliation.json` | `audit/populations.json`, `audit/alignment.json` |
| `spec`, `reproduce` | `study_spec.json`, `reproduce.py` | `plan.json`, `replay.py` |

For CSV filenames, exclusion terms (`exclu`, `reject`, `omission`, `dropped`, `剔除`, `排除`) take priority. Names containing `analyz`, `member` or `tested` identify per-question members. Other CSV aliases select the wide cleaned table. It has one row per source observation retained by cleaning, linkage and QC. It preserves business, joined, derived and cleaning fields. A keyless source includes a stable record number. In the default comparison it follows the primary population.

Explicit `outputs` entries take precedence for their paths. For example, use `{"outputs":{"cleaned":"tables/wide.csv","analyzed":"tables/members.csv","values":"derived/harvest.json"}}` to name the products explicitly. Aliases copy the role's bytes, so a renamed analysis CSV still contains one record per included observation and question. Choose a different data product explicitly if a recipient needs a different schema. Each published path has its own SHA-256 entry in `artifacts`. Verification checks the bytes of each copy and its source.

Keep source, scratch and publication directories disjoint. Use relative paths with forward slashes. Parent segments, backslashes, drive letters, links, names that differ only in case and file/directory collisions are rejected. A missing renderer leaves a warning when an optional PNG cannot be drawn. A required PNG must be present and verified.

### Restrict question figures

For two or more tests, `figures/<name>.svg` and `figures/<name>.png` belong to the named analysis. `plot_test` controls the primary `response` and `diagnostics` files. An allowlist can select question files individually, by format (`figures/*.svg` or `figures/*.png`) or by analysis (`figures/fit.*`). Patterns grant permission. Use concrete paths in `required_files` to make a particular image mandatory. The primary graphics and their aliases need their own permissions.

For example, `{"allowed_files":["result.json","findings.md","cleaned_data.csv"]}` publishes a receipt, a report and the real wide table. No question figures or member CSV appear in that release. The generated report references only permitted figures. Each released chart is bound to the analyzed-table digest. A missing required file still blocks completion.

### Bind a report template

Use `"report_template":"report_template.md"` relative to scratch or pass `--report-template FILE` to `run`. The latter copies the file as `report_template.md` in scratch. Choose the language and headings from `task.md`. Design constants and section numbers may appear literally in this template. A measured result should always use a bound token.

| Example | Source |
|---|---|
| `{{yield_mean}}` | Flat key in `values.json` for the example question |
| `{{values.yield_mean:.4f}}` | The same key with four decimal places |
| `{{contrasts.tests.yield.groups_by_arm.A.mean}}` | Group A mean for the named question, when A is present |
| `{{reconciliation.metrics_reconciled}}` | Outcome of mandatory comparisons |

When fixed precision would round a nonzero value to zero, the engine uses `.6g`. Unknown tokens and unmatched braces fail validation. Reference local figures relative to the report, for example `![Study comparison](<figures/comparison.svg>)` in the contract above. The path must resolve to an image produced for this edition. The engine adds its statistical and provenance appendix and binds the template and report to `05-report`. The `narrative` field still accepts only flat tokens for numbers. Literal digits, unknown tokens and broken braces there remain invalid.

## Check independent summaries against SQLite

The following study fragment assumes `plots.csv` contains the measurements and a separate closed database contains a table named `t`. The first query checks the overall mean. The second checks one mean per treatment by the actual label in `arm`. Use an explicit aggregate alias for every compared column.

```json
{
  "observations": {"file": "plots.csv"},
  "identity": null,
  "roster": null,
  "tests": [{"name": "yield", "method": "describe", "reading": "y", "arm": "arm"}],
  "reconcile_checks": [
    {
      "name": "overall",
      "file": "check.sqlite",
      "sql": "SELECT AVG(y) AS m FROM t",
      "metrics": {"m": "values.yield_mean"},
      "required": true
    },
    {
      "name": "by_arm",
      "file": "check.sqlite",
      "sql": "SELECT arm, AVG(y) AS m FROM t GROUP BY arm",
      "group_column": "arm",
      "metrics": {"m": "contrasts.tests.yield.groups_by_arm.{group}.mean"},
      "rel_tol": 1e-9,
      "abs_tol": 1e-12,
      "required": true
    }
  ]
}
```

`sql_checks` is an alternative name for `reconcile_checks`. A single-row query must identify one summary. In a grouped query, `{group}` selects the matching treatment label. Each path begins with the scientific role, independent of its publication filename. Check denominators, missing codes, preprocessing and units on both sides. SQLite `AVG` ignores SQL NULL but can count a text sentinel as zero. Use numeric observations with genuine NULLs or declare matching filters.

Only a read-only SELECT or WITH query over regular tables and permitted functions is supported. Close and checkpoint databases first. WAL and journal sidecars, virtual tables, schema changes and writes are rejected. Default tolerances are `rel_tol=1e-9` and `abs_tol=1e-12`. Compare unrounded estimates.

### Distinguish a mirror from a summary

An automatic mirror is a second representation of the original field records. Its default check is mandatory. In the absence of business keys, review the common-column means and the multiset of rows. A changed duplicate count can leave the mean unchanged. If a duplicate export is advisory, declare it explicitly in the plan.

```json
{"mirrors": [{"file": "mirror.sqlite", "table": "t", "required": false}]}
```

A required mirror disagreement can block intake before analysis. For an independent aggregate, inspect `reconciliation_checks` in `reconciliation.json` and `result.json`, and the corresponding table in `findings.md`. Check the SQL estimate, pipeline estimate, difference, metric and affected group. Reconcile the source snapshot, unit conversion and inclusion rule before accepting the disputed conclusion.

| Finding | Publication consequence |
|---|---|
| All mandatory checks agree | `metrics_reconciled=true`. Completion also requires verified outputs and a valid contract. |
| A mandatory aggregate differs or fails | `metrics_reconciled=false`, `contract_valid=false`, `status="partial"`. The retained evidence supports investigation. `run`, `verify` and `finalize` return nonzero. |
| Only an advisory check differs | The discrepancy appears in `warnings`. Valid mandatory evidence can still reach `completed`. |

## Verify the receipt and trace a claim

`run` emits one JSON object. `N` uses the first question, `cleaned_rows` counts eligible wide rows, and `cleaned_columns` lists their headers. `tests` maps names to `method`, `n`, `p` and `figure`. `artifacts` is a filename list in this summary and a digest mapping in the full receipt. Review `status`, `contract_valid`, `metrics_reconciled`, `warnings`, `issues`, `needs_agent_mapping` and `missing_files`. A required SQL discrepancy or unsatisfied contract retains the available statistical evidence for diagnosis.

Preserve the case identifier exactly, including leading zeros. In a result schema, `required` names mandatory keys and `properties` describes their values. The compact `required_fields` form also names keys. A descriptor such as `{"crop":{"type":"string","required":true,"value":"rice"}}` fixes a typed answer. A closed schema restricts the public receipt and keeps the full verification evidence in scratch.

Read `output_contract_check.needs_agent_mapping` for unanswered fields. Supply study-specific metadata in `responses` or a JSON object via `finalize --finalize-values /app/work/contract_values.json`. Use JSON numbers for estimates and preserve nested arrays and objects. The engine computes status, file presence, reconciliation flags and digests. Check `all_present`, `contract_valid`, `status`, `sources`, `artifacts`, `change_record`, `warnings` and `uncertainty` together.

1. Compare `sources` and the five stage checkpoints with the approved edition. Verification never repairs them.
2. Match `cleaned_data.csv` to the source-level eligible records. Read `cleaning_ledger` and each question's funnel in `reconciliation.json`. Follow each removed or modified source record into the exclusions and distribution summaries.
3. Compare the member IDs in `members.json` and `analyzed.csv` against each question's denominator. The first question supplies the headline `N`. The selected `plot_test` can have a different population.
4. Check effect direction, intervals and assumptions in `contrasts.json`. Trace each numerical statement in the supplied `narrative` through a token such as `{{yield_mean}}` in `values.json`. Unbound numbers, unknown tokens and malformed braces stop publication.
5. Check each figure's denominator, plotted records or heatmap feature count and table hash. Check residual order and normal quantiles for `plot_test`. Run `engine/recheck_harvest.py` against the original roots. Regenerate the study with `reproduce.py` in fresh scratch and output directories against the same source snapshot. Replay restores the plan and locked template.
