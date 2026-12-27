"""Independent numerical paths for trial plans. No fitted value is used as raw input."""
import sys
sys.dont_write_bytecode = True

import itertools
import math
import statistics
from collections import Counter, defaultdict


GROUPS = {"welch_t", "student_t", "mann_whitney", "anova", "welch_anova", "kruskal"}
PAIRS = {"paired_t", "wilcoxon"}
COUNTS = {"fisher", "chi_square"}
CORRELATIONS = {"spearman", "pearson"}


def _scipy():
    try:
        from scipy import stats, special, integrate
        return stats, special, integrate
    except ImportError as exc:
        raise ValueError("Independent numerical checks require SciPy") from exc


def _numpy():
    try:
        import numpy as np
        return np
    except ImportError as exc:
        raise ValueError("Independent OLS checks require NumPy") from exc


def require(ok, path):
    if not ok:
        raise ValueError("Independent check failed at " + path)


def match(actual, reference, path, *, exact=False):
    """Numerical paths tolerate roundoff. Saved JSON must agree exactly, down to a list index."""
    if isinstance(reference, dict):
        require(isinstance(actual, dict), path)
        for k, value in reference.items():
            require(k in actual, f"{path}.{k} (missing)")
            match(actual[k], value, f"{path}.{k}", exact=exact)
        if exact:
            require(set(reference) == set(actual), path + " (extra fields)")
    elif isinstance(reference, (tuple, list)):
        require(isinstance(actual, (tuple, list)) and len(actual) == len(reference), path)
        for i, (a, b) in enumerate(zip(actual, reference)):
            match(a, b, f"{path}[{i}]", exact=exact)
    elif not exact and isinstance(reference, float):
        require(isinstance(actual, (float, int)) and math.isclose(
            actual, reference, rel_tol=2e-8, abs_tol=1e-10), path)
    else:
        require(actual == reference and isinstance(actual, bool) == isinstance(reference, bool), path)


def holm(tests, field="holm", size=None):
    running = 0.
    for index, (path, item, p) in enumerate(sorted(tests, key=lambda t: t[2])):
        running = max(running, min(1., (len(tests)-index) * p))
        match(item, {field: running}, path + ".Holm")
        if size:
            match(item, {size: len(tests)}, path)


def correction(df):
    _, special, _ = _scipy()
    return math.exp(special.gammaln(df/2) - special.gammaln((df-1)/2) - math.log(df/2)/2)


def interval(value, se, df):
    stats, _, _ = _scipy()
    half = float(stats.t.isf(.025, df)) * se
    return [value-half, value+half]


def standardized_interval(bounds, d, scale, df, path):
    """Test the two confidence limits in the noncentral t distribution, without inverting it."""
    stats, special, integrate = _scipy()
    require(isinstance(bounds, list) and len(bounds) == 2, path)
    for i, bound in enumerate(bounds):
        t = abs(d)/scale
        delta = (1 if d >= 0 else -1)*bound/scale
        tail = .975 if (i == 0) == (d >= 0) else .025
        probability = stats.nct.cdf(t, df, delta) if t <= 200 else math.nan
        if not math.isfinite(probability):
            probability = integrate.quad(lambda z: math.exp(-.5*z*z) * special.gammaincc(
                df/2, df/2 * (max(0., z + delta) / t)**2), -10, 10, points=[0])[0] / math.sqrt(2*math.pi)
        require(abs(probability-tail) < 2e-7, f"{path}[{i}]")


def contrast(a, b, method):
    stats, _, _ = _scipy()
    n, m = len(a), len(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    diff = statistics.fmean(a)-statistics.fmean(b)
    nu = n + m - 2
    pool = math.sqrt(((n-1)*va + (m-1)*vb) / nu)
    scale = math.sqrt(1/n + 1/m)
    d = diff/pool if pool else None
    estimate = {"difference": diff, "hedges_g": correction(nu)*d if pool else None, "cohens_d": d}
    if method == "student_t":
        df, se = nu, pool * scale
    elif pool:
        se = math.sqrt(va/n + vb/m)
        df = (va/n + vb/m)**2 / ((va/n)**2/(n-1) + (vb/m)**2/(m-1))
    else:
        df, se = None, 0.
    estimate["ci95"] = interval(diff, se, df) if pool else None
    if method == "mann_whitney":
        ranks = stats.rankdata(list(a) + list(b))
        u = float(sum(ranks[:n]) - n*(n+1)/2)
        estimate.update(statistic=u, p=float(stats.mannwhitneyu(a, b, alternative="two-sided").pvalue),
                        cliffs_delta=2*u/(n*m)-1, median_difference=statistics.median(a)-statistics.median(b))
    else:
        t = diff/se
        estimate.update(statistic=t, p=float(2*stats.t.sf(abs(t), df)), df=df)
    return estimate


def group_test(arrays, method):
    stats, _, _ = _scipy()
    k = len(arrays)
    sizes = [len(row) for row in arrays]
    means = [statistics.fmean(row) for row in arrays]
    n = sum(sizes)
    if method == "kruskal":
        values = list(itertools.chain.from_iterable(arrays))
        ranks = iter(stats.rankdata(values))
        sums = [sum(itertools.islice(ranks, size)) for size in sizes]
        tie_corr = 1 - sum(t**3-t for t in Counter(values).values())/(n**3-n)
        h = max(0., (12/(n*(n+1))*sum(s*s/m for s, m in zip(sums, sizes)) - 3*(n+1))/tie_corr)
        return dict(statistic=float(h), df=k-1, p=float(stats.chi2.sf(h, k-1)), epsilon_squared=float(h/(n-1)))
    mean = statistics.fmean(itertools.chain.from_iterable(arrays))
    sb = math.fsum(m*(avg-mean)**2 for m, avg in zip(sizes, means))
    sw = math.fsum((v-avg)**2 for row, avg in zip(arrays, means) for v in row)
    if method == "anova":
        df2 = n-k
        f = sb/(k-1) / (sw/df2)
    else:
        weights = [len(g)/statistics.variance(g) for g in arrays]
        total = math.fsum(weights)
        center = math.fsum(w*v for w, v in zip(weights, means))/total
        term = math.fsum((1-w/total)**2/(m-1) for w, m in zip(weights, sizes))
        df2 = (k*k-1)/(3*term)
        f = math.fsum(w*(avg-center)**2 for w, avg in zip(weights, means)) / (k-1) / (1+2*(k-2)/(3*df2))
    return dict(statistic=f, df=[k-1, df2], p=float(stats.f.sf(f, k-1, df2)), eta_squared=sb/(sb+sw))


def posthoc(pairs, groups, method, path):
    require(len(pairs) == math.comb(len(groups), 2), path + ".length")
    family = []
    rank = method in ("kruskal", "mann_whitney")
    for idx, (left, right) in enumerate(itertools.combinations(groups, 2)):
        row, where = pairs[idx], f"{path}[{idx}]"
        a, b = groups[left], groups[right]
        ref = contrast(a, b, "mann_whitney" if rank else "welch_t")
        values = dict(left=left, right=right, p=ref["p"], difference=ref["difference"],
                      difference_ci95=ref["ci95"], g=ref["hedges_g"])
        if not rank:
            values.update(df=ref["df"], t=ref["statistic"])
        match(row, values, where)
        if "ci95" in row and ref["cohens_d"] is not None:
            standardized_interval(row["ci95"], ref["cohens_d"], math.sqrt(1/len(a)+1/len(b)),
                                  len(a)+len(b)-2, where+".ci95")
        family.append((where, row, ref["p"]))
    holm(family)


def pair_test(differences, method):
    stats, _, _ = _scipy()
    n = len(differences)
    mean, sd = statistics.fmean(differences), statistics.stdev(differences)
    dz = mean/sd if sd else None
    ref = dict(difference=mean, median_difference=statistics.median(differences),
               ci95=interval(mean, sd/math.sqrt(n), n-1), cohens_dz=dz,
               hedges_gz=correction(n-1)*dz if n > 2 and sd else None)
    if method == "wilcoxon":
        nz = [d for d in differences if d]
        ranks = stats.rankdata([abs(d) for d in nz])
        wp = float(sum(r for r, d in zip(ranks, nz) if d > 0))
        total = len(nz)*(len(nz)+1)/2
        ref.update(nonzero_n=len(nz), statistic=min(wp, total-wp), rank_biserial_r=2*wp/total-1,
                   p=float(stats.wilcoxon(nz, alternative="two-sided").pvalue))
    else:
        t = mean*math.sqrt(n)/sd
        ref.update(statistic=t, df=n-1, p=float(2*stats.t.sf(abs(t), n-1)))
    return ref


def association(x, y, method):
    stats, _, _ = _scipy()
    n = len(x)
    if method == "spearman":
        x, y = map(stats.rankdata, (x, y))
    avg_x, avg_y = statistics.fmean(x), statistics.fmean(y)
    cross = math.fsum((a-avg_x)*(b-avg_y) for a, b in zip(x, y))
    r = max(-1., min(1., cross/(n-1)/statistics.stdev(x)/statistics.stdev(y)))
    if method == "pearson":
        p = 2*stats.beta.cdf((1-abs(r))/2, n/2-1, n/2-1)
        if n == 3 and abs(r) > 1-1e-12:
            p = stats.pearsonr(x, y).pvalue
    else:
        p = 2*stats.t.sf(abs(r)*math.sqrt((n-2)/(1-r*r)), n-2) if abs(r) < 1 else 0.
    ci = None
    if n > 3:
        width = statistics.NormalDist().inv_cdf(.975)/math.sqrt(n-3)
        ci = [r, r] if abs(r) >= 1-1e-15 else [math.tanh(math.atanh(r)+w) for w in (-width, width)]
    return dict(r=r, ci95=ci, p=float(p))


def counts_test(table, method):
    stats, _, _ = _scipy()
    if method == "chi_square":
        n = sum(map(sum, table))
        r, c = len(table)-1, len(table[0])-1
        expected = [[sum(row)*sum(col)/n for col in zip(*table)] for row in table]
        x2 = math.fsum((v-e)**2/e for a, b in zip(table, expected) for v, e in zip(a, b))
        return dict(table=table, statistic=x2, df=r*c, p=float(stats.chi2.sf(x2, r*c)),
                    cramers_v=math.sqrt(x2/(n*min(r, c))))
    (a, b), (c, d) = table
    u, v = a/(a+b), c/(c+d)
    l1, h1 = stats.binomtest(a, a+b).proportion_ci(method="wilson")
    l2, h2 = stats.binomtest(c, c+d).proportion_ci(method="wilson")
    lo, hi = stats.contingency.odds_ratio(table, kind="conditional").confidence_interval(.95)
    return dict(table=table, odds_ratio=a*d/(b*c) if b*c else None, rd=u-v,
                rd_ci95=[u-v-math.hypot(u-l1, h2-v), u-v+math.hypot(h1-u, v-l2)],
                odds_ci95=[float(lo), float(hi) if math.isfinite(hi) else None],
                p=float(stats.fisher_exact(table, alternative="two-sided").pvalue))


def ols(x, y, labels, ids, item, path):
    np = _numpy()
    stats, _, _ = _scipy()
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n, k = x.shape
    df = n-k
    pinv = np.linalg.pinv(x)
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    h = np.einsum("ij,ji->i", x, pinv)
    residual = y-x@beta
    rss = float(residual@residual)
    se = np.sqrt(np.diag((pinv*(residual/(1-h))**2)@pinv.T))
    cooks = h*(residual/(1-h))**2/(k*rss/df)
    r2 = 1-rss/float(sum((y-y.mean())**2))

    def named(v):
        return dict(zip(labels, map(float, v)))

    ref = dict(coefficients=named(beta), hc3=named(se), p=named(2*stats.t.sf(abs(beta/se), df)),
               ci95={key: interval(float(b), float(s), df) for key, b, s in zip(labels, beta, se)},
               residual_df=df, cooks_d=cooks.tolist(), influence_cutoff=4/n)
    ref.update(statistic=named(beta/se), r_squared=r2, adj_r_squared=1-(1-r2)*(n-1)/df)
    if "method" in item:
        ref["df"] = df
    mask = cooks <= 4/n
    alternative = dict(n=int(mask.sum()), excluded_records=[i for i, ok in zip(ids, mask) if not ok])
    if "coefficients" in item.get("refit", {}):
        clean = np.linalg.lstsq(x[mask], y[mask], rcond=None)[0]
        alternative.update(coefficients=named(clean), changes=named(clean-beta))
    match(item, dict(ref, refit=alternative), path)


def variables(q):
    method, group = q["method"], q.get("group")
    if method in PAIRS:
        return ([q["outcome"]] if q.get("time") or group else [q["before"], q["after"]])
    if method in COUNTS:
        return []
    predictors = (q.get("predictors", [q.get("predictor")]) if method == "ols" else
                  [q["predictor"]] if method in CORRELATIONS else [])
    return [q["outcome"], *predictors]


def get_pairs(q, matrix):
    before, after = (q["before"], q["after"]) if q.get("before") else q["levels"]
    subject = q.get("subject", q.get("id"))
    visit = q.get("time") or q.get("group")
    by_subject = defaultdict(lambda: defaultdict(list))
    for pos, row in matrix.items():
        if row[subject] is None:
            continue
        for slot in (before, after):
            if not visit or row[visit] == slot:
                by_subject[row[subject]][slot].append((pos, row[q["outcome"] if visit else slot]))
    pairs = []
    for key, visits in by_subject.items():
        if len(visits[before]) != 1 or len(visits[after]) != 1:
            continue
        (i, a), (j, b) = visits[before][0], visits[after][0]
        if a is not None and b is not None:
            pairs.append(dict(subject=key, records=sorted({i, j}), before=a, after=b, difference=b-a))
    return pairs


def summary(values):
    return dict(n=len(values), mean=statistics.fmean(values), median=statistics.median(values),
                min=min(values), max=max(values), sd=statistics.stdev(values) if len(values) > 1 else None)


def verify_fit(q, item, matrix, path, excluded_extra=(), assumptions=None, all_record_ids=None):
    stats, _, _ = _scipy()
    method, group, y = q["method"], q.get("group"), q.get("outcome")
    match(item, {"method": method}, path)
    numeric = variables(q)
    levels = [str(s) for s in q.get("levels", [])]
    if method in PAIRS:
        pairs = get_pairs(q, matrix)
        ids = [i for pair in pairs for i in pair["records"]]
        n = len(pairs)
    else:
        grouped = method in GROUPS | COUNTS or method == "describe" and group
        required = numeric + ([group] if grouped else []) + ([y] if method in COUNTS else [])
        selected = {i: r for i, r in matrix.items() if all(r[k] is not None for k in required)
                    and (not levels or not grouped or r[group] in levels)}
        rows, ids, n = list(selected.values()), list(selected), len(selected)
    universe = set(all_record_ids) if all_record_ids is not None else (set(matrix) | set(excluded_extra))
    excluded = sorted(universe - set(ids))
    match(item, dict(n=n, members=ids, excluded_records=excluded), path)
    if method in PAIRS:
        match(item["pairs"], pairs, path+".pairs")
        delta = [p["difference"] for p in pairs]
        if method == "wilcoxon":
            match(item, {"nonzero_n": sum(d != 0 for d in delta)}, path)
        if delta:
            match(item, {"descriptives": {"after minus before": summary(delta)},
                         "difference": statistics.fmean(delta), "median_difference": statistics.median(delta)}, path)
        if assumptions is not None and 3 <= n <= 5000 and min(delta) != max(delta):
            w, p = stats.shapiro(delta)
            match(assumptions, {"shapiro_differences": {"statistic": float(w), "p": float(p)}}, path+".assumptions")
    elif method in GROUPS | COUNTS | {"describe"}:
        levels = (levels or sorted({r[group] for r in rows})) if grouped else ["all"]
        groups = {level: [r[y] for r in rows if not grouped or r[group] == level] for level in levels}
        match(item, {"sizes": {key: len(v) for key, v in groups.items()}}, path)
        if method not in COUNTS and rows:
            match(item, {"descriptives": {k: summary(v) for k, v in groups.items() if v}}, path)
    elif rows:
        match(item, {"descriptives": {key: summary([r[key] for r in rows]) for key in numeric}}, path)
    if item.get("status") == "unavailable":
        require(item.get("reason"), path+".reason")
        return None
    if method in PAIRS:
        ref = pair_test(delta, method)
    elif method == "ols":
        x = [[1.] + [r[k] for k in numeric[1:]] for r in rows]
        ols(x, [r[y] for r in rows], ["intercept", *numeric[1:]], ids, item, path)
        return None
    elif method in CORRELATIONS:
        ref = association([r[q["predictor"]] for r in rows], [r[y] for r in rows], method)
        ref.update(statistic=ref["r"], df=n-2)
    else:
        if method in COUNTS:
            cats = sorted({r[y] for r in rows})
            if method == "fisher":
                event = str(q.get("event", cats[-1]))
                cats = [event] + [c for c in cats if c != event]
            table = [[group_values.count(cat) for cat in cats] for group_values in groups.values()]
            ref = counts_test(table, method)
            ref.update(levels=levels, categories=cats)
            if method == "fisher":
                ref.update(statistic=ref["odds_ratio"], ci95=ref["rd_ci95"])
        else:
            if method == "describe":
                overall = summary([r[y] for r in rows])
                ci = interval(overall["mean"], overall["sd"]/math.sqrt(n), n-1) if n > 1 else None
                match(item, {"mean": overall["mean"], "ci95": ci}, path)
                return None
            arrays = list(groups.values())
            if method in {"welch_t", "student_t", "mann_whitney"}:
                ref = contrast(*arrays, method)
                if method == "mann_whitney":
                    for key in ("hedges_g", "cohens_d"):
                        if key not in item:
                            ref.pop(key)
                elif ref["cohens_d"] is not None:
                    a, b = map(len, arrays)
                    standardized_interval(item["hedges_g_ci95"], ref["cohens_d"], math.sqrt(1/a+1/b),
                                          a+b-2, path+".hedges_g_ci95")
            else:
                ref = group_test(arrays, method)
            ref["levels"] = levels
            posthoc(item["posthoc"], groups, method, path+".posthoc")
    match(item, ref, path)
    return ref["p"]


def flags(matrix, columns):
    flagged = set()
    for key in columns:
        data = {i: r[key] for i, r in matrix.items() if isinstance(r.get(key), (int, float))}
        if len(data) < 4:
            continue
        lo, center, hi = statistics.quantiles(data.values(), method="inclusive")
        mad = statistics.median(abs(v-center) for v in data.values())
        for i, v in data.items():
            if (v < lo-1.5*(hi-lo) or v > hi+1.5*(hi-lo) or
                    mad and abs(.6744897501960817*(v-center)/mad) > 3.5):
                flagged.add(i)
    return flagged


def load_matrix(source, plan, roles, core, questions):
    header = list(source[0][1]) if source else [k for k in roles if k not in core.derive_dependencies(plan)]
    plan = dict(plan, questions=list(questions.values()),
                derive=core.api.for_projection(plan.get("derive"), core.derive_dependencies(plan), header))
    codes = {str(t).strip().casefold() for t in [*core.ABSENT, ">uloq", *plan.get("missing_codes", [])]
             if core.number(str(t)) != 0}
    raw_ids, copies = set(), set()
    for i, row in source:
        signature = tuple(row.values())
        if signature in raw_ids:
            copies.add(i)
        raw_ids.add(signature)
    units = core.measurement_units(plan, header, source, roles, codes)
    local = {name: core.measurement_units(plan, header, source, roles, codes, q)
             for name, q in questions.items() if q.get("unit_column") or q.get("unit") or plan.get("unit_column")}
    for name, q in questions.items():
        if q.get("unit_column"):
            units.update({k: v for k, v in local[name].items() if len(v) > 1})
    conflicts = {k: v for k, v in units.items() if len(v) > 1}
    unit_checks = {name: core.question_unit(q, {**local.get(name, units), **conflicts}) for name, q in questions.items()}
    measurements = core.numeric_tokens(header, source, roles, units)
    _, rows = core.api.derive(header, measurements, plan.get("derive"), codes)
    raw = set(header)
    matrix = {i: {k: None if not v.strip() or k in raw and core.omitted(source_row[k], codes)
                  else core.measurement_number(v) if roles[k] == "numeric" else v.strip()
                  for k, v in row.items()} for (i, row), (_, source_row) in zip(rows, source)}
    return matrix, copies, unit_checks


def independent_check(raw, plan, answers, resolved, roles, core, source_rows, assumptions=None):
    """Reopen the source, reconstruct membership, then check each fit and each multiplicity family."""
    require(set(answers) == set(resolved), "question names")
    correlations, exploratory, cache = [], [], {}
    keep = plan.get("duplicates", "keep") == "keep"
    dependencies = core.derive_dependencies(plan)
    for name, q in resolved.items():
        item, path = answers[name], "analyses." + name
        role = roles[name] if isinstance(roles.get(name), dict) else roles
        feed = q.get("feed") or plan["feed"]
        key = (feed["file"], feed.get("table", feed.get("relation")), feed.get("sql"), tuple(role.items()))
        if key not in cache:
            source = list(source_rows(raw, feed, None))
            questions = {k: v for k, v in resolved.items() if (v.get("feed") or plan["feed"]) == feed}
            cache[key] = load_matrix(source, plan, role, core, questions)
        full, copies, unit_checks = cache[key]
        unit, reason = unit_checks[name]
        match(item, {"source": feed, "unit": unit}, path)
        if reason:
            match(item, dict(n=0, members=[], excluded_records=sorted(full), status="unavailable", reason=reason), path)
            continue
        base_main = full if keep else {i: row for i, row in full.items() if i not in copies}
        where_rules = core.api.parse_where(q.get("where"))
        if where_rules:
            kept_list, dropped_n = core.api.apply_where(list(base_main.items()), where_rules, role)
            main = dict(kept_list)
            match(item, {"filter": core.api.describe_where(where_rules), "filter_excluded_count": dropped_n}, path)
        else:
            main = base_main
        diagnosis = assumptions.get(name) if assumptions else None
        p = verify_fit(q, item, main, path, () if keep else copies, diagnosis, all_record_ids=full.keys())
        if item.get("status") == "unavailable":
            continue
        if p is not None:
            if q.get("exploratory"):
                exploratory.append((path, item, p))
            elif q["method"] in CORRELATIONS:
                correlations.append((path, item, p))
        if q["method"] == "ols":
            used = {q["outcome"]}
        else:
            used = set(variables(q))
        for k in list(used):
            used.update(dependencies.get(k, ()))
        outliers = flags(full, used) & set(main.keys())
        active_copies = (copies if keep else set()) & set(main.keys())
        for field, removed in (("duplicate_sensitivity", active_copies),
                               ("outlier_sensitivity", outliers)):
            if not removed:
                require(field not in item, path+"."+field+" (unexpected)")
                continue
            where = path+"."+field
            require(field in item, where+" (missing)")
            alternative = item[field]
            match(alternative, {"removed_records": sorted(removed)}, where)
            reduced = {i: row for i, row in main.items() if i not in removed}
            alternative_q = dict(q, levels=item["levels"]) if item.get("levels") else q
            verify_fit(alternative_q, alternative, reduced, where)
    holm(correlations, "holm", "family_size")
    holm(exploratory, "holm", "family_size")
    holm(exploratory, "exploratory_holm", "exploratory_family_size")
