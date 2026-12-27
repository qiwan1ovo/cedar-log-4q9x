# Landrace Inference

A field team can use this toolbox to compare cultivars, study treatment responses, or reconstruct the observations behind a published estimate. Start with the sampling design. When water was randomized by plot, leaves collected from that plot share an assignment.

## What to prepare

Use Python 3.9 or later, NumPy and SciPy. The optional jsonschema package supplies additional plan and contract checks. Keep the package tree intact when copying it to an offline environment.

Place the original observations, `case.json`, `task.md` and the field dictionary in `/input`. Use CSV, TSV or a closed SQLite snapshot. Keep plot identifiers such as 001 as text. The working directory defaults to `/app/work` and the publication directory to `/app/output`.

## First trial

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/landrace_inference.py" inspect
# Review the draft and save the approved field questions in /app/work/trial.plan.json.
python3 -B "$KIT_HOME/engine/landrace_inference.py" build --plan /app/work/trial.plan.json
python3 -B "$KIT_HOME/engine/landrace_inference.py" verify --plan /app/work/trial.plan.json
```

If `needs_agent_mapping` lists unanswered fields, calculate them, save a JSON object and run `finalize --plan /app/work/trial.plan.json --finalize-values /app/work/contract_values.json`. Check the original case ID, contract validity, outstanding mappings and publication hashes in the receipt.

An unrestricted explicit plan produces five CSV tables, method diagnostics, question-level evidence, editable SVG figures, a written interpretation, a replay script and a copy of the plan. See [the manual](MANUAL.md) for the separate prespecified estimand workflow.

## Offline checks

Run `python3 -B audit/tool_probes.py` from the package directory. The six offline synthetic probes cover empty intake, altered cultivar means, rewritten raw readings, incomplete or mistyped contract answers, repeatable computed overlays, and rejected evidence or path tampering. The two scientific probes invoke named cases from the shipped test suite.

Use `python3 -B fixtures/smoke_check.py` for the short wheat example and `python3 -B -m unittest discover -s tests -v` for the full suite. These local checks use artificial field data. They cannot establish the quality or independence of a real sampling design.

Read [methods](specs/methods.md) for test selection and [contracts](specs/contracts.md) for file bindings and recovery. The package is distributed under the [MIT license](LICENSE.md).
