import sys
sys.dont_write_bytecode = True

import math
import re
import statistics as stat
import warnings
import importlib.util
import itertools
from functools import lru_cache
from pathlib import Path
from collections import Counter, defaultdict


GROUP = re.compile(r"cultivar|treatment|arm|regime|genotype|variety|group|condition|stress|品种|处理|分组", re.I)
QC = re.compile(r"^(?:qc|quality|qc[_ -]?(?:flag|pass|status)|pass[_ -]?qc|质控)$", re.I)
AGRICULTURE = re.compile(
    r"(?<![a-z])(?:plots?|plotid|rice|wheat|crops?|spad|cultivars?|harvests?|yields?|paddy|maize|barley|soybeans?)(?![a-z])"
    r"|小区|品种|稻|麦|作物|农田|亩产|收获", re.I)
PAIRED = ("paired_t", "wilcoxon")
BINARY = ("fisher", "chi_square", "categorical")


CORRELATIONS = ("pearson", "spearman")
UNGROUPED = (*PAIRED, *CORRELATIONS, "ols", "describe", "exploratory")
OMNIBUS = ("anova", "welch_anova", "kruskal")
_spec = importlib.util.spec_from_file_location("analysis_inputs", Path(__file__).with_name("analysis_inputs.py"))
inputs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inputs)


def agricultural(spec, headings=()):
    """Use source metadata only. A question name, report title or plot_test key is not a crop signal."""
    labels = list(headings)
    for plan in [spec, *spec.get("tests", [])]:
        for key in ("observations", "roster", "after_source"):
            source = plan.get(key) or {}
            labels.extend((Path(source.get("file") or "").name, source.get("table")))
        labels.extend(plan.get(key) for key in ("identity", "reading", "x", "y", "unit", "arm"))
        labels.extend((plan.get("units") or {}).values())
        labels.extend(plan.get("predictors") or [])
    return any(AGRICULTURE.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(label))) for label in labels if label)


def normalize(spec):
    """Resolve aliases once, including before schema validation. Never hide conflicting declarations."""
    result = dict(spec)
    for key, alternatives in (("method", ("type",)), ("arm", ("group", "by", "group_col")),
                              ("reading", ("outcome", "metric", "value")), ("x", ("x_col",)), ("y", ("y_col",))):
        for field in (key, *alternatives):
            if field not in result:
                continue
            value = result.pop(field)
            if key == "method" and isinstance(value, str):
                value = value.strip().casefold()
            if key in result and result[key] != value:
                raise ValueError("Conflicting aliases for " + key)
            result[key] = value
    if isinstance(result.get("tests"), list):
        result["tests"] = [normalize(q) if isinstance(q, dict) else q for q in result["tests"]]
    return result


def study_defaults(spec, headings, units=None):
    """A numeric endpoint alone defines an ungrouped description. Preserve legacy treatment analyses."""
    spec = normalize(spec)
    reading = spec.get("reading")

    def single(pattern, role):
        if role in spec:
            return spec[role]
        hits = list(dict.fromkeys(k for k in headings if k and k not in (spec.get("identity"), reading)
                                  and pattern.search(k)))
        if len(hits) > 1 and role != "arm":
            raise ValueError("Choose one " + role + " field or declare it null")
        return hits[0] if len(hits) == 1 else None

    unit = (units or {}).get(reading, "SPAD" if (reading or "").casefold() == "spad" else "as recorded")
    arm = single(GROUP, "arm")
    if spec.get("method") in UNGROUPED and "arm" not in spec:
        arm = None
    if not spec.get("tests") and not spec.get("method") and not arm and reading:
        spec["method"] = "describe"
    return {"roster": None, "identity": None, "reading": reading, "arm": arm, "unit": unit,
            "quality": single(QC, "quality"), "pass_values": ["pass", "ok", "true", "1"],
            "fence": 1.5, "narrative": "", "responses": {}, "outputs": {}, **spec}


def plans(spec):
    spec = normalize(spec)
    if spec.get("tests") and "method" in spec:
        raise ValueError("Choose either tests or a single method")
    entries = spec.get("tests") or ([spec] if "method" in spec else [])
    result = {}
    for item in entries:
        name = item.get("name", item["method"])
        if name in result and "name" not in item:
            suffix = 2
            while f"{name}_{suffix}" in result:
                suffix += 1
            name = f"{name}_{suffix}"
        if name in result:
            raise ValueError("Give each test a unique name")
        result[name] = item
    if spec.get("plot_test") and spec["plot_test"] not in result:
        raise ValueError("Unknown plot_test")
    return result


def linked_units(observed, roster, spec, absent):
    """Check raw joins before QC, then align each measured child to exactly one parent."""
    how = spec.get("cardinality")
    key = spec.get("join_key", spec["identity"])
    unit = spec["identity"]
    if not spec.get("roster"):
        if how or "join_key" in spec:
            raise ValueError("A join declaration needs a roster")
        return observed, roster, None
    if not unit or not key:
        raise ValueError("A roster requires a business identity and join key")
    if how not in (None, "1:1", "1:m", "m:1"):
        raise ValueError("Choose cardinality 1:1, 1:m or m:1")
    if any(key not in row for source in (observed, roster) for _, row in source):
        raise ValueError("The join key is required on both sides")
    left, right = [Counter(row[key] for _, row in source if not absent(row[key]))
                   for source in (observed, roster)]
    if any(left[k] > 1 and right[k] > 1 for k in left.keys() & right.keys()):
        raise ValueError("Many-to-many (m:m) linkage would multiply observations")
    if how is None and key == unit:
        return observed, roster, None
    how = how or "1:1"
    if ((how in ("1:1", "1:m") and any(n > 1 for n in left.values())) or
            (how in ("1:1", "m:1") and any(n > 1 for n in right.values()))):
        raise ValueError("Raw join violates declared cardinality " + how)
    child, parent = (roster, observed) if how == "1:m" else (observed, roster)
    if how == "1:m" and spec.get("reading") and any(spec["reading"] not in r for _, r in child):
        raise ValueError("For 1:m, measure the roster children instead of replicating a parent response")
    if any(unit not in row for _, row in child):
        raise ValueError("Measure a distinct identity on the child side")
    lookup = {row[key]: (idx, row) for idx, row in parent if not absent(row[key])}
    multiplicity = right if how == "1:m" else left
    aligned, metadata, matched, aliases, links = [], [], set(), set(), []
    for index, row in child:
        label, join = row[unit], row[key]
        if key == unit and multiplicity[join] > 1:
            label = f"{label}@{index}"
        if label in aliases and not absent(label) and not any(
                q.get("time") for q in plans(spec).values()):
            raise ValueError("Child identities must be unique within the declared join")
        aliases.add(label)
        aligned.append((index, dict(row, **{unit: label})))
        if join in lookup:
            source, parent_row = lookup[join]
            if label not in matched:
                metadata.append((source, dict(parent_row, **{unit: label})))
            matched.add(label)
            links.append({"id": label, "join_key": join, "child_record": index, "parent_record": source})
    for index, row in parent:
        original = row[key]
        if absent(original) or original not in multiplicity:
            unique = original if original not in aliases else f"unmatched@{index}:{original}"
            metadata.append((index, dict(row, **{unit: unique})))
    return aligned, metadata, {"cardinality": how, "join_key": key, "links": links,
                               "measurement_side": "roster" if how == "1:m" else "observations"}


def selection(spec, plan, observed, roster, second, numeric, missing):
    """Record units in input order. Preserve the exact object key, including leading zeroes."""
    plan = normalize(plan)
    key = spec.get("identity")
    mode = plan["method"]
    field = plan.get("reading") or spec.get("reading")
    arm = plan.get("arm", spec.get("arm")) if mode not in UNGROUPED else None
    if mode == "describe":
        arm = plan.get("arm")
    if mode in CORRELATIONS:
        field = plan.get("y") or field
        if not plan.get("x") or not field:
            raise ValueError("Correlation requires x and y")
    if mode == "exploratory":
        field = None
    elif mode not in PAIRED and not field:
        raise ValueError("Choose a response for " + mode)
    if key is None:
        if spec.get("roster") or plan.get("time") or second is not None:
            raise ValueError("A business key is required across rows or sources")
        observed = [(pos, row if None in row else {**row, None: f"row:{i}"})
                    for i, (pos, row) in enumerate(observed, 1)]
    missing = inputs.is_missing
    qc = spec["quality"]
    passed = {x.strip().casefold() for x in spec["pass_values"]}
    if any(missing(x) for x in passed):
        raise ValueError("A missing QC token cannot pass")
    log, selected, metadata = [], [], defaultdict(list)
    def details(**extra):
        if mode in PAIRED:
            cols = [plan["time"], field] if plan.get("time") else [plan["before"], plan["after"]]
        elif mode == "ols":
            cols = [field, *plan["predictors"]]
        elif mode in CORRELATIONS:
            cols = [plan["x"], field]
        elif mode == "exploratory":
            cols = extra["columns"]
        else:
            cols = [arm, field] if arm else [field]
        return {"original_n": len(observed), "exclusions": log, "reading": field,
                "source_columns": cols, "where": plan.get("where"), **extra}

    if spec.get("tests") and observed and mode not in PAIRED:
        available = set(observed[0][1]) | (set(roster[0][1]) if roster else set())
        required = [c for c in (field, arm) if c]
        if mode in CORRELATIONS:
            required.append(plan["x"])
        if mode == "ols":
            required.extend(plan["predictors"])
        unknown = sorted(set(required) - available)
        if unknown:
            log.extend({"side": "observation", "record": pos, "id": row[key],
                        "reason": "missing_column"} for pos, row in observed)
            return [], log, details(levels=[], unavailable_columns=unknown)

    for pos, row in roster:
        metadata[row[key]].append((pos, row))
    observed_ids = {row[key] for _, row in observed}

    def reject(side, pos, label, reason):
        log.append({"side": side, "record": pos, "id": label, "reason": reason})

    for pos, row in roster:
        label = row[key]
        if missing(label) or label not in observed_ids or len(metadata[label]) != 1:
            reject("roster", pos, label, "missing_id" if missing(label) else
                   "duplicate_id" if len(metadata[label]) > 1 else "unmatched")

    def eligible(side, pos, row):
        label = row[key]
        if missing(label):
            reject(side, pos, label, "missing_id")
            return None
        if spec["roster"] and len(metadata[label]) != 1:
            reject(side, pos, label, "ambiguous_roster" if metadata[label] else "unmatched")
            return None
        extra = metadata[label][0][1] if metadata[label] else {}
        if qc and (qc not in row and qc not in extra or
                   any(r[qc].strip().casefold() not in passed for r in (row, extra) if qc in r)):
            reject(side, pos, label, "qc_fail")
            return None
        if arm and arm in extra and arm in row and row[arm] != extra[arm]:
            reject(side, pos, label, "arm_disagreement")
            return None
        combined = {**extra, **row}
        if plan.get("where") is not None and not inputs.matches(combined, plan["where"]):
            reject(side, pos, label, "where")
            return None
        return combined

    if mode in PAIRED:
        before, after = plan["before"], plan["after"]
        visit = plan.get("time")
        if visit and second is not None or before == after and second is None:
            raise ValueError("Use two distinct visits or columns, or a second source")
        samples = {"before": defaultdict(list), "after": defaultdict(list)}
        for side, slot, column, records in (("before", before, before, observed),
                                            ("after", after, after, second if second is not None else observed)):
            for pos, row in records:
                if visit and row[visit] != slot:
                    if side == "before" and row[visit] != after:
                        reject("observation", pos, row[key], "other_visit")
                    continue
                samples[side][row[key]].append((pos, row))
        valid = {"before": {}, "after": {}}
        for side, column in (("before", before), ("after", after)):
            for label, cells in samples[side].items():
                if len(cells) != 1:
                    for pos, row in cells:
                        reject(side, pos, label, "duplicate_visit")
                    continue
                pos, row = cells[0]
                clean = eligible(side, pos, row)
                if clean is None:
                    continue
                value = numeric(clean[field if visit else column])
                if value is None:
                    reject(side, pos, label, "missing_or_invalid")
                else:
                    valid[side][label] = (pos, value)
        base, follow = valid["before"], valid["after"]
        complete = []
        for side, group, other in (("before", base, follow), ("after", follow, base)):
            for label, (pos, value) in group.items():
                if label not in other:
                    reject(side, pos, label, "incomplete_pair")
        for label, (pos, value) in base.items():
            if label not in follow:
                continue
            end, final = follow[label]
            difference = final - value
            complete.append(difference)
            if mode == "wilcoxon" and difference == 0:
                reject("pair", pos, label, "zero_difference")
                continue
            selected.append({"record": pos, "after_record": end, "id": label, "arm": "After - before",
                             "before": value, "after": final, "value": difference, "tail": False})
        context = {"pair_n": len(complete), "mean_difference": stat.fmean(complete) if complete else None,
                   "before_n": len(base), "after_n": len(follow),
                   "marginal_difference": stat.fmean(v for _, v in follow.values()) -
                                          stat.fmean(v for _, v in base.values()) if base and follow else None}
        return selected, log, details(**context)

    multiplicity = Counter(r[key] for _, r in observed)
    levels = [str(v) for v in plan.get("levels", [])] if arm else []
    if levels and (len(set(levels)) != len(levels) or any(missing(x) for x in levels)):
        raise ValueError("Use distinct, nonmissing levels")
    event, control = str(plan.get("event", 1)), str(plan.get("non_event", 0))
    if mode in BINARY and (event == control or missing(event) or missing(control)):
        raise ValueError("Use distinct binary labels")
    eligible_rows = []
    for pos, raw in observed:
        label = raw[key]
        row = eligible("observation", pos, raw)
        if row is None:
            continue
        if multiplicity[label] != 1:
            reject("observation", pos, label, "duplicate_id")
            continue
        eligible_rows.append((pos, label, row))
    if mode == "exploratory":
        columns = []
        for col in dict.fromkeys(c for _, _, row in eligible_rows for c in row):
            if col in (key, qc, None):
                continue
            observed_cells = [row[col] for _, _, row in eligible_rows if not missing(row.get(col))]
            if observed_cells and all(numeric(v) is not None for v in observed_cells):
                columns.append(col)
        for pos, label, row in eligible_rows:
            cells = [numeric(row[c]) for c in columns]
            first = next((x for x in cells if x is not None), None)
            if first is None:
                reject("observation", pos, label, "no_numeric_measurements")
                continue
            selected.append({"record": pos, "id": label, "arm": "Observed", "value": first,
                             "x": cells, "tail": False})
        return selected, log, details(columns=columns, levels=["Observed"] if selected else [])

    for pos, label, row in eligible_rows:
        group = row[arm] if arm else "Observed"
        if missing(group) or levels and group not in levels:
            reject("observation", pos, label, "outside_groups")
            continue
        raw_value = row[field]
        value = {event: 1, control: 0}.get(raw_value) if mode in BINARY else numeric(raw_value)
        if value is None:
            reject("observation", pos, label, "invalid_binary" if mode in BINARY else "missing_or_invalid")
            continue
        record = {"record": pos, "id": label, "arm": group, "value": value, "tail": False}
        if mode == "ols":
            if field in plan["predictors"] or key in plan["predictors"]:
                raise ValueError("Remove the outcome and identifier from predictors")
            x = [numeric(row[c]) for c in plan["predictors"]]
            if None in x:
                reject("observation", pos, label, "missing_predictor")
                continue
            record["x"] = x
        if mode in CORRELATIONS:
            record["x"] = numeric(row[plan["x"]])
            if record["x"] is None:
                reject("observation", pos, label, "missing_or_invalid_x")
                continue
        selected.append(record)
    groups = sorted({r["arm"] for r in selected})
    return selected, log, details(levels=levels or groups)


def two_groups(data, result, mode, stats):
    a, b = data
    if mode in BINARY:
        x, y = int(sum(a)), int(sum(b))
        table = [[x, len(a)-x], [y, len(b)-y]]
        denominator = (len(a)-x)*y
        result.update(table=table, event_counts=[x, y], denominators=[len(a), len(b)],
                      risk_difference=x/len(a)-y/len(b),
                      odds_ratio=x*(len(b)-y)/denominator if min(map(min, table)) else None)
        if min(x+y, len(a)+len(b)-x-y) == 0:
            result["warning"] = "No outcome variation was observed across the two groups."
        elif mode == "fisher":
            result["p"] = float(stats.fisher_exact(table, alternative="two-sided")[1])
        else:
            test = stats.chi2_contingency(table, correction=False)
            result["expected_min"] = float(test[3].min())
            if result["expected_min"] < 5:
                result["warning"] = "Expected counts below five preclude the chi-square approximation."
            else:
                result.update(statistic=float(test[0]), p=float(test[1]))
        if result["odds_ratio"] is None:
            result["warning"] = (result.get("warning", "") + " A zero cell precludes a finite odds estimate.").strip()
        return
    if mode == "mann_whitney":
        if len(set(a + b)) < 2:
            result.update(statistic=len(a)*len(b)/2, p=None, warning="All ranks are tied.")
            return
        test = stats.mannwhitneyu(a, b, alternative="two-sided")
        result.update(statistic=float(test.statistic), p=float(test.pvalue))
        return
    if min(map(len, data)) < 2:
        raise ValueError("Two independent measurements per group are required")
    u, v = stat.variance(a)/len(a), stat.variance(b)/len(b)
    if mode == "student_t":
        df = len(a) + len(b) - 2
        variance = ((len(a)-1)*stat.variance(a)+(len(b)-1)*stat.variance(b))/df*(1/len(a)+1/len(b))
    else:
        variance = u+v
        df = variance**2 / (u*u/(len(a)-1)+v*v/(len(b)-1)) if variance else None
    estimate_mean(result, stat.fmean(a) - stat.fmean(b), variance, df, stats)


def estimate_mean(result, estimate, variance, df, stats):
    result["difference"] = estimate
    if variance <= 0:
        result["warning"] = "Zero variance prevents the t statistic from being estimated."
        return
    se = math.sqrt(variance)
    half = float(stats.t.ppf(.975, df))*se
    result.update(statistic=estimate/se, df=df, p=float(2*stats.t.sf(abs(estimate/se), df)),
                  ci_half_width=half, interval=[estimate-half, estimate+half])


def quantile(ordered, fraction):
    """Linearly interpolate between adjacent order statistics (type seven)."""
    index = (len(ordered) - 1) * fraction
    low = int(index)
    return ordered[low] + (index - low) * (ordered[math.ceil(index)] - ordered[low])


def t_tail(t, df):
    """Two-sided Student tail for integer df using the integral of cos(theta) ** (df - 1)."""
    theta = math.atan(abs(t) / math.sqrt(df))
    s, c = math.sin(theta), math.cos(theta)
    m = df - 1
    if m % 2:
        numerator, denominator, start = s, 1., 3
    else:
        numerator, denominator, start = theta, math.pi / 2, 2
    for k in range(start, m + 1, 2):
        numerator = ((k - 1) * numerator + s * c ** (k - 1)) / k
        denominator *= (k - 1) / k
    return max(0., min(1., 1 - numerator / denominator))


@lru_cache(maxsize=256)
def critical(df, stats):
    if stats is not None:
        return float(stats.t.isf(.025, df))
    left, right = 0., 13.
    for _ in range(48):
        middle = (left + right) / 2
        if t_tail(middle, df) < .05:
            right = middle
        else:
            left = middle
    return (left + right) / 2


def describe(seq, stats):
    ordered = sorted(seq)
    n = len(ordered)
    mean = stat.fmean(ordered)
    sd = stat.stdev(ordered) if n > 1 else None
    half = critical(n - 1, stats) * sd / math.sqrt(n) if n > 1 else None
    q1, q3 = quantile(ordered, .25), quantile(ordered, .75)
    return {"n": n, "mean": mean, "sd": sd, "median": stat.median(ordered), "q1": q1, "q3": q3,
            "iqr": q3 - q1, "min": ordered[0], "max": ordered[-1], "ci_half_width": half,
            "interval": [mean - half, mean + half] if half is not None else None}


def rank_scores(seq):
    """Centered doubled midranks keep the exact two-sided tail comparison integral."""
    totals = Counter(seq)
    scores, start = {}, 0
    for x, count in sorted(totals.items()):
        scores[x] = 2 * start + count - len(seq)
        start += count
    return [scores[x] for x in seq]


@lru_cache(maxsize=128)
def permutation_distribution(left, right):
    """Count assignments by subset and dot product, including separate occurrences of ties."""
    counts = {0: Counter({0: 1})}
    for score in left:
        nxt = defaultdict(Counter)
        for mask, freq in counts.items():
            for j, other in enumerate(right):
                bit = 1 << j
                if not mask & bit:
                    target, delta = nxt[mask | bit], score * other
                    for subtotal, weight in freq.items():
                        target[subtotal + delta] += weight
        counts = nxt
    return counts[(1 << len(left)) - 1]


def correlation(xs, ys, mode, stats):
    n = len(xs)
    if n < 3 or len(set(xs)) < 2 or len(set(ys)) < 2:
        raise ValueError("Correlation needs at least three complete pairs and two varying columns.")
    if mode == "spearman":
        a, b = rank_scores(xs), rank_scores(ys)
        cross = sum(x*y for x, y in zip(a, b))
    else:
        mx, my = stat.fmean(xs), stat.fmean(ys)
        a, b = [x - mx for x in xs], [y - my for y in ys]
        cross = math.fsum(x*y for x, y in zip(a, b))
    r = cross / math.sqrt(math.fsum(x*x for x in a) * math.fsum(y*y for y in b))
    if math.isclose(abs(r), 1., rel_tol=2e-15):
        r = math.copysign(1., r)
    if mode == "spearman" and n <= 9:
        distribution = permutation_distribution(tuple(sorted(a)), tuple(sorted(b)))
        p = sum(weight for value, weight in distribution.items() if abs(value) >= abs(cross)) / math.factorial(n)
        p_method = "exact_permutation"
    else:
        if abs(r) == 1:
            p = 0.
        else:
            t = abs(r) * math.sqrt((n - 2) / (1 - r * r))
            p = float(2 * stats.t.sf(t, n-2)) if stats is not None else t_tail(t, n-2)
        p_method = "asymptotic_t" if mode == "spearman" else "student_t"
    interval = half = None
    if n > 3:
        if abs(r) == 1:
            interval = [r, r]
        else:
            z, radius = math.atanh(r), stat.NormalDist().inv_cdf(.975) / math.sqrt(n - 3)
            interval = [math.tanh(z - radius), math.tanh(z + radius)]
        half = (interval[1] - interval[0]) / 2
    return {"estimate": r, "statistic": r, "p": p, "p_method": p_method, "n": n, "interval": interval,
            "ci_half_width": half, "interval_method": "fisher_z" if interval is not None else None}


def adjust(pairs):
    """Count the full prespecified family, even when some individual contrasts are unavailable."""
    ranked = sorted((pair for pair in pairs if pair["p"] is not None), key=lambda r: r["p"])
    m, low, high = len(pairs), 0., 1.
    for i, item in enumerate(ranked):
        low = min(1., max(low, item["p"] * (m - i)))
        item["holm"] = low
    for i, item in reversed(list(enumerate(ranked, 1))):
        high = min(high, item["p"] * m / i)
        item["bh"] = high


def explore(result, records, stats):
    columns = result["columns"]
    by_column = {c: [r["x"][i] for r in records if r["x"][i] is not None] for i, c in enumerate(columns)}
    result["descriptions"] = {c: describe(xs, stats) for c, xs in by_column.items()}
    for mode in CORRELATIONS:
        matrix = [[None] * len(columns) for _ in columns]
        pairs = []
        for i, c in enumerate(columns):
            matrix[i][i] = 1. if len(set(by_column[c])) > 1 else None
            for j in range(i + 1, len(columns)):
                complete = [(r["x"][i], r["x"][j]) for r in records
                            if r["x"][i] is not None and r["x"][j] is not None]
                item = {"x": c, "y": columns[j], "n": len(complete), "holm": None, "bh": None}
                try:
                    item.update(correlation([pair[0] for pair in complete], [pair[1] for pair in complete],
                                            mode, stats))
                except (ValueError, ArithmeticError) as exc:
                    item.update(status="not_estimable", warning=str(exc), estimate=None, p=None)
                matrix[i][j] = matrix[j][i] = item["estimate"]
                pairs.append(item)
        adjust(pairs)
        result[mode] = pairs
        result[mode + "_matrix"] = matrix


def shapiro(values, stats):
    if stats is not None and 3 <= len(values) <= 5000 and len(set(values)) > 1:
        return float(stats.shapiro(values).pvalue)
    return None


def regression(plan, records, stats):
    import numpy as np

    x = np.asarray([[1., *r["x"]] for r in records], dtype=float)
    y = np.asarray([r["value"] for r in records], dtype=float)
    columns = ["intercept", *plan["predictors"]]
    n, k = x.shape
    df = n - k
    if df <= 0 or np.linalg.matrix_rank(x) != k:
        raise ValueError("OLS requires a full-rank design with positive residual degrees of freedom")
    q, upper = np.linalg.qr(x, mode="reduced")
    inverse = np.linalg.inv(upper)
    beta = np.linalg.solve(upper, q.T @ y)
    fitted = x @ beta
    residual = y - fitted
    sse = float(residual @ residual)
    total = float(np.sum((y - y.mean()) ** 2))
    exact = (np.linalg.norm(residual) <= 8 * np.finfo(float).eps * max(n, k) *
             (np.linalg.norm(y) + np.linalg.norm(x) * np.linalg.norm(beta)))
    variance = sse / df
    r2 = 1 - sse / total if total else None
    f = max(0., total - sse) / ((k - 1) * variance) if total and not exact else None
    fp = float(stats.f.sf(f, k - 1, df)) if f is not None else None
    hat = np.sum(q * q, axis=1)
    influence_ok = (1 - hat) > np.finfo(float).eps * max(n, k)
    cooks = [float(e**2 * h / (k * variance * (1 - h)**2)) if ok and not exact else None
             for e, h, ok in zip(residual, hat, influence_ok)]
    se = np.sqrt(np.diag(inverse @ inverse.T) * variance)
    robust = None
    if influence_ok.all() and not exact:
        weighted = (inverse @ q.T) * (residual / (1 - hat))
        robust = np.linalg.norm(weighted, axis=1)
    coefs, vif = [], {}
    for i, (name, b, error) in enumerate(zip(columns, beta, se)):
        item = {"column": name, "estimate": float(b), "se": float(error), "p": None,
                "hc3_se": None, "hc3_p": None, "interval": None, "ci_half_width": None}
        if error > 0 and not exact:
            estimate_mean(item, float(b), float(error)**2, df, stats)
            item.pop("difference")
        if robust is not None and robust[i] > 0:
            item.update(hc3_se=float(robust[i]), hc3_p=float(2*stats.t.sf(abs(b / robust[i]), df)))
        if i:
            centered = x[:, i] - x[:, i].mean()
            vif[name] = float((centered @ centered) * (inverse[i] @ inverse[i]))
            item["vif"] = vif[name]
        coefs.append(item)
    threshold = 4 / n
    retained = np.array([d is None or d <= threshold for d in cooks])
    flagged = [r["id"] for r, keep in zip(records, retained) if not keep]
    refit = {"n": int(retained.sum()), "removed_ids": flagged, "status": "no_influential_points"}
    if flagged:
        refit["status"] = "not_estimable"
        xr, yr = x[retained], y[retained]
        if len(yr) > k and np.linalg.matrix_rank(xr) == k:
            br = np.linalg.lstsq(xr, yr, rcond=None)[0]
            rss, tss = float(np.sum((yr - xr @ br)**2)), float(np.sum((yr - yr.mean())**2))
            refit.update(status="estimated", r_squared=1 - rss/tss if tss else None,
                         coefficients=[{"column": c, "estimate": float(b)} for c, b in zip(columns, br)])
    reset = {"statistic": None, "p": None, "df": [1, df - 1], "status": "not_estimable"}
    if df > 1 and not exact:
        square = (fitted - fitted.mean()) ** 2
        extra = square - q @ (q.T @ square)
        if np.linalg.norm(extra) > np.linalg.norm(square) * np.finfo(float).eps * max(n, k):
            reduction = float((residual @ extra)**2 / (extra @ extra))
            if sse > reduction:
                score = reduction * (df - 1) / (sse - reduction)
                reset.update(statistic=score, p=float(stats.f.sf(score, 1, df - 1)), status="estimated")
    headline = coefs[1]
    return {"coefficients": coefs, "df": df, "tested_predictor": plan["predictors"][0],
            "estimate": headline["estimate"], "statistic": headline.get("statistic"), "p": headline["p"],
            "interval": headline["interval"], "ci_half_width": headline["ci_half_width"],
            "r_squared": r2, "adj_r_squared": 1 - (1-r2)*(n-1)/df if r2 is not None else None,
            "rmse": math.sqrt(sse/n), "mae": float(np.mean(np.abs(residual))),
            "f_statistic": f, "f_p_value": fp, "f_p": fp, "vif": vif,
            "hc3_se": {c["column"]: c["hc3_se"] for c in coefs},
            "hc3_p": {c["column"]: c["hc3_p"] for c in coefs},
            "fitted": fitted.tolist(), "residuals": residual.tolist(), "cooks_d": cooks,
            "cook_threshold": threshold, "influential_ids": flagged, "refit": refit,
            "reset_2": reset, "residual_shapiro_p": shapiro(residual, stats) if not exact else None}


def group_diagnostics(groups, result, mode, stats):
    levels = result["levels"]
    rows = [dict(describe(g, stats), arm=label, shapiro_p=shapiro(g, stats)) for label, g in zip(levels, groups)]
    result.update(groups=rows, groups_by_arm={r["arm"]: r for r in rows})
    if mode == "describe":
        return
    levene = None
    if stats is not None and len(groups) > 1 and min(map(len, groups)) >= 2:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            p = float(stats.levene(*groups, center="median").pvalue)
        levene = p if math.isfinite(p) else None
    normality = [row["shapiro_p"] for row in rows]
    flags = [p < .05 for p in normality if p is not None]
    normal = False if any(flags) else None if len(flags) != len(groups) else True
    equal = None if levene is None else levene >= .05
    notes = ["Independence must be checked against the study design."]
    if mode in ("mann_whitney", "kruskal"):
        notes.append("The rank test compares distributions. A location shift assumes comparable shapes.")
    else:
        if normal is False:
            notes.append("Shapiro suggests a shape departure. Inspect the distributions and influential observations.")
        elif normal is None:
            notes.append("Normality could not be assessed in every arm.")
        else:
            notes.append("Shapiro detected no departure at the stated threshold.")
        if mode in ("student_t", "anova"):
            notes.append("Check the equal-variance assumption." if equal is not True else
                         "Levene detected no variance difference at the stated threshold.")
            if equal is False:
                notes.append("Consider a Welch sensitivity analysis.")
        elif mode in ("welch_t", "welch_anova"):
            notes.append("Welch allows unequal variances.")
    result.update(levene_p=levene, assumptions={"alpha": .05, "normality_not_rejected": normal,
                  "equal_variance_not_rejected": equal, "levene_p": levene, "method_fit": " ".join(notes)})
    if mode in ("student_t", "welch_t") and len(groups) == 2 and min(map(len, groups)) >= 2:
        a, b = groups
        df = len(a) + len(b) - 2
        pooled = math.sqrt(((len(a)-1)*stat.variance(a) + (len(b)-1)*stat.variance(b)) / df)
        d = (stat.fmean(a) - stat.fmean(b)) / pooled if pooled else None
        result.update(cohens_d=d, hedges_g=d * (1 - 3/(4*df-1)) if d is not None else None)
    if mode in ("anova", "welch_anova"):
        values = list(itertools.chain.from_iterable(groups))
        grand = stat.fmean(values)
        ss = math.fsum((y-grand)**2 for y in values)
        between = math.fsum(len(g)*(stat.fmean(g)-grand)**2 for g in groups)
        result["eta_squared"] = between / ss if ss else None
    if len(groups) > 2 and mode in OMNIBUS and stats is not None:
        pairs = []
        method = {"anova": "student_t", "welch_anova": "welch_t", "kruskal": "mann_whitney"}[mode]
        for i, j in itertools.combinations(range(len(groups)), 2):
            item = {"left": levels[i], "right": levels[j], "method": method,
                    "contrast_direction": levels[i] + " - " + levels[j], "p": None, "holm": None, "bh": None}
            if min(len(groups[i]), len(groups[j])) >= 2:
                two_groups([groups[i], groups[j]], item, method, stats)
            pairs.append(item)
        adjust(pairs)
        result["posthoc"] = pairs


def fit(plan, records, context, omnibus):
    plan = normalize(plan)
    try:
        from scipy import stats
    except (ImportError, OSError):
        stats = None
    mode, n = plan["method"], len(records)
    levels = context.get("levels", [])
    labels = {"paired_t": "t", "student_t": "t", "welch_t": "t", "mann_whitney": "U",
              "anova": "F", "welch_anova": "F", "kruskal": "H", "wilcoxon": "W",
              "fisher": "odds_ratio", "chi_square": "chi_square", "pearson": "r", "spearman": "rho",
              "describe": "mean", "categorical": "event_rate", "ols": "first_slope_t", "exploratory": "pairwise_correlations"}
    if mode not in labels:
        raise ValueError("Unsupported method " + mode)
    direction = None
    if mode in PAIRED:
        direction = str(plan["after"]) + " - " + str(plan["before"])
    elif mode not in UNGROUPED and len(levels) >= 2:
        direction = levels[0] + " - " + levels[1] if len(levels) == 2 else "omnibus"
    result = {"method": mode, "requested_method": mode, "applied_method": mode, "status": "estimated",
              "primary_statistic_label": labels[mode], "primary_p_value": None, "contrast_direction": direction,
              "n": n, "members": [r["id"] for r in records], "p": None, **context}
    values = [r["value"] for r in records]
    try:
        if context.get("unavailable_columns"):
            raise ValueError("Missing source columns " + ", ".join(context["unavailable_columns"]))
        if not n:
            raise ValueError("No estimable members for " + mode)
        groups = [sorted(r["value"] for r in records if r["arm"] == level) for level in levels]
        if any(not g for g in groups):
            raise ValueError("No eligible observations for a requested group.")
        if mode == "describe" or mode not in (*UNGROUPED, *BINARY):
            group_diagnostics(groups, result, mode, stats)
        if mode == "describe":
            result.update(describe(values, stats))
            result.update(estimate=result["mean"], statistic=result["mean"])
        elif mode in CORRELATIONS:
            result.update(x=plan["x"], y=context["reading"])
            result.update(correlation([r["x"] for r in records], values, mode, stats))
        elif mode == "exploratory":
            explore(result, records, stats)
        elif mode == "categorical":
            z = stat.NormalDist().inv_cdf(.975)
            rates = {}
            for arm, group in zip(levels, groups):
                total, events = len(group), sum(group)
                p = events / total
                center = (events + z*z/2) / (total + z*z)
                radius = z * math.sqrt(total*p*(1-p) + z*z/4) / (total + z*z)
                rates[arm] = {"events": events, "n": total, "rate": p,
                              "interval": [max(0., center-radius), min(1., center+radius)]}
            result.update(groups_by_arm=rates, event_counts=[sum(g) for g in groups],
                          denominators=list(map(len, groups)), interval_method="wilson_95")
        elif stats is None:
            raise ValueError("SciPy is unavailable. Inference cannot be estimated in this environment.")
        elif mode == "paired_t":
            if n < 2:
                raise ValueError("Paired t requires at least two complete pairs")
            estimate_mean(result, stat.fmean(values), stat.variance(values)/n, n-1, stats)
        elif mode == "wilcoxon":
            test = stats.wilcoxon(values, zero_method="wilcox", alternative="two-sided")
            result.update(statistic=float(test.statistic), p=float(test.pvalue))
        elif mode == "ols":
            result.update(regression(plan, records, stats))
            if result["p"] is None:
                result["warning"] = "A perfect fit prevents residual-based slope inference."
        elif mode in OMNIBUS:
            if len(groups) < 2 or min(map(len, groups)) < 2:
                raise ValueError("Need at least two replicate units per treatment")
            if len(set(values)) == 1 or (mode != "kruskal" and all(len(set(g)) == 1 for g in groups)):
                raise ValueError("No within-group variation was available for the omnibus test.")
            if mode == "welch_anova":
                test = omnibus(groups, stats)
                result.update({k: test[k] for k in ("statistic", "df", "p")})
                if test["p"] is None:
                    result["warning"] = "A zero sample variance leaves Welch weights undefined."
            else:
                test = (stats.kruskal if mode == "kruskal" else stats.f_oneway)(*groups)
                result.update(statistic=float(test.statistic), p=float(test.pvalue))
                if mode == "kruskal":
                    result["epsilon_squared"] = (result["statistic"] - len(groups) + 1) / (n - len(groups))
        else:
            if len(groups) != 2:
                raise ValueError("Exactly two levels are required for " + mode)
            two_groups(groups, result, mode, stats)
            if mode == "mann_whitney":
                result["rank_biserial"] = 2*result["statistic"]/(len(groups[0])*len(groups[1])) - 1
    except (ValueError, ArithmeticError, ImportError) as exc:
        result.update(status="not_estimable", warning=str(exc), p=None)
    if result.get("warning") and result["p"] is None and mode not in ("describe", "exploratory"):
        result["status"] = "not_estimable"
    result["primary_p_value"] = result["p"]
    return result


def _vocabulary(spec, field_context):
    if field_context is None:
        field_context = agricultural(spec)
    if field_context:
        return "Field trial results", "plots"
    return "Scientific analysis report", "observations"


def report(spec, results, metrics, substitute, agricultural=None, figures=None):
    """Bind measured text through the same strict token renderer as user prose."""
    title, units = _vocabulary(spec, agricultural)
    lines = ["# " + title, "", spec["narrative"], "",
             "Each question uses its own eligible " + units + ". Response unit • {{unit}}.", "",
             "| Question | Method | Input | Tested | p |", "| --- | --- | ---: | ---: | ---: |"]
    metrics["unit"] = spec["unit"]
    details = []
    for i, (name, row) in enumerate(results.items(), 1):
        prefix = f"section_{i}_"

        def token(label, value):
            key = prefix + label
            if key in metrics and metrics[key] != value:
                raise ValueError("Ambiguous report metric " + key)
            metrics[key] = value
            return "{{" + key + "}}"

        def measured(key):
            return "{{" + name + "_" + key + "}}"

        def interval(data, stem):
            if not data.get("interval"):
                return "unavailable"
            lower, upper = data["interval"]
            return (token("confidence", "95%") + " CI [" + token(stem+"_lower", lower) + ", " +
                    token(stem+"_upper", upper) + "]")

        label, mode = token("name", name), row["method"]
        metrics.setdefault(name + "_unit", row.get("unit", spec["unit"]))
        lines.append("| " + " | ".join([label, measured("method"), measured("original_n"),
                                        measured("n"), measured("p")]) + " |")
        details.extend(["", "## " + label, "", "Source columns • " + token("columns", ", ".join(
            str(x) for x in row["source_columns"])) + ". Unit • " + measured("unit") +
            ". Eligible " + units + " • " + measured("original_n")
            + " → " + measured("n") + "."])
        if figures and name in figures:
            caption = [measured("method"), "N = " + measured("n")]
            if mode == "exploratory":
                caption.append(token("feature_count", len(row.get("columns", []))) + " features")
            for key, text in (("mean", "mean"), ("median", "median"), ("iqr", "IQR"),
                              ("mean_difference", "mean change across all complete pairs"), ("difference", "difference"),
                              ("risk_difference", "risk difference"), ("r_squared", "R²"),
                              ("adj_r_squared", "adjusted R²"), ("rmse", "RMSE")):
                if row.get(key) is not None:
                    caption.append(text + " = " + measured(key))
            if mode not in ("describe", "ols") and row.get("statistic") is not None:
                caption.append(measured("primary_statistic_label") + " = " + measured("statistic"))
            if mode == "categorical" and row.get("groups_by_arm"):
                rates = ", ".join(f"{arm} {v['rate']:.4g}" for arm, v in row["groups_by_arm"].items())
                caption.append(token("rates", "Event rates with 95% Wilson intervals · " + rates))
            if mode not in ("describe", "exploratory", "categorical"):
                caption.append("p = " + measured("p") +
                               (" (" + measured("p_method") + ")" if row.get("p_method") else ""))
            details.extend(["", "![" + label + "](" + token("figure", figures[name]) + ")",
                            "", "*" + " · ".join(caption) + ".*", ""])
        if row.get("where") is not None:
            import json
            details.append("Subset • " + token("where", json.dumps(row["where"], ensure_ascii=False)) + ".")
        if row.get("contrast_direction"):
            details.append("Contrast direction • " + measured("contrast_direction") + ".")
        if row.get("warning"):
            details.append(measured("warning"))
        if row.get("status") == "not_estimable" and not any(
                k in row for k in ("groups", "coefficients", "event_counts", "pair_n")):
            continue
        if mode in PAIRED:
            details.append("Mean after-minus-before change over " + measured("pair_n") +
                           " complete pairs was " + measured("mean_difference") + ". Marginal sample sizes were " +
                           measured("before_n") + " and " + measured("after_n") +
                           ". Marginal mean difference was " + measured("marginal_difference") + ".")
            if mode == "wilcoxon":
                details.append("The signed-rank test omits zero differences.")
        elif mode in BINARY and "event_counts" in row:
            for j, (arm, count, n) in enumerate(zip(row["levels"], row["event_counts"], row["denominators"])):
                details.append("- " + token(f"arm_{j}", arm) + " had " + token(f"events_{j}", count) +
                               " events among " + token(f"total_{j}", n) + " " + units + ".")
                if mode == "categorical":
                    rate = row["groups_by_arm"][arm]
                    details[-1] += (" Rate = " + token(f"rate_{j}", rate["rate"]) +
                                    ", Wilson " + interval(rate, f"rate_{j}") + ".")
            if mode != "categorical":
                details.append("The first group relative to the second had risk difference " +
                               measured("risk_difference") + " and odds ratio " + measured("odds_ratio") + ".")
        elif mode == "ols" and "coefficients" in row:
            details.extend(["The main p value tests the first slope with an intercept.",
                            token("r2_label", "R²") + " = " + measured("r_squared") + ", adjusted " +
                            token("r2_label", "R²") + " = " + measured("adj_r_squared") + ", RMSE = " +
                            measured("rmse") + ", MAE = " + measured("mae") + ", model F = " +
                            measured("f_statistic") + ", model p = " + measured("f_p") + ".", "",
                            "| Predictor | Coefficient | Interval | p | VIF | " + token("robust", "HC3 p") + " |",
                            "| --- | ---: | --- | ---: | ---: | ---: |"])
            for j, term in enumerate(row["coefficients"]):
                cells = [token(f"coef_{j}_{k}", term.get(k)) for k in ("column", "estimate", "p", "vif", "hc3_p")]
                cells.insert(2, interval(term, f"coef_{j}"))
                details.append("| " + " | ".join(cells) + " |")
            details.extend(["", "Cook threshold = " + measured("cook_threshold") + ". Flagged " + units + " • " +
                            token("flagged", ", ".join(row["influential_ids"]) or "none") +
                            ". Sensitivity refit • " + token("refit", row["refit"]["status"]) +
                            ". RESET p = " + token("reset", row["reset_2"]["p"]) +
                            ". Residual Shapiro–Wilk p = " + measured("residual_shapiro_p") + "."])
        elif mode in CORRELATIONS and "estimate" in row:
            details.append(measured("primary_statistic_label") + " = " + measured("estimate") + ", p = " +
                           measured("p") + " (" + measured("p_method") + "). Fisher transform interval • " +
                           interval(row, "correlation") + ".")
        elif mode == "describe" and "mean" in row:
            details.append("Mean = " + measured("mean") + ", SD = " + measured("sd") +
                           ", median = " + measured("median") + ", IQR = " + measured("iqr") +
                           ". Mean interval • " + interval(row, "mean") + ".")
        elif mode == "exploratory" and "descriptions" in row:
            details.extend(["The two correlation families use pairwise complete observations. "
                            "See the contrasts file for all raw, Holm and BH probabilities.", "",
                            "| Column | n | Mean | SD | Median | IQR |", "| --- | ---: | ---: | ---: | ---: |"])
            for j, (col, desc) in enumerate(row["descriptions"].items()):
                details.append("| " + token(f"col_{j}", col) + " | " + " | ".join(
                    token(f"feature_{j}_{k}", desc[k]) for k in ("n", "mean", "sd", "median", "iqr")) + " |")
        if row.get("groups"):
            details.extend(["", "| Group | n | Mean | SD | Median | IQR | Shapiro p | Mean interval |",
                            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"])
            for j, group in enumerate(row["groups"]):
                cells = [token(f"group_{j}_{k}", group[k]) for k in
                         ("arm", "n", "mean", "sd", "median", "iqr", "shapiro_p")]
                details.append("| " + " | ".join(cells + [interval(group, f"group_{j}")]) + " |")
            details.append("")
        if row.get("assumptions"):
            details.append("Median-centered Levene p = " + measured("levene_p") + ". " +
                           token("method_fit", row["assumptions"]["method_fit"]) + " Diagnostic threshold = " +
                           token("alpha", row["assumptions"]["alpha"]) + ".")
        for key in ("cohens_d", "hedges_g", "rank_biserial", "eta_squared", "epsilon_squared"):
            if key in row:
                details.append(key + " = " + measured(key) + ".")
        if row.get("interval") and "difference" in row:
            details.append("Mean difference = " + measured("difference") + " with " + interval(row, "difference") +
                           " and half-width " + measured("ci_half_width") + ".")
        for j, pair in enumerate(row.get("posthoc", [])):
            details.append("- " + token(f"pair_{j}", pair["contrast_direction"]) + " (" +
                           token(f"pair_{j}_method", pair["method"]) + ") • Holm p = " +
                           token(f"pair_{j}_holm", pair["holm"]) + ", BH q = " +
                           token(f"pair_{j}_bh", pair["bh"]) + ".")
    lines.extend(details + ["", "Cross-question p values are unadjusted. Nonsignificance does not prove equivalence.", ""])
    return substitute("\n".join(lines), metrics).encode("utf-8")
