# Methods for replicated crop measurements

## Observation and role decisions

Identify the experimental unit from the allocation sheet. A cultivar may have repeated plants per pot, technical repeats per plant or measurements at several visits. Define which row represents one independent unit before choosing a test. Preserve planting block, irrigation treatment and plot identifier even when only a subset enters the current model.

The explicit plan uses `column_roles`. Keep identifiers as text, treatment codes as factors and measured values as numeric. A column containing two to six distinct integer values may encode a treatment. Review this warning against the field dictionary. Numeric measurements can legitimately have few values.

The selected source can be CSV, TSV or an immutable SQLite snapshot. A single SELECT or WITH may project or join ordinary tables and read-only views using approved deterministic functions (including `IIF`, `GROUP_CONCAT`, `SQRT`, `POW`, `LOG`, `FLOOR`, `CEIL`, window and date functions). Per-question `"where"` filters apply validated declarative comparisons without `eval`. The read-only metadata allowlist includes table_info, table_xinfo, foreign_key_list, index_list, database_list, table_list and query_only. Close writers and checkpoint the database first. A pending write-ahead log or active journal can make a snapshot incomplete.

## Derived quantities and quality

A `derive` mapping evaluates declared expressions in order. For example, `dry_g = fresh_g * (1 - water_pct / 100)` assumes water percentage on a wet-mass basis. Confirm that convention before interpreting a yield conversion. Decimal column names or names with spaces can be referenced using `col('mass g')`. Only approved arithmetic and numeric functions are accepted. Missing operands and invalid numeric domains produce blank results.

The quality ledger separates missing items, type mismatches, duplicate observations and outlier flags. Exact copies and recurring identifiers have different meanings. A repeated identifier can be the intended link between visits. `drop_exact` applies to copied source rows. Preserve missing observations as blanks and measured zeroes as numbers.

For four or more measurements, inclusive quartiles define the lower and upper Tukey fences at 1.5 times the interquartile range beyond Q1 and Q3. The modified Z score uses 0.67449 times the deviation from the median divided by the median absolute deviation. Values with absolute score above 3.5 are flagged. A zero denominator leaves this score undefined. Flags prompt a review of field notes without changing the observation.

## Method selection

| Question | Method and interpretation |
|---|---|
| Distribution within a plot group | `describe` reports count, mean, sample spread, median and range |
| Two independent treatment means | `welch_t` allows unequal variance, `student_t` pools variance |
| Two independent rank distributions | `mann_whitney` compares ranks |
| Several group means | `anova` or `welch_anova`, with the variance model declared beforehand |
| Several rank distributions | `kruskal` followed by the recorded pairwise family |
| Repeated measurements | `paired_t` on complete differences or `wilcoxon` on nonzero differences |
| Association | `pearson` for linear correlation, `spearman` for monotone rank association |
| Multiple categorical states | `chi_square` on an r-by-c table, with Cramér's V and expected-count diagnostics |
| Binary counts | `fisher` for a two-by-two comparison, with declared event and group orientation |
| Continuous covariates | `ols` with intercept, HC3 errors, leverage diagnostics and specification checks |

Correlation intervals use Fisher's transformation when estimable. Interpret the interval for a rank coefficient as approximate. Holm adjustment covers the correlation questions in the plan. Group post hoc families remain specific to their question. A small p value does not quantify agronomic importance.

For paired data, supply `subject` and either before/after columns or a time column and ordered visits. Duplicate visits cannot establish a unique pair. The trial plan takes after minus before. All complete changes, including zeros, enter n, the mean, median, t interval and normality review. Wilcoxon uses only nonzero_n nonzero changes for its rank statistic and rank-biserial effect. An all-zero sample has no signed-rank test. An unpaired difference of marginal means has a different denominator.

Regression checks include Cook's distance above 4/N, an influence refit and RESET-2. Compare the direction and magnitude of coefficients across the reported fits. An influential plot can be a real biological response. Inspect its source sheet before considering exclusion.

### Reading effect sizes

Cohen's d uses pooled sample SD. Hedges' g applies the exact correction J(ν) = Γ(ν/2) / [√(ν/2) Γ((ν−1)/2)] with ν = n₁+n₂−2. The noncentral t interval targets the population standardized contrast under a common-variance model, including when the raw mean interval uses Welch standard errors. Paired dz uses the sample SD of changes and gz uses ν = n−1. Zero SD prevents standardization. J requires ν > 1.

Mann–Whitney reports U for the first group and Cliff's δ = 2U/(n₁n₂)−1. The matched rank-biserial coefficient is (W⁺−W⁻)/(W⁺+W⁻). For rank tests, a mean interval describes a separate parameter. For ANOVA and Welch ANOVA, η² is descriptive between-group SS divided by total SS. Kruskal–Wallis uses rank ε² = H/(N−1). Omnibus tests have no single directional contrast. Their post hoc tables show pairwise mean differences, pointwise Welch intervals and pooled g alongside the declared comparison test and within-question Holm adjustment.

### Quality and sensitivity

Audit raw values before evaluating formulas. A missing operand or invalid domain creates a separate `derived_missing_or_domain` entry. Default missing tokens include blank cells, `NA`, `N/A`, `#N/A`, `NULL`, `ND`, `<LOD`, `-999`, `NAN`, `?`, `MISSING` and `.` (measured zero is never missing, and categorical labels such as `"none"` are preserved unless explicitly listed in `missing_codes`). The same raw record can trigger both outlier rules, but the sensitivity refit removes the union of flagged records once. For multivariable OLS, influence sensitivity is governed by the Cook's D > 4/N `refit`, while `outlier_sensitivity` checks univariate outcome outliers rather than taking an IQR union across all predictors. Exact copies are assessed separately. Cross-check every removal against the original records before deciding whether it represents an error.

### Chart selection

Each question renders a deterministic figure matched to its statistical design (`boxplot_jitter_ci` for group comparisons, `distribution_strip_ci` for descriptive outcomes, `paired_slope_and_diff` for paired designs, `scatter_trend` for correlations, `ols_residuals_and_cooks` for regression diagnostics, `stacked_contingency` for contingency tables, and `unavailable_summary` when data support is insufficient), with Matplotlib native SVG/PNG/PDF export and an automatic pure-SVG fallback. Chart type and rationale are recorded in both `analysis_evidence.json` and `interpretation.md`.

## Exploration and independent verification

A default `auto` plan and `screen` consider up to 24 eligible comparisons and rank correlations in field order. Completeness, group support and variation determine eligibility. One Holm family covers all estimable exploratory tests. A named auto item explicitly requested alongside other questions retains the single-comparison behavior. Prespecified questions alone trigger no screen. Screening results need validation in a separate trial.

The independent check reopens each projection and rebuilds member lists, intervals, primary effects, test statistics, degrees of freedom, probabilities and Holm families. It recomputes outlier and exact-copy refits separately. A second linear algebra path checks HC3 coefficients and influence. The full audit compares regenerated publication bytes to the stored edition. It cannot detect an incorrect treatment assignment that was already present in the original field sheet.
