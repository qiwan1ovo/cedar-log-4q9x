# Trellis Layout field validation

## Agronomy use case

Use this package to adapt a crop trial deck to an institutional master or conference theme.
Identify the study draft and the target layout before reflowing its text and figures.
Record growth stages, treatment labels, numbers and image crops that must survive the transfer.
Keep the page sequence and the relationship between each observation and its supporting chart.
A slide template defines presentation geometry. The study draft supplies the agronomic evidence.

The inventory records draft and template roles, protected artwork and native slots. Verification compares each saved placeholder with its chosen layout, checks data and notes against the draft, and compares protected template parts byte for byte.

## Worked offline trial

The demo creates a wheat maturity draft and a separate faculty master, migrates the slides and reopens the 6.3 t/ha observation and explicit title geometry. The fixture creates all teaching materials at runtime in a disposable working directory. Its final check reads the actual published presentation and inspects the result receipt.

Open delivery includes the editable deck, `transfer_audit.json`, `speaker_notes.md`, `evidence_map.json`, `reproduce.py` and the result receipt.
The speaker copy distinguishes source notes from suggested cues. The object map traces native tables, charts and pictures to draft shape IDs or named trial columns. The replay file contains the approved plan and checks every source digest before rebuilding in separate directories.

A synthetic rice comparison exercises wet and dry SPAD readings in a native three-rule table and a multi-series chart. The checks reopen the worksheet and category cache, preserve plot codes 001 and 002 and retain measured zero. Separate tests challenge a changed line weight and an edited workbook. Another run reconstructs the same deck and companion files with the approved plan, then rejects modified observations.
Read each page’s fit, contrast, picture, number, chart and placeholder checks in the transfer audit.

## Six offline synthetic probes

These are local fault injections against small, synthetic agronomy cases. They provide reproducible checks of the stated behaviors and make no claim about an external ranking or a hidden evaluation.

| Probe | Evidence and expected behavior |
|---|---|
| 1. Empty field intake | Inspect and initialize an empty source. Both actions return 0 and produce a digest and a starter plan in scratch, leaving input and publication untouched. |
| 2. `test_transfer.LayoutMigration.test_strip_of_placeholder_geometry_is_rejected` | Remove the stored position and extent of a populated placeholder. The saved slide must fail the geometry audit. |
| 3. `test_transfer.LayoutMigration.test_source_and_artifact_drift` | Alter a measurement, theme, automatic resizing setting or original input. Verification must detect the changed evidence. |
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

A separate offline run used LibreOffice 26.8.3.1 and PyMuPDF. The template migration demo produced a one-page PDF and a 1440 × 1080 PNG preview. The page image decoded successfully. The PDF page count matched the slide count and both file hashes matched the preview map and published evidence. The geometry checks separately inspect placeholder transforms and title alignment. These observations describe this synthetic fixture and local font environment.

## Interpretation and limitations

Text fit is a geometric estimate and depends on installed fonts. Closely spaced chart labels, ornate backgrounds and grouped art require visual review. Source artwork with groups should be ungrouped in an approved working copy before migration.

Source and artifact hashes tie the review to specific files. The change record identifies the published evidence, and the uncertainty field explains the boundaries of verification. Required outputs and typed answers remain subject to the contract even when publication is open. Optional rendering advisories appear in warnings. Review visual quality and agronomic interpretation with the study team before presenting.
