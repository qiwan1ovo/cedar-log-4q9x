# Field-trial operator manual

## Installation and layout

Use Python 3.9 or newer with NumPy and SciPy. Install dependencies from your approved environment before taking the package offline. JSON Schema support is optional. The smoke example also uses Pillow to inspect a temporary wheat illustration.

| Location | Purpose |
|---|---|
| `engine/landrace_inference.py` | Mounted entry point and detailed estimand workflow |
| `engine/trial_tools.py` | Multi-question analysis, charts, screening and rechecks |
| `engine/analysis_inputs.py` | Read-only queries and constrained derived columns |
| `engine/recheck_trials.py` | Separate verification of the prespecified analysis |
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
```

Read `trial_digest.md` and `trial_inventory.json` first. Inspection writes a starter without touching the field table or publication. For repeated work, keep the approved plan separate from the generated starter.

Build includes the raw-data and publication checks. Repeat them with `verify --plan`. Rerun build after editing the plan. Only if `needs_agent_mapping` lists unanswered fields, save computed answers in a JSON object and run `finalize --plan /app/work/trial.plan.json --finalize-values /app/work/contract_values.json`. Finalization checks the saved analysis before applying the overlay.

For explicit hypothesis generation, use `screen --plan` with a separate working and output directory. Screening selects supported comparisons and associations. Inspect the exploratory notices before describing a result in a breeding report.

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
