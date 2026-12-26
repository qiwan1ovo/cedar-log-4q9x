# Trial contract and recovery reference

## Identify the source

A trial case retains its original identifier, including numeric types and leading zeroes in strings. The source inventory covers the entire read-only root. A revised field dictionary is a source change even if no observation moved.

```json
{
  "case_id": "WHEAT-N-07",
  "output_contract": {
    "required": ["station", "complete_plots"],
    "properties": {
      "station": {"type": "string", "minLength": 1},
      "complete_plots": {"type": "integer", "minimum": 1}
    },
    "crop": {"type": "string", "required": true, "value": "wheat"},
    "required_fields": ["season"],
    "required_files": ["analysis_evidence.json", "cleaned.csv"],
    "allowed_files": []
  }
}
```

An empty or absent allowlist publishes all standard evidence. A nonempty allowlist limits the public edition. Include every required file, plus `result.json` if the receipt must be public. When excluded, find the receipt in scratch. Use paths relative to the output root. Parent traversal, symbolic links and conflicting file assignments are invalid.

## Mapping computed answers

Read the member list for the named question before filling the number of complete plots. For a two-visit analysis, the number of source rows can be twice the number of usable pairs. For signed ranks, a complete but unchanged pair can also be excluded.

A reviewed answer file might contain `{"station":"North field","complete_plots":18,"season":"2026 winter"}`. This is an example of field types. Compute the actual denominator and confirm the site and season independently. A string containing digits cannot stand in for an integer. Save the object outside the source root. Reapply with `finalize --plan` and `--finalize-values`.

The contract also accepts named descriptors carrying type, required status and a supplied value. Extra computed data may be added at the top level. Protect the generated case identifier, status, model results, validation status, provenance and evidence hashes from manual replacement.

## Audit trail

| Receipt or artifact | Reconcile against |
|---|---|
| `sources` | Relative paths and SHA-256 digests of the original case files |
| `artifacts` and `change_record` | Hashes of actual publication files and recorded publication operations |
| `uncertainty` | Scope and limitations of checks performed |
| `warnings` | Low-cardinality roles, sparse cells, duplicates or outlier flags |
| `output_contract_check.needs_agent_mapping` | Unanswered or mistyped required answers |
| `trial_seal.json` in scratch | Original input hashes, approved plan hash and expected scientific files |
| `analysis_evidence.json` | Per-question members, exclusions, roles, coefficients and figure digests |

## Recovery procedure

1. If an input digest differs, locate the original table or acknowledge the new source as a separate analysis.
2. If membership differs, compare the subject key, treatment levels, time labels, missing codes and duplicate policy.
3. If an effect differs, recompute its numerator, denominator and sign from the member records. Check units before adjusting a plan.
4. If a figure differs, pair the SVG with its recorded question and evidence hash. Preserve the suspect copy for review.
5. If the contract is incomplete, resolve every listed key using approved evidence. Rerun the mapped final command and read the resulting file from disk.

Use a new scratch root for a substantively new analysis. An idempotent rerun addresses the same case, original records and approved question. A clean receipt says nothing about the validity of the original biological design.
