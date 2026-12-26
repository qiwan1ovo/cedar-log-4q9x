# Linking a rice trial analysis to a publication contract

## Select the study and destination names

Place the study brief in `task.md` and the analysis inputs under `/input`. Inspect `sources.json` before accepting `study_spec.json`. Confirm selected tables, arm labels, visit definitions, units and the expected number of experimental units.

This case fragment limits publication to the analyzed rows, paper and receipt. Add the study's own roles before building.

```json
{
  "case_id": "rice-013",
  "output_contract": {
    "required_fields": ["case_id", "status", "N", "primary_p"],
    "required_files": ["result.json", "tables/plot.csv", "paper.md"],
    "allowed_files": ["result.json", "tables/plot.csv", "paper.md"]
  },
  "study": {
    "method": "welch_t",
    "outputs": {"analyzed": "tables/plot.csv", "findings": "paper.md"}
  }
}
```

Use `outputs` to name study files while preserving their type. Keep additional study restrictions compatible with the case. For a site explanation or other external metadata, put the attested value in `responses` or the final values file.

## Resolve the result contract

Read `output_contract` from `/input/case.json`. Preserve the original `case_id`, including leading zeros on text identifiers. A result schema uses `required` to select mandatory keys and `properties` to describe their values. A property can be optional. The compact `required_fields` form names extra keys directly. A nested descriptor such as `{"crop":{"type":"string","required":true,"value":"rice"}}` supplies a typed requirement with a fixed value.

Keep source materials, working records and published results in three disjoint directories. File names are relative to their designated roots. Reject symlinks, parent segments, duplicate output paths and paths outside the selected directory. A declared `required_files` list is a minimum. Omitted or empty `allowed_files` preserves the complete edition. A nonempty list restricts publication. Resolve conflicts between required and allowed names with the task owner.

The default receipt is `/app/output/result.json`. If a nonempty list excludes that file, review the copy in scratch. Compare the relative paths and SHA-256 values in `sources` with the frozen inputs. Check `artifacts` against the actual release and read `change_record` and `uncertainty` alongside any `warnings`.

Read `output_contract_check.needs_agent_mapping` for unanswered fields. Supply independently computed values as a top-level JSON object in `/app/work/contract_values.json` and use `finalize --finalize-values /app/work/contract_values.json`. Use JSON numbers for numerical results and preserve the structure of arrays and objects. A hand-entered status, file-presence claim or digest cannot establish completion.

Repeat the same operation in the same output directory for the same approved edition. Atomic replacement protects the receipt from a partial write. Check that `contract_valid` is true and `status` is `completed` after verification. An incomplete edition may remain `partial`. Investigate a `failed` receipt before reusing its evidence.

## Follow a claim back to the source

| Evidence | Review |
|---|---|
| `analyzed.csv` | Count distinct members within each test. Inspect record positions and measurements. |
| `exclusions.csv` and `exclusions.json` | Resolve side, source row, identifier, visit and reason for each omitted record. |
| `members.json` | Compare the exact identifiers for each method, preserving leading zeros. |
| `reconciliation.json` | Review raw key multiplicity, source choice, mirrors and unmatched roster entries. |
| `contrasts.json` | Check denominators, uncertainty, effect direction and selected plotting population. |
| `values.json` and `findings.md` | Resolve every narrative number to a named metric. |
| `response.svg` and `response.png` | Compare the labeled member set and distribution with the selected question. |
| `diagnostics.svg` and `diagnostics.png` | Compare residual order and normal quantiles with that same population. |
| `study_spec.json` and `reproduce.py` | Rebuild the same study from the approved snapshot and tool version. |

The first explicit question supplies the headline `N`. A different `plot_test` can have a smaller effective sample. Check each count in context. Named test metrics use the test name and field, for example `paired_t_n`. The default group workflow also exposes metrics such as `primary_welch_p`, `primary_rank_p` and `sensitivity_n`.

In `narrative`, write `The primary analysis included {{primary_n}} plots.` and check the substituted value against `values.json`. Unknown names, raw numerical claims and broken braces cannot be audited and prevent publication of that narrative.

## Investigate a disputed release

1. Review the original source digests and approved analysis checkpoints. A new export requires its own initialization.
2. Inspect the join on unfiltered records. Preserve a genuine replicate, correct a duplicate export and investigate any many-to-many expansion.
3. Compare visit margins with complete pairs. Explain asymmetric missingness and any difference in effective signed-rank counts.
4. For sparse expected counts review the chosen test and the original protocol. Record a decision to use an exact test explicitly.
5. Confirm which graphics were mandatory. Resolve a missing required renderer, rebuild and independently verify the file contents. Supporting evidence excluded from publication is regenerated for inspection.
6. Trace a divergent estimate to the raw source before rebuilding. Never infer statistical validity from the presence of all files alone.
