# From the rice field protocol to a test population

## Declare the experimental unit

Record the treatment order, experimental unit, response and units before comparing outcomes. Three leaves sampled on one randomized plot still represent one plot assignment. Aggregate within-plot subsamples according to the protocol. A split plot, a random block effect or a long seasonal trajectory may require a separate model.

Identifiers are text. Plot `001` and plot `1` remain distinct. The primary file belongs in `observations`. Give a named table for SQLite or a null table for CSV and TSV. For apparent mirrors, compare identifiers, occurrence counts and numeric readings. A differently sorted export must never increase the sample size. Declare a separate follow-up in `after_source`.

## Check linkage before screening

| Declared relationship | Unit on the left | Unit on the right | Check |
|---|---|---|---|
| `1:1` | Plot | Assignment | A matched key occurs once on each side. |
| `m:1` | Distinct measurements | Parent plot | Every linked child points to one parent. |
| `1:m` | Parent plot | Measured children | The right side supplies the outcome and child records. |

Use `join_key` for the common parent and `identity` for the measured child. If they coincide, inspect the record suffixes used to distinguish repeated rows. A key repeated on both sides would create an artificial product of the two counts. Resolve the source multiplicity before applying quality filters. Report unmatched keys from both tables.

Check pass flags after trimming whitespace and normalizing case. Keep missing flags distinct from positive evidence. Empty measurements, ND, censored readings and numerically equivalent sentinel codes do not supply a measured response. Zero does.

## Query a snapshot and derive units

Use a closed, immutable SQLite snapshot without a write-ahead log. The connection uses read-only mode, query-only access and an authorizer for approved reads and functions. Submit one SELECT or WITH statement. Include a deterministic ordering for ties. Keep all columns needed for quality review.

```json
{
  "observations": {"file":"rice.sqlite","table":null},
  "sql": "SELECT plot_id, treatment, mass_g, area_m2, qc FROM plots ORDER BY plot_id",
  "derive": [
    {"column":"mass_kg","expression":"mass_g / 1000"},
    {"column":"yield_ha","expression":"mass_kg * 10000 / area_m2"}
  ],
  "reading": "yield_ha"
}
```

A mapping of new columns to arithmetic expressions is also valid. Define dependencies first. Use `col("mass g")` for an unusual header. The expression parser supports arithmetic, remainder, powers, signs and a small set of numerical functions including `abs`, `sqrt`, `log`, `log10` and `exp`. Missing operands, division by zero and nonfinite answers leave an empty reading. Attribute access and unrestricted calls are rejected.

## Reconstruct paired estimates

For wide data, `before` and `after` are column names. For long data, supply `time`, two visit labels and one `reading`. On separate visits, identify the follow-up file explicitly. Join by object at each visit. Inspect repeated visits, incomplete pairs and additional time points individually.

The paired mean is the average of the after-minus-before differences for complete pairs. The marginal difference subtracts the mean of all qualifying baseline readings from the mean of all qualifying follow-ups. The sets can differ in both size and composition. Check `pair_n`, `before_n`, `after_n`, `mean_difference` and `marginal_difference` together.

For `paired_t`, use the sample standard deviation of differences divided by the square root of the pair count. The two-sided 95% interval half-width uses the 0.975 Student quantile with one fewer degree of freedom than the pair count. Constant differences can leave inference undefined. The signed-rank test excludes zero differences under the Wilcox convention. Its plotted identifiers follow the effective signed-rank population.

## Compare independent arms

The default analysis compares the complete eligible set with a sensitivity analysis that removes flagged within-group extremes where groups have enough observations. Review a direction reversal or a change in evidence across that analysis. Keep the prespecified primary estimate.

For two groups compare Welch and Mann–Whitney results. For multiple groups compare Welch ANOVA and Kruskal–Wallis. The default pairwise Welch family includes Holm and BH corrections with unadjusted intervals. Shapiro and median-centered Levene tests are diagnostics. A pooled Student test assumes common within-group variance. Interpreting a rank comparison as a location shift requires additional distributional assumptions.

Give each explicit question a unique name. Separate questions have no implicit common multiplicity adjustment. State the family and interpretation in the study protocol.

## Check binary outcomes and regression

In a binary table order rows by `levels` and columns by event and non-event. The risk difference is first-row risk minus second-row risk. The odds ratio uses the ratio of diagonal products. Review excluded third codes, zero cells and empty margins. Pearson chi-square uses no continuity correction. An expected cell below five precludes this estimate. A prespecified Fisher test uses fixed margins and a two-sided probability.

OLS uses a full-rank matrix including an intercept and positive residual degrees of freedom. The QR fit uses conventional standard errors. The headline test addresses the first predictor. Review the full coefficient table and check independence of residuals against the sampling design.

## Verify both figures

`plot_test` selects the population for both plots. Paired points represent after minus before. Binary points represent the event indicator. Regression points represent complete-case responses. The default group plot marks sensitivity exclusions within the primary population.

Compare every plotted object and record position to `members.json`. The diagnostic panels show residual order and normal quantiles, using fitted residuals for regression and within-group centering otherwise. Reopen the source to verify denominators, interval half-widths, test probabilities and the published SVG and PNG evidence.
