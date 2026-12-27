"""Compare quantitative claims with read-only snapshots, retaining the evidence for each decision."""
import sys
sys.dont_write_bytecode = True

import math
import re
import statistics
from collections import Counter
from decimal import Decimal


def origin(key):
    return {"file": key[0], "table": key[1]}


def source(rule):
    feed = rule.get("source", rule.get("database", rule.get("db", rule.get("file", rule.get("sqlite_file")))))
    return feed if isinstance(feed, dict) else {"file": feed, "table": rule.get("table")}


def declared(spec):
    if "reconcile_checks" in spec and "sql_checks" in spec and spec["reconcile_checks"] != spec["sql_checks"]:
        raise ValueError("Specify one set of SQL cross-checks")
    return spec.get("reconcile_checks", spec.get("sql_checks", []))


def compare_tables(tables, spec, inputs, skip=()):
    """Automatic mirrors have the same headings. Explicit mirrors may project common columns."""
    selected = spec["observations"]
    primary = selected["file"], selected.get("table")
    others = [primary]
    if spec.get("roster"):
        others.append((spec["roster"]["file"], spec["roster"].get("table")))
    mirrors = spec.get("mirrors", spec.get("mirror_checks", []))
    matched = set()
    checks = []
    for base in others:
        columns, rows = tables[base]
        for target, (fields, candidates) in tables.items():
            if target in others or target in skip:
                continue
            explicit = next(((i, entry) for i, entry in enumerate(mirrors)
                             if source(entry)["file"] == target[0] and source(entry).get("table") in (None, target[1])
                             and base == primary), None)
            if not explicit and (set(columns) != set(fields) or (base == primary and
                                  (selected.get("sql") or spec.get("sql")))):
                continue
            common = sorted(set(columns) & set(fields))
            if not common:
                continue
            required, automatic = True, True
            if explicit:
                matched.add(explicit[0])
                required, automatic = explicit[1].get("required", True), False
            elif base == primary:
                # If the same mirror is explicitly designated advisory, respect its declared severity.
                policies = [c.get("required", True) for c in declared(spec) if source(c)["file"] == target[0]]
                if policies:
                    required, automatic = any(policies), False
            key = spec.get("join_key", spec["identity"])
            numeric_cols = set()
            means = {}
            for col in common:
                if col in (key, spec["identity"], spec.get("arm"), spec.get("quality")):
                    continue
                series = [[r[col] for _, r in group if not inputs.is_missing(r[col])] for group in (rows, candidates)]
                if (col == spec.get("reading") or
                        all(inputs.numeric(v) is not None and not re.match(r"^0\d", v) for group in series for v in group)):
                    numeric_cols.add(col)
                    def mean(values):
                        nums = [n for v in values if (n := inputs.numeric(v)) is not None]
                        return statistics.fmean(nums) if nums else None
                    a, b = map(mean, series)
                    means[col] = {"pipeline_value": a, "mirror_value": b,
                                  "difference": b-a if a is not None and b is not None else None}

            def signature(records):
                def canonical(c, cell):
                    if inputs.is_missing(cell):
                        return None
                    if c in numeric_cols and inputs.numeric(cell) is not None:
                        return Decimal(cell.strip().replace("−", "-"))
                    return cell
                return Counter(tuple(canonical(c, row[c]) for c in common) for _, row in records)
            a, b = signature(rows), signature(candidates)
            ids = sorted({str(r[common.index(key)]) for r in (a-b) + (b-a)}) if key in common else []
            checks.append({"selected": origin(base), "compared": origin(target), "automatic": automatic,
                           "required": required, "identical": a == b, "different_ids": ids,
                           "missing_rows": sum((a-b).values()), "additional_rows": sum((b-a).values()),
                           "common_columns": common, "means": means})
    for i, entry in enumerate(mirrors):
        if i not in matched:
            checks.append({"selected": origin(primary), "compared": source(entry), "automatic": False,
                           "required": entry.get("required", True), "identical": False, "different_ids": [],
                           "error": "Mirror not found or no shared columns", "means": {}})
    return checks


def bindings(rule, headings):
    requested = rule.get("metrics", rule.get("mapping", rule.get("comparisons", rule.get("checks"))))
    if isinstance(requested, list):
        return [pair for sub in requested for pair in bindings(sub, headings)]
    if isinstance(requested, dict):
        result = []
        for label, path in requested.items():
            if isinstance(path, dict):
                path = path.get("path", path.get("metric", path.get("target")))
            if path in headings and label not in headings:
                label, path = path, label
            result.append((label, path))
        return result
    column = rule.get("sql_column", rule.get("value_column", rule.get("column", rule.get("alias"))))
    path = next((rule[k] for k in ("metric", "metric_path", "path", "target", "pipeline_path",
                                   "metric_template", "path_template", "pipeline_metric", "value_key",
                                   "metric_path_template", "group_metric_template", "result_path", "values_key")
                 if k in rule), None)
    if not column and len(headings) == 1:
        column = headings[0]
    return [(column, path)]


def resolve(path, values, contrasts, group):
    if isinstance(path, list):
        parts = list(path)
    elif isinstance(path, str):
        clean = re.sub(r"^(values|contrasts)\.json(?=[.:/]|$)", r"\1", path.strip())
        clean = re.sub(r"\[([0-9]+)\]", r".\1", clean)
        parts = re.split(r"[.:/]", clean.lstrip("$./"))
    else:
        raise ValueError("Name the metric path for each SQL column")
    if not parts:
        raise ValueError("Missing metric path")
    node = contrasts if parts[0] in ("contrasts", "tests", "primary", "sensitivity") else values
    if parts[0] in ("values", "contrasts"):
        parts.pop(0)
    if group is not None:
        parts = [k.replace("{{group}}", group).replace("{group}", group).replace("{arm}", group)
                 if isinstance(k, str) else k for k in parts]
    for part in parts:
        node = node[int(part)] if isinstance(node, list) else node[part]
    if isinstance(node, bool) or not isinstance(node, (int, float)) or not math.isfinite(node):
        raise ValueError("Pipeline metric unavailable or nonnumeric")
    return node


def sql_check(rule, index, raw, file_in, inputs, values, contrasts):
    feed = source(rule)
    query = rule.get("sql", rule.get("query", feed.get("sql")))
    name = rule.get("name", "SQL " + str(index))
    common = {"name": name, "source": feed["file"], "sql": query, "required": rule.get("required", True),
              "sql_value": None, "pipeline_value": None, "difference": None, "group": None,
              "metric": rule.get("metric", rule.get("metrics"))}
    entries = []
    try:
        header, rows = inputs.select_rows(file_in(raw, feed["file"]), query)
        group = rule.get("group_column")
        if not rows or (not group and len(rows) != 1):
            raise ValueError("Expect one aggregate row, or nonempty groups with group_column")
        if group and group not in header:
            raise ValueError("Missing SQL group column " + str(group))
        pairs = bindings(rule, [k for k in header if k != group])
        if not pairs:
            raise ValueError("No SQL metrics configured")
        rel, absolute = rule.get("rel_tol", 1e-9), rule.get("abs_tol", 1e-12)
        if not all(type(t) in (float, int) and math.isfinite(t) and t >= 0 for t in (rel, absolute)):
            raise ValueError("Tolerances must be finite and nonnegative")
        seen = set()
        for _, cells in rows:
            row = dict(zip(header, cells))
            arm = row.get(group)
            if group and (inputs.is_missing(arm) or arm in seen):
                raise ValueError("Group keys must be distinct and nonmissing")
            seen.add(arm)
            for label, path in pairs:
                item = dict(common, metric=path, group=arm, sql_column=label, rel_tol=rel, abs_tol=absolute)
                try:
                    if group and "{group}" not in str(path) and "{arm}" not in str(path):
                        raise ValueError("Grouped comparisons require a {group} metric template")
                    actual = float(row[label])
                    if not math.isfinite(actual):
                        raise ValueError("Nonfinite SQL metric")
                    item["sql_value"] = actual
                    expected = resolve(path, values, contrasts, arm)
                    item.update(pipeline_value=expected, difference=actual-expected,
                                status="matched" if math.isclose(actual, expected, rel_tol=rel, abs_tol=absolute)
                                else "mismatch")
                except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
                    item.update(status="error", error=str(exc))
                entries.append(item)
        if group:
            # A query that silently drops a whole treatment cannot certify a complete mapping.
            for _, path in pairs:
                if isinstance(path, str):
                    match = re.search(r"tests[./]([^./]+)[./]groups_by_arm[./]", path)
                    expected = (set(contrasts["tests"][match[1]]["groups_by_arm"]) if match else
                                set(map(str, rule.get("groups", []))))
                    for absent in sorted(expected-seen):
                        entries.append(dict(common, group=absent, metric=path, status="error",
                                            error="Missing SQL treatment group"))
    except (KeyError, IndexError, TypeError, ValueError, OSError, OverflowError) as exc:
        entries.append(dict(common, status="error", error=str(exc)))
    for item in entries:
        item["message"] = (f"{name} ({item['source']}, group={item['group']}) {item['status']}. "
                           f"SQL={item['sql_value']}, pipeline={item['pipeline_value']}, "
                           f"difference={item['difference']}. Affected metric {item['metric']}.")
        if item["status"] != "matched":
            item["message"] += (" " + item.get("error", "") +
                                " Check the snapshot, group keys, units, missing codes and filters before inference.")
    return entries


def evaluate(raw, file_in, inputs, spec, mirrors, values, contrasts):
    results = []
    for mirror in mirrors:
        state = "matched" if mirror["identical"] else ("error" if "error" in mirror else "mismatch")
        message = (f"Mirror {mirror['compared']} {state}. Missing rows={mirror.get('missing_rows')}, "
                   f"extra rows={mirror.get('additional_rows')}.")
        if state != "matched":
            message += " " + mirror.get("error", "") + " Check row multiplicities, source versions and units."
            for col, m in mirror["means"].items():
                if m["difference"] != 0:
                    message += (f" {col} mirror={m['mirror_value']}, pipeline={m['pipeline_value']}, "
                                f"difference={m['difference']}.")
        results.append({"name": "mirror", "source": mirror["compared"], "status": state, "message": message,
                        "required": mirror["required"], "means": mirror["means"]})
    for i, rule in enumerate(declared(spec), 1):
        results.extend(sql_check(rule, i, raw, file_in, inputs, values, contrasts))
    return {"reconciliation_checks": results,
            "metrics_reconciled": all(not e["required"] or e["status"] == "matched" for e in results)}
