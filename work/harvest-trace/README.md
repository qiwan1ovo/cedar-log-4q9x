# Harvest Trace

Harvest Trace connects each field-trial estimate to the source plots, screening decisions and analysis that produced it. The five commands preserve a source inventory, an approved study plan and an immutable chain of five review checkpoints.

## Start from a field notebook

1. Inspect the CSV, TSV and closed SQLite tables. Confirm the experimental unit, treatment direction and measurement units. The starter contains only surveyed fields.
2. Use `identity: null` for a single table of independent rows without identifiers. Exact duplicates remain separate plots unless the plan explicitly removes them. Keyed joins check multiplicity before screening.
3. Declare arithmetic and ordered cleaning, then one question per endpoint. A missing yield does not remove a soil reading from its own summary. Each test records its member IDs, source columns, exclusions and denominator.
4. Review the comparison, paired change, contingency table, correlation, OLS diagnostics or full exploratory matrix in `contrasts.json`. Rank correlations use exact two-sided permutations for three through nine complete pairs.
5. Reconcile independent SQL totals or treatment means, inspect the plots and issue the requested aliases. The [worked study plan](SKILL.md) shows the JSON fields and [local manual](MANUAL.md) covers replay.

If the mandatory SQL mean differs, the edition retains the numerical work and exposes the discrepancy in the findings and receipt. Check the source snapshot, units, filters and missing codes. Verification and finalization stay blocked until mandatory comparisons agree. Optional discrepancies produce warnings.

## Two SPAD visits in a rice field trial

A rice trial has one incomplete baseline and one plot with identical readings at both visits. The follow-up table may be shuffled. A row-wise subtraction or a single global count would confuse visit coverage with the effective statistical sample.

The agronomist identifies the experimental unit and the analyst locks the test family. A second reviewer checks visit alignment, sample counts and the interpretation of the planned contrast.

## Local use

Use Python 3.9 or later, SciPy and NumPy for inference, plus Matplotlib and Pillow for the full figure workflow. With no rendering libraries, the standard library still produces both SVGs. A required PNG remains a release condition. The bundled validator handles the local schema when jsonschema is unavailable.

Keep the folder hierarchy intact. Start in the package directory or mount the package at `/skills/weekly-skill`.
Supply a field brief in `/input/task.md`, the case identifier and contract in `/input/case.json`, and the original trial materials.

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

Review the inventory before accepting the starter. Inspection is safe with an empty inbox. Real field materials are required to produce a scientific edition.

Use `--finalize-values /app/work/contract_values.json` after the final verb for additional computed top-level answers. An absent or empty `allowed_files` keeps the full evidence set. A nonempty list restricts publication.

## Evidence to review

The open release contains analysis and exclusion tables, membership, source reconciliation, contrasts, metric values, findings, response figures, diagnostic figures, the exact study specification and a replay script. The release receipt records `all_present`, `contract_valid`, `metrics_reconciled`, `status` and artifact digests. Review each flag separately.

Inspect the five summaries under `checkpoints/` in scratch. They trace `01-intake`, `02-screening`, `03-analysis`, `04-figure` and `05-report`. Verification compares the recorded bytes and never replaces a changed checkpoint. Use `reproduce.py` with the original sources and package in a fresh work and publication directory.

Start with a statement in the findings. Locate its key in values.json, check the direction and uncertainty in contrasts.json, then match the included identifiers to the source record numbers and quality log.

Independent verification reopens the source tables and reconstructs exclusions and per-test membership. It checks probability values, interval half-widths, group denominators and the identifiers attached to the response plot.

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

The [local benchmark](audit/gain_ablation_bench.py) compares a short CSV script and the entire workflow on synthetic trials. It disables one guard at a time and records the observed failures, coverage, repair proxy and wall time in [the run record](audit/gain_ablation_results.json). These measurements describe this machine and these fixtures only.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
