# Furrow Cells

Clean crop trial tables, distinguish true zeros from censored observations, convert units, reconcile plot and batch keys, and trace every reported value to its original field sheet.

## Wheat light intensity and leaf temperature

A wheat station records plot 001 in more than one batch. One harvest exports printing-style exponents, another reports a nondetect, and one temperature is followed by a dispersion. A defensible cleaning decision keeps the original coordinates and accounts for each source row.

A field manager supplies measurement definitions. A data steward resolves collisions and unit discrepancies. An analyst reviews sensitivity to exclusions before modeling.

## Local use

Use Python 3.9 or later with the standard library. The optional jsonschema package enables the full schema validator. The trial demo draws a disposable SVG using text operations.

Keep the folder hierarchy intact. Start in the package directory or mount the package at `/skills/weekly-skill`.
Supply a field brief in `/input/task.md`, the case identifier and contract in `/input/case.json`, and the original trial materials.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
python3 -B "$KIT_HOME/engine/furrow_cells.py" init
# Review /app/work/clean_spec.json against the field protocol.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
python3 -B "$KIT_HOME/engine/furrow_cells.py" verify
python3 -B "$KIT_HOME/engine/furrow_cells.py" finalize
```

Review the inventory before accepting the starter. Inspection is safe with an empty inbox. Real field materials are required to produce a scientific edition.

Use `--finalize-values /app/work/contract_values.json` after the final verb for additional computed top-level answers. An absent or empty `allowed_files` keeps the full evidence set. A nonempty list restricts publication.

## Evidence to review

The default edition contains cleaned measurements, quarantined rows, both lineage tables, four quality ledgers, a Markdown report, the approved plan, replay script and result receipt.

Trace the light reading from the source column through the scale factor into the cleaned value. In a second pass, inspect the bound column and source inequality. Count duplicate groups separately from excluded rows.

The input manifest keeps every source digest. The independent ledger reader checks raw row and column coordinates, exact original text and arithmetic against the accepted data. It also verifies each retained output position and dispersion.

## Offline checks

Run from this package directory.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Six offline synthetic probes exercise empty intake, two domain-specific changes, missing or mistyped contract values, idempotent finalization and tamper resistance. Two probes reuse selected unit tests and do not constitute additional independent studies.

The synthetic wheat run checks an instrument limit, a protected zero, an ambiguous date, the temperature spread and an independent replay. A temporary strip chart omits censored values.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
