import sys
sys.dont_write_bytecode = True

import argparse
import csv
import importlib.util
import io
import itertools
import json
import math
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape


_child = importlib.util.spec_from_file_location("crop_models", Path(__file__).with_name("landrace_inference.py"))
core = importlib.util.module_from_spec(_child)
_child.loader.exec_module(core)
check = core.require
GROUP = {"student_t", "welch_t", "mann_whitney", "anova", "welch_anova", "kruskal"}
PAIRED = {"paired_t", "wilcoxon"}
CORRELATION = {"pearson", "spearman"}
COUNTS = {"chi_square", "fisher"}
METHODS = GROUP | PAIRED | CORRELATION | COUNTS | {"describe", "auto", "ols"}


def roots(args):
    paths = [args.source, args.scratch, args.publish]
    for path in paths:
        check(".." not in path.parts and not any(p.is_symlink() for p in (path, *path.parents)),
              "Use local directories without links or parent traversal")
    result = [p.resolve() for p in paths]
    check(all(not a.is_relative_to(b) and not b.is_relative_to(a) for a, b in itertools.combinations(result, 2)),
          "Source, scratch and publication directories must be disjoint")
    return result


def inspect(raw, work):
    state = core.snapshot(raw)
    choices, notices = [], []
    lines = ["# Crop trial inventory", "", "Input files are read only. Proposed roles need scientific review.", ""]
    for name in sorted(state):
        if Path(name).suffix.lower() not in (".csv", ".tsv", ".db", ".sqlite", ".db3", ".sqlite3"):
            continue
        try:
            for _, table, header, rows in core.sources(raw, [name]):
                audit = core.inspect_columns(header, rows, {c.casefold() for c in core.ABSENT})
                roles = {k: v["suggested"] for k, v in audit.items()}
                choices.append({"feed": {"file": name, "table": table}, "column_roles": roles})
                lines.extend([f"## {name}" + (" / " + table if table else ""), "",
                              f"{len(rows)} raw records.", "", "| Column | Role | Missing | Distinct | Checks |",
                              "|---|---|---:|---:|---|"])
                for field, meta in audit.items():
                    lines.append(f"| {field} | {roles[field]} | {meta['missing']} | {meta['distinct']} | "
                                 f"{', '.join(meta['alerts']) or 'none'} |")
                lines.append("")
        except Exception as exc:
            notices.append(f"{name} could not be profiled. {exc}")
    if not choices:
        notices.append("Add a delimited table or a closed SQLite trial snapshot to the source directory.")
    if len(choices) > 1:
        notices.append("Choose one feed explicitly. Mirrored observations must not be stacked.")
    if notices:
        lines.extend(["## Review", ""] + ["- " + w for w in notices])
    starter = dict(choices[0]) if choices else {"feed": {"file": "", "table": None}, "column_roles": {}}
    if len(choices) > 1:
        starter["available_feeds"] = choices
    starter.update(derive={}, duplicates="keep", questions=[{"name": "trial", "method": "auto"}], responses={})
    core.write(core.relative(work, "trial_digest.md"), ("\n".join(lines)+"\n").encode("utf8"))
    core.write(core.relative(work, "trial.starter.json"), starter)
    core.write(core.relative(work, "trial_inventory.json"), {"sources": state, "feeds": choices, "warnings": notices})
    check(state == core.snapshot(raw), "Source changed during inspection")
    return 0


def normalize_trial(plan):
    plan = core.normalize_source(plan)
    if "column_roles" not in plan:
        plan["column_roles"] = plan.get("roles", plan.get("columns", {}))
    items = next((plan[key] for key in ("questions", "analyses", "tests", "analysis") if key in plan), None)
    if items is None:
        items = [dict(plan)] if "method" in plan else [{"method": "auto"}]
    if isinstance(items, dict):
        items = [items]
    check(isinstance(items, list) and all(isinstance(item, dict) for item in items),
          "Each trial question must be an object")
    for item in items:
        method = item.get("method", item.get("test"))
        check(isinstance(method, str), "Specify a trial method")
        method = method.strip().lower().replace("-", "_")
        item["method"] = {"welch": "welch_t", "welch_ttest": "welch_t", "regression": "ols",
                          "descriptive": "describe"}.get(method, method)
        if "outcome" not in item:
            for key in ("y", "vertical", "response"):
                if key in item:
                    item["outcome"] = item[key]
                    break
        if item["method"] in CORRELATION | {"ols"}:
            if "predictor" not in item and ("x" in item or "horizontal" in item):
                item["predictor"] = item.get("x", item.get("horizontal"))
        elif "group" not in item:
            for key in ("factor", "split", "x", "horizontal"):
                if key in item:
                    item["group"] = item[key]
                    break
    plan["questions"] = items
    return plan


def read_feed(raw, plan):
    feed = plan.get("feed", plan.get("source"))
    if isinstance(feed, str):
        feed = {"file": feed}
    check(isinstance(feed, dict) and feed.get("file"), "Choose one observation feed")
    file = feed["file"]
    sql = plan.get("sql", feed.get("sql"))
    if sql:
        header, rows = core.api.select_rows(core.relative(raw, file), sql)
    else:
        table = feed.get("table", feed.get("relation"))
        choices = [(h, r) for _, t, h, r in core.sources(raw, [file]) if table is None or table == t]
        check(len(choices) == 1, "Choose a unique source file and SQLite table")
        header, rows = choices[0]
    check(rows and header and all(len(values) == len(header) for i, values in rows), "Empty or ragged trial")
    check(len(set(header)) == len(header) and all(x.strip() for x in header), "Check field names")
    return header, rows


def csv_bytes(header, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue().encode("utf8")


def table_products(plan, header, rows, notices):
    missing = {str(v).strip().casefold() for v in plan.get("missing_codes", [])} | {
        token.casefold() for token in core.ABSENT} | {">uloq"}
    if any(core.number(x) == 0 for x in missing):
        missing = {x for x in missing if core.number(x) != 0}
        notices.append("A missing code matched real zero. Measured zeroes were preserved.")
    original = csv_bytes(header, [values for _, values in rows])
    fields, matrix = core.api.derive(header, rows, plan.get("derive"), missing)
    audit = core.inspect_columns(fields, matrix, missing)
    declared = plan.get("column_roles", {})
    check(isinstance(declared, dict) and not (set(declared) - set(fields)), "Unknown column_roles field")
    questions = plan.get("questions", plan.get("analyses", plan.get("tests", [plan])))
    inferred = {}
    for q in questions:
        method = q.get("method")
        if method not in METHODS or method == "auto":
            continue
        inferred[q.get("group", q.get("factor"))] = "factor"
        inferred[q.get("outcome", q.get("y"))] = "factor" if method in COUNTS else "numeric"
        if method in CORRELATION:
            inferred[q.get("predictor", q.get("x"))] = "numeric"
        if method == "ols":
            for column in q.get("predictors", [q.get("predictor")]):
                inferred[column] = "numeric"
        if method in PAIRED:
            inferred[q.get("subject", q.get("id"))] = "identifier"
            if not (q.get("time") or q.get("group") or q.get("factor")):
                for column in ("before", "after"):
                    inferred[q.get(column)] = "numeric"
    roles = {}
    for key in fields:
        value = declared.get(key, inferred.get(key, "numeric" if key not in header else audit[key]["suggested"]))
        if "integer_levels" in audit[key]["alerts"] and key not in declared:
            notices.append(f"{key} has two to six integer levels. Review the proposed role before interpretation.")
        role = value.get("role") if isinstance(value, dict) else value
        role = {"categorical": "factor", "group": "factor", "continuous": "numeric",
                "id": "identifier", "outcome": "numeric", "predictor": "numeric"}.get(role, role)
        check(role in {"numeric", "identifier", "factor", "ignore"}, "Unknown column role for " + key)
        roles[key] = role
    check(plan.get("duplicates", "keep") in ("keep", "drop_exact"), "Choose keep or drop_exact for duplicates")
    ids = [k for k, role in roles.items() if role == "identifier"]
    seen_rows, seen_ids, cleaned = {}, {}, []
    logs = {key: [] for key in ("missing", "duplicates", "mismatches", "outliers")}
    for index, values in matrix:
        row = {}
        for key, token in zip(fields, values):
            if core.omitted(token, missing):
                logs["missing"].append([index, key, token, "missing_or_censored", ""])
                value = None
            elif roles[key] == "numeric":
                value = core.number(token)
                if value is None:
                    logs["mismatches"].append([index, key, token, "invalid_number", ""])
            else:
                value = token.strip()
            row[key] = value
        signature = tuple(values[:len(header)])
        key = tuple(row[x] for x in ids)
        if ids and None not in key:
            if key in seen_ids:
                logs["duplicates"].append([index, "|".join(ids), "|".join(key), "repeated_id", seen_ids[key]])
            else:
                seen_ids[key] = index
        if signature in seen_rows:
            logs["duplicates"].append([index, "", "", "exact_copy", seen_rows[signature]])
            if plan.get("duplicates") == "drop_exact":
                continue
        else:
            seen_rows[signature] = index
        cleaned.append((index, row))
    for key in fields:
        if roles[key] != "numeric":
            continue
        entries = [(i, r[key]) for i, r in cleaned if r[key] is not None]
        if len(entries) < 4:
            continue
        values = [x for _, x in entries]
        lo, median, hi = statistics.quantiles(values, method="inclusive")
        mad = statistics.median(abs(x-median) for x in values)
        for index, value in entries:
            if value < lo - 1.5*(hi-lo) or value > hi + 1.5*(hi-lo):
                logs["outliers"].append([index, key, value, "tukey", 1.5])
            if mad:
                z = .6744897501960817*(value-median)/mad
                if abs(z) > 3.5:
                    logs["outliers"].append([index, key, value, "modified_z", z])
        if not mad:
            notices.append(f"{key} has zero median absolute deviation. Modified Z scores are undefined.")
    if logs["outliers"]:
        notices.append("Tukey or modified Z alerts were retained in the analysis.")
    if logs["duplicates"]:
        notices.append("The duplicate ledger includes repeated identifiers and exact record copies.")
    ledger = [[name, *entry] for name, entries in logs.items() for entry in entries]
    products = {"raw_snapshot.csv": original,
                "cleaned.csv": csv_bytes(fields, [[r[c] for c in fields] for i, r in cleaned]),
                "row_quality.csv": csv_bytes(["ledger", "record", "column", "raw", "rule", "detail"], ledger)}
    return roles, cleaned, products, {name: len(entries) for name, entries in logs.items()}


def exploratory(roles, data, expand):
    numeric = [k for k in roles if roles[k] == "numeric" and len({r[k] for i, r in data} - {None}) >= 2]
    factors = [k for k in roles if roles[k] == "factor" and 2 <= len({r[k] for i, r in data}-{None}) <= 12]
    result = []
    for x, y in itertools.product(factors, numeric):
        groups = defaultdict(list)
        for _, row in data:
            if row[x] is not None and row[y] is not None:
                groups[row[x]].append(row[y])
        if len(groups) >= 2 and all(len(set(v)) > 1 for v in groups.values()):
            result.append({"method": "welch_t" if len(groups) == 2 else "welch_anova", "group": x, "outcome": y})
        if result and not expand:
            return result
        if len(result) == 24:
            return result
    for x, y in itertools.combinations(numeric, 2):
        pairs = [(r[x], r[y]) for i, r in data if None not in (r[x], r[y])]
        if len(pairs) >= 4 and all(len(set(a)) >= 2 for a in zip(*pairs)):
            result.append({"method": "spearman", "predictor": x, "outcome": y})
        if len(result) == 24 or result and not expand:
            break
    if not result and numeric:
        result = [{"method": "describe", "outcome": numeric[0]}]
    check(result, "No eligible numeric response. Check column_roles.")
    return result


def plans(plan, data, roles, screen, notices):
    items = [{"method": "auto"}] if screen else plan.get("questions", plan.get("analyses", plan.get("tests")))
    if items is None:
        items = [plan] if "method" in plan else [{"method": "auto"}]
    check(isinstance(items, list) and items, "A plan needs at least one question")
    result = {}
    for index, entry in enumerate(items, 1):
        check(isinstance(entry, dict) and entry.get("method") in METHODS, "Unsupported trial method")
        name = entry.get("name", entry.get("tag", f"q{index}"))
        check(isinstance(name, str) and name.strip(), "Name each analysis")
        if entry["method"] == "auto":
            notices.append("Exploratory screen. Choices use role, completeness and variation, never the smallest p value.")
            selected = exploratory(roles, data, screen)
        else:
            selected = [dict(entry)]
        for sequence, question in enumerate(selected, 1):
            key = name if len(selected) == 1 else f"{name}_{sequence}"
            check(key not in result, "Question names must be unique")
            question["exploratory"] = entry["method"] == "auto"
            question["group"] = question.get("group", question.get("factor"))
            question["outcome"] = question.get("outcome", question.get("y"))
            question["predictor"] = question.get("predictor", question.get("x"))
            if question["method"] == "describe" and not question["outcome"]:
                question["outcome"] = next((k for k, v in roles.items() if v == "numeric"), None)
            result[key] = question
    return result


def summary(values):
    return {"n": len(values), "mean": statistics.fmean(values),
            "sd": statistics.stdev(values) if len(values) >= 2 else None,
            "median": statistics.median(values), "min": min(values), "max": max(values)}


def holm(items):
    last = 0.
    for index, item in enumerate(sorted(items, key=lambda a: a["p"])):
        last = max(last, min(1., (len(items)-index)*item["p"]))
        item["holm"] = last


def paired_data(q, rows):
    subject = q.get("subject", q.get("id"))
    before, after = q.get("before"), q.get("after")
    visit, outcome = q.get("time", q.get("group")), q.get("outcome")
    if visit and not before and not after:
        before, after = q["levels"]
    check(subject and before and after and before != after, "Specify the subject, before and after")
    lookup = defaultdict(lambda: defaultdict(list))
    for i, row in rows:
        label = row[subject]
        if label is None:
            continue
        if visit:
            if row[visit] in (before, after):
                lookup[label][row[visit]].append((i, row[outcome]))
        else:
            for key in (before, after):
                lookup[label][key].append((i, row[key]))
    pairs = []
    for label, visits in lookup.items():
        if len(visits[before]) != 1 or len(visits[after]) != 1:
            continue
        (pre, a), (post, b) = visits[before][0], visits[after][0]
        if a is None or b is None:
            continue
        check(isinstance(a, float) and isinstance(b, float), "Paired responses must be numeric")
        if q["method"] != "wilcoxon" or a != b:
            pairs.append({"subject": label, "records": sorted({pre, post}), "before": a, "after": b,
                          "difference": b-a})
    return pairs


def inference(q, rows, roles):
    st = core.st
    method, y, x, group = (q[k] for k in ("method", "outcome", "predictor", "group"))
    result = {"method": method, "exploratory": q["exploratory"], "outcome": y}
    assumptions, means, posthoc = {}, {}, []
    if method in PAIRED:
        pairs = paired_data(q, rows)
        change = [r["difference"] for r in pairs]
        n = len(change)
        check(n >= 2, "Two usable complete pairs are required")
        means["after minus before"] = summary(change)
        half = st.t.ppf(.975, n-1)*statistics.stdev(change)/math.sqrt(n)
        mean = statistics.fmean(change)
        if method == "paired_t":
            check(max(change) > min(change), "Paired differences have no variance")
            test = st.ttest_1samp(change, 0)
        else:
            test = st.wilcoxon(change, alternative="two-sided")
        result.update(core.result_of(test), pairs=pairs, n=n, difference=mean,
                      ci95=[float(mean-half), float(mean+half)], interval_target="mean difference",
                      members=[i for pair in pairs for i in pair["records"]])
        assumptions["shapiro_differences"] = core.normality(change)
    else:
        predictors = q.get("predictors", [x] if x else [])
        numeric = [] if method in COUNTS else [y]
        factors = [group] if method in GROUP | COUNTS or method == "describe" and group else []
        if method in CORRELATION:
            numeric.append(x)
        if method == "ols":
            check(isinstance(predictors, list) and predictors and len(set(predictors)) == len(predictors),
                  "OLS needs distinct predictors")
            numeric.extend(predictors)
        check(all(roles.get(c) == "numeric" for c in numeric), "Check numeric column_roles")
        check(all(roles.get(c) == "factor" for c in factors), "Check factor column_roles")
        check(method not in COUNTS or roles.get(y) == "factor", "Event categories need a factor role")
        columns = numeric + factors + ([y] if method in COUNTS else [])
        levels = [str(v) for v in q.get("levels", [])]
        kept = [(i, r) for i, r in rows if all(r[c] is not None for c in columns)
                and (not levels or not factors or r[group] in levels)]
        check(kept, "No complete cases for this question")
        result.update(n=len(kept), members=[i for i, r in kept])
        if method in GROUP | COUNTS | {"describe"}:
            if factors:
                levels = levels or sorted({r[group] for i, r in kept})
                check(len(set(levels)) == len(levels), "Repeated treatment level")
                groups = {level: [r[y] for i, r in kept if r[group] == level] for level in levels}
            else:
                groups = {"all": [r[y] for i, r in kept]}
            check(all(groups.values()), "Empty treatment group")
            result["group"] = group
            result["sizes"] = {k: len(v) for k, v in groups.items()}
            if method in COUNTS:
                categories = sorted({r[y] for i, r in kept})
                check(len(levels) >= 2 and len(categories) >= 2, "Need at least two rows and two columns")
                result.update(levels=levels, categories=categories)
                if method == "fisher":
                    check(len(levels) == len(categories) == 2, "Fisher needs a 2 by 2 table")
                    event = str(q.get("event", categories[-1]))
                    check(event in categories, "Event label is absent")
                    result.update(core.binary({"levels": levels, "event": event, "factor": group, "outcome": y}, kept))
                    result.update(categories=[event, next(c for c in categories if c != event)], p=result["fisher"]["p"])
                else:
                    table = [[values.count(cat) for cat in categories] for values in groups.values()]
                    chi, p, df, expected = st.chi2_contingency(table, correction=False)
                    result.update(table=table, statistic=float(chi), p=float(p), df=int(df),
                                  cramers_v=math.sqrt(chi/(len(kept)*min(len(levels)-1, len(categories)-1))))
                    assumptions.update(expected=expected.tolist(), sparse_cells=int((expected < 5).sum()))
            else:
                means = {name: summary(values) for name, values in groups.items()}
                assumptions["shapiro"] = {k: core.normality(v) for k, v in groups.items()}
                result["descriptives"] = means
                if method in GROUP:
                    check(len(groups) >= 2 and all(len(v) >= 2 for v in groups.values()),
                          "Each treatment needs two observations")
                    arrays = list(groups.values())
                    if method in {"student_t", "welch_t", "mann_whitney"}:
                        check(len(groups) == 2, "Declare exactly two treatment levels")
                        a, b = arrays
                        result.update(levels=levels, difference=statistics.fmean(a)-statistics.fmean(b))
                        if method == "mann_whitney":
                            result.update(core.result_of(st.mannwhitneyu(a, b, alternative="two-sided")))
                        else:
                            pooled = method == "student_t"
                            check(statistics.variance(a)+statistics.variance(b) > 0, "Zero standard error")
                            fit = st.ttest_ind(a, b, equal_var=pooled)
                            result.update(core.result_of(fit))
                            va, vb = statistics.variance(a), statistics.variance(b)
                            n, m = len(a), len(b)
                            if pooled:
                                df = n+m-2
                                se = math.sqrt(((n-1)*va+(m-1)*vb)*(1/n+1/m)/df)
                            else:
                                se = math.sqrt(va/n+vb/m)
                                df = se**4 / ((va/n)**2/(n-1)+(vb/m)**2/(m-1))
                            margin = float(st.t.ppf(.975, df))*se
                            result.update(df=df, ci95=[result["difference"]-margin, result["difference"]+margin])
                    elif method == "kruskal":
                        result.update(core.result_of(st.kruskal(*arrays)), df=len(arrays)-1, levels=levels)
                    else:
                        check(all(len(set(v)) > 1 for v in arrays), "Omnibus variance is undefined")
                        fit = core.omnibus(arrays)["welch" if method == "welch_anova" else "anova"]
                        result.update(fit, levels=levels)
                    if any(len(set(abs(x-statistics.median(v)) for x in v)) > 1 for v in arrays):
                        assumptions["levene"] = core.result_of(st.levene(*arrays, center="median"))
                    for a, b in itertools.combinations(groups, 2):
                        left, right = groups[a], groups[b]
                        if method in ("kruskal", "mann_whitney"):
                            stat = st.mannwhitneyu(left, right, alternative="two-sided")
                            pair = {"left": a, "right": b, "test": "mann_whitney",
                                    "difference": statistics.fmean(left)-statistics.fmean(right), "p": float(stat.pvalue)}
                        elif len(set(left)) == len(set(right)) == 1:
                            continue
                        else:
                            pair = core.pair_summary(a, b, left, right)
                            pair["test"] = "welch_t"
                        posthoc.append(pair)
                    holm(posthoc)
                    result["posthoc"] = posthoc
        elif method in CORRELATION:
            result.update(core.correlation({"outcome": y, "predictor": x, "primary": method}, kept))
            means[y] = summary([r[y] for i, r in kept])
            means[x] = summary([r[x] for i, r in kept])
            assumptions["ci_method"] = "Fisher z approximation" if result["ci95"] else "Too few observations"
        elif method == "ols":
            result.update(core.regression({"outcome": y, "predictors": predictors}, kept))
            result["predictors"] = predictors
            means[y] = summary([r[y] for i, r in kept])
            assumptions.update({k: result[k] for k in ("reset2", "residual_shapiro", "influence_cutoff")})
    result["excluded_records"] = sorted({i for i, _ in rows} - set(result["members"]))
    return result, assumptions, means, posthoc


def chart(title, estimate):
    """Render aggregates used by this question, including the tested population size."""
    if estimate.get("descriptives"):
        bars = [(k, v["mean"]) for k, v in estimate["descriptives"].items()]
        metric = "Mean response"
    elif "table" in estimate:
        bars = [(f"{label} / {cat}", count) for label, counts in zip(estimate["levels"], estimate["table"])
                for cat, count in zip(estimate["categories"], counts)]
        metric = "Observed count"
    elif "coefficients" in estimate:
        bars = list(estimate["coefficients"].items())
        metric = "OLS coefficients"
    elif "r" in estimate:
        bars = [(estimate["method"], estimate["r"])]
        metric = "Correlation"
    else:
        bars = [(str(p["subject"]), p["difference"]) for p in estimate["pairs"]]
        metric = "Within-plot change"
    height = 100 + 32*len(bars)
    bound = max((abs(v) for _, v in bars), default=1.) or 1.
    ns = "ht" + "tp://www.w3.org/2000/svg"
    items = [f'<svg xmlns="{ns}" width="840" height="{height}" viewBox="0 0 840 {height}">',
             '<rect width="100%" height="100%" fill="#fff"/>',
             '<g font-family="sans-serif" font-size="14" fill="#193b34">',
             f'<text x="18" y="28" font-size="20">{escape(title)}</text>',
             f'<text x="18" y="54">{metric} · N = {estimate["n"]}</text>',
             f'<path d="M480 64V{height-12}" stroke="#9aaea8"/>']
    for i, (label, value) in enumerate(bars):
        width = 230*abs(value)/bound
        x = 480-width if value < 0 else 480
        y = 72+32*i
        color = "#ae6225" if value < 0 else "#246750"
        items.extend([f'<text x="18" y="{y+15}">{escape(str(label))}</text>',
                      f'<rect x="{x:.3f}" y="{y}" width="{width:.3f}" height="19" fill="{color}"/>',
                      f'<text x="730" y="{y+15}">{value:.6g}</text>'])
    return ("\n".join(items+["</g></svg>", ""])).encode("utf8")


def independent_check(raw, plan, answers, resolved, roles):
    """Reopen source records, reconstruct membership and check estimates by separate numerical paths."""
    ids = set()
    fields, raw_records = read_feed(raw, plan)
    missing = {str(v).strip().casefold() for v in plan.get("missing_codes", [])} | {
        x.casefold() for x in core.ABSENT} | {">uloq"}
    missing = {x for x in missing if core.number(x) != 0}
    columns, records = core.api.derive(fields, raw_records, plan.get("derive"), missing)
    matrix = {}
    for i, row in records:
        signature = tuple(row[:len(fields)])
        if plan.get("duplicates") == "drop_exact" and signature in ids:
            continue
        ids.add(signature)
        matrix[i] = {k: None if core.omitted(v, missing) else core.number(v) if roles[k] == "numeric" else v.strip()
                     for k, v in zip(columns, row)}

    def close(a, b):
        check(math.isclose(float(a), float(b), rel_tol=1e-8, abs_tol=1e-10), "Raw estimate mismatch")

    for name, result in answers.items():
        q = resolved[name]
        method, y, group = q["method"], q["outcome"], q.get("group")
        if method in PAIRED:
            got = {}
            visit = q.get("time", group)
            subject = q.get("subject", q.get("id"))
            points = [q["before"], q["after"]] if "before" in q else q["levels"]
            for i, row in matrix.items():
                if row[subject] is not None:
                    by_visit = got.setdefault(row[subject], {p: [] for p in points})
                    for slot in points:
                        if not visit or row[visit] == slot:
                            by_visit[slot].append((i, row[y if visit else slot]))
            diffs, indices = [], []
            for label, pair in got.items():
                if any(len(a) != 1 or a[0][1] is None for a in pair.values()):
                    continue
                (i, x), (j, z) = [pair[slot][0] for slot in points]
                if method == "wilcoxon" and z == x:
                    continue
                diffs.append(z-x)
                indices.extend(sorted({i, j}))
            check(indices == result["members"] and len(diffs) == result["n"], "Paired denominator mismatch")
            close(math.fsum(diffs)/len(diffs), result["difference"])
            if method == "paired_t":
                statistic = statistics.mean(diffs)*math.sqrt(len(diffs))/statistics.stdev(diffs)
                close(result["p"], 2*core.st.t.sf(abs(statistic), len(diffs)-1))
            continue
        necessary = [y]
        if method in GROUP | COUNTS or (method == "describe" and group):
            necessary.append(group)
        if method in CORRELATION:
            necessary.append(q["predictor"])
        if method == "ols":
            necessary.extend(result["predictors"])
        levels = [str(v) for v in q.get("levels", [])]
        selected = {i: row for i, row in matrix.items() if all(row[c] is not None for c in necessary)
                    and (not levels or group not in necessary or row[group] in levels)}
        check(list(selected) == result["members"] and len(selected) == result["n"], "Membership mismatch")
        rows = list(selected.values())
        if method in GROUP or method == "describe":
            for level, summary_row in result["descriptives"].items():
                v = [r[y] for r in rows if not group or r[group] == level]
                check(len(v) == summary_row["n"], "Denominator mismatch")
                close(summary_row["mean"], math.fsum(v)/len(v))
        elif method in COUNTS:
            bins = Counter((r[group], r[y]) for r in rows)
            counts = [[bins[level, cat] for cat in result["categories"]] for level in result["levels"]]
            check(counts == result["table"], "Contingency count mismatch")
            if method == "chi_square":
                n = len(rows)
                expected = [[sum(a)*sum(c)/n for c in zip(*counts)] for a in counts]
                chi = sum((v-e)**2/e for row, exp in zip(counts, expected) for v, e in zip(row, exp))
                close(chi, result["statistic"])
                close(core.st.chi2.sf(chi, result["df"]), result["p"])
        elif method == "ols":
            design = [[1.] + [r[k] for k in result["predictors"]] for r in rows]
            beta = core.np.linalg.lstsq(design, [r[y] for r in rows], rcond=None)[0]
            for variable, coefficient in zip(["intercept", *result["predictors"]], beta):
                close(coefficient, result["coefficients"][variable])
        elif method in CORRELATION:
            pair = [[r[k] for r in rows] for k in (q["predictor"], y)]
            if method == "spearman":
                pair = [core.st.rankdata(a) for a in pair]
            close(core.np.corrcoef(*pair)[0, 1], result["r"])


def report(answers, counts, notices):
    lines = ["# Crop trial inference", "",
             "Each comparison uses its own complete records. Pair differences are after minus before.",
             "The order of independent groups defines the direction of the mean contrast.", "",
             "| Question | Method | N | Two-sided or omnibus p |", "|---|---|---:|---:|"]
    for key, item in answers.items():
        p = item.get("p")
        display = f"{p:.6g}" if isinstance(p, (float, int)) else "See details"
        lines.append(f"| {key} | {item['method']} | {item['n']} | {display} |")
    for key, item in answers.items():
        lines.extend(["", f"## {key}", ""])
        if "r" in item:
            lines.append(f"The correlation is {item['r']:.5g}. Holm-adjusted p = {item['holm']:.5g}.")
        if "difference" in item:
            lines.append(f"Mean difference = {item['difference']:.6g}.")
        if "cramers_v" in item:
            lines.append(f"Cramér's V = {item['cramers_v']:.5g}, df = {item['df']}.")
        if "rd" in item:
            odds = item["odds_ratio"]
            lines.append(f"Risk difference = {item['rd']:.5g}. Odds ratio = "
                         + (f"{odds:.5g}." if odds is not None else "unbounded."))
        if "coefficients" in item:
            lines.extend(["| Variable | Slope or intercept | HC3 SE | p |", "|---|---:|---:|---:|"])
            for k, beta in item["coefficients"].items():
                lines.append(f"| {k} | {beta:.5g} | {item['hc3'][k]:.5g} | {item['p'][k]:.5g} |")
            lines.append(f"\nCook's D threshold = {item['influence_cutoff']:.5g}. "
                         f"RESET-2 p = {core.fmt(item['reset2']['p'])}.")
        elif item.get("ci95"):
            low, high = item["ci95"]
            lines.append(f"The 95% interval runs from {low:.6g} to {high:.6g}.")
        for level, values in item.get("descriptives", {}).items():
            lines.append(f"- {level} has mean {values['mean']:.6g} from {values['n']} observations.")
        if item["method"] in {"mann_whitney", "kruskal", "wilcoxon"}:
            lines.append("The test operates on ranks. Any reported mean or mean interval is descriptive.")
    lines.extend(["", "## Quality ledger", ""])
    lines.extend(f"- {key.title()} entries numbered {number}." for key, number in counts.items())
    lines.extend(["", "## Scope", "", "An exploratory association does not establish a causal effect."])
    lines.extend("- " + message for message in dict.fromkeys(notices))
    return ("\n".join(lines)+"\n").encode("utf8")


def replay():
    return b'''import sys
sys.dont_write_bytecode = True

import argparse
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
parser.add_argument("--scratch", "--work", type=Path, required=True)
parser.add_argument("--publish", "--output", type=Path, required=True)
a = parser.parse_args()
for stage in ("analyze", "audit-only"):
    subprocess.run([sys.executable, "-B", a.kit_home / "engine" / "landrace_inference.py", stage,
                    "--plan", Path(__file__).with_name("trial_plan.json"), "--source", a.source,
                    "--scratch", a.scratch, "--publish", a.publish], check=True)
'''


def run(args):
    raw, work, out = roots(args)
    if args.verb == "inspect":
        return inspect(raw, work)
    checking = args.verb in ("audit-only", "verify", "finalize")
    case_file = core.relative(raw, "case.json")
    case = core.read(case_file) if case_file.is_file() else {}
    state = core.snapshot(raw)
    reviewed = core.relative(work, "trial.plan.json")
    plan_path = args.plan or (reviewed if reviewed.is_file() else core.relative(work, "trial.starter.json"))
    check(".." not in plan_path.parts and not any(p.is_symlink() for p in (plan_path, *plan_path.parents)),
          "Unsafe plan path")
    plan = normalize_trial(core.read(plan_path))
    for key, default in (("responses", {}), ("column_roles", {}), ("derive", {}), ("duplicates", "keep")):
        plan.setdefault(key, default)
    seal = core.relative(work, "trial_seal.json")
    old = core.read(seal) if seal.is_file() else {}
    if args.verb == "screen" or checking and old.get("screen"):
        plan["screen"] = True
    fingerprint = core.digest(json.dumps(plan, ensure_ascii=False, allow_nan=False).encode("utf8"))
    if checking:
        check(old.get("sources") == state and old.get("plan_sha256") == fingerprint, "Source or plan drift")
    if old:
        check(old["sources"] == state, "Source drift requires a fresh scratch directory")
    core.dependencies()
    notices, answers, assumptions, summaries, comparisons = [], {}, {}, [], []
    header, rows = read_feed(raw, plan)
    roles, cleaned, products, counts = table_products(plan, header, rows, notices)
    decisions = plans(plan, cleaned, roles, plan.get("screen", False), notices)
    for index, (name, question) in enumerate(decisions.items(), 1):
        fit, diagnosis, descriptive, pairs = inference(question, cleaned, roles)
        if diagnosis.get("sparse_cells"):
            notices.append(f"{name} has expected counts below five. The chi-square approximation is uncertain.")
        answers[name], assumptions[name] = fit, diagnosis
        for label, row in descriptive.items():
            summaries.append([name, label, *[row[k] for k in ("n", "mean", "sd", "median", "min", "max")]])
        for pair in pairs:
            comparisons.append([name, *[pair[k] for k in ("left", "right", "test", "difference", "p", "holm")]])
        products[f"figures/trial_{index:02d}.svg"] = chart(name, fit)
    holm([entry for entry in answers.values() if entry["method"] in CORRELATION])
    independent_check(raw, plan, answers, decisions, roles)
    figure_hashes = {k: core.digest(v) for k, v in products.items() if k.startswith("figures/")}
    evidence = {"column_roles": roles, "quality_counts": counts, "analyses": answers, "questions": decisions,
                "figure_sha256": figure_hashes,
                "raw_rows": len(rows), "cleaned_rows": len(cleaned), "source_sha256": state,
                "independent_recompute": True}
    products.update({
        "descriptives.csv": csv_bytes(["question", "level", "n", "mean", "sd", "median", "min", "max"], summaries),
        "posthoc.csv": csv_bytes(["question", "left", "right", "test", "difference", "p", "holm"], comparisons),
        "analysis_evidence.json": core.blob(evidence), "assumptions.json": core.blob(assumptions),
        "interpretation.md": report(answers, counts, notices), "reproduce.py": replay(),
        "trial_plan.json": (json.dumps(plan, ensure_ascii=False, indent=2)+"\n").encode("utf8")})
    bindings = core.delivery.bind_products(case, products, answers, "estimates.json", "interpretation.md")
    allowed = core.delivery.permitted(case)
    if allowed is not None:
        products = {name: content for name, content in products.items() if name in allowed}
        check(not (set(core.snapshot(out)) - allowed), "Publication has a file outside allowed_files")
    receipt = core.relative(out if allowed is None or "result.json" in allowed else work, "result.json")
    required = core.contract(case)[1]
    check(not (required - set(products) - {"result.json"}), "Unbound required file")
    check(products or receipt.parent == out, "No scientific evidence permitted")
    check(core.snapshot(raw) == state, "Input changed during inference")
    hashes = {name: core.digest(data) for name, data in products.items()}
    record = {"sources": state, "plan_sha256": fingerprint, "exports": hashes, "screen": bool(plan.get("screen"))}
    responses = plan.get("responses", {})
    check(isinstance(responses, dict) and not set(responses).intersection(
          core.delivery.SYSTEM_FIELDS | bindings.keys() | {"uncertainty"}), "Reserved trial response")
    result = dict(responses, case_id=case.get("case_id", plan.get("case_id", "crop-trial")), status="completed",
                  analyses=answers, warnings=list(dict.fromkeys(notices)), issues=[], exports=hashes,
                  provenance={"source_sha256": state})
    result.update(bindings)
    if checking:
        check(record == old, "Recomputed evidence differs from the analysis seal")
        prior = core.api.checked_receipt(work, core.read(receipt), core.delivery)
        check(prior.get("analyses") == answers and prior.get("case_id") == result["case_id"]
              and all(prior.get(k) == v for k, v in bindings.items()), "Edited estimates or bindings")
        for name, blob in products.items():
            path = core.relative(out, name)
            check(path.is_file() and path.read_bytes() == blob, "Recomputed content differs from " + name)
    else:
        for name, content in products.items():
            core.write(core.relative(out, name), content)
        # Retire only unchanged generated charts no longer in the reviewed question set.
        for name, checksum in old.get("exports", {}).items():
            if name not in products and re.fullmatch(r"figures/trial_\d+\.svg", name):
                path = core.relative(out, name)
                if path.is_file() and core.digest(path.read_bytes()) == checksum:
                    path.unlink()
        core.write(seal, record)
        core.write(receipt, result)
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description="Profile, estimate and independently audit crop trial outcomes.")
    parser.add_argument("verb", choices=("inspect", "analyze", "screen", "audit-only", "build", "verify", "finalize"))
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--plan", "--spec", type=Path)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.verb in ("verify", "audit-only") else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
