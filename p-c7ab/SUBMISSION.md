# Canopy Ink validation record

## Rice nitrogen pathways with reusable flag-leaf motifs

A rice treatment series uses separate SVG files for the experimental panels and the leaf icon. A label spans two text fragments. Several instances of the same icon share a definition. An inhibition bar distinguishes a blocked pathway from a positive response.

The illustrator provides the source vectors and asset declarations. The crop scientist confirms terminology and connector semantics. A production reviewer checks visual alignment and the requested print formats.

## Evidence and review

The open edition includes corrected panels, available preview images, detailed per-panel checks, a Markdown table, reusable style and asset settings, the approved plan and a replay script.

Begin with the treatment label and verify its whole-word replacement across text fragments. Follow the arrow to its endpoint. Count visible instances of the registered leaf symbol and review inherited opacity at the destination.

Verification reconstructs the expected series from source files and the locked plan. The reconstructed outputs are checked against the files on disk, with separate terms, instance counts and renderer details.

The release contract distinguishes files that must be present from files allowed for publication. An empty allowlist leaves the full edition visible. A nonempty allowlist can restrict which supporting details leave the working directory. Preserve the original evidence until the reviewer has reconciled the selected artifacts with the receipt.

An operator may supply additional computed JSON values at finalization. Status, source hashes and scientific ledgers remain controlled by the engine. An unresolved field is recorded under `output_contract_check.needs_agent_mapping`. A mapping must satisfy the supplied type and any applicable field constraints.

## Six offline synthetic probes

The following checks are local exercises. They provide no estimate of performance on unseen agricultural trials or external evaluations.

| Probe | Fault or challenge | Condition required to pass |
|---|---|---|
| 1 | Inspect and initialize an empty study directory. | Both commands succeed, write a digest and starter, and leave input and publication untouched. |
| 2 | Change the required motif count to force underuse and overuse. | Observed instance totals no longer match the locked series declaration. |
| 3 | Remove the inhibition marker from a response pathway. | A connector with changed biological meaning fails the pathway check. |
| 4 | Omit the station and wheat SPAD summary, then supply a mean as text. | The receipt lists unresolved keys and then the type error. |
| 5 | Compute the mean from two measured plots and finalize twice. | Correct values, hashes and an identical repeat receipt are required. |
| 6 | Attempt to overwrite protected fields, traverse the working path and change the issued ledger. | Each unsafe action must be rejected. |

Probes 2 and 3 execute selected domain tests from the local suite. The other probes exercise command-line intake and the common contract adapter. The temporary field ledger used for contract checks is an external synthetic deliverable. The smoke example exercises the entire scientific workflow separately.

## Additional coverage

`tests/test_series_edition.py` covers declared counts and missing artwork. `tests/test_canopy.py` checks connectors, style scope and source drift. `tests/test_portable_vector.py` checks paints and symbol references. `tests/test_no_render.py` exercises the renderer chain.

The offline example draws a rice panel and icon dynamically, generates a small PNG swatch and checks the revised Flag leaf wording. It independently reads the delivered SVG, the one visible icon use and the replay script.

From the package directory run the probe script, smoke workflow and full independent suite.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Review the actual test summary for failures, errors and skipped cases. The scripts create their materials in local temporary directories. Their generated tables and images are disposable.

## Interpretation and recovery

When a panel is missing, inspect drawing_tasks.json and supply reviewed artwork. If an expected motif is missing or repeated, check the slot and instance hierarchy. Restore broken local references before rebuilding.

Magnify the panel around node edges, arrowheads, unit exponents and subscript baselines. A missing preview carries an explicit warning when the contract only requires vectors. Mandatory bitmaps need actual render evidence.

A successful structural comparison cannot confirm every rasterized glyph or all font substitutions. The package preserves approved new artwork supplied by the operator. It does not generate missing biological observations or validate the scientific truth of a diagram.
