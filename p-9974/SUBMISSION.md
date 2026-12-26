# Panicle Talk field validation

## Agronomy use case

Use this package for a field-day briefing, a thesis defense or an agronomy seminar.
Identify the crop, experimental unit, treatments, growth stage and comparison before writing a slide.
Read the manuscript alongside its figure captions, treatment ledger and requested speaking time.
Keep the direction and printed precision of every observed change.
An author’s prior-work citation does not establish a new observation from the current trial.

A source index connects slide claims to passages, quantitative table cells and extracted figures. The audit checks each chart’s workbook and cache, the physical slide geometry, the speaker text and the total speaking duration.

## Worked offline trial

The demo writes a rice drought paper, builds a two-page presentation and reopens its timed notes and 0.72 t/ha yield change. The fixture creates all teaching materials at runtime in a disposable working directory. Its final check reads the actual published presentation and inspects the result receipt.

Open delivery includes the editable PPTX, `slide_audit.json`, `speaker_notes.md`, `evidence_map.json`, `reproduce.py` and the result receipt.
A table regression compares drought and irrigation, checks each cited measurement and reopens all three rules. Swapped treatments, a changed sign, a different unit or a fourth rule invalidate the comparison. Contrast tests check the unrounded WCAG threshold of 4.5 for native text, including table cells and chart labels. Text photographed in a figure needs visual review.
The PDF intake tests cover wrapped author references, line-end hyphens and typographic ligatures. The index retains physical page numbers. The replay and transcript tests exercise changed input records, altered companion files and restricted publication.
The working directory also holds the evidence index, selected crops and the wireframe review.

## Six offline synthetic probes

These are local fault injections against small, synthetic agronomy cases. They provide reproducible checks of the stated behaviors and make no claim about an external ranking or a hidden evaluation.

| Probe | Evidence and expected behavior |
|---|---|
| 1. Empty field intake | Inspect and initialize an empty source. Both actions return 0 and produce a digest and a starter plan in scratch, leaving input and publication untouched. |
| 2. `test_delivery.TalkDelivery.test_disk_geometry_notes_and_numeric_tampering` | Alter a saved slide, speaker note or number. The result must disagree with the evidence and slide plan. |
| 3. `test_native.NativeCropCharts.test_signed_workbook_edit_fails_even_with_unchanged_chart_cache` | Reverse an embedded yield measurement while retaining the chart cache. The workbook check must reject the mismatch. |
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

Conversion has a 30-second timeout. A separate offline run used LibreOffice 26.8.3.1 and PyMuPDF. The rice drought demo produced two slides with speaker notes, a two-page PDF and two 1800 × 1013 PNG previews. Reopening the deck recovered the reported 0.72 t/ha yield change. Each page image decoded successfully and the recorded SHA-256 hashes matched the PDF and both images. These observations describe this synthetic fixture and local font environment.

## Interpretation and limitations

The file reads extractable PDF text and raster figures. Scanned passages, uncaptured vector artwork and unsupported fonts need a source-aware human review. A 300 DPI crop documents the rasterization scale, not the original instrument resolution.

Source and artifact hashes tie the review to specific files. The change record identifies the published evidence, and the uncertainty field explains the boundaries of verification. Required outputs and typed answers remain subject to the contract even when publication is open. Optional rendering advisories appear in warnings. Review visual quality and agronomic interpretation with the study team before presenting.
