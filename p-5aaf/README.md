# Harvest Trace

Reconcile field observations and treatment rosters, run group, paired, binary and regression analyses, and trace figures and reported statistics to the exact plots included in each test.

## Two SPAD visits in a rice field trial

A rice trial has one incomplete baseline and one plot with identical readings at both visits. The follow-up table may be shuffled. A row-wise subtraction or a single global count would confuse visit coverage with the effective statistical sample.

The agronomist identifies the experimental unit and the analyst locks the test family. A second reviewer checks visit alignment, sample counts and the interpretation of the planned contrast.

## Local use

Use Python 3.9 or later, SciPy and NumPy for inference, plus Matplotlib and Pillow for the full figure workflow. The optional jsonschema validator checks the study declaration.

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

The open release contains analysis and exclusion tables, membership, source reconciliation, contrasts, metric values, findings, response figures, diagnostic figures, the exact study specification and a replay script.

Start with a statement in the findings. Locate its key in values.json, check the direction and uncertainty in contrasts.json, then match the included identifiers to the source record numbers and quality log.

Independent verification reopens the source tables and reconstructs exclusions and per-test membership. It checks probability values, interval half-widths, group denominators and the identifiers attached to the response plot.

## Offline checks

Run from this package directory.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Six offline synthetic probes exercise empty intake, two domain-specific changes, missing or mistyped contract values, idempotent finalization and tamper resistance. Two probes reuse selected unit tests and do not constitute additional independent studies.

The offline rice example generates six plot records. Five pairs contribute to the paired mean and four nonzero pairs enter the signed ranks. The script checks the exact plotted identifiers, both graphics formats and replayed contrasts.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
