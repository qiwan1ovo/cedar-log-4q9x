# Plotgrain

Use this local toolbox to turn crop observations into an editable SVG, vector PDF, print PNG, caption and independently checked data ledger. The default example is a wheat SPAD comparison. Install Python 3.9 or newer, Matplotlib and Pillow locally. PyMuPDF supports optional PDF ink checks. SciPy and jsonschema enhance inference and schema checks when installed.

## Field workflow

Follow SKILL.md from inspection to finalization. The container mounts this package at `/skills/weekly-skill`. From another working directory set the kit path explicitly. Source, work and publication directories must be disjoint.

- `engine/plotgrain.py` owns the commands. `engine/delivery.py` validates release metadata.
- `engine/recheck_series.py` recomputes counts, values and errors from original observations.
- `engine/plate_review.py` checks print geometry and provides the Student interval calculation.
- `schemas/chart-encoding.schema.json` defines plot options, column choices and file-name overrides.

The default publication uses a full evidence set. A nonempty allowed_files array restricts public filenames. Required field answers can be stored in the approved specification or passed as an object with `--finalize-values`. Computed evidence, status and input hashes are protected. Repeated finalization checks the same source and saved figures before applying the approved values.

## Local verification

Run the following in the package directory. These checks have no network or submission step.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes exercise empty intake, replaced print files, a changed data source with matching replacement figures, a missing or mistyped contract answer, repeatable final mapping and protected evidence. The disposable wheat demo reopens all five products and compares their digests. The test suite includes malformed tables, variable-role mistakes, uncertainty intervals, signed bars, editable text and print readback.

A zero exit code indicates success for that command. Use the final receipt to distinguish an initialized or built edition from a verified release. A missing measurement, unsupported scale or inconsistent file needs a corrected plan or input before a new release can be certified.
