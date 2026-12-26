# Scion Revision field validation

## Agronomy use case

Use this package for a correction, slide reorder or documented addition to a breeding presentation.
Establish which observation changed and which slides, tables and charts carry the same measurement.
Read the author’s correction and the original slide inventory before choosing an object.
Keep cultivar codes, growth stages, dose units and signed yield differences in their original context.
Use a separate revision plan when corrections come from different experimental snapshots.

The working inventory records visible slide order, original XML digests, shapes and measurement ranges. Each requested chart point is read back from the final embedded workbook, even when several points share one chart. Verification compares unchanged slide bytes and protected presentation parts.

## Worked offline trial

The demo corrects a rice chlorophyll label, preserves the 41.2 reading and adds a follow-up slide with a new speaker note. The fixture creates all teaching materials at runtime in a disposable working directory. Its final check reads the actual published presentation and inspects the result receipt.

An open delivery includes the PPTX, `change_log.md`, `content_map.json`, `evidence_map.json`, `reproduce.py` and the compatible `reproduce.sh`.
The content map records `final_workbooks` for chart edits. Recovery copies live in scratch `versions/`.

## Six offline synthetic probes

These are local fault injections against small, synthetic agronomy cases. They provide reproducible checks of the stated behaviors and make no claim about an external ranking or a hidden evaluation.

| Probe | Evidence and expected behavior |
|---|---|
| 1. Empty field intake | Inspect and initialize an empty source. Both actions return 0 and produce a digest and a starter plan in scratch, leaving input and publication untouched. |
| 2. `test_workbook.IrrigationWorkbook.test_changed_chart_and_workbook_are_checked_separately` | Change the chart cache and workbook cell independently. Neither altered representation may pass as the approved measurement. |
| 3. `test_order.OriginalPositions.test_whitespace_only_tampering_breaks_the_untouched_slide_lock` | Introduce whitespace in a protected slide part. The unchanged-slide XML lock must detect the byte change. |
| 4. Open contract | Request a count, mean SPAD and station for two wheat plots. Missing answers and a mean encoded as text fail the contract check. |
| 5. Computed values and repeatability | Compute the mean of 30 and 36, submit the numeric result with plot identifiers and repeat finalization. The receipt must remain byte-identical. |
| 6. Protected fields and evidence | Attempt to replace status, traverse the values path and alter the field ledger. The CLI rejects each invalid operation. |

The two named domain checks reuse the assertions in the standalone test suite. They are not additional independent field experiments. The contract probes exercise actual CLI subprocesses, including a rerun in a nonempty publication directory.

## Reproduce the checks

Use Python 3.9 or newer with `python-pptx lxml Pillow PyMuPDF jsonschema` installed in the current environment. The README lists the installation command and optional conversion software.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/audit/tool_probes.py"
python3 -B "$KIT_HOME/fixtures/smoke_check.py"
python3 -B -m unittest discover -s "$KIT_HOME/tests" -v
```

Successful probes print `TOOL PROBES: 6/6 passed` and return 0. The smoke command reports PASS after the presentation is reopened. Inspect the standalone suite output separately for test count, failures and skips.

## Local rendering check

A separate offline run used LibreOffice 26.8.3.1 and PyMuPDF. The synthetic revision demo produced a two-page PDF and two 1440 × 1080 PNG previews. Each page image decoded successfully. The hashes of the exported PDF and both page images matched the published evidence and the preview map. The workbook tests separately check final values after multiple edits to the same chart. These observations describe this synthetic fixture and local font environment.

## Editable measurement checks

The standalone tests add rice measurements as a three-rule table and a multi-series chart on the same page, then reopen the final PowerPoint and embedded workbook. Separate tests exercise a line chart and table without a caption, reject mismatched category lengths, protect formula cells and array ranges, and detect altered slide evidence. A replay test rebuilds the deck from the locked plan and source files and compares its digest.

The contrast test uses a low-contrast revision on light paper. Verification requires at least 4.5:1 for measurable text and records any unresolved inherited color in `wcag.unresolved` for visual review. The object inventory and evidence map connect original locations to changes, credits and notes.

## Interpretation and limitations

Workbook changes require a direct numeric cell with an unambiguous reference. Formula-driven cells, external sheets and shared dependencies need an explicit author-approved source revision. A matching digest cannot establish whether a corrected number was biologically justified.

Source and artifact hashes tie the review to specific files. The change record identifies the published evidence, and the uncertainty field explains the boundaries of verification. Required outputs and typed answers remain subject to the contract even when publication is open. Optional rendering advisories appear in warnings. Review visual quality and agronomic interpretation with the study team before presenting.
