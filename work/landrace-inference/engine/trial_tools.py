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
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape


_child = importlib.util.spec_from_file_location("crop_models", Path(__file__).with_name("landrace_inference.py"))
core = importlib.util.module_from_spec(_child)
_child.loader.exec_module(core)
_audit = importlib.util.spec_from_file_location("trial_audit", Path(__file__).with_name("recheck_trials.py"))
auditor = importlib.util.module_from_spec(_audit)
_audit.loader.exec_module(auditor)
_charts = importlib.util.spec_from_file_location("trial_charts", Path(__file__).with_name("trial_charts.py"))
charts = importlib.util.module_from_spec(_charts)
_charts.loader.exec_module(charts)
check = core.require
need = core.estimable
GROUP = {"student_t", "welch_t", "mann_whitney", "anova", "welch_anova", "kruskal"}
PAIRED = {"paired_t", "wilcoxon"}
CORRELATION = {"pearson", "spearman"}
COUNTS = {"chi_square", "fisher"}
METHODS = GROUP | PAIRED | CORRELATION | COUNTS | {"describe", "auto", "ols"}
METHOD_ALIASES = {
    "welch": "welch_t", "welch_ttest": "welch_t", "welch_t_test": "welch_t",
    "t_test": "welch_t", "ttest": "welch_t", "ttest_ind": "welch_t", "independent_t": "welch_t",
    "student_t_test": "student_t", "pooled_t": "student_t",
    "mann_whitney_u": "mann_whitney", "mwu": "mann_whitney", "wilcoxon_rank_sum": "mann_whitney", "rank_sum": "mann_whitney",
    "oneway_anova": "anova", "one_way_anova": "anova", "f_test": "anova",
    "kruskal_wallis": "kruskal", "kw": "kruskal",
    "paired_t_test": "paired_t", "ttest_rel": "paired_t", "dependent_t": "paired_t",
    "wilcoxon_signed_rank": "wilcoxon", "signed_rank": "wilcoxon",
    "pearson_r": "pearson", "pearsonr": "pearson", "correlation": "pearson",
    "spearman_r": "spearman", "spearmanr": "spearman", "rank_correlation": "spearman",
    "chi2": "chi_square", "chisq": "chi_square", "chi_squared": "chi_square", "contingency": "chi_square",
    "fisher_exact": "fisher",
    "regression": "ols", "linear_regression": "ols", "lm": "ols", "ols_hc3": "ols", "hc3": "ols",
    "descriptive": "describe", "summary": "describe", "descriptives": "describe", "profile": "describe",
    "explore": "auto", "exploratory": "auto", "screening": "auto",
}
DICT_FILE_RE = re.compile(r"(?:^|[_ -])(?:dict|dictionary|codebook|schema|metadata|glossary|readme)(?:$|[_ .-])", re.I)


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
    choices, ranked, notices = [], [], []
    lines = ["# Dataset inventory", "", "Input files are read only. Proposed roles need scientific review.", "", core.INTEGER_REVIEW, ""]
    for name in sorted(state):
        if Path(name).suffix.lower() not in (".csv", ".tsv", ".db", ".sqlite", ".db3", ".sqlite3"):
            continue
        try:
            for _, table, header, rows in core.sources(raw, [name]):
                audit = core.inspect_columns(header, rows, {c.casefold() for c in core.ABSENT})
                roles = {k: v["suggested"] for k, v in audit.items()}
                numeric = {k: "numeric" for k, v in audit.items() if v["numeric"] and roles[k] != "identifier"}
                units = core.measurement_units({}, header, rows, numeric, {c.casefold() for c in core.ABSENT})
                entry = {"feed": {"file": name, "table": table}, "column_roles": roles}
                choices.append(entry)
                num_role_count = sum(1 for r in roles.values() if r == "numeric")
                is_meta = bool(DICT_FILE_RE.search(Path(name).stem))
                ranked.append(((int(num_role_count > 0), int(not is_meta), len(rows), num_role_count), entry))
                lines.extend([f"## {name}" + (" / " + table if table else ""), "",
                              f"{len(rows)} raw records.", "", "| Column | Role | Missing | Distinct | Checks | Unit |",
                              "|---|---|---:|---:|---|---|"])
                for field, meta in audit.items():
                    observed = units.get(field, [])
                    if len(observed) > 1:
                        notices.append(f"{name} / {field} 检测到多种单位（{', '.join(observed)}），请先按数据字典统一单位后再分析。")
                    lines.append(f"| {field} | {roles[field]} | {meta['missing']} | {meta['distinct']} | "
                                 f"{', '.join(meta['alerts']) or 'none'} | {', '.join(observed) or 'unit unspecified'} |")
                lines.append("")
        except Exception as exc:
            notices.append(f"{name} could not be profiled. {exc}")
    if not choices:
        notices.append("Add a delimited table or a closed SQLite snapshot to the source directory.")
    if len(choices) > 1:
        notices.append("Specify a feed for each question. Mirrored observations must not be stacked.")
    if notices:
        lines.extend(["## Review", ""] + ["- " + w for w in notices])
    best = max(ranked, key=lambda item: item[0])[1] if ranked else {"feed": {"file": "", "table": None}, "column_roles": {}}
    starter = dict(best)
    if len(choices) > 1:
        starter["available_feeds"] = choices
    starter.update(derive={}, duplicates="keep", questions=[{"name": "trial", "method": "auto"}], responses={})
    core.write(core.relative(work, "trial_digest.md"), ("\n".join(lines)+"\n").encode("utf8"))
    core.write(core.relative(work, "trial.starter.json"), starter)
    core.write(core.relative(work, "trial_inventory.json"), {"sources": state, "feeds": choices, "warnings": notices})
    check(state == core.snapshot(raw), "Source changed during inspection")
    summary_lines = [
        f"[landrace-inference] inspect completed: {len(choices)} data feed(s) profiled, {len(state)} source file(s) hashed",
        f"  default_feed: {starter['feed'].get('file') or 'none'}" +
        (f" / {starter['feed']['table']}" if starter['feed'].get('table') else ""),
        f"  written: {work / 'trial_digest.md'}, {work / 'trial.starter.json'}",
    ]
    for warn in notices[:5]:
        summary_lines.append("  notice: " + warn)
    print("\n".join(summary_lines))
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
        method = re.sub(r"[\s-]+", "_", method.strip().lower())
        item["method"] = METHOD_ALIASES.get(method, method)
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


def feed_for(plan, q):
    """A question can replace the file or just select a different projection within it."""
    parent = plan.get("feed", {})
    override = core.normalize_source(q).get("feed", {})
    check(isinstance(parent, dict) and isinstance(override, dict), "Invalid feed")
    file = override.get("file", parent.get("file"))
    check(isinstance(file, str) and file, "Choose one observation feed per question")
    source = {"file": file}
    table = q.get("table", q.get("relation", override.get("table", override.get("relation"))))
    sql = q.get("sql", override.get("sql"))
    if not sql and not table and not override:
        sql = plan.get("sql", parent.get("sql"))
        table = parent.get("table", parent.get("relation"))
    if sql:
        source["sql"] = sql
    elif table is not None:
        source["table"] = table
    return source


def read_feed(raw, plan):
    feed = plan["feed"]
    file, sql = feed["file"], feed.get("sql")
    if sql:
        header, rows = core.api.select_rows(core.relative(raw, file), sql)
    else:
        table = feed.get("table")
        choices = [(t, h, r) for _, t, h, r in core.sources(raw, [file]) if table is None or table == t]
        check(len(choices) == 1, "Choose a unique source file and SQLite table")
        table, header, rows = choices[0]
        if table is not None:
            feed["table"] = table
    check(header and all(len(values) == len(header) for i, values in rows), "Empty header or ragged trial")
    check(len(set(header)) == len(header) and all(x.strip() for x in header), "Check field names")
    return header, rows


def csv_bytes(header, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue().encode("utf8")


def column_roles(plan, header, audit):
    declared = plan.get("column_roles", {})
    check(isinstance(declared, dict), "Use a column_roles object")
    derived = core.derive_dependencies(plan)
    inferred = {k: "numeric" for fields in derived.values() for k in fields}
    for q in plan["questions"]:
        method = q["method"]
        if method == "auto":
            continue
        inferred[q.get("group", q.get("factor"))] = "factor"
        inferred[q.get("outcome")] = "factor" if method in COUNTS else "numeric"
        if method in CORRELATION:
            inferred[q.get("predictor")] = "numeric"
        if method == "ols":
            for field in q.get("predictors", [q.get("predictor")]):
                inferred[field] = "numeric"
        if method in PAIRED:
            inferred[q.get("subject", q.get("id"))] = "identifier"
            if q.get("time"):
                inferred[q["time"]] = "factor"
            elif not q.get("group"):
                for column in ("before", "after"):
                    inferred[q.get(column)] = "numeric"
    roles = {}
    for key in [*header, *derived]:
        default = audit[key]["suggested"] if key in audit else "numeric"
        value = declared.get(key, inferred.get(key, default))
        role = value.get("role") if isinstance(value, dict) else value
        role = {"categorical": "factor", "group": "factor", "continuous": "numeric",
                "id": "identifier", "outcome": "numeric", "predictor": "numeric"}.get(role, role)
        check(role in {"numeric", "identifier", "factor", "ignore"}, "Unknown column role for " + key)
        roles[key] = role
    return roles


def flag_outliers(data, fields, roles, units, logs, notices, flags, prefix=""):
    for key in fields:
        if roles[key] != "numeric" or len(units.get(key, [])) > 1:
            continue
        entries = [(i, r[key]) for i, r in data if r[key] is not None]
        if len(entries) < 4:
            continue
        values = [x for _, x in entries]
        lo, median, hi = statistics.quantiles(values, method="inclusive")
        mad = statistics.median(abs(x-median) for x in values)
        for index, value in entries:
            if value < lo - 1.5*(hi-lo) or value > hi + 1.5*(hi-lo):
                logs["outliers"].append([index, key, value, prefix+"tukey", 1.5])
                flags[key].add(index)
            if mad:
                z = .6744897501960817*(value-median)/mad
                if abs(z) > 3.5:
                    logs["outliers"].append([index, key, value, prefix+"modified_z", z])
                    flags[key].add(index)
        if not mad:
            notices.append(f"{key} has zero median absolute deviation. Modified Z scores are undefined.")


def table_products(plan, header, rows, notices):
    """Audit the unmodified source first. Derivation never adds a raw defect."""
    missing = {str(v).strip().casefold() for v in plan.get("missing_codes", [])} | {
        token.casefold() for token in core.ABSENT} | {">uloq"}
    if any(core.number(x) == 0 for x in missing):
        missing = {x for x in missing if core.number(x) != 0}
        notices.append("A missing code matched real zero. Measured zeroes were preserved.")
    audit = core.inspect_columns(header, rows, missing)
    roles = column_roles(plan, header, audit)
    for key in header:
        if "integer_levels" in audit[key]["alerts"] and key not in plan["column_roles"]:
            notices.append(f"{key} has two to six integer levels. Review the proposed role before interpretation.")
    check(plan["duplicates"] in ("keep", "drop_exact"), "Choose keep or drop_exact for duplicates")
    units = core.measurement_units(plan, header, rows, roles, missing)
    for q in plan["questions"]:
        if q.get("unit_column"):
            mapped = core.measurement_units(plan, header, rows, roles, missing, q)
            for field, labels in mapped.items():
                if len(labels) > 1:
                    units[field] = labels
    ids = [k for k in header if roles[k] == "identifier"]
    logs = {key: [] for key in ("missing", "duplicates", "mismatches", "outliers")}
    derived = {key: [] for key in logs}
    seen_rows, seen_ids, copies = {}, {}, set()
    raw_data, flags = [], defaultdict(set)
    for index, values in rows:
        row = {}
        for key, token in zip(header, values):
            if core.omitted(token, missing):
                logs["missing"].append([index, key, token, "missing_or_censored", ""])
                value = None
            elif roles[key] == "numeric":
                value = core.measurement_number(token)
                if value is None:
                    logs["mismatches"].append([index, key, token, "invalid_number", ""])
                if len(units.get(key, [])) > 1:
                    value = None
            else:
                value = token.strip()
            row[key] = value
        signature = tuple(values)
        key = tuple(row[x] for x in ids)
        if ids and None not in key:
            if key in seen_ids:
                logs["duplicates"].append([index, "|".join(ids), "|".join(key), "repeated_id", seen_ids[key]])
            else:
                seen_ids[key] = index
        if signature in seen_rows:
            logs["duplicates"].append([index, "", "", "exact_copy", seen_rows[signature]])
            copies.add(index)
        else:
            seen_rows[signature] = index
        raw_data.append((index, row))
    flag_outliers(raw_data, header, roles, units, logs, notices, flags)
    raw_counts = {k: len(v) for k, v in logs.items()}
    fields, matrix = core.api.derive(header, core.numeric_tokens(header, rows, roles, units),
                                     plan["derive"], missing)
    for (i, row), (_, values) in zip(raw_data, matrix):
        for key, token in zip(fields[len(header):], values[len(header):]):
            if not token.strip():
                derived["missing"].append([i, key, "", "derived_missing_or_domain", ""])
                row[key] = None
            else:
                row[key] = core.number(token) if roles[key] == "numeric" else token.strip()
    flag_outliers(raw_data, fields[len(header):], roles, units, derived, notices, flags, "derived_")
    cleaned = [(i, r) for i, r in raw_data if plan["duplicates"] == "keep" or i not in copies]
    if flags:
        notices.append("Tukey or modified Z alerts were retained in the main analysis.")
    if logs["duplicates"]:
        notices.append("Repeated IDs and exact record copies are distinct rules. Only drop_exact removes copies.")
    ledger = [[k, *event] for log in (logs, derived) for k, events in log.items() for event in events]
    return dict(header=header, rows=rows, fields=fields, cleaned=cleaned, roles=roles, units=units,
                feed=plan["feed"], plan=plan, missing=missing, flags=flags, copies=copies, ledger=ledger,
                raw_quality_counts=raw_counts, derived_quality_counts={k: len(v) for k, v in derived.items()})


def source_label(feed):
    return " / ".join(str(feed[k]) for k in ("file", "table", "sql") if k in feed)


def quality_csvs(tables):
    multi = len(tables) > 1
    products = {}
    for filename, key in (("raw_snapshot.csv", "header"), ("cleaned.csv", "fields")):
        fields = list(dict.fromkeys(c for t in tables for c in t[key]))
        meta = []
        if multi:
            for label in ("_source", "_record"):
                while label in fields:
                    label = "_" + label
                meta.append(label)
        records = []
        for table in tables:
            raw = key == "header"
            for i, row in table["rows" if raw else "cleaned"]:
                values = dict(zip(table[key], row)) if raw else row
                prefix = [source_label(table["feed"]), i] if multi else []
                records.append(prefix + [values.get(c) for c in fields])
        products[filename] = csv_bytes(meta+fields, records)
    fields = ["ledger", "record", "column", "raw", "rule", "detail"]
    products["row_quality.csv"] = csv_bytes(fields + (["source"] if multi else []),
        [entry + ([source_label(t["feed"])] if multi else []) for t in tables for entry in t["ledger"]])
    return products


def exploratory(roles, data, expand):
    numeric = [k for k in roles if roles[k] == "numeric" and len({r[k] for i, r in data} - {None}) >= 2]
    factors = [k for k in roles if roles[k] == "factor" and 2 <= len({r[k] for i, r in data}-{None}) <= 12]
    result = []
    for x, y in itertools.product(factors, numeric):
        groups = defaultdict(list)
        for _, row in data:
            if row[x] is not None and row[y] is not None:
                groups[row[x]].append(row[y])
        if len(groups) == len({r[x] for _, r in data} - {None}) and len(groups) >= 2 and all(len(set(v)) > 1 for v in groups.values()):
            result.append({"method": "welch_t" if len(groups) == 2 else "welch_anova", "group": x, "outcome": y})
        if result and not expand:
            return result
        if len(result) == 24:
            break
    for x, y in itertools.combinations(numeric, 2):
        pairs = [(r[x], r[y]) for i, r in data if None not in (r[x], r[y])]
        if len(pairs) >= 4 and all(len(set(a)) >= 2 for a in zip(*pairs)):
            # Keep both types of screen represented when eligible contrasts fill the cap.
            if len(result) == 24:
                result.pop()
            result.append({"method": "spearman", "predictor": x, "outcome": y})
            if len(result) == 24 or not expand:
                break
    if not result and numeric:
        result = [{"method": "describe", "outcome": numeric[0]}]
    check(result, "No eligible numeric response. Check column_roles.")
    return result


def plans(raw, plan, notices):
    items = [{"method": "auto"}] if plan.get("screen") else plan["questions"]
    check(items, "A plan needs at least one question")
    feeds, order, decisions, contexts = {}, [], {}, {}
    for idx, entry in enumerate(items, 1):
        check(entry["method"] in METHODS, "Unsupported trial method")
        name = entry.get("name", entry.get("tag", f"q{idx}"))
        check(isinstance(name, str) and name.strip(), "Name each analysis")
        feed = feed_for(plan, entry)
        key = tuple(feed.items())
        if key not in feeds:
            feeds[key] = dict(plan, feed=feed, questions=[])
        feeds[key]["questions"].append(entry)
        order.append((key, entry, name))
    tables = {}
    dependencies = core.derive_dependencies(plan)
    applied = set()
    for key, scoped in feeds.items():
        header, rows = read_feed(raw, scoped)
        if len(feeds) > 1:
            scoped["derive"] = core.api.for_projection(plan["derive"], dependencies, header)
        applied.update(core.derive_dependencies(scoped))
        tables[key] = table_products(scoped, header, rows, notices)
    check(applied == set(dependencies), "A derive expression has no source with all required operands")
    known = {k for t in tables.values() for k in t["roles"]}
    check(not (set(plan["column_roles"]) - known), "Unknown column_roles field")
    for key, entry, name in order:
        table = tables[key]
        roles, cleaned = table["roles"], table["cleaned"]
        if entry["method"] == "auto":
            notices.append("Exploratory screen. Choices use role, completeness and variation, never the smallest p value.")
            conflicts = [f"{k} ({', '.join(v)})" for k, v in table["units"].items() if len(v) > 1]
            if conflicts:
                reason = "检测到多种单位（" + "、".join(conflicts) + "），请先按数据字典统一单位后再分析。"
                notices.append(reason)
                check(any(role == "numeric" and len(table["units"].get(k, [])) <= 1 for k, role in roles.items()), reason)
            # A named auto item alongside explicit questions remains one requested comparison.
            selected = exploratory(roles, cleaned, len(items) == 1)
        else:
            selected = [dict(entry)]
        for sequence, q in enumerate(selected, 1):
            tag = name if len(selected) == 1 else f"{name}_{sequence}"
            check(tag not in decisions, "Question names must be unique")
            q.update(exploratory=entry["method"] == "auto", feed=table["feed"])
            for field in ("group", "outcome", "predictor"):
                q.setdefault(field, None)
            if q["method"] == "describe" and not q["outcome"]:
                q["outcome"] = next((k for k, v in roles.items() if v == "numeric"), None)
            if "practical_threshold" in plan:
                q.setdefault("practical_threshold", plan["practical_threshold"])
            validate_question(q, roles)
            decisions[tag], contexts[tag] = q, table
    return decisions, contexts, list(tables.values())


def validate_question(q, roles):
    """Only estimability failures are recoverable. Invalid designs fail before fitting."""
    method, y, x, group = (q[k] for k in ("method", "outcome", "predictor", "group"))
    levels = q.get("levels", [])
    check(isinstance(levels, list) and len(set(map(str, levels))) == len(levels), "Check treatment levels")
    if "primary" in q:
        check(type(q["primary"]) is bool, "Use a boolean primary flag")
    threshold = q.get("practical_threshold")
    check(threshold is None or type(threshold) in (int, float) and math.isfinite(threshold) and threshold >= 0,
          "practical_threshold must be a finite nonnegative magnitude")
    where_rules = core.api.parse_where(q.get("where"))
    if where_rules:
        core.api.apply_where([], where_rules, roles)
    numeric, factors = [y], []
    if method in PAIRED:
        subject, visit = q.get("subject", q.get("id")), q.get("time") or group
        check(subject and roles.get(subject) == "identifier", "Specify a subject identifier for paired records")
        if visit:
            if not q.get("before") and not q.get("after"):
                check(len(levels) == 2, "Specify the two visit levels")
                q["before"], q["after"] = map(str, levels)
            elif q.get("before") is not None and q.get("after") is not None:
                q["before"], q["after"] = str(q["before"]), str(q["after"])
            check(visit != y, "Visit and response must be distinct")
            factors.append(visit)
        else:
            numeric = [q.get("before"), q.get("after")]
        check(q.get("before") and q.get("after") and q["before"] != q["after"], "Specify distinct before and after")
    elif method in GROUP | COUNTS or method == "describe" and group:
        check(group != y, "Group and response must be distinct")
        factors.append(group)
        if method in COUNTS:
            numeric, factors = [], [group, y]
        if levels and method != "describe":
            check(len(levels) >= 2, "Specify at least two levels")
            if method in {"welch_t", "student_t", "mann_whitney", "fisher"}:
                check(len(levels) == 2, "Declare exactly two treatment levels")
    elif method in CORRELATION:
        check(x != y, "Choose distinct correlation variables")
        numeric.append(x)
    elif method == "ols":
        predictors = q.get("predictors", [x] if x else [])
        check(isinstance(predictors, list) and predictors and len(set(predictors)) == len(predictors)
              and y not in predictors and "intercept" not in predictors, "OLS needs distinct predictors")
        numeric.extend(predictors)
    check(all(roles.get(c) == "numeric" for c in numeric), "Check numeric column_roles")
    check(all(roles.get(c) == "factor" for c in factors), "Check factor column_roles")
    return numeric, factors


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
    visit, outcome = q.get("time") or q.get("group"), q.get("outcome")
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
        pairs.append({"subject": label, "records": sorted({pre, post}), "before": a, "after": b,
                      "difference": b-a})
    return pairs


def gamma_correction(df):
    return math.exp(math.lgamma(df/2) - .5*math.log(df/2) - math.lgamma((df-1)/2))


def paired_estimate(q, rows, result, assumptions, means):
    st = core.st
    pairs = paired_data(q, rows)
    change = [r["difference"] for r in pairs]
    n = len(change)
    result.update(n=n, pairs=pairs, members=[i for pair in pairs for i in pair["records"]],
                  direction=f"{q['after']} minus {q['before']}", interval_target="mean difference")
    if n:
        means["after minus before"] = summary(change)
        result.update(difference=statistics.fmean(change), median_difference=statistics.median(change))
    assumptions["shapiro_differences"] = core.normality(change)
    result["shapiro_differences"] = assumptions["shapiro_differences"]
    if q["method"] == "wilcoxon":
        nonzero = [d for d in change if d != 0]
        result["nonzero_n"] = len(nonzero)
    need(n >= 2, "Two usable complete pairs are required")
    mean, sd = result["difference"], statistics.stdev(change)
    half = float(st.t.ppf(.975, n-1))*sd/math.sqrt(n)
    dz = mean/sd if sd else None
    result.update(ci95=[mean-half, mean+half], cohens_dz=dz,
                  hedges_gz=gamma_correction(n-1)*dz if n > 2 and sd else None)
    if q["method"] == "paired_t":
        need(sd, "Paired differences have zero variance")
        result.update(core.result_of(st.ttest_1samp(change, 0)), df=n-1)
    else:
        need(nonzero, "全部配对差为零，符号秩未定义。")
        ranks = st.rankdata([abs(d) for d in nonzero])
        signed = sum(float(r) if d > 0 else -float(r) for d, r in zip(nonzero, ranks))
        test = st.wilcoxon(nonzero, alternative="two-sided")
        result.update(core.result_of(test), rank_biserial_r=signed/float(sum(ranks)), df=None)


def pairwise(groups, rank):
    pairs = []
    for a, b in itertools.combinations(groups, 2):
        left, right = groups[a], groups[b]
        if len(set(left)) == len(set(right)) == 1:
            pair = dict(left=a, right=b, difference=left[0]-right[0], difference_ci95=None, g=None, ci95=None)
        else:
            pair = core.pair_summary(a, b, left, right)
        if rank:
            test = core.st.mannwhitneyu(left, right, alternative="two-sided")
            pair.update(test="mann_whitney", statistic=float(test.statistic), p=float(test.pvalue))
            pair.pop("t", None)
            pair.pop("df", None)
        else:
            pair.update(test="welch_t", statistic=pair["t"])
        pair.update(hedges_g=pair["g"], hedges_g_ci95=pair["ci95"])
        pairs.append(pair)
    holm(pairs)
    return pairs


def group_estimate(method, groups, result, assumptions):
    st = core.st
    arrays, levels = list(groups.values()), list(groups)
    k = len(groups)
    need(k >= 2 and all(len(v) >= 2 for v in arrays), "Each treatment needs at least two observations")
    rank = method in {"kruskal", "mann_whitney"}
    if not rank:
        constant = [key for key, sample in groups.items() if min(sample) == max(sample)]
        need(not constant, "Zero variance in treatment " + ", ".join(constant))
    if any(len(set(abs(x-statistics.median(v)) for x in v)) > 1 for v in arrays):
        assumptions["levene"] = core.result_of(st.levene(*arrays, center="median"))
    else:
        assumptions["levene"] = dict(statistic=None, p=None, reason="No variation in absolute deviations")
    if method in {"student_t", "welch_t", "mann_whitney"}:
        need(k == 2, "Declare exactly two treatment levels")
        a, b = arrays
        n, m = len(a), len(b)
        diff = statistics.fmean(a)-statistics.fmean(b)
        result.update(difference=diff, direction=" minus ".join(levels), interval_target="mean difference")
        if rank:
            test = st.mannwhitneyu(a, b, alternative="two-sided")
            result.update(core.result_of(test), median_difference=statistics.median(a)-statistics.median(b),
                          cliffs_delta=2*float(test.statistic)/(n*m)-1, df=None)
        else:
            pooled = method == "student_t"
            va, vb = statistics.variance(a), statistics.variance(b)
            sd = math.sqrt(((n-1)*va+(m-1)*vb)/(n+m-2))
            fit = st.ttest_ind(a, b, equal_var=pooled)
            if pooled:
                df, se = n+m-2, sd*math.sqrt(1/n+1/m)
            else:
                se = math.sqrt(va/n+vb/m)
                df = se**4 / ((va/n)**2/(n-1)+(vb/m)**2/(m-1))
            margin = float(st.t.ppf(.975, df))*se
            result.update(core.result_of(fit), df=df, ci95=[diff-margin, diff+margin], cohens_d=diff/sd,
                          hedges_g_method="pooled SD, exact Gamma J(n1+n2-2), common-variance noncentral t CI")
    elif method == "kruskal":
        need(len(set(itertools.chain.from_iterable(arrays))) > 1, "All ranks are tied")
        result.update(core.result_of(st.kruskal(*arrays)), df=k-1)
        result["epsilon_squared"] = result["statistic"]/(result["n"]-1)
    else:
        test = core.omnibus(arrays)["welch" if method == "welch_anova" else "anova"]
        values = list(itertools.chain.from_iterable(arrays))
        center = statistics.fmean(values)
        between = math.fsum(len(a)*(statistics.fmean(a)-center)**2 for a in arrays)
        result.update(test, eta_squared=between/math.fsum((x-center)**2 for x in values))
    result["posthoc"] = pairwise(groups, rank)
    pair = result["posthoc"][0]
    if method in {"student_t", "welch_t"}:
        result.update(hedges_g=pair["g"], hedges_g_ci95=pair["ci95"])
    elif method == "mann_whitney":
        result["ci95"] = pair["difference_ci95"]


def count_estimate(q, groups, kept, result, assumptions):
    st = core.st
    levels, y = list(groups), q["outcome"]
    categories = sorted({r[y] for i, r in kept})
    need(len(levels) >= 2 and len(categories) >= 2, "Need at least two rows and two columns")
    result.update(categories=categories)
    if q["method"] == "fisher":
        need(len(levels) == len(categories) == 2, "Fisher needs a 2 by 2 table")
        event = str(q.get("event", categories[-1]))
        check(event in categories, "Event label is absent")
        result.update(core.binary({"levels": levels, "event": event, "factor": q["group"], "outcome": y}, kept))
        result.update(categories=[event, next(c for c in categories if c != event)], p=result["fisher"]["p"],
                      statistic=result["odds_ratio"], ci95=result["rd_ci95"], df=None,
                      direction=event + " risk, " + " minus ".join(levels))
        expected = st.contingency.expected_freq(result["table"])
    else:
        table = [[values.count(cat) for cat in categories] for values in groups.values()]
        chi, p, df, expected = st.chi2_contingency(table, correction=False)
        result.update(table=table, statistic=float(chi), p=float(p), df=int(df),
                      cramers_v=math.sqrt(chi/(len(kept)*min(len(levels)-1, len(categories)-1))))
    assumptions.update(expected=expected.tolist(), sparse_cells=int((expected < 5).sum()))


def inference(q, rows, roles, conflict=None):
    numeric, factors = validate_question(q, roles)
    method, y, x, group = (q[k] for k in ("method", "outcome", "predictor", "group"))
    result = dict(method=method, exploratory=q["exploratory"], outcome=y, n=0, members=[],
                  status="completed", direction=y or "after minus before")
    if method in PAIRED:
        result["direction"] = f"{q['after']} minus {q['before']}"
    assumptions, means = {}, {}
    try:
        need(not conflict, conflict)
        if method in PAIRED:
            paired_estimate(q, rows, result, assumptions, means)
        else:
            levels = [str(v) for v in q.get("levels", [])]
            kept = [(i, r) for i, r in rows if all(r[c] is not None for c in numeric+factors)
                    and (not levels or not factors or r[group] in levels)]
            result.update(n=len(kept), members=[i for i, r in kept])
            if method in GROUP | COUNTS | {"describe"}:
                if factors:
                    levels = levels or sorted({r[group] for i, r in kept})
                    groups = {level: [r[y] for i, r in kept if r[group] == level] for level in levels}
                else:
                    groups = {"all": [r[y] for i, r in kept]}
                result.update(group=group, levels=levels, sizes={k: len(v) for k, v in groups.items()})
                if factors:
                    result["direction"] = f"{y} by {group} (" + ", ".join(levels) + ")"
                    if method in {"welch_t", "student_t", "mann_whitney"} and len(levels) == 2:
                        result["direction"] = " minus ".join(levels)
                if method not in COUNTS:
                    means = {name: summary(v) for name, v in groups.items() if v}
                    assumptions["shapiro"] = {k: core.normality(v) for k, v in groups.items()}
                need(kept and all(groups.values()), "No complete cases or empty treatment group")
                if method in COUNTS:
                    count_estimate(q, groups, kept, result, assumptions)
                elif method in GROUP:
                    group_estimate(method, groups, result, assumptions)
                else:
                    values = [r[y] for _, r in kept]
                    mean = statistics.fmean(values)
                    result.update(mean=mean, ci95=None)
                    if len(values) > 1:
                        half = float(core.st.t.ppf(.975, len(values)-1))*statistics.stdev(values)/math.sqrt(len(values))
                        result["ci95"] = [mean-half, mean+half]
            else:
                means = {key: summary([r[key] for _, r in kept]) for key in numeric if kept}
                need(kept, "No complete cases for this question")
                if method in CORRELATION:
                    result["direction"] = f"{x} vs {y}"
                    result.update(core.correlation({"outcome": y, "predictor": x, "primary": method}, kept))
                    result.update(statistic=result["r"], df=len(kept)-2)
                    assumptions["ci_method"] = "Fisher z approximation" if result["ci95"] else "Too few observations"
                    assumptions["shapiro"] = {k: core.normality([r[k] for _, r in kept]) for k in numeric}
                else:
                    predictors = q.get("predictors", [x])
                    result.update(predictors=predictors, direction=f"{y} per {predictors[0]} (adjusted slope)")
                    result.update(core.regression({"outcome": y, "predictors": predictors}, kept))
                    result["df"] = result["residual_df"]
                    assumptions.update({k: result[k] for k in ("reset2", "residual_shapiro", "influence_cutoff")})
        need(method == "describe" or result.get("p") is not None, "Undefined test statistic or p value")
    except (core.EstimabilityError, ArithmeticError, core.np.linalg.LinAlgError) as exc:
        result.update(status="unavailable", reason=str(exc))
    if means:
        result["descriptives"] = means
    result["excluded_records"] = sorted({i for i, _ in rows} - set(result["members"]))
    return result, assumptions, means, result.get("posthoc", [])


def build_plot_data(q, rows, fit, outlier_records):
    """Collect lightweight plot-only vectors without bloating serialized JSON outputs."""
    method = q["method"]
    data = {"outlier_records": sorted(outlier_records)}
    if fit.get("status") == "unavailable":
        return data
    kept_set = set(fit.get("members") or ())
    row_map = {i: r for i, r in rows}
    if method in GROUP or method == "describe":
        y, group = q["outcome"], q.get("group")
        levels = fit.get("levels") or ["all"]
        groups = {}
        for level in levels:
            pts = [(i, row_map[i][y]) for i in fit["members"]
                   if i in row_map and row_map[i].get(y) is not None and (not group or row_map[i].get(group) == level)]
            groups[level] = pts
        data["groups"] = groups
    elif method in PAIRED:
        data["pairs"] = fit.get("pairs") or []
        data["before_label"] = q.get("before") or (q.get("levels") or ["Before", "After"])[0]
        data["after_label"] = q.get("after") or (q.get("levels") or ["Before", "After"])[1]
    elif method in CORRELATION:
        x, y = q["predictor"], q["outcome"]
        data["predictor"] = x
        data["xy"] = [(i, row_map[i][x], row_map[i][y]) for i in fit["members"]
                      if i in row_map and row_map[i].get(x) is not None and row_map[i].get(y) is not None]
    elif method == "ols":
        y, predictors = q["outcome"], fit.get("predictors") or []
        coeffs = fit.get("coefficients") or {}
        intercept = coeffs.get("intercept", 0.0)
        fitted, residuals = [], []
        for i in fit["members"]:
            r = row_map.get(i)
            if r is None:
                continue
            y_hat = intercept + sum(coeffs[p] * r[p] for p in predictors)
            fitted.append(y_hat)
            residuals.append(r[y] - y_hat)
        data["fitted"] = fitted
        data["residuals"] = residuals
        data["cooks_d"] = fit.get("cooks_d") or []
    return data


def chart(title, estimate, plot_data=None, suffix=".svg"):
    """Render deterministic statistical figures aligned with the question design."""
    return charts.render_figure(title, estimate, plot_data=plot_data, suffix=suffix)


def independent_check(raw, plan, answers, resolved, roles, assumptions=None):
    """Reopen the original feeds through the separate audit implementation."""
    auditor.independent_check(raw, plan, answers, resolved, roles, assumptions=assumptions)


def report(evidence, notices):
    spec = importlib.util.spec_from_file_location("trial_report", Path(__file__).with_name("trial_report.py"))
    renderer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(renderer)
    return renderer.report(evidence, notices, core.delivery.estimate_fields, source_label)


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


def fit_question(name, q, table, plan, notices):
    roles, cleaned = table["roles"], table["cleaned"]
    where_rules = core.api.parse_where(q.get("where"))
    filtered_rows, filter_dropped = core.api.apply_where(cleaned, where_rules, roles)
    metadata = core.measurement_units(table["plan"], table["header"], table["rows"], roles, table["missing"], q)
    for k, labels in table["units"].items():
        if len(labels) > 1:
            metadata[k] = labels
    unit, conflict = core.question_unit(q, metadata)
    fit, diagnosis, descriptive, pairs = inference(q, filtered_rows, roles, conflict)
    fit.update(source=q["feed"], unit=unit, assumptions=diagnosis)
    if where_rules:
        fit["filter"] = core.api.describe_where(where_rules)
        fit["filter_excluded_count"] = filter_dropped
    if q.get("question_text"):
        fit["question_text"] = str(q["question_text"])
    if q.get("narrative"):
        fit["narrative"] = str(q["narrative"])
    chart_type, chart_rationale = charts.chart_metadata(fit)
    fit.update(chart_type=chart_type, chart_rationale=chart_rationale)
    if q["method"] in CORRELATION | {"ols"}:
        fit["variable_units"] = {k: v[0] if len(v) == 1 else "unit unspecified"
                                 for k, v in metadata.items() if k in descriptive}
        if q["outcome"] in descriptive:
            fit["variable_units"][q["outcome"]] = unit
    fit["excluded_records"] = sorted({i for i, _ in table["rows"]} - set(fit["members"]))
    if "practical_threshold" in q:
        fit["practical_threshold"] = q["practical_threshold"]
    if diagnosis.get("sparse_cells") and q["method"] == "chi_square":
        notices.append(f"{name} has expected counts below five. The chi-square approximation is uncertain.")
    numeric, _ = validate_question(q, roles)
    dependencies = core.derive_dependencies(plan)
    used = {q["outcome"]} if q["method"] == "ols" else set(numeric)
    for field in list(used):
        used.update(dependencies.get(field, ()))
    active_ids = {i for i, _ in filtered_rows}
    outliers = {i for field in used for i in table["flags"].get(field, ())} & active_ids
    plot_data = build_plot_data(q, filtered_rows, fit, outliers)
    if fit["status"] == "unavailable":
        notices.append(f"{name} unavailable — {fit['reason']}")
        return fit, diagnosis, descriptive, pairs, plot_data
    copies = (table["copies"] if plan["duplicates"] == "keep" else set()) & active_ids
    for field, removed in (("outlier_sensitivity", outliers), ("duplicate_sensitivity", copies)):
        if removed:
            reduced = [(i, r) for i, r in filtered_rows if i not in removed]
            # Keep the original levels, even when one arm disappears entirely.
            alt_q = dict(q, levels=fit["levels"]) if fit.get("levels") else q
            alternate = inference(alt_q, reduced, roles)[0]
            alternate.update(removed_records=sorted(removed), unit=unit)
            if field == "outlier_sensitivity":
                alternate["flagged_values"] = [{"record": i, "column": key, "value": row[key]}
                    for i, row in filtered_rows if i in removed for key in sorted(used)
                    if i in table["flags"].get(key, ())]
            if alternate["status"] == "unavailable":
                notices.append(f"{name} {field} unavailable — {alternate['reason']}")
            fit[field] = alternate
    return fit, diagnosis, descriptive, pairs, plot_data


def adjust(answers):
    exploratory = [r for r in answers.values() if r["exploratory"] and r["status"] == "completed"
                   and isinstance(r.get("p"), (float, int))]
    correlations = [r for r in answers.values() if not r["exploratory"] and r["method"] in CORRELATION
                    and r["status"] == "completed"]
    for family in (correlations, exploratory):
        holm(family)
        for item in family:
            item["family_size"] = len(family)
            if item["exploratory"]:
                item.update(exploratory_holm=item["holm"], exploratory_family_size=len(family))
    return len(exploratory)


def primary_name(plan, decisions, answers):
    selected = [k for k, q in decisions.items() if q.get("primary") is True]
    primary = None if plan.get("screen") else plan.get("primary_question")
    if primary is not None:
        selected.append(primary)
    check(len(set(selected)) <= 1 and all(k in answers for k in selected), "Choose one known primary_question")
    return selected[0] if selected else next(k for k, fit in answers.items() if fit["status"] != "unavailable")


def compile_results(raw, plan, state, case_id):
    notices, answers, assumptions, summaries, comparisons, plot_data_by_q = [], {}, {}, [], [], {}
    decisions, contexts, tables = plans(raw, plan, notices)
    products = quality_csvs(tables)
    for index, (name, q) in enumerate(decisions.items(), 1):
        fit, diagnosis, descriptive, pairs, plot_data = fit_question(name, q, contexts[name], plan, notices)
        answers[name], assumptions[name], plot_data_by_q[name] = fit, diagnosis, plot_data
        for label, row in descriptive.items():
            summaries.append([name, label, *[row[k] for k in ("n", "mean", "sd", "median", "min", "max")],
                              fit.get("variable_units", {}).get(label, fit["unit"]), source_label(fit["source"])])
        for pair in pairs:
            comparisons.append([name, *[pair[k] for k in ("left", "right", "test", "difference", "p", "holm")],
                                *(pair["difference_ci95"] or (None, None)), pair["g"],
                                *(pair["ci95"] or (None, None)), pair["statistic"], pair.get("df"), fit["unit"]])
        products[f"figures/trial_{index:02d}.svg"] = chart(name, fit, plot_data, ".svg")
    limits = [f"{key} unavailable — {r['reason']}" for key, r in answers.items() if r["status"] == "unavailable"]
    check(len(limits) < len(answers), " ".join(limits))
    primary = primary_name(plan, decisions, answers)
    family_size = adjust(answers)
    roles = {name: t["roles"] for name, t in contexts.items()}
    independent_check(raw, plan, answers, decisions, roles, assumptions)
    figure_hashes = {k: core.digest(v) for k, v in products.items() if k.startswith("figures/")}
    counts = {key: {rule: sum(t[key][rule] for t in tables) for rule in tables[0][key]}
              for key in ("raw_quality_counts", "derived_quality_counts")}
    metadata = [{key: t[key] for key in ("feed", "roles", "units", *counts)} for t in tables]
    evidence = dict(case_id=case_id, column_roles=tables[0]["roles"] if len(tables) == 1 else roles,
                    feeds=metadata, quality_counts=counts["raw_quality_counts"], **counts,
                    analyses=answers, questions=decisions, assumptions=assumptions, primary_question=primary,
                    exploratory_family_size=family_size, figure_sha256=figure_hashes,
                    exploratory_holm={k: v["exploratory_holm"] for k, v in answers.items() if "exploratory_holm" in v},
                    raw_rows=sum(len(t["rows"]) for t in tables), cleaned_rows=sum(len(t["cleaned"]) for t in tables),
                    source_sha256=state, independent_recompute=True)
    for field in ("title", "study_context", "conclusions"):
        if plan.get(field):
            evidence[field] = plan[field]
    products.update({
        "descriptives.csv": csv_bytes(["question", "level", "n", "mean", "sd", "median", "min", "max",
                                        "unit", "source"], summaries),
        "posthoc.csv": csv_bytes(["question", "left", "right", "test", "difference", "p", "holm", "ci_low",
                                  "ci_high", "hedges_g", "g_ci_low", "g_ci_high", "statistic", "df", "unit"], comparisons),
        "analysis_evidence.json": core.blob(evidence), "assumptions.json": core.blob(assumptions),
        "interpretation.md": report(evidence, notices), "reproduce.py": replay(),
        "trial_plan.json": (json.dumps(plan, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode("utf8")})
    return evidence, products, notices, limits, plot_data_by_q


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
    for field in ("practical_threshold", "units", "unit_column"):
        if field in case:
            plan.setdefault(field, case[field])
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
    case_id = case.get("case_id", plan.get("case_id", "study"))
    evidence, products, notices, limits, plot_data_by_q = compile_results(raw, plan, state, case_id)
    answers, primary = evidence["analyses"], evidence["primary_question"]
    compact_answers = core.delivery.compact_analyses(answers)

    def render_primary(suffix):
        return chart(primary, answers[primary], plot_data_by_q.get(primary), suffix)

    bindings = core.delivery.bind_products(
        case, products, answers, "estimates.json", "interpretation.md", primary,
        compact_answers=compact_answers, file_bindings=plan.get("file_bindings"), figure_renderer=render_primary,
    )
    allowed = core.delivery.permitted(case)
    if allowed is not None:
        products = {name: content for name, content in products.items() if name in allowed}
        check(not (set(core.snapshot(out)) - allowed), "Publication has a file outside allowed_files")
    receipt = core.relative(out if allowed is None or "result.json" in allowed else work, "result.json")
    required = core.contract(case)[1]
    for req_file in required:
        core.delivery.contract_name(req_file)
    check(products or receipt.parent == out, "No scientific evidence permitted")
    check(core.snapshot(raw) == state, "Input changed during inference")
    hashes = {name: core.digest(data) for name, data in products.items()}
    record = {"sources": state, "plan_sha256": fingerprint, "exports": hashes, "screen": bool(plan.get("screen"))}
    responses = plan.get("responses", {})
    check(isinstance(responses, dict) and not set(responses).intersection(
          core.delivery.SYSTEM_FIELDS | bindings.keys() | {"uncertainty"}), "Reserved trial response")
    uncertainty = "Checks cover only the supplied input records and declared transformations. " + " ".join(limits)
    result = dict(responses, case_id=case_id, status="completed", uncertainty=uncertainty.strip(),
                  raw_quality_counts=evidence["raw_quality_counts"], derived_quality_counts=evidence["derived_quality_counts"],
                  primary_question=primary, exploratory_family_size=evidence["exploratory_family_size"],
                  analyses=compact_answers, warnings=list(dict.fromkeys(notices)), issues=[], exports=hashes,
                  provenance={"source_sha256": state})
    result.update(bindings)
    if checking:
        check(record == old, "Recomputed evidence differs from the analysis seal")
        auditor.check_publication(work, out, receipt, case_id, answers, products, compact_answers=compact_answers)
        prior = core.api.checked_receipt(work, core.read(receipt), core.delivery)
        check(prior.get("analyses") == compact_answers and prior.get("case_id") == result["case_id"]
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
