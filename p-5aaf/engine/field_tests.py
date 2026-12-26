import sys
sys.dont_write_bytecode = True

import math
import statistics as stat
import warnings
from collections import Counter, defaultdict


PAIRED = ("paired_t", "wilcoxon")
BINARY = ("fisher", "chi_square")


def plans(spec):
    if "tests" in spec and "method" in spec:
        raise ValueError("Choose either tests or a single method")
    entries = spec.get("tests", [spec] if "method" in spec else [])
    result = {}
    for item in entries:
        name = item.get("name", item["method"])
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
    if how not in (None, "1:1", "1:m", "m:1"):
        raise ValueError("Choose cardinality 1:1, 1:m or m:1")
    if any(key not in row for source in (observed, roster) for _, row in source):
        raise ValueError("The join key is required on both sides")
    left, right = [Counter(row[key] for _, row in source if not absent(row[key]))
                   for source in (observed, roster)]
    if any(left[k] > 1 and right[k] > 1 for k in left.keys() & right.keys()):
        raise ValueError("Many-to-many (m:m) linkage would multiply plot observations")
    if how is None and key == unit:
        return observed, roster, None
    how = how or "1:1"
    if ((how in ("1:1", "1:m") and any(n > 1 for n in left.values())) or
            (how in ("1:1", "m:1") and any(n > 1 for n in right.values()))):
        raise ValueError("Raw join violates declared cardinality " + how)
    child, parent = (roster, observed) if how == "1:m" else (observed, roster)
    if how == "1:m" and any(spec["reading"] not in r for _, r in child):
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
    key = spec["identity"]
    field = plan.get("reading", spec["reading"])
    arm = plan.get("arm", spec["arm"])
    qc = spec["quality"]
    passed = {x.strip().casefold() for x in spec["pass_values"]}
    if any(missing(x) for x in passed):
        raise ValueError("A missing QC token cannot pass")
    mode = plan["method"]
    log, selected, metadata = [], [], defaultdict(list)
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
        if arm in extra and arm in row and row[arm] != extra[arm]:
            reject(side, pos, label, "arm_disagreement")
            return None
        return dict(extra, **row)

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
        if not complete:
            raise ValueError("No complete pairs for " + mode)
        context = {"pair_n": len(complete), "mean_difference": stat.fmean(complete),
                   "before_n": len(base), "after_n": len(follow),
                   "marginal_difference": stat.fmean(v for _, v in follow.values()) -
                                          stat.fmean(v for _, v in base.values())}
        return selected, log, context

    multiplicity = Counter(r[key] for _, r in observed)
    levels = [str(v) for v in plan.get("levels", [])]
    if levels and (len(set(levels)) != len(levels) or any(missing(x) for x in levels)):
        raise ValueError("Use distinct, nonmissing levels")
    event, control = str(plan.get("event", 1)), str(plan.get("non_event", 0))
    if mode in BINARY and (event == control or missing(event) or missing(control)):
        raise ValueError("Use distinct binary labels")
    for pos, raw in observed:
        label = raw[key]
        row = eligible("observation", pos, raw)
        if row is None:
            continue
        if multiplicity[label] != 1:
            reject("observation", pos, label, "duplicate_id")
            continue
        group = row[arm] if mode != "ols" else "Observed"
        if missing(group) or levels and group not in levels:
            reject("observation", pos, label, "outside_groups")
            continue
        raw_value = row[field]
        if mode in BINARY:
            value = {event: 1, control: 0}.get(raw_value)
        else:
            value = numeric(raw_value)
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
        selected.append(record)
    groups = sorted({r["arm"] for r in selected})
    if levels and set(levels) != set(groups):
        raise ValueError("No approved observations for a requested group")
    return selected, log, {"levels": levels or groups}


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


def fit(plan, records, context, omnibus):
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("Install SciPy and NumPy for the requested test") from exc
    mode, n = plan["method"], len(records)
    if not n:
        raise ValueError("No estimable members for " + mode)
    result = {"method": mode, "n": n, "members": [r["id"] for r in records], "p": None, **context}
    values = [r["value"] for r in records]
    if mode == "paired_t":
        if n < 2:
            raise ValueError("Paired t requires at least two complete pairs")
        estimate_mean(result, stat.fmean(values), stat.variance(values)/n, n-1, stats)
    elif mode == "wilcoxon":
        test = stats.wilcoxon(values, zero_method="wilcox", alternative="two-sided")
        result.update(statistic=float(test.statistic), p=float(test.pvalue))
    elif mode == "ols":
        x = np.asarray([[1., *r["x"]] for r in records])
        if n <= x.shape[1] or np.linalg.matrix_rank(x) < x.shape[1]:
            raise ValueError("OLS requires a full-rank design with positive residual degrees of freedom")
        q, upper = np.linalg.qr(x, mode="reduced")
        beta = np.linalg.solve(upper, q.T @ values)
        df = n-x.shape[1]
        residuals = values - x @ beta
        inverse = np.linalg.inv(upper)
        se = np.sqrt(np.diag(inverse @ inverse.T)*float(residuals @ residuals)/df)
        coefs = []
        for column, estimate, error in zip(["intercept", *plan["predictors"]], beta, se):
            item = {"column": column, "estimate": float(estimate), "p": None}
            if error > 0:
                estimate_mean(item, float(estimate), float(error)**2, df, stats)
                item.pop("difference")
            coefs.append(item)
        result.update(coefficients=coefs, df=df, p=coefs[1]["p"], tested_predictor=plan["predictors"][0])
    else:
        groups = [[r["value"] for r in records if r["arm"] == level] for level in context["levels"]]
        if mode in ("kruskal", "anova", "welch_anova"):
            if len(groups) < 2 or min(map(len, groups)) < 2:
                raise ValueError("Need at least two replicate units per treatment")
            if len(set(values)) == 1 or (mode != "kruskal" and all(len(set(g)) == 1 for g in groups)):
                result["warning"] = "No within-group variation was available for the omnibus test."
            elif mode == "welch_anova":
                test = omnibus(groups, stats)
                result.update({k: test[k] for k in ("statistic", "df", "p")})
                if test["p"] is None:
                    result["warning"] = "A zero sample variance leaves Welch weights undefined."
            else:
                test = (stats.kruskal if mode == "kruskal" else stats.f_oneway)(*groups)
                result.update(statistic=float(test.statistic), p=float(test.pvalue))
        else:
            if len(groups) != 2:
                raise ValueError("Exactly two levels are required for " + mode)
            two_groups(groups, result, mode, stats)
    return result


def report(spec, results, metrics, substitute):
    """All numeric report text, including user prose, comes from the delivered metrics table."""
    lines = ["# Field trial results", "", spec["narrative"], "",
             "Each comparison has its own eligible plots. The table shows actual tested denominators.", "",
             "| Question | Method | n | p |", "| --- | --- | ---: | ---: |"]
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

        label = token("name", name)
        lines.append("| " + " | ".join([label, measured("method"), measured("n"), measured("p")]) + " |")
        details.extend(["", "## " + label, ""])
        if row["method"] in PAIRED:
            details.append("The mean after-minus-before change over " + measured("pair_n") +
                           " complete pairs was " + measured("mean_difference") + ". Marginal sample sizes were " +
                           measured("before_n") + " and " + measured("after_n") +
                           ". Their marginal mean difference was " + measured("marginal_difference") + ".")
            if row["method"] == "wilcoxon":
                details.append("The signed-rank test omits zero differences.")
        elif row["method"] in BINARY:
            for j, (arm, count, n) in enumerate(zip(row["levels"], row["event_counts"], row["denominators"])):
                details.append("- " + token(f"arm_{j}", arm) + " had " + token(f"events_{j}", count) +
                               " events among " + token(f"total_{j}", n) + " plots.")
            details.append("The first group relative to the second had risk difference " +
                           measured("risk_difference") + " and odds ratio " + measured("odds_ratio") + ".")
        elif row["method"] == "ols":
            details.extend(["The main p value tests the first slope in a model with an intercept.", "",
                            "| Predictor | Coefficient | p |", "| --- | ---: | ---: |"])
            for j, term in enumerate(row["coefficients"]):
                details.append("| " + " | ".join(token(f"coef_{j}_{k}", term[k])
                                                  for k in ("column", "estimate", "p")) + " |")
        else:
            details.append("Treatment order was " + token("levels", ", ".join(row["levels"])) + ".")
        if row.get("interval"):
            lower, upper = row["interval"]
            details.append("Mean difference " + measured("difference") + " with " + token("confidence", "95%") +
                           " interval " + token("lower", lower) + " to " + token("upper", upper) +
                           " and half-width " + measured("ci_half_width") + ".")
        if row.get("warning"):
            details.append(measured("warning"))
    lines.extend(details + ["", "Cross-question p values are unadjusted. Nonsignificance does not prove equivalence.", ""])
    return substitute("\n".join(lines), metrics).encode("utf-8")
