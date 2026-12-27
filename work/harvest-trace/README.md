# Harvest Trace

Trace a scientific result from a CSV, TSV or SQLite table through cleaning, analysis, reconciliation, figures and a reproducible report. Harvest Trace grew out of crop-trial audits. Its default report uses neutral wording for general research and field terminology when the source tables, columns or units indicate agriculture.

## Inspect and run

From the package directory, put original tables, `task.md` and `case.json` in `/input`. Include `case_id` and `output_contract` in the case. Use separate scratch and publication directories.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
# Review /app/work/harvest_digest.md and save the approved study_spec.json.
python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json
```

`inspect` writes an inventory and `harvest.starter.json`. Check them against the study brief before approving a plan. `run` freezes the initial source snapshot or checks the existing snapshot, then builds, verifies and finalizes the edition. Add `--report-template /app/work/report_template.md` for a Markdown report and `--finalize-values /app/work/contract_values.json` for extra contract fields.

The single JSON summary on stdout distinguishes the first question's `N`, the wide table's `cleaned_rows` and `cleaned_columns`, and the `method`, `n`, `p` and `figure` for each entry in `tests`. Look for `status="completed"`, `contract_valid=true` and `metrics_reconciled=true`. On a nonzero exit, inspect `needs_agent_mapping`, `missing_files`, `issues` and `warnings`. The `artifacts` list names the published evidence.

## Design a study

1. Inspect the CSV, TSV and closed SQLite tables. Confirm the experimental unit, treatment direction and measurement units. The starter contains only surveyed fields.
2. Use `identity: null` for a single table of independent rows without identifiers. Exact duplicates remain separate plots unless the plan explicitly removes them. Keyed joins check multiplicity before screening.
3. Declare arithmetic and ordered cleaning, then one question per endpoint. A missing yield does not remove a soil reading from its own summary. Each test records its member IDs, source columns, exclusions and denominator.
4. Review the comparison, paired change, contingency table, correlation, OLS diagnostics or full exploratory matrix in `contrasts.json`. Rank correlations use exact two-sided permutations for three through nine complete pairs.
5. Reconcile independent SQL totals or treatment means, inspect the plots and issue the requested aliases. The [worked study plan](SKILL.md) shows the JSON fields and [local manual](MANUAL.md) covers replay.

If the mandatory SQL mean differs, the edition retains the numerical work and exposes the discrepancy in the findings and receipt. Check the source snapshot, units, filters and missing codes. Verification and finalization stay blocked until mandatory comparisons agree. Optional discrepancies produce warnings.

## Two SPAD visits in a rice field trial

A rice trial has one incomplete baseline and one plot with identical readings at both visits. The follow-up table may be shuffled. A row-wise subtraction or a single global count would confuse visit coverage with the effective statistical sample.

The agronomist identifies the experimental unit and the analyst locks the test family. A second reviewer checks visit alignment, sample counts and the interpretation of the planned contrast.

## Installation and five-step review

Use Python 3.9 or later, SciPy and NumPy for inference, plus Matplotlib and Pillow for the full figure workflow. With no rendering libraries, the standard library still produces SVGs. A required PNG remains a release condition. The bundled validator handles the local schema when jsonschema is unavailable.

Keep the folder hierarchy intact. Start in the package directory or mount the package at `/skills/weekly-skill`.
Use the five separate commands when a reviewer needs to examine intermediate evidence.

```sh
KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect
python3 -B "$KIT_HOME/engine/harvest_trace.py" init
# Review /app/work/study_spec.json against the field protocol.
python3 -B "$KIT_HOME/engine/harvest_trace.py" build
python3 -B "$KIT_HOME/engine/harvest_trace.py" verify
python3 -B "$KIT_HOME/engine/harvest_trace.py" finalize
```

Review the inventory before accepting the starter. Inspection is safe with an empty inbox. Real field materials are required to produce a scientific edition.

Use `--finalize-values /app/work/contract_values.json` after the final verb for additional computed top-level answers. An absent or empty `allowed_files` keeps the full evidence set. A nonempty list restricts publication.

## Evidence to review

| File | What to check |
|---|---|
| `cleaned_data.csv` | One row per eligible observation after source-level screening. Business, joined and derived fields remain, including cleaning flags and bins. A keyless source has a stable source record number. Aliases such as `cleaned_table.csv` copy these bytes. |
| `analyzed.csv` | One membership row per question and tested observation, linked to `members.json` and exclusions. A test's missing predictor or `where` clause leaves other questions intact. |
| `contrasts.json`, `values.json`, `reconciliation.json` | Estimates, denominators, units, attrition, SQL comparisons and the values used by report tokens. |
| `figures/<name>.svg` and `.png` | One method-specific chart per question for multi-test studies. `plot_test` selects the main `response` and `diagnostics` files. The report embeds available charts with captions. |
| `findings.md` | Check every claim against its question. `narrative` accepts only bound numbers. A separate `report_template` supports numbered sections, design constants, local figures and formatted values such as `{{values.fit_r_squared:.4f}}`. The engine appends the statistical and provenance evidence. |
| `result.json` | Check `all_present`, `contract_valid`, `metrics_reconciled`, `status` and each artifact digest separately. |

Use `allowed_files` patterns such as `figures/*.svg` or `figures/fit.*` for question figures. An explicit list containing only `result.json`, `findings.md` and `cleaned_data.csv` delivers just those files. The [contract guide](specs/contracts.md) explains other aliases and restrictions.

Inspect the five summaries under `checkpoints/` in scratch. They trace `01-intake`, `02-screening`, `03-analysis`, `04-figure` and `05-report`. Verification compares the recorded bytes, including the cleaned table binding at screening and template evidence at reporting. Changed checkpoints fail verification. Use `reproduce.py` with the original sources and package in a fresh work and publication directory.

Start with a statement in the findings. Locate its key in values.json, check the direction and uncertainty in contrasts.json, then match the included identifiers to the source record numbers and quality log.

Independent verification reopens the source tables and reconstructs exclusions and per-test membership. It checks the wide table cell by cell, probability values, interval half-widths, group denominators, figure membership and table hashes. Replay restores the approved plan and report template. Keep the same runtime and fonts for byte-level image comparisons.

## Offline checks

Run from this package directory.

```sh
python -B -m unittest discover -s tests -v
python -B audit/tool_probes.py
python -B fixtures/smoke_check.py
python -B audit/gain_ablation_bench.py
```

Six offline synthetic probes exercise empty intake, two domain-specific changes, missing or mistyped contract values, idempotent finalization and tamper resistance. Two probes reuse selected unit tests and do not constitute additional independent studies.

The offline rice example generates six plot records. Five pairs contribute to the paired mean and four nonzero pairs enter the signed ranks. The script checks the exact plotted identifiers, both graphics formats and replayed contrasts.

The [local benchmark](audit/gain_ablation_bench.py) checks the wide table and compares a short CSV script, the staged workflow and one-command execution on synthetic studies. It disables one guard at a time and records the observed failures, coverage, repair proxy and wall time in [the run record](audit/gain_ablation_results.json). These measurements describe this machine and these fixtures only.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
