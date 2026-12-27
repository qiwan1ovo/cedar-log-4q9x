# From the scientific protocol to a test population

Harvest Trace applies the same provenance checks to materials, chemical, biological and field measurements. Agricultural signals in input names, headers and units select field wording. Other studies receive neutral report and figure labels. The terminology does not change sample selection or the estimator.

Review `harvest_digest.md` and the starter after `inspect`. Save the approved study plan and call `run --spec /app/work/study_spec.json`. The [operating manual](../MANUAL.md) also documents `inspect`, `init`, `build`, `verify` and `finalize` as separate steps. Read the JSON summary's wide-table dimensions alongside the first question's `N` and each entry in `tests`.

## Declare the experimental unit

Record the treatment order, experimental unit, response and units before comparing outcomes. Three leaves sampled on one randomized plot still represent one plot assignment. Aggregate within-plot subsamples according to the protocol. A split plot, a random block effect or a long seasonal trajectory may require a separate model.

For a single table with no trustworthy key, set `"identity": null`. The original data-row ordinal becomes `row:1`, `row:2` and so on. Physical CSV record positions still include the header. Identical rows contribute separate observations unless a declared cleaning step removes them. Establish independence from the field notebook before interpreting a test. A roster, long paired series or separate follow-up table requires a real key.

Identifiers are text. Plot `001` and plot `1` remain distinct. The primary file belongs in `observations`. Give a named table for SQLite or a null table for CSV and TSV. For apparent mirrors, compare identifiers, occurrence counts and numeric readings. A differently sorted export must never increase the sample size. Declare a separate follow-up in `after_source`.

## Check linkage before screening

| Declared relationship | Unit on the left | Unit on the right | Check |
|---|---|---|---|
| `1:1` | Plot | Assignment | A matched key occurs once on each side. |
| `m:1` | Distinct measurements | Parent plot | Every linked child points to one parent. |
| `1:m` | Parent plot | Measured children | The right side supplies the outcome and child records. |

Use `join_key` for the common parent and `identity` for the measured child. If they coincide, inspect the record suffixes used to distinguish repeated rows. A key repeated on both sides would create an artificial product of the two counts. Resolve the source multiplicity before applying quality filters. Report unmatched keys from both tables.

Check pass flags after trimming whitespace and normalizing case. Keep missing flags distinct from positive evidence. Blank cells, NA, N/A, ND, NULL, NONE, NAN, <LOD, <LOQ, >ULOQ, 未检出 and numeric equivalents of −999 are missing. Matching ignores case and surrounding spaces. Zero remains a measurement.

## Query a snapshot and derive units

Use a closed, immutable SQLite snapshot without a write-ahead log. The connection uses read-only mode, query-only access and an authorizer for approved reads and functions. Submit one SELECT or WITH statement. Include a deterministic ordering for ties. Keep all columns needed for quality review.

```json
{
  "observations": {"file":"rice.sqlite","table":null},
  "identity": "plot_id",
  "arm": "treatment",
  "quality": "qc",
  "unit": "kg/ha",
  "sql": "SELECT plot_id, treatment, mass_g, area_m2, qc FROM plots ORDER BY plot_id",
  "derive": [
    {"column":"mass_kg","expression":"mass_g / 1000"},
    {"column":"yield_ha","expression":"mass_kg * 10000 / area_m2"}
  ],
  "reading": "yield_ha"
}
```

A mapping of new columns to arithmetic expressions is also valid. Define dependencies first. Use `col("mass g")` for an unusual header. The expression parser supports arithmetic, remainder, powers, signs and a small set of numerical functions including `abs`, `sqrt`, `log`, `log10` and `exp`. Missing operands, division by zero and nonfinite answers leave an empty reading. Attribute access and unrestricted calls are rejected.

## Define the denominator for each question

Run derivations before ordered `cleaning_steps`. Use `filter`, `deduplicate`, `impute`, `winsorize` and `bin` only with a stated reason. The cleaning ledger records row changes. Imputation and capping can change both variance and effective uncertainty. Compare conclusions with the original observed cases when the choice matters.

```json
{
  "observations": {"file": "leaf.csv"},
  "identity": null,
  "reading": null,
  "tests": [
    {"method":"describe","name":"height","reading":"height_cm"},
    {"method":"describe","name":"leaf_water","reading":"water_pct","arm":"variety"},
    {"method":"Spearman","name":"association","x_col":"height_cm","y_col":"water_pct",
     "where":{"column":"visit","op":"==","value":"heading"}},
    {"method":"ols","name":"yield_fit","reading":"yield_kg","predictors":["height_cm","water_pct"]},
    {"method":"exploratory","name":"survey"}
  ]
}
```

### Keep the cleaned observations separate from test membership

`cleaned_data.csv` preserves the eligible source records with their original business fields, joined columns, arithmetic derivations and cleaning results such as `imputed_rain_mm` or a density band. Each record appears once regardless of how many questions use it. Without a declared business key the table carries a source record number under `source_record` or a collision-safe variant. Identical independent observations keep separate record numbers. The default group comparison uses its primary eligible rows, including observations flagged for sensitivity analysis.

For explicit questions, the wide table follows source cleaning, linkage and QC. A question's `where` condition, missing predictor, incomplete pair or signed-rank zero affects that question's analysis. The member table `analyzed.csv` stacks the tested units by question. Compare `test`, `record`, `after_record`, `id`, `arm`, `before`, `after`, `value`, `x` and `tail` to the source, `members.json` and the exclusions. Its row count equals the sum of the question denominators. The cleaned and member tables have separate artifact digests and both are bound to `02-screening`.

An item in `tests` can select its own endpoint and subset. Method names ignore case. Use `type` for `method`, `x_col` and `y_col` for `x` and `y`, `group`, `by` or `group_col` for `arm`, and `outcome`, `metric` or `value` for `reading`. Conflicting declarations fail validation. A list of conditions means all must pass. The first question determines the primary denominator and p value. Use `plot_test` to select another question for the main response and diagnostic panels.

Within each question the engine checks identity, linkage, quality and subset membership, then the required measurements. For example, missing water measurements leave the height description intact. Review `original_n`, `n`, `exclusions`, `source_columns` and `members` together. An unestimable question carries a warning and `status="not_estimable"`. Its p value remains null.

The overall description uses all eligible values of the selected column. To stratify an individual description, declare its own `arm`. Each summary reports the sample SD, median, linearly interpolated quartiles, IQR, range and a two-sided Student 95% interval for the mean. A singleton has no sample SD or mean interval.

### Correlation and exploratory scans

Pearson estimates linear association. Spearman uses average ranks for ties. Both require at least three complete pairs with variation on each axis. For Spearman with three through nine pairs, the exact two-sided tail counts all labeled permutations at least as extreme in absolute rank correlation. A subset recurrence counts each tied observation separately. The independent checker enumerates permutations and compares squared rank distances. From ten pairs, the Spearman p value uses the approximate Student reference with `n - 2` degrees of freedom. Pearson uses the corresponding linear-correlation t test.

Fisher-z intervals require more than three pairs. The transformed bounds are asymmetric on the correlation scale. The stored half-width is half the distance between the back-transformed bounds. At perfect correlation the limiting interval collapses to the boundary. Treat the Spearman interval as approximate, especially for small samples and ties.

`exploratory` scans numeric measurement columns, excluding the declared key and quality flag. A column needs at least one observed value and all nonmissing values must parse numerically. Inspect numeric category codes and censored measurements before interpreting the matrix. Descriptions use the available values of each feature. Each distinct feature pair has its own complete-case denominator. The `pearson` and `spearman` lists contain raw, Holm and Benjamini–Hochberg probabilities, with a separate family for each method. The corresponding square matrices follow `columns`. Constant or insufficient pairs have null estimates. The adjustment family includes unavailable comparisons conservatively.

## Reconstruct paired estimates

For wide data, `before` and `after` are column names. For long data, supply `time`, two visit labels and one `reading`. On separate visits, identify the follow-up file explicitly. Join by object at each visit. Inspect repeated visits, incomplete pairs and additional time points individually.

The paired mean is the average of the after-minus-before differences for complete pairs. The marginal difference subtracts the mean of all qualifying baseline readings from the mean of all qualifying follow-ups. The sets can differ in both size and composition. Check `pair_n`, `before_n`, `after_n`, `mean_difference` and `marginal_difference` together.

For `paired_t`, use the sample standard deviation of differences divided by the square root of the pair count. The two-sided 95% interval half-width uses the 0.975 Student quantile with one fewer degree of freedom than the pair count. Constant differences can leave inference undefined. The signed-rank test excludes zero differences under the Wilcox convention. Its plotted identifiers follow the effective signed-rank population.

## Compare independent arms

The default analysis compares the complete eligible set with a sensitivity analysis that removes flagged within-group extremes where groups have enough observations. Review a direction reversal or a change in evidence across that analysis. Keep the prespecified primary estimate.

For two groups compare Welch and Mann–Whitney results. For multiple groups compare Welch ANOVA and Kruskal–Wallis. The default pairwise Welch family includes Holm and BH corrections with unadjusted intervals. Shapiro and median-centered Levene tests are diagnostics. A pooled Student test assumes common within-group variance. Interpreting a rank comparison as a location shift requires additional distributional assumptions.

In explicit group tests, `levels` controls direction. Otherwise the labels are sorted lexicographically. Two-arm effects follow the first label minus the second. The `groups_by_arm` map preserves a direct lookup by label. Review each arm's Shapiro–Wilk diagnostic for varying samples of size 3 through 5,000. The median-centered Levene test checks dispersion. A diagnostic p value above 0.05 does not establish normality or homoscedasticity. The requested test stays fixed.

For t tests, Cohen's d uses the pooled within-arm SD. Hedges' g uses the small-sample factor `1 - 3 / (4 df - 1)`. Mann–Whitney reports the signed rank-biserial effect `2 U / (n₁ n₂) - 1`. ANOVA and Welch ANOVA include the descriptive between-group fraction of total sum of squares. Kruskal–Wallis reports `(H - k + 1) / (N - k)` as epsilon squared, which can be negative in small samples. For three or more arms, post hoc comparisons use pooled t, Welch t or Mann–Whitney for ANOVA, Welch ANOVA or Kruskal–Wallis respectively. Holm and BH adjustment cover the pairwise family for that question.

Give each explicit question a unique name. Separate questions have no implicit common multiplicity adjustment. State the family and interpretation in the study protocol.

## Check binary outcomes and regression

Use `categorical` for descriptive event rates across two or more groups. Each rate has a 95% Wilson interval. The descriptive method leaves p unset. Use `fisher` or `chi_square` for a prespecified two-group test.

In a binary table order rows by `levels` and columns by event and non-event. The risk difference is first-row risk minus second-row risk. The odds ratio uses the ratio of diagonal products. Review excluded third codes, zero cells and empty margins. Pearson chi-square uses no continuity correction. An expected cell below five precludes this estimate. A prespecified Fisher test uses fixed margins and a two-sided probability.

OLS uses a full-rank matrix including an intercept and positive residual degrees of freedom. The QR fit uses conventional standard errors. The headline test addresses the first predictor. Review the full coefficient table and check independence of residuals against the sampling design.

The model F test addresses all slopes jointly. RMSE uses the mean squared residual over observations. The conventional coefficient variance uses residual degrees of freedom. VIF quantifies predictor collinearity. HC3 scales each residual by the inverse of one minus leverage and uses a Student reference for the reported robust p values. Leverage of one makes HC3 undefined. The plots retain every fitted observation. Cook's D above `4/n` triggers a separate sensitivity refit when enough independent rows remain. Check field notes before excluding any influential plot.

The quadratic RESET check augments the design with the squared fitted term and uses a partial F test. It needs an independent extra column and positive residual degrees of freedom. Inspect the residual Shapiro–Wilk test alongside the order and QQ panels. Exact fits, constant responses, collinearity or too few observations can leave inference undefined. Clustered samples, repeated measurements and random blocks need a suitable design-specific model.

The independent checker uses SVD least squares and auxiliary regressions for variance inflation. Narrative tokens include `{{yield_fit_r_squared}}`, `{{yield_fit_adj_r_squared}}`, `{{yield_fit_rmse}}` and `{{yield_fit_f_p}}` for the named example above.

## Verify all figures

The main `response` and `diagnostics` figures follow `plot_test`. A multi-question study also renders one `figures/<name>.svg` and one `figures/<name>.png` per analysis, subject to `allowed_files` and rendering dependencies. The SVG is native XML. PNGs use 320 DPI. Each caption ties the method and key results to that question's denominator.

| Analysis | What the figure represents |
|---|---|
| Ungrouped `describe` | A frequency histogram and a dot for each record, with mean, median, IQR and the middle 50% marked. |
| Grouped `describe` and independent comparisons | Individual observations, quartiles, median, means, estimable 95% Student intervals and group counts. Comparisons display the main p value. Open points in the default comparison mark sensitivity exclusions. |
| Correlations | Pearson shows raw coordinates and the least-squares trend. Spearman shows average ranks and a fitted rank trend. Read the p-value method and effective N beside the estimate. |
| OLS | Complete-case responses against fitted values, a 1:1 line, R², adjusted R² and RMSE. Red points identify large Cook distances. An unavailable model can still show the observed response distribution. |
| Paired tests | Lines join the two visits. The change panel summarizes the tested differences with the mean and its 95% Student interval where estimable. For Wilcoxon, this descriptive interval covers the nonzero sample's mean change. |
| Exploratory scan | All eligible features appear in the matrix. Pearson occupies the upper triangle, Spearman the lower. A per-record strip shows feature completeness. Check the individual pair denominators in `contrasts.json`. |
| Binary outcomes | Event rates by group, annotated with counts, denominators and 95% Wilson score intervals. Each colored strip records the event indicators in source order. |

The Wilson interval for event proportion `p` in `n` records has center `(p + z²/(2n))/(1 + z²/n)` and half-width `z sqrt(p(1−p)/n + z²/(4n²))/(1 + z²/n)`, where `z` is the standard normal 0.975 quantile. The interval describes one group's rate. The Fisher or chi-square p value addresses the group comparison.

The diagnostic panels show residual order and normal quantiles. They use fitted residuals for OLS, deviations from a raw or ranked trend for correlations, centered feature availability for exploratory data and within-group centering for other measurements. Compare the tested members with the SVG `observation-<record>` markers, PNG population metadata and analyzed-table SHA-256. For heatmaps also check the feature count. `engine/recheck_harvest.py` independently recomputes the rows, estimates and figure populations.

## Bind measured claims to the report

`narrative` takes flat `values.json` tokens and rejects literal numbers, unknown names and malformed braces. For numbered sections, method constants and image references, supply a scratch-relative `report_template` or use `run --report-template FILE`. In the example above, `{{yield_fit_r_squared:.4f}}` formats the model fit, `{{values.association_p}}` reads a p value, and `{{reconciliation.metrics_reconciled}}` reports mandatory agreement. A fixed-point format that would hide a nonzero estimate falls back to `.6g`. Confirm authored design constants against the protocol.

Each image reference must identify a figure produced for the edition. The machine-generated appendix records sources, cleaning, statistical results, assumptions, effect sizes, SQL checks and figures. The report checkpoint binds the template and generated evidence. Replay with `reproduce.py` restores the template alongside the approved study plan. See [publication contracts](contracts.md) for paths, flags and release conditions.
