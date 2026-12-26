---
name: furrow-cells
description: Clean crop trial tables, distinguish true zeros from censored observations, convert units, reconcile plot and batch keys, and trace every reported value to its original field sheet.
---

# Clean field measurements and recover their original coordinates

Identify the observation unit before choosing a key. A plant, a plot and a treatment mean have different denominators.
Keep plot numbers and cultivar codes as text, including leading zeros.
Use one source table per run. Choose `records` for observations or `aggregate` for published summaries.
Read the field protocol, instrument limits and units before changing any measurement.

## Run the field workflow

Keep originals in `/input`, working evidence in `/app/work` and published files in `/app/output`.
Supply `case.json` with the original `case_id` and `output_contract`, plus `task.md` with the study brief.
Use three disjoint directories. For local paths add `--source`, `--scratch` and `--publish` after each verb.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/furrow_cells.py" inspect
python3 -B "$KIT_HOME/engine/furrow_cells.py" init
# Review ledger_digest.md and intake.json. Edit /app/work/clean_spec.json.
python3 -B "$KIT_HOME/engine/furrow_cells.py" build
python3 -B "$KIT_HOME/engine/furrow_cells.py" verify
python3 -B "$KIT_HOME/engine/furrow_cells.py" finalize --finalize-values /app/work/contract_values.json
```

Inspection writes `ledger_digest.md` and `ledger.starter.json` in scratch, including for an empty source.
Initialization creates the working plan. Build the evidence and verify it from the original materials.
Use a JSON object for extra computed answers. Omit `--finalize-values` when all answers are present.

## Working plan

The example uses wheat.csv with plot_id, batch, soil and temp columns.
Set source limits in instrument units. Apply quality bounds in the converted units.

```json
{
  "dataset": "wheat.csv",
  "relation": null,
  "mode": "records",
  "key": ["plot_id"],
  "batches": ["batch"],
  "deduplication": "equal",
  "measures": {
    "soil": {"from_unit":"mg/kg","to_unit":"g/kg","lod":"0.2"},
    "temp": {"from_unit":"°C","to_unit":"K","spread":"temp_sd"}
  },
  "responses": {}
}
```
## Preserve measurement states

- Declare only quantitative columns under `measures`. Other fields retain their source text.
- Keep true zeros even when `sentinels` mistakenly includes zero. Check the resulting warning.
- Distinguish blanks, missing codes, non-detects, censored observations and measured values.
- Give `lod` and `uloq` for instrument limits. A numeric inequality supplies its own bound.
- Leave the censored value empty. Store the converted limit in a separate `_bound` column.
- Read the direction of the inequality in the cell ledger. Leave an unknown bound empty.
- For `1.20×10⁻³ mW` use `from_unit` of mW and `to_unit` of W. Match case exactly.
- Check area and reciprocal area separately. Supply `molar_mass` in g/mol for amount-to-mass conversions.
- Celsius-to-kelvin offsets apply to the estimate. A dispersion following ± takes only the scale factor.
- Set `minimum` and `maximum` in output units. Review out-of-range values without discarding them.
- Preserve ambiguous dates as supplied. List known date fields under `date_columns`.
## Resolve duplicates within a batch

| Strategy | Selection |
|---|---|
| `equal` | Collapse equivalent records and isolate the whole group when values conflict. |
| `most_complete` | Prefer more usable values, breaking ties by stable record content. |
| `authoritative` | Use `authority_field` and an explicit `authority_order` before completeness. |
| `keep_conflicts` | Retain every disagreement and record the reason. Collapse wholly equal groups. |

Leave `key` empty to preserve separate observations when identity is uncertain.
Include batch and block in the review. The engine also recognizes common batch headings.
Compare the original numeric values before interpreting a tie in rounded output.
## Reconcile the tables

Check `cleaned.csv` and `conflicts.csv` against `row_lineage.csv` and `cell_lineage.csv`.
The row ledger records the winning source row. Cell records preserve coordinates, units and dispersion.
Review `missing.csv`, `invalid.csv`, `duplicates.csv` and `outliers.csv` independently.
An outlier flag calls for review of the field book. It does not change the value.
Count retained, collapsed and isolated rows. Their sum must equal the original row count.
The independent verifier reopens the raw source and uses fraction arithmetic for numerical checks.
Read `report.md` and preserve the approved configuration and `reproduce.py` with the edition.

## Review the release

A missing or empty `allowed_files` keeps the full evidence set. A nonempty list limits publication.
Use `required_files` for mandatory outputs. Provide the extra contract values in `responses` or at finalization.
Read `result.json` in the output directory, or in scratch when a whitelist excludes the receipt.
Check `contract_valid` and resolve `output_contract_check.needs_agent_mapping` against the study records.
Confirm `status` is `completed` and compare `sources`, `artifacts`, `change_record` and `uncertainty`.

| Finding | Action |
|---|---|
| Ambiguous date, range warning or protected zero | Check the corresponding original record. Keep the warning. |
| Incompatible units or a reused column name | Correct the work order and rebuild. |
| Changed row position, converted value or input hash | Recover the approved source and regenerate the affected edition. |

Budget 64 rounds / 900 seconds. Reserve time for independent verification and final contract review.
See [methods](specs/methods.md), [contract examples](specs/contracts.md) and [local setup](MANUAL.md).
