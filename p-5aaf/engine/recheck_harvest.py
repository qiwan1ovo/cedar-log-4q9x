import sys
sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import statistics
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import importlib.util
import warnings
import xml.etree.ElementTree as ET


def companion(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


delivery = companion("delivery")
inputs = companion("analysis_inputs")
field = companion("field_tests")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def file_at(base, name):
    check(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Invalid file reference")
    path = base.resolve()
    for part in name.split("/"):
        check(part not in ("", ".", "..") and not part.endswith((" ", ".")), "Unsafe file name")
        path /= part
        check(not path.is_symlink() and path.resolve().is_relative_to(base.resolve()), "Unsafe file link")
    check(path.is_file(), "Unavailable file " + name)
    return path


def source_rows(raw, feed, expected):
    name = feed["file"]
    path = file_at(raw, name)
    check(hashlib.sha256(path.read_bytes()).hexdigest() == expected[name], "Source changed " + name)
    relation = feed.get("relation", feed.get("table"))
    if feed.get("sql"):
        fields, records = inputs.select_rows(path, feed["sql"])
        for idx, row in records:
            yield idx, dict(zip(fields, row))
        return
    if relation is None:
        with io.StringIO(delivery.read_text(path), newline="") as source:
            reader = csv.reader(source, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
            fields = next(reader)
            check(all(f.strip() for f in fields) and len(fields) == len(set(fields)), "Invalid header")
            for row in reader:
                row = row or [""] * len(fields)
                check(len(row) == len(fields), "Ragged input")
                yield reader.line_num, dict(zip(fields, row))
        return
    for suffix in ("-wal", "-journal"):
        log = path.with_name(path.name + suffix)
        check(not log.exists() or not log.stat().st_size, "Open SQLite snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        check(db.execute("PRAGMA query_only").fetchone()[0] == 1, "Read-only guard failed")
        meta = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (relation,)).fetchone()
        check(meta and not re.search(r"CREATE\s+VIRTUAL\s+TABLE", meta[0], re.I), "Invalid relation")
        table = '"' + relation.replace('"', '""') + '"'
        fields = [r[0] for r in db.execute("SELECT * FROM " + table + " LIMIT 0").description]
        order = ",".join(str(i+1) for i in range(len(fields)))
        for pos, row in enumerate(db.execute("SELECT * FROM " + table + " ORDER BY " + order), 1):
            yield pos, dict(zip(fields, [str(v) if v is not None else "" for v in row]))


def number(token):
    token = token.strip().replace("−", "-")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", token):
        return None
    value = float(token)
    return value if math.isfinite(value) else None


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-10)


def same_number(observed, expected, description):
    check((observed is None and expected is None) or (
        isinstance(observed, (float, int)) and expected is not None and close(observed, expected)), description)


def audit_interval(entry, estimate, half):
    same_number(entry["ci_half_width"], half, "Incorrect confidence half-width")
    check(len(entry["interval"]) == 2, "Invalid confidence interval")
    for boundary, expected in zip(entry["interval"], [estimate-half, estimate+half]):
        same_number(boundary, expected, "Incorrect confidence interval")


def audit_welch(entry, first, second, stats, pooled=False):
    n, m = len(first), len(second)
    delta = statistics.fmean(first)-statistics.fmean(second)
    same_number(entry["difference"], delta, "Incorrect contrast")
    u = statistics.variance(first)/n
    v = statistics.variance(second)/m
    if u+v == 0:
        check(entry["p"] is None, "Zero variance p value invented")
        return
    if pooled:
        df = n + m - 2
        variance = ((n-1)*n*u + (m-1)*m*v)*(1/n+1/m)/df
    else:
        df = (u+v)**2/(u*u/(n-1)+v*v/(m-1))
        variance = u+v
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        p = stats.ttest_ind(first, second, equal_var=pooled).pvalue
    same_number(entry["p"], p, "Independent p value disagrees")
    audit_interval(entry, delta, stats.t.isf(.025, df)*math.sqrt(variance))


def graph(out, names, rows, keys):
    check([r["id"] for r in rows] == keys, "Figure members differ from tested objects")
    diagnostic = names.get("diagnostics_svg", "diagnostics.svg")
    if (out / diagnostic).is_file():
        tree = ET.parse(file_at(out, diagnostic))
        for prefix in ("order-", "quantile-"):
            actual = [tag.get("id") for tag in tree.iter() if tag.get("id", "").startswith(prefix)]
            check(Counter(actual) == Counter(prefix + str(row["record"]) for row in rows),
                  "Diagnostic figure differs from tested records")
        labels = {"".join(tag.itertext()) for tag in tree.iter() if tag.tag.endswith("}text")}
        check(f"N = {len(rows)}" in labels, "Wrong diagnostic denominator")
    png = names.get("diagnostics_png", "diagnostics.png")
    if (out / png).is_file():
        try:
            from PIL import Image
        except ImportError as exc:
            raise ValueError("Install Pillow to verify the diagnostic PNG") from exc
        with Image.open(file_at(out, png)) as image:
            check(image.info.get("Population") == str(len(rows)), "Wrong raster diagnostic denominator")
            check(image.info.get("Description") == hashlib.sha256(
                file_at(out, names["analyzed"]).read_bytes()).hexdigest(), "Diagnostic table linkage changed")
            image.verify()
    svg = out / names["svg"]
    if svg.is_file():
        tree = ET.parse(file_at(out, names["svg"]))
        markers = [tag.get("id") for tag in tree.iter() if tag.get("id", "").startswith("observation-")]
        check(Counter(markers) == Counter("observation-" + str(r["record"]) for r in rows),
              "Figure does not cover the exact tested records")
        labels = {"".join(tag.itertext()) for tag in tree.iter() if tag.tag.endswith("}text")}
        check(f"N = {len(rows)}" in labels, "Incorrect figure denominator")


def audit_tests(observed, roster, plans, spec, raw, hashes, out, names, stats):
    def read(key):
        return json.loads(file_at(out, names[key]).read_bytes())

    def absent(v):
        return v.strip().upper() in {"", "NA", "N/A", "ND", "<LOD", "NULL", "NAN"} or number(v) == -999

    def numeric(v):
        return None if absent(v) else number(v)

    tests, memberships, values = read("contrasts"), read("members"), read("values")
    with file_at(out, names["analyzed"]).open(encoding="utf-8", newline="") as stream:
        actual = list(csv.DictReader(stream))
    check(set(tests["tests"]) == set(plans) == set(memberships), "Missing test or membership")
    excluded, populations = [], {}
    for name, plan in plans.items():
        mode = plan["method"]
        follow = (list(source_rows(raw, plan["after_source"], hashes)) if plan.get("after_source") else None)
        data, log, details = field.selection(spec, plan, observed, roster, follow, numeric, absent)
        excluded.extend(dict(row, test=name) for row in log)
        populations[name] = data
        ids = [row["id"] for row in data]
        n = len(data)
        fit = tests["tests"][name]
        check(ids == memberships[name] == fit["members"], "Wrong tested members")
        check(n == values[name + "_n"] == fit["n"], "Wrong denominator")
        published = [row for row in actual if row["test"] == name]
        check(len(published) == n, "Incorrect number of plotted rows")
        for row, expected in zip(published, data):
            check(row["id"] == expected["id"] and row["record"] == str(expected["record"])
                  and close(float(row["value"]), expected["value"]), "Raw record changed " + row["record"])
        for key, value in details.items():
            check(fit[key] == value, "Changed population statistic " + key)
        y = [r["value"] for r in data]
        groups = [[r["value"] for r in data if r["arm"] == g] for g in details.get("levels", [])]
        p = None
        if mode == "paired_t" and statistics.variance(y):
            p = stats.ttest_rel([r["after"] for r in data], [r["before"] for r in data]).pvalue
            audit_interval(fit, statistics.fmean(y), stats.t.isf(.025, n-1)*stats.sem(y))
        elif mode == "wilcoxon":
            p = stats.wilcoxon(y, alternative="two-sided").pvalue
        elif mode in field.BINARY:
            x, z = groups
            a, b, c, d = x.count(1), x.count(0), z.count(1), z.count(0)
            check(fit["table"] == [[a, b], [c, d]] and fit["denominators"] == list(map(len, groups)),
                  "Incorrect contingency denominator")
            same_number(fit["risk_difference"], a/len(x)-c/len(z), "Incorrect risk difference")
            same_number(fit["odds_ratio"], a*d/(b*c) if min(a,b,c,d) else None, "Incorrect odds ratio")
            if (a+c)*(b+d):
                if mode == "fisher":
                    p = stats.fisher_exact([[a,b],[c,d]])[1]
                elif min(len(x),len(z))*min(a+c,b+d) >= 5*n:
                    chi = n*(a*d-b*c)**2/(len(x)*len(z)*(a+c)*(b+d))
                    p = stats.chi2.sf(chi, 1)
        elif mode in ("welch_t", "student_t"):
            audit_welch(fit, *groups, stats, pooled=mode == "student_t")
            p = fit["p"]
        elif mode == "mann_whitney":
            p = stats.mannwhitneyu(*groups, alternative="two-sided").pvalue
        elif mode == "kruskal" and len(set(y)) > 1:
            p = stats.kruskal(*groups).pvalue
        elif mode == "anova" and any(len(set(g)) > 1 for g in groups):
            p = stats.f_oneway(*groups).pvalue
        elif mode == "welch_anova":
            p = welch_anova(groups, stats)
        elif mode == "ols":
            try:
                import numpy as np
            except ImportError as exc:
                raise ValueError("NumPy is required to verify regression") from exc
            design = np.asarray([[1., *row["x"]] for row in data])
            estimates = np.linalg.lstsq(design, y, rcond=None)[0]
            residual = design @ estimates - y
            df = n - len(estimates)
            se = np.sqrt(np.diag(np.linalg.inv(design.T @ design))*(residual @ residual)/df)
            check(len(fit["coefficients"]) == len(estimates), "Missing regression coefficient")
            for i, term in enumerate(fit["coefficients"]):
                same_number(term["estimate"], estimates[i], "Incorrect OLS coefficient")
                test = 2*stats.t.sf(abs(estimates[i]/se[i]), df) if se[i] else None
                same_number(term["p"], test, "Incorrect OLS p value")
                if se[i]:
                    audit_interval(term, estimates[i], stats.t.isf(.025, df)*se[i])
                if i == 1:
                    p = test
        same_number(fit["p"], p, "Incorrect test p value")
        same_number(values[name+"_p"], p, "Incorrect reported p value")
    check(excluded == read("exclusion_details"), "Incomplete exclusion log")
    first = next(iter(plans))
    check(values["primary_n"] == len(populations[first]), "Incorrect primary denominator")
    same_number(values["primary_p"], tests["tests"][first]["p"], "Incorrect primary p value")
    plotted = spec.get("plot_test", first)
    check(tests["plot_test"] == plotted and tests["plot_members"] == memberships[plotted], "Wrong plotted test")
    graph(out, names, populations[plotted], memberships[plotted])


def welch_anova(groups, stats):
    if any(not statistics.variance(g) for g in groups):
        return None
    weights = [len(g)/statistics.variance(g) for g in groups]
    fractions = [v/sum(weights) for v in weights]
    center = sum(a*statistics.fmean(g) for a, g in zip(fractions, groups))
    k = len(groups)
    numerator = sum(w*(statistics.fmean(g)-center)**2 for w, g in zip(weights, groups))/(k-1)
    correction = sum((1-f)**2/(len(g)-1) for f, g in zip(fractions, groups))/(k*k-1)
    return stats.f.sf(numerator/(1+2*(k-2)*correction), k-1, 1/(3*correction))


def audit_linkage(observed, roster, spec, out, names):
    """Verify both raw multiplicities and each side of the published join independently."""
    def absent(value):
        return value.strip().upper() in {"", "NA", "N/A", "ND", "<LOD", "NULL", "NAN"} or number(value) == -999

    if not spec.get("roster"):
        check(not spec.get("cardinality") and not spec.get("join_key"), "Declared join has no second table")
        return observed, roster
    column, ident = spec.get("join_key", spec["identity"]), spec["identity"]
    shape = spec.get("cardinality", "1:1")
    check(shape in ("1:1", "1:m", "m:1"), "Unsupported join cardinality")
    groups = []
    for records in (observed, roster):
        index = {}
        for pos, row in records:
            key = row[column]
            if not absent(key):
                index.setdefault(key, []).append((pos, row))
        groups.append(index)
    a, b = groups
    check(not any(len(a[x]) > 1 and len(b[x]) > 1 for x in a.keys() & b.keys()),
          "Many-to-many (m:m) raw join")
    if "cardinality" not in spec and column == ident:
        return observed, roster
    for side, group in zip(shape.split(":"), groups):
        check(side != "1" or all(len(rows) == 1 for rows in group.values()), "Join cardinality violated")
    if shape == "1:m":
        observed, roster = roster, observed
        a, b = b, a
    links, child_rows, parent_rows = [], [], {}
    for pos, row in observed:
        key, label = row[column], row[ident]
        if column == ident and len(a.get(key, [])) > 1:
            label = label + "@" + str(pos)
        child_rows.append((pos, {**row, ident: label}))
        if key in b:
            index, parent = b[key][0]
            parent_rows.setdefault(label, (index, {**parent, ident: label}))
            links.append({"id": label, "join_key": key, "child_record": pos, "parent_record": index})
    parents = list(parent_rows.values())
    aliases = {r[ident] for _, r in child_rows}
    for index, row in roster:
        key = row[column]
        if key not in a:
            label = key if key not in aliases else "unmatched@" + str(index) + ":" + key
            parents.append((index, {**row, ident: label}))
    alignment = out / names["reconciliation"]
    if alignment.is_file():
        join = json.loads(file_at(out, names["reconciliation"]).read_bytes())["join"]
        check(join == {"cardinality": shape, "join_key": column, "links": links,
                       "measurement_side": "roster" if shape == "1:m" else "observations"},
              "Join lineage differs from raw keys")
    return child_rows, parents


def verify(raw, work, out):
    try:
        from scipy import stats
    except ImportError as exc:
        raise ValueError("SciPy is required for independent verification") from exc
    survey = json.loads(delivery.read_text(file_at(work, "sources.json")))
    spec = json.loads(delivery.read_text(file_at(work, "study_spec.json")))
    feed = dict(spec["observations"])
    if "sql" in spec:
        feed["sql"] = spec["sql"]
    observed = list(source_rows(raw, feed, survey["sha256"]))
    roster = list(source_rows(raw, spec["roster"], survey["sha256"])) if spec["roster"] else []
    if spec.get("cardinality") == "1:m" and roster:
        _, roster = inputs.derive(list(roster[0][1]), roster, spec.get("derive"), {"N/A", "NAN"})
    elif observed:
        _, observed = inputs.derive(list(observed[0][1]), observed, spec.get("derive"), {"N/A", "NAN"})
    names = {"analyzed": "analyzed.csv", "exclusions": "exclusions.csv",
             "values": "values.json", "contrasts": "contrasts.json", "members": "members.json",
             "exclusion_details": "exclusions.json", "svg": "response.svg"}
    names["reconciliation"] = "reconciliation.json"
    names.update(spec.get("outputs", {}))
    observed, roster = audit_linkage(observed, roster, spec, out, names)
    plans = field.plans(spec)
    if plans:
        return audit_tests(observed, roster, plans, spec, raw, survey["sha256"], out, names, stats)
    key, group, response, quality = (spec[k] for k in ("identity", "arm", "reading", "quality"))
    valid = {v.strip().casefold() for v in spec["pass_values"]}

    def absent(v):
        return v.strip().upper() in {"", "NA", "N/A", "ND", "<LOD", "NULL", "NAN", "-999"} or (
            v.strip().replace("−", "-").startswith("-") and number(v) == -999
            and Decimal(v.strip().replace("−", "-")) == -999)

    groups = {}
    for record, row in roster:
        groups.setdefault(row[key], []).append((record, row))
    freq = Counter(row[key] for _, row in observed)
    expected, excluded = {}, []
    for record, row in observed:
        label = row[key]
        reasons, side = [], {}
        side_position = ""
        if absent(label):
            reasons.append("missing_id")
        else:
            if freq[label] > 1:
                reasons.append("duplicate_id")
            if spec["roster"]:
                copies = groups.get(label, [])
                if len(copies) == 1:
                    side_position, side = copies[0]
                else:
                    reasons.append("ambiguous_roster" if copies else "unmatched")
        names_seen = [v[group] for v in (row, side) if group in v]
        if len(set(names_seen)) > 1:
            reasons.append("arm_disagreement")
        if names_seen and absent(names_seen[0]):
            reasons.append("missing_arm")
        if quality and any(v[quality].strip().casefold() not in valid for v in (row, side) if quality in v):
            reasons.append("qc_fail")
        measured = number(row[response])
        if absent(row[response]):
            reasons.append("missing_reading")
        elif measured is None:
            reasons.append("invalid_reading")
        if reasons:
            excluded.extend(("observation", str(record), label, r) for r in reasons)
        else:
            expected[str(record)] = (label, names_seen[0], row[response], measured, str(side_position))
    for record, row in roster:
        label = row[key]
        reason = ("missing_id" if absent(label) else "unmatched" if label not in freq
                  else "duplicate_id" if len(groups[label]) > 1 else "")
        if reason:
            excluded.append(("roster", str(record), label, reason))

    def read_csv(name):
        with file_at(out, names[name]).open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))

    actual = read_csv("analyzed")
    rejected = [(r["side"], r["record"], r["id"], r["reason"]) for r in read_csv("exclusions")]
    check(Counter(rejected) == Counter(excluded), "Wrong exclusion ledger")
    check(Counter(r["record"] for r in actual) == Counter(expected.keys()), "Unexpected approved positions")
    for row in actual:
        check(expected[row["record"]] == (row["id"], row["arm"], row["raw_value"],
                                          float(row["value"]), row["roster_record"]),
              "Raw record changed " + row["record"])
    arms = {v[1] for v in expected.values()}
    flagged = set()
    for arm in arms:
        population = [v[3] for v in expected.values() if v[1] == arm]
        if len(population) < 4:
            continue
        q1, _, q3 = statistics.quantiles(population, method="inclusive")
        delta = spec["fence"]*(q3-q1)
        flagged.update(pos for pos, v in expected.items() if v[1] == arm and not q1-delta <= v[3] <= q3+delta)
    check(all(row["tail"] == str(row["record"] in flagged) for row in actual), "Incorrect sensitivity flags")
    values = json.loads(file_at(out, names["values"]).read_bytes())
    tests = json.loads(file_at(out, names["contrasts"]).read_bytes())
    check(values["input_n"] == len(observed) and values["excluded_n"] == len(observed) - len(expected),
          "Source record counts disagree")
    members = json.loads(file_at(out, names["members"]).read_bytes())
    graph(out, names, actual, tests["plot_members"])
    for phase in ("primary", "sensitivity"):
        active = [v for pos, v in expected.items() if phase == "primary" or pos not in flagged]
        section = tests[phase]
        check(values[phase + "_n"] == len(active) == section["n"], "Analysis count changed")
        check({r["arm"] for r in section["groups"]} == arms, "Group set changed")
        means = {}
        for i, summary in enumerate(section["groups"], 1):
            arm = summary["arm"]
            measured = [v[3] for v in active if v[1] == arm]
            check(len(measured) == summary["n"], "Count changed for " + arm)
            if measured:
                means[arm] = statistics.fmean(measured)
                check(close(means[arm], summary["mean"]) and
                      close(means[arm], values[f"{phase}_g{i}_mean"]), "Independent group mean disagrees")
        keys = [r[0] for r in active]
        check(section["members"] == keys == members[phase+"_welch"] == members[phase+"_rank"],
              "Wrong member list")
        series = [[v[3] for v in active if v[1] == group["arm"]] for group in section["groups"]]
        for index, pair in enumerate(section["pairs"], 1):
            subset = [r for r in active if r[1] in (pair["left"], pair["right"])]
            check(pair["members"] == [r[0] for r in subset] == members[f"{phase}_c{index}"],
                  "Pairwise membership disagrees")
            a, b = [[v[3] for v in subset if v[1] == group] for group in (pair["left"], pair["right"])]
            audit_welch(pair, a, b, stats)
        if min(map(len, series)) < 2:
            continue
        if len(series) == 2:
            audit_welch(section["welch"], *series, stats)
            p = section["welch"]["p"]
        else:
            p = welch_anova(series, stats)
        q = None
        if len({r[3] for r in active}) > 1:
            q = (stats.mannwhitneyu(*series, alternative="two-sided").pvalue if len(series) == 2
                 else stats.kruskal(*series).pvalue)
        for key, expected_p in (("welch", p), ("rank", q)):
            same_number(section[key]["p"], expected_p, "Incorrect test p value")
            same_number(values[phase+"_"+key+"_p"], expected_p, "Incorrect reported p value")


def main():
    parser = argparse.ArgumentParser(description="Independently recompute published results from raw observations.")
    parser.add_argument("--source", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        verify(args.source, args.scratch, args.publish)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("Independent recomputation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
