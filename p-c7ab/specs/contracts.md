# Contract and recovery for a crop figure series

## Select an edition

Supply `case.json` and `task.md` with the original panels and artwork. Pass `--spec` for an approved explicit declaration. Otherwise check the working `spec.json` and the input `spec.json` before using inferred settings. Preserve the explicit plan when inspecting or initializing the same edition. Review `series_digest.md`, `series.starter.json` and the convenience copy `starter.json`.

The following example requires the field station and a new saline-treatment panel in two formats. The open contract keeps the supporting evidence.

```json
{
  "case_id": "rice-0007",
  "output_contract": {
    "type": "object",
    "required": ["station"],
    "properties": {"station": {"type":"string","minLength":1}},
    "required_files": ["saline.svg", "saline.png"],
    "allowed_files": []
  }
}
```

Use `answers` or the final values file for an independently verified station name. `required_figures` can also identify mandatory outputs. Inspect entries supplied as file names or descriptors with `path` or `filename`. A source icon belongs to the library. Its appearance inside the finished diagram supplies evidence of use.

## Resolve the result contract

Read `output_contract` from `/input/case.json`. Preserve the original `case_id`, including leading zeros on text identifiers. A result schema uses `required` to select mandatory keys and `properties` to describe their values. A property can be optional. The compact `required_fields` form names extra keys directly. A nested descriptor such as `{"crop":{"type":"string","required":true,"value":"rice"}}` supplies a typed requirement with a fixed value.

Keep source materials, working records and published results in three disjoint directories. File names are relative to their designated roots. Reject symlinks, parent segments, duplicate output paths and paths outside the selected directory. A declared `required_files` list is a minimum. Omitted or empty `allowed_files` preserves the complete edition. A nonempty list restricts publication. Resolve conflicts between required and allowed names with the task owner.

The default receipt is `/app/output/result.json`. If a nonempty list excludes that file, review the copy in scratch. Compare the relative paths and SHA-256 values in `sources` with the frozen inputs. Check `artifacts` against the actual release and read `change_record` and `uncertainty` alongside any `warnings`.

Read `output_contract_check.needs_agent_mapping` for unanswered fields. Supply independently computed values as a top-level JSON object in `/app/work/contract_values.json` and use `finalize --finalize-values /app/work/contract_values.json`. Use JSON numbers for numerical results and preserve the structure of arrays and objects. A hand-entered status, file-presence claim or digest cannot establish completion.

Repeat the same operation in the same output directory for the same approved edition. Atomic replacement protects the receipt from a partial write. Check that `contract_valid` is true and `status` is `completed` after verification. An incomplete edition may remain `partial`. Investigate a `failed` receipt before reusing its evidence.

## Supply an additional panel

A missing required drawing appears in `drawing_tasks.json`. A vector and bitmap with the same stem can describe one treatment. Check the requested destinations, reference panels, palette, terms and motif counts before obtaining the artwork.

- Put the approved drawing in scratch. Use `generated_svg` to map the target vector to the supplied work file. The older `supplies` mapping is also accepted.
- For a bitmap-only requirement, use `generated_image` with a PNG or JPEG. Pillow decodes the source and writes a single-frame PNG. A bitmap cannot demonstrate editable nodes or local motif references.
- Use one source for each new figure. When both formats are mandatory, provide an editable vector and review the resulting PNG.
- Repeat build and verification after supplying the artwork. Check the treatment labels and geometry against the brief. A repeated control panel cannot establish a new experimental observation.

## Review the published edition

`intake.json` records input hashes including the style, brief and terminology. `edition.json` locks the plan and published files. `figure_details.json` provides per-panel evidence and `report.md` summarizes the results and term mappings. Verify each drawing and inspect the renderer and asset counts. A configuration file by itself cannot satisfy the requirement for a finished panel.

The replay script packages declarations, source hashes and supplied working artwork. Share it only with the appropriate artwork permissions. Reproduction also requires the original inputs and matching tool version. A change of fonts or rendering backend can change PNG bytes. Compare proofs in a separate edition after such a change.

| Symptom | Resolution |
|---|---|
| Wrong count in `asset_counts` | Inspect the explicit slot, nested symbol instances and hidden ancestors. |
| Unchanged term | Check both CSV columns, case, prefixes and text-fragment boundaries. |
| Broken gradient or marker | Restore the local identifier and inspect all its references. |
| Missing optional bitmap | Retain the vector and read the advisory about unavailable visual evidence. |
| Required PNG missing | Supply a working renderer or the permitted approved bitmap and repeat verification. |
| Panel restored to the original | Check excessive label length, clipping and motif collisions before retrying. |
| Files present but contract invalid | Resolve extra fields, edition drift and any conflict in the required and allowed file lists. |
