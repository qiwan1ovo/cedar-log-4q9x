# Furrow Cells validation record

## Wheat light intensity and leaf temperature

A wheat station records plot 001 in more than one batch. One harvest exports printing-style exponents, another reports a nondetect, and one temperature is followed by a dispersion. A defensible cleaning decision keeps the original coordinates and accounts for each source row.

A field manager supplies measurement definitions. A data steward resolves collisions and unit discrepancies. An analyst reviews sensitivity to exclusions before modeling.

## Evidence and review

The default edition contains cleaned measurements, quarantined rows, both lineage tables, four quality ledgers, a Markdown report, the approved plan, replay script and result receipt.

Trace the light reading from the source column through the scale factor into the cleaned value. In a second pass, inspect the bound column and source inequality. Count duplicate groups separately from excluded rows.

The input manifest keeps every source digest. The independent ledger reader checks raw row and column coordinates, exact original text and arithmetic against the accepted data. It also verifies each retained output position and dispersion.

The release contract distinguishes files that must be present from files allowed for publication. An empty allowlist leaves the full edition visible. A nonempty allowlist can restrict which supporting details leave the working directory. Preserve the original evidence until the reviewer has reconciled the selected artifacts with the receipt.

An operator may supply additional computed JSON values at finalization. Status, source hashes and scientific ledgers remain controlled by the engine. An unresolved field is recorded under `output_contract_check.needs_agent_mapping`. A mapping must satisfy the supplied type and any applicable field constraints.

## Six offline synthetic probes

The following checks are local exercises. They provide no estimate of performance on unseen agricultural trials or external evaluations.

| Probe | Fault or challenge | Condition required to pass |
|---|---|---|
| 1 | Inspect and initialize an empty study directory. | Both commands succeed, write a digest and starter, and leave input and publication untouched. |
| 2 | Replace a cleaned measurement while retaining its field identifier. | The recomputed value and published table disagree. |
| 3 | Reassign a cell coordinate in the lineage table. | Original field, physical row and column no longer identify the same cell. |
| 4 | Omit the station and wheat SPAD summary, then supply a mean as text. | The receipt lists unresolved keys and then the type error. |
| 5 | Compute the mean from two measured plots and finalize twice. | Correct values, hashes and an identical repeat receipt are required. |
| 6 | Attempt to overwrite protected fields, traverse the working path and change the issued ledger. | Each unsafe action must be rejected. |

Probes 2 and 3 execute selected domain tests from the local suite. The other probes exercise command-line intake and the common contract adapter. The temporary field ledger used for contract checks is an external synthetic deliverable. The smoke example exercises the entire scientific workflow separately.

## Additional coverage

`tests/test_harvest.py` covers batch keys, decimal commas, detection limits, superscripts, molar conversion, offsets, source drift and all four duplicate policies.

The synthetic wheat run checks an instrument limit, a protected zero, an ambiguous date, the temperature spread and an independent replay. A temporary strip chart omits censored values.

From the package directory run the probe script, smoke workflow and full independent suite.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Review the actual test summary for failures, errors and skipped cases. The scripts create their materials in local temporary directories. Their generated tables and images are disposable.

## Interpretation and recovery

Select one observation table when multiple files or SQLite relations are present. Confirm the delimiter and encoding from intake. Restore the original source or rerun initialization after a documented correction.

Review physical line numbers for source records that contain embedded newlines. Published rows count logical CSV records, including the header. A missing output coordinate is expected for an isolated or collapsed row.

Instrument limits, analyte molar mass, unit conventions and laboratory precedence require external evidence. A flagged extreme remains an observed result. Statistical analysis and decisions about censoring belong in the later study protocol.
