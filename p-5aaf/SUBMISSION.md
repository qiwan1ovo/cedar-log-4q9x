# Harvest Trace validation record

## Two SPAD visits in a rice field trial

A rice trial has one incomplete baseline and one plot with identical readings at both visits. The follow-up table may be shuffled. A row-wise subtraction or a single global count would confuse visit coverage with the effective statistical sample.

The agronomist identifies the experimental unit and the analyst locks the test family. A second reviewer checks visit alignment, sample counts and the interpretation of the planned contrast.

## Evidence and review

The open release contains analysis and exclusion tables, membership, source reconciliation, contrasts, metric values, findings, response figures, diagnostic figures, the exact study specification and a replay script.

Start with a statement in the findings. Locate its key in values.json, check the direction and uncertainty in contrasts.json, then match the included identifiers to the source record numbers and quality log.

Independent verification reopens the source tables and reconstructs exclusions and per-test membership. It checks probability values, interval half-widths, group denominators and the identifiers attached to the response plot.

The release contract distinguishes files that must be present from files allowed for publication. An empty allowlist leaves the full edition visible. A nonempty allowlist can restrict which supporting details leave the working directory. Preserve the original evidence until the reviewer has reconciled the selected artifacts with the receipt.

An operator may supply additional computed JSON values at finalization. Status, source hashes and scientific ledgers remain controlled by the engine. An unresolved field is recorded under `output_contract_check.needs_agent_mapping`. A mapping must satisfy the supplied type and any applicable field constraints.

## Six offline synthetic probes

The following checks are local exercises. They provide no estimate of performance on unseen agricultural trials or external evaluations.

| Probe | Fault or challenge | Condition required to pass |
|---|---|---|
| 1 | Inspect and initialize an empty study directory. | Both commands succeed, write a digest and starter, and leave input and publication untouched. |
| 2 | Change the p value, confidence interval width or denominator independently of the recorded hashes. | Recalculation from the original field observations exposes the inconsistent estimate. |
| 3 | Insert an unknown metric token, malformed braces or an unbound numerical claim. | The narrative cannot be traced to the approved metric table. |
| 4 | Omit the station and wheat SPAD summary, then supply a mean as text. | The receipt lists unresolved keys and then the type error. |
| 5 | Compute the mean from two measured plots and finalize twice. | Correct values, hashes and an identical repeat receipt are required. |
| 6 | Attempt to overwrite protected fields, traverse the working path and change the issued ledger. | Each unsafe action must be rejected. |

Probes 2 and 3 execute selected domain tests from the local suite. The other probes exercise command-line intake and the common contract adapter. The temporary field ledger used for contract checks is an external synthetic deliverable. The smoke example exercises the entire scientific workflow separately.

## Additional coverage

`tests/test_methods.py` covers cardinality, paired populations, dense and sparse tables, regression, diagnostics and raw statistical checks. `tests/test_study.py` exercises mirror conflicts, quality flags, checkpoint drift and metric substitution. `tests/test_analysis_inputs.py` checks restricted SQL and arithmetic.

The offline rice example generates six plot records. Five pairs contribute to the paired mean and four nonzero pairs enter the signed ranks. The script checks the exact plotted identifiers, both graphics formats and replayed contrasts.

From the package directory run the probe script, smoke workflow and full independent suite.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Review the actual test summary for failures, errors and skipped cases. The scripts create their materials in local temporary directories. Their generated tables and images are disposable.

## Interpretation and recovery

Inspect raw multiplicities before removing failed readings. For a disputed mirror, compare its original keys and duplicate counts. For a publication mismatch, compare the analysis and report checkpoints before generating a new edition.

A lower p value after removing an extreme plot does not justify choosing the filtered analysis. Report any change of direction and retain both sets of identifiers. Check how many plots each contrast actually compared.

The investigator must justify independence, matching keys, the estimand and the direction of an effect. Diagnostics cannot establish randomization. Repeated field plots across several seasons may need an explicit mixed model beyond these comparisons.
