# Landrace Inference · evidence for crop-trial comparisons

## Field question

A wheat breeder has a plot ledger containing cultivar codes, two flag-leaf SPAD readings, moisture measurements and a disease score. The codes are integers. One late visit is missing, a technician copied one record twice, and several low readings are genuine zeroes. The investigator wants to compare cultivars, estimate within-plot change and check whether a fitted association depends on a single influential plot.

Those questions need different sets of observations. Dropping every row with a missing cell would remove valid information from unrelated questions. Treating all surviving cells as independent plants would inflate the apparent replication. The toolbox retains raw record identities, assigns column roles and records the observations used by each analysis.

## From the ledger to an estimate

Inspection builds a column inventory and an editable starter in scratch. It can run before measurements arrive. In the explicit-plan workflow the analyst selects the source, confirms column roles and names each question. Low-cardinality integers trigger review. Exact record copies and repeated subject identifiers are recorded separately so that a second visit can be distinguished from an accidental duplicate.

The tool reads local CSV, TSV and closed SQLite databases. A database projection permits a bounded read-only query or one of seven metadata operations. Write-ahead logs and active journals require a clean snapshot before use. A derived dry-mass column can combine fresh mass and measured water percentage. Missing operands and division by zero produce an empty value. Measured zero remains an observation.

A single plan can contain descriptive summaries, an exploratory choice and 13 inferential methods. Two independent arms support Welch, pooled-variance and rank comparisons. Several treatment levels support ordinary and Welch analysis of variance and Kruskal–Wallis. Paired questions align plants or plots by subject and visit before calculating change. Paired t and signed-rank results retain their own denominators. Signed ranks exclude zero differences.

Pearson and Spearman coefficients carry correlation-family Holm adjustments and Fisher-z intervals where available. Multi-category disease counts support a contingency test with Cramér's V and expected-cell diagnostics. Two-by-two event counts support exact Fisher inference. Linear regression reports HC3 standard errors, influence measures, an influence refit where possible and RESET-2 diagnostics. The declared group order and measurement units remain essential to interpretation.

## Evidence for a reviewer

An open explicit plan delivers the selected raw snapshot, cleaned observations, a four-part quality ledger, descriptive summaries and post hoc results as five CSVs. It also delivers assumptions, analysis evidence, editable SVG figures, a written interpretation and replay material. The quality ledger distinguishes missingness, duplicates, mismatches and outliers. Both Tukey and modified Z flags are retained for review. No automatic exclusion follows from a flag.

The independent calculation reopens source records and reconstructs analysis membership. It checks group denominators and means, complete-pair differences, contingency counts and correlations. A separate least-squares calculation checks regression coefficients. The full audit also compares regenerated files with the stored edition. Figure digests in the analysis evidence connect the visual summaries to the questions that generated them.

## Offline synthetic probes

Run `python3 -B audit/tool_probes.py` in the package directory. The six probes exercise the following behavior. The two scientific fault cases reuse the corresponding named unit tests to keep their original setup and assertions.

| Probe | Injected condition | Expected evidence |
|---|---|---|
| 1 | Empty field directory | Inspection and initialization succeed with a starter and digest, leaving source and publication empty |
| 2 | Altered cultivar means | Reverification rejects the rewritten estimate |
| 3 | Rewritten raw SPAD readings | The original analysis plan cannot validate the changed input |
| 4 | Missing station and denominator, followed by a mean supplied as text | The result remains partial and identifies the unresolved or mistyped fields |
| 5 | An analyst computes the count and mean from two wheat plots and applies the same overlay twice | Both runs retain an identical receipt, correct values and source hashes |
| 6 | Attempts to override status, traverse a parent directory and alter the published ledger | Protected operations and modified evidence fail the final gate |

The short example runs with `python3 -B fixtures/smoke_check.py`. Run `python3 -B -m unittest discover -s tests -v` for the full local suite, including simultaneous methods, safe database access, invalid roles and tampered figures. The probes use synthetic material. They provide no external evaluation score.

## Interpretation boundary

A field ledger can contain a correctly recorded extreme observation. An analyst should revisit the sampling log, weather and treatment assignment before excluding it. Exploratory questions are labeled and selected by data support. Confirmatory claims need a prespecified design and appropriate replication. Repeated visits, nested blocks and spatial dependence may call for a model beyond this toolbox.
