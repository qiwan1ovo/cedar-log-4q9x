# Delivery contract for a cleaned wheat trial

## Select the table

The case may carry its rules under `workorder`. If `workorder.json` is present as well, the supplied rules must agree. Select one file under `dataset` (CSV, TSV, PSV, OOXML `.xlsx` or SQLite), homogeneous multi-file inputs under `sources[]`, or heterogeneous sheets/files under `tables[]` with optional `cross_table_checks`. Use `relation` (or alias `sheet`) for a database table or `.xlsx` worksheet and `null` for a delimited file. Confirm encoding (`UTF-8`, `UTF-16`, `GB18030`, `CP1252`), delimiter, header, row count, structural diagnostics and source units against `intake.json` and `ledger_digest.md`.

```json
{
  "case_id": "N-003",
  "workorder": {
    "dataset": "wheat.csv",
    "key": ["plot_id"],
    "batches": ["batch"],
    "measures": {"soil":{"from_unit":"mg/kg","to_unit":"g/kg","lod":"0.2"}}
  },
  "output_contract": {
    "required_fields": ["station"],
    "required_files": ["cleaned.csv", "cell_lineage.csv"]
  }
}
```

Supply an attested station code in `responses` or the final values file. Keep the code as text. Review the editable `clean_spec.json` before building any cleaned records. Enable dirty-table switches (`skip_preamble_rows`, `skip_blank_rows`, `skip_repeated_headers`, `skip_footer_prefixes`, `ragged_rows`, `repair_mojibake`, `allow_cached_formulas`) only after reviewing the raw source diagnostics.

## Resolve the result contract

Read `output_contract` from `/input/case.json`. Preserve the original `case_id`, including leading zeros on text identifiers. A result schema uses `required` to select mandatory keys and `properties` to describe their values. A property can be optional. The compact `required_fields` form names extra keys directly. A nested descriptor such as `{"crop":{"type":"string","required":true,"value":"wheat"}}` supplies a typed requirement with a fixed value.

Keep source materials, working records and published results in three disjoint directories. File names are relative to their designated roots. Reject symlinks, parent segments, duplicate output paths and paths outside the selected directory. A declared `required_files` list is a minimum. Omitted or empty `allowed_files` preserves the complete edition. A nonempty list restricts publication. Externally generated downstream figures or derived tables can be registered via `--register-artifacts rel/path=source_path` (or `extra_artifacts` in `clean_spec.json`) so they are hashed into `artifacts`, verified against tampering and restored during `reproduce.py` replay.

The default receipt is `/app/output/result.json`. If a nonempty list excludes that file, review the copy in scratch. Compare the relative paths and SHA-256 values in `sources` with the frozen inputs. Check `artifacts` against the actual release and read `change_record` and `uncertainty` alongside any `warnings`.

Read `output_contract_check.needs_agent_mapping` for unanswered fields. Supply independently computed values as a top-level JSON object in `/app/work/contract_values.json` and use `finalize --finalize-values /app/work/contract_values.json`. Use JSON numbers for numerical results and preserve the structure of arrays and objects. A hand-entered status, file-presence claim or digest cannot establish completion.

Repeat the same operation in the same output directory for the same approved edition. Atomic replacement protects the receipt from a partial write. Check that `contract_valid` is true and `status` is `completed` after verification. An incomplete edition may remain `partial`. Investigate a `failed` receipt before reusing its evidence.

## Reconcile the evidence

| Artifact | Independent check |
|---|---|
| `cleaned.csv` / `tables[]` outputs | Recompute point estimates, spreads, bounds and normalized operators at exact output coordinates. |
| `row_lineage.csv` | Match every source row to its disposition, representative and output position; prove equivalent duplicate merges on unrounded rationals. |
| `cell_lineage.csv` | Check original tokens, units, scale factors, offsets, `unit_conflict` details and three-state reversibility flags (`conversion_exact`, `display_rounded`, `recoverable_from_display`). |
| `skipped_rows.csv` | Present whenever physical rows were skipped; verify exact physical row conservation (`physical == header + data + skipped`). |
| `conflicts.csv` | Inspect all original fields and the isolation reason. |
| `missing.csv` and `invalid.csv` | Distinguish absent or censored readings from damaged values and unit conflicts. |
| `duplicates.csv` and `outliers.csv` | Reconcile repeated keys and review extreme readings in their field context. |
| `clean_spec.json`, `report.md`, `summary.json` and `reproduce.py` | Compare the accepted work order, per-field quality counts, cross-table checks, registered artifacts and clean-room replay output. |

Use `table_name` or `lineage_name` to rename the corresponding table without colliding with another output. Verification compares the actual release and regenerates any supporting evidence excluded from publication in a disposable work area.

## Resolve discrepancies

- Compare the frozen file digests first. For a corrected source, initialize a separate edition and preserve the previous evidence.
- Check both coordinate systems for quoted multiline fields, sparse `.xlsx` row numbers and skipped physical preamble/blank lines.
- A generated bound or spread column must have a unique name. Check source and target dimensions (and `unit_column` agreement) before changing a conversion.
- Review protected zero, fallback encoding, mojibake repair, cached formula, unit conflict, ambiguous date or range warnings without erasing the original token. Use the field book to establish any correction.
