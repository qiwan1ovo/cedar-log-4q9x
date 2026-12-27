"""Independent checks for estimates, model diagnostics and multiple-testing families."""
import sys
sys.dont_write_bytecode = True

import itertools
import math
import statistics as stat
import warnings
from collections import Counter
from functools import lru_cache


def require(condition, label):
    if not condition:
        raise ValueError("Independent statistical check failed for " + label)


def equal(actual, target, label, rel=1e-8, absolute=1e-10):
    if target is None:
        require(actual is None, label)
    elif isinstance(target, (float, int)):
        require(type(actual) in (int, float) and math.isclose(actual, target, rel_tol=rel, abs_tol=absolute), label)
    elif isinstance(target, (tuple, list)):
        require(isinstance(actual, list) and len(actual) == len(target), label)
        for i, (x, y) in enumerate(zip(actual, target)):
            equal(x, y, f"{label}[{i}]", rel, absolute)
    else:
        require(actual == target, label)


def check_summary(row, seq, stats):
    mean, n = stat.mean(seq), len(seq)
    sd = stat.stdev(seq) if n >= 2 else None
    q1, median, q3 = stat.quantiles(seq, n=4, method="inclusive") if n > 1 else [seq[0]] * 3
    for k, value in (("n", n), ("mean", mean), ("sd", sd), ("min", min(seq)), ("max", max(seq)),
                     ("q1", q1), ("q3", q3), ("median", median), ("iqr", q3-q1)):
        equal(row[k], value, "description " + k)
    if n <= 1 or stats is not None:
        half = float(stats.t.ppf(.975, n-1)) * sd / math.sqrt(n) if n > 1 else None
        equal(row["ci_half_width"], half, "mean half-width")
        equal(row["interval"], [mean-half, mean+half] if n > 1 else None, "mean interval")
    else:
        half = row["ci_half_width"]
        equal(row["interval"], [mean-half, mean+half], "mean interval")
        if sd:
            equal(student_p(half * math.sqrt(n) / sd, n-1), .05, "Student coverage", 1e-6)


@lru_cache(maxsize=96)
def permuted_scores(left, right):
    """Enumerate all n! reassignments. Squared distances differ from covariance by a fixed offset."""
    constant = sum(x*x for x in left + right)
    return Counter(abs(constant - sum((x-y)**2 for x, y in zip(left, perm)))
                   for perm in itertools.permutations(right))


def centered_ranks(xs):
    positions = {}
    for i, x in enumerate(sorted(xs), 1):
        positions.setdefault(x, [i, i])[1] = i
    return [sum(positions[x]) - len(xs) - 1 for x in xs]


def student_p(t, df):
    """Independent Student tail integration for offline checks without scientific libraries."""
    if not t:
        return 1.
    # Integrate after rescaling so that narrow large-df distributions still span several panels.
    limit = math.atan(abs(t))
    density0 = math.exp(math.lgamma((df+1)/2) - math.lgamma(df/2)) / math.sqrt(df * math.pi)
    steps = 4096
    h = limit / steps
    mass = math.fsum((1 if i in (0, steps) else 2 if i % 2 == 0 else 4) *
                     math.exp(-.5*(df+1)*math.log1p(math.tan(i*h)**2/df)) / math.cos(i*h)**2
                     for i in range(steps+1))
    return max(0., 1 - 2*density0*mass*h/3)


def check_correlation(row, xs, ys, mode, stats):
    n = len(xs)
    equal(row["n"], n, "pair count")
    if n < 3 or min(len(set(xs)), len(set(ys))) < 2:
        require(row["status"] == "not_estimable" and row.get("estimate") is None and row["p"] is None,
                "unavailable correlation")
        return
    if mode == "spearman":
        xs, ys = centered_ranks(xs), centered_ranks(ys)
    xbar, ybar = stat.mean(xs), stat.mean(ys)
    numerator = math.fsum((x-xbar)*(y-ybar) for x, y in zip(xs, ys))
    r = numerator / ((n-1) * stat.stdev(xs) * stat.stdev(ys))
    if math.isclose(abs(r), 1., rel_tol=2e-15):
        r = math.copysign(1., r)
    equal(row["estimate"], r, mode + " estimate")
    equal(row["statistic"], r, mode + " statistic")
    if mode == "spearman" and n <= 9:
        observed = abs(2 * sum(x*y for x, y in zip(xs, ys)))
        hist = permuted_scores(tuple(sorted(xs)), tuple(sorted(ys)))
        p = sum(v for k, v in hist.items() if k >= observed) / sum(hist.values())
        method = "exact_permutation"
    else:
        method = "student_t" if mode == "pearson" else "asymptotic_t"
        p = 0.
        if abs(r) < 1:
            t = abs(r) / math.sqrt((1-r)*(1+r)/(n-2))
            p = float(stats.t.cdf(-t, n-2)*2) if stats is not None else student_p(t, n-2)
    equal(row["p_method"], method, "tail method")
    equal(row["p"], p, mode + " probability", absolute=1e-9 if stats is None else 1e-10)
    ci = None
    if n > 3:
        if abs(r) == 1:
            ci = [r, r]
        else:
            z, radius = .5*math.log((1+r)/(1-r)), 1.959963984540054/math.sqrt(n-3)
            ci = [1 - 2/(1 + math.exp(2*v)) for v in (z-radius, z+radius)]
    equal(row["interval"], ci, "Fisher interval")
    equal(row["ci_half_width"], (ci[1]-ci[0])/2 if ci else None, "Fisher half-width")


def check_adjusted(items):
    ranked = sorted((p for p in items if p["p"] is not None), key=lambda x: x["p"])
    size = len(items)
    # A prespecified, unavailable comparison contributes to family size and has no adjusted estimate.
    for item in items:
        if item["p"] is None:
            require(item["holm"] is None and item["bh"] is None, "unavailable adjusted comparison")
    holm, bh = 0., 1.
    for i, (a, b) in enumerate(zip(ranked, reversed(ranked))):
        holm = min(1., max(holm, (size-i) * a["p"]))
        bh = min(bh, size * b["p"] / (len(ranked)-i))
        equal(a["holm"], holm, "Holm probability")
        equal(b["bh"], bh, "BH probability")


def check_exploration(data, fit, stats):
    columns = fit["columns"]
    require(set(fit["descriptions"]) == set(columns), "feature coverage")
    for i, col in enumerate(columns):
        check_summary(fit["descriptions"][col], [r["x"][i] for r in data if r["x"][i] is not None], stats)
    for mode in ("pearson", "spearman"):
        pairs, matrix = fit[mode], fit[mode + "_matrix"]
        m = len(columns)
        require(len(matrix) == m and all(len(row) == m for row in matrix), "correlation dimensions")
        require(len(pairs) == m*(m-1)//2, "pairwise coverage")
        for i in range(m):
            varying = len({r["x"][i] for r in data if r["x"][i] is not None}) > 1
            equal(matrix[i][i], 1. if varying else None, "matrix diagonal")
        for (i, j), item in zip(itertools.combinations(range(m), 2), pairs):
            require((item["x"], item["y"]) == (columns[i], columns[j]), "correlation labels")
            sample = [r["x"] for r in data if None not in (r["x"][i], r["x"][j])]
            check_correlation(item, [r[i] for r in sample], [r[j] for r in sample], mode, stats)
            equal(matrix[i][j], item["estimate"], "upper triangular correlation")
            equal(matrix[j][i], item["estimate"], "lower triangular correlation")
        check_adjusted(pairs)


def check_ols(plan, data, fit, stats):
    import numpy as np
    x = np.array([[1., *r["x"]] for r in data])
    y = np.array([r["value"] for r in data])
    columns = ["intercept", *plan["predictors"]]
    n, k = x.shape
    df = n-k
    if df <= 0 or np.linalg.matrix_rank(x) < k or stats is None:
        require(fit["status"] == "not_estimable" and fit["p"] is None, "rank-deficient model")
        return
    # SVD least squares and pseudoinverse, independent of the production QR implementation.
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    fitted, pinv = x @ beta, np.linalg.pinv(x)
    residual = y - fitted
    sse = float(np.dot(residual, residual))
    ss = float(np.var(y) * n)
    exact = (np.linalg.norm(residual) <= 8 * np.finfo(float).eps * max(n, k) *
             (np.linalg.norm(y) + np.linalg.norm(x) * np.linalg.norm(beta)))
    r2 = 1-sse/ss if ss else None
    f = max(0., ss-sse) * df / ((k-1)*sse) if ss and not exact else None
    fp = float(stats.f.sf(f, k-1, df)) if f is not None else None
    for name, target in (("r_squared", r2), ("adj_r_squared", 1-(n-1)*sse/(df*ss) if ss else None),
                         ("rmse", math.sqrt(sse/n)), ("mae", float(np.mean(abs(residual)))),
                         ("f_statistic", f), ("f_p_value", fp), ("f_p", fp), ("df", df),
                         ("fitted", fitted.tolist()), ("residuals", residual.tolist())):
        equal(fit[name], target, "OLS " + name, absolute=1e-8)
    leverage = np.sum(np.linalg.svd(x, full_matrices=False)[0]**2, axis=1)
    valid = 1 - leverage > np.finfo(float).eps * max(n, k)
    threshold = 4/n
    equal(fit["cook_threshold"], threshold, "influence cutoff")
    d = [float(h * e**2 * df / (sse * k * (1-h)**2)) if ok and not exact else None
         for h, e, ok in zip(leverage, residual, valid)]
    equal(fit["cooks_d"], d, "Cook distances", absolute=1e-8)
    retained = [i for i, value in enumerate(d) if value is None or value <= threshold]
    flagged = [row["id"] for row, value in zip(data, d) if value is not None and value > threshold]
    equal(fit["influential_ids"], flagged, "flagged records")
    refit = fit["refit"]
    equal(refit["removed_ids"], flagged, "refit exclusions")
    equal(refit["n"], len(retained), "refit size")
    if flagged and len(retained) > k and np.linalg.matrix_rank(x[retained]) == k:
        refit_x, refit_y = x[retained], y[retained]
        refit_beta = np.linalg.pinv(refit_x) @ refit_y
        equal([a["estimate"] for a in refit["coefficients"]], refit_beta.tolist(), "refit estimates", absolute=1e-8)
        refit_ss = float(np.var(refit_y) * len(retained))
        equal(refit["r_squared"], 1-float(np.sum((refit_y-refit_x @ refit_beta)**2))/refit_ss if refit_ss else None,
              "refit explained variance")
    else:
        equal(refit["status"], "not_estimable" if flagged else "no_influential_points", "refit status")
    robust = None
    if valid.all() and not exact:
        robust = np.sqrt((pinv**2) @ ((residual/(1-leverage))**2))
    require(len(fit["coefficients"]) == k, "coefficient count")
    for i, (column, term) in enumerate(zip(columns, fit["coefficients"])):
        equal(term["column"], column, "slope label")
        estimate = float(beta[i])
        error = float(np.linalg.norm(pinv[i]) * math.sqrt(sse/df))
        p = float(2*stats.t.cdf(-abs(estimate/error), df)) if error and not exact else None
        half = float(stats.t.ppf(.975, df)) * error if p is not None else None
        bounds = [estimate-half, estimate+half] if half is not None else None
        for key, target in (("estimate", estimate), ("se", error), ("p", p), ("interval", bounds),
                            ("ci_half_width", half)):
            equal(term[key], target, column + " " + key, absolute=1e-8)
            if i == 1 and key != "se":
                equal(fit[key], target, "first slope " + key, absolute=1e-8)
        hc3 = float(robust[i]) if robust is not None and robust[i] > 0 else None
        prob = float(2*stats.t.sf(abs(estimate/hc3), df)) if hc3 else None
        for key, expected in (("hc3_se", hc3), ("hc3_p", prob)):
            equal(term[key], expected, column + " " + key, absolute=1e-8)
            equal(fit[key][column], expected, "indexed " + key, absolute=1e-8)
        if i:
            other = np.delete(x, i, axis=1)
            aux = x[:, i] - other @ np.linalg.lstsq(other, x[:, i], rcond=None)[0]
            vif = float(n*np.var(x[:, i]) / np.dot(aux, aux))
            equal(term["vif"], vif, "VIF " + column, rel=1e-6)
            equal(fit["vif"][column], vif, "indexed VIF", rel=1e-6)
    reset = fit["reset_2"]
    score = probability = None
    if df > 1 and not exact:
        square = (fitted-fitted.mean())**2
        added = square - x @ (pinv @ square)
        if np.linalg.norm(added) > np.linalg.norm(square) * np.finfo(float).eps * max(n, k):
            extended = np.column_stack((x, square))
            residual2 = y - extended @ np.linalg.lstsq(extended, y, rcond=None)[0]
            sse2 = float(residual2 @ residual2)
            if sse2 > 0:
                score = max(0., (sse/sse2-1)*(df-1))
                probability = float(stats.f.sf(score, 1, df-1))
    equal(reset["statistic"], score, "RESET F", rel=1e-6, absolute=1e-7)
    equal(reset["p"], probability, "RESET p", rel=1e-6, absolute=1e-7)
    shapiro = float(stats.shapiro(residual).pvalue) if not exact and 3 <= n <= 5000 and np.ptp(residual) else None
    equal(fit["residual_shapiro_p"], shapiro, "residual normality", absolute=1e-7)


def check_groups(mode, data, fit, stats):
    levels = fit["levels"]
    groups = [[r["value"] for r in data if r["arm"] == g] for g in levels]
    if not groups or any(not g for g in groups):
        require(fit["status"] == "not_estimable", "empty group")
        return
    require(len(fit["groups"]) == len(groups), "arm count")
    require(set(fit["groups_by_arm"]) == set(levels), "arm labels")
    for level, seq, row in zip(levels, groups, fit["groups"]):
        require(row["arm"] == level and row == fit["groups_by_arm"][level], "arm index")
        check_summary(row, seq, stats)
        shapiro = (float(stats.shapiro(seq).pvalue) if stats and 3 <= len(seq) <= 5000
                   and len(set(seq)) > 1 else None)
        equal(row["shapiro_p"], shapiro, "group normality")
    if mode == "describe" or stats is None:
        return
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        lev = (float(stats.levene(*groups, center="median").pvalue)
               if len(groups) >= 2 and min(map(len, groups)) >= 2 else None)
    lev = lev if lev is not None and math.isfinite(lev) else None
    equal(fit["levene_p"], lev, "median-centered Levene")
    equal(fit["assumptions"]["levene_p"], lev, "variance assumption")
    if len(groups) == 2:
        a, b = groups
        if mode in ("student_t", "welch_t") and min(len(a), len(b)) > 1:
            df = len(a)+len(b)-2
            within = math.fsum(stat.pvariance(g) * len(g) for g in groups)
            d = (stat.fmean(a)-stat.fmean(b)) / math.sqrt(within/df) if within else None
            equal(fit["cohens_d"], d, "Cohen d")
            equal(fit["hedges_g"], d*(1-3/(4*df-1)) if d is not None else None, "Hedges g")
        if mode == "mann_whitney":
            u = float(stats.mannwhitneyu(a, b).statistic) if len(set(a + b)) > 1 else len(a)*len(b)/2
            equal(fit["rank_biserial"], 2*u/(len(a)*len(b))-1, "rank effect")
    if mode in ("anova", "welch_anova"):
        seq = [r["value"] for r in data]
        ss = stat.pvariance(seq)*len(seq)
        explained = 1 - math.fsum(stat.pvariance(g)*len(g) for g in groups) / ss if ss else None
        equal(fit["eta_squared"], explained, "eta squared")
    if mode == "kruskal" and fit.get("statistic") is not None:
        h = float(stats.kruskal(*groups).statistic)
        equal(fit["epsilon_squared"], (h-len(groups)+1)/(len(data)-len(groups)), "epsilon squared")
    if len(groups) >= 3 and mode in ("anova", "welch_anova", "kruskal"):
        pairs = fit["posthoc"]
        require(len(pairs) == len(groups)*(len(groups)-1)//2, "post hoc coverage")
        for (i, j), pair in zip(itertools.combinations(range(len(groups)), 2), pairs):
            require((pair["left"], pair["right"]) == (levels[i], levels[j]), "post hoc direction")
            a, b = groups[i], groups[j]
            p = None
            if min(len(a), len(b)) >= 2:
                if mode == "kruskal":
                    if len(set(a + b)) > 1:
                        p = float(stats.mannwhitneyu(a, b, alternative="two-sided").pvalue)
                elif stat.variance(a) + stat.variance(b):
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", RuntimeWarning)
                        p = float(stats.ttest_ind(a, b, equal_var=mode == "anova").pvalue)
            equal(pair["p"], p, "post hoc probability")
        check_adjusted(pairs)


def audit(plan, data, details, fit, values, name, stats):
    """Rebuild new statistical summaries directly from eligible observations."""
    mode = plan["method"]
    require(fit["method"] == fit["requested_method"] == fit["applied_method"] == mode, "method binding")
    equal(fit["primary_p_value"], fit["p"], "primary probability")
    for key, value in details.items():
        require(fit[key] == value, "population " + key)
    for key, value in fit.items():
        if value is None or isinstance(value, (float, int, str)):
            equal(values[name + "_" + key], value, "metric " + name + "_" + key)
    if not data:
        require(fit["status"] == "not_estimable" and fit["p"] is None, "empty analysis")
        return
    y = [r["value"] for r in data]
    if mode in ("spearman", "pearson"):
        check_correlation(fit, [r["x"] for r in data], y, mode, stats)
    elif mode == "exploratory":
        check_exploration(data, fit, stats)
    elif mode == "ols" and stats is not None:
        check_ols(plan, data, fit, stats)
    elif mode in ("describe", "anova", "welch_anova", "kruskal", "mann_whitney", "student_t", "welch_t"):
        check_groups(mode, data, fit, stats)
        if mode == "describe" and fit["status"] == "estimated":
            check_summary(fit, y, stats)
            equal(fit["estimate"], stat.mean(y), "descriptive estimate")
    levels = details.get("levels", [])
    if len(levels) == 2 and mode != "describe":
        equal(fit["contrast_direction"], levels[0] + " - " + levels[1], "group direction")
    return fit["p"]
