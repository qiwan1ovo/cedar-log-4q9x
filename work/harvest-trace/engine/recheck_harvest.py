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
from pathlib import Path

import importlib.util
import warnings


def companion(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


delivery = companion("delivery")
inputs = companion("analysis_inputs")
field = companion("field_tests")
independent = companion("stat_recheck")
crosscheck = companion("reconciliation")
figures = companion("figure_audit")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def file_at(base, name):
    check(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Invalid file reference")
    path = base.resolve()
    for part in name.split("/"):
        check(part not in ("", ".", "..") and not part.endswith((" ", ".")), "Unsafe file name")
        path /= part
        check(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
              and path.resolve().is_relative_to(base.resolve()), "Unsafe file link")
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
        check(not log.is_symlink() and not log.exists(), "Open SQLite snapshot")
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


number = inputs.numeric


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


def graph(out, names, rows, keys, question=None, features=None):
    figures.graph(out, names, rows, keys, file_at, question=question, features=features)


def audit_tests(observed, roster, plans, spec, raw, hashes, out, names, stats, removed, evidence):
    def read(key):
        return json.loads(file_at(out, names[key]).read_bytes())

    absent, numeric = inputs.is_missing, inputs.numeric
    tests, memberships, values = read("contrasts"), read("members"), read("values")
    with file_at(out, names["analyzed"]).open(encoding="utf-8", newline="") as stream:
        actual = list(csv.DictReader(stream))
    check(set(tests["tests"]) == set(plans) == set(memberships), "Missing test or membership")
    check(tests["primary_test"] == next(iter(plans)), "Incorrect primary analysis")
    check(len(actual) == sum(map(len, memberships.values())), "Extra or missing analyzed rows")
    check(tests["table_sha256"] == hashlib.sha256(file_at(out, names["analyzed"]).read_bytes()).hexdigest(),
          "Analyzed table differs from linked measurements")
    excluded, populations = [dict(r, test="all") for r in removed], {}
    flows = {}
    for name, plan in plans.items():
        mode = plan["method"]
        follow = (list(source_rows(raw, plan["after_source"], hashes)) if plan.get("after_source") else None)
        data, log, details = field.selection(spec, plan, observed, roster, follow, numeric, absent)
        excluded.extend(dict(row, test=name) for row in log)
        flows[name] = inputs.funnel(observed, log)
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
            if "x" in expected:
                check(json.loads(row["x"]) == expected["x"], "Changed predictor data")
            for key in ("arm", "before", "after", "after_record", "tail"):
                if key in expected:
                    check(str(expected[key]) == row[key], "Changed tested " + key)
        independent.audit(plan, data, details, fit, values, name, stats)
        if len(plans) > 1:
            features = len(details["columns"]) if mode == "exploratory" else None
            graph(out, names, data, ids, name, features)
        if mode in ("ols", "describe", "pearson", "spearman", "exploratory") or fit["status"] == "not_estimable":
            continue
        y = [r["value"] for r in data]
        groups = [[r["value"] for r in data if r["arm"] == g] for g in details.get("levels", [])]
        p = None
        if mode == "paired_t" and statistics.variance(y):
            p = stats.ttest_rel([r["after"] for r in data], [r["before"] for r in data]).pvalue
            audit_interval(fit, statistics.fmean(y), stats.t.isf(.025, n-1)*stats.sem(y))
        elif mode == "wilcoxon":
            p = stats.wilcoxon(y, alternative="two-sided").pvalue
        elif mode == "categorical":
            check(fit["event_counts"] == [sum(g) for g in groups] and fit["denominators"] == list(map(len, groups)),
                  "Incorrect categorical counts")
            for arm, g in zip(details["levels"], groups):
                prop, size = statistics.fmean(g), len(g)
                z = statistics.NormalDist().inv_cdf(.975)
                scale = 1 + z*z/size
                midpoint = (prop + z*z/(2*size))/scale
                radius = z*math.sqrt((prop*(1-prop) + z*z/(4*size))/size)/scale
                entry = fit["groups_by_arm"][arm]
                check(entry["n"] == size and entry["events"] == sum(g) and len(entry["interval"]) == 2,
                      "Wrong categorical denominator")
                same_number(entry["rate"], prop, "Wrong event rate")
                for end, expected in zip(entry["interval"], (midpoint-radius, midpoint+radius)):
                    same_number(end, expected, "Changed Wilson interval")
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
        same_number(fit["p"], p, "Incorrect test p value")
        same_number(values[name+"_p"], p, "Incorrect reported p value")
    check(excluded == read("exclusion_details"), "Incomplete exclusion log")
    if (out / names["exclusions"]).is_file():
        with file_at(out, names["exclusions"]).open(encoding="utf-8", newline="") as stream:
            check(list(csv.DictReader(stream)) == [{k: str(v) for k, v in row.items()} for row in excluded],
                  "Incomplete exclusion CSV")
    if evidence is not None:
        check(evidence["funnels"] == flows, "Changed per-question attrition")
    check(values["input_n"] == len(observed) + len(removed), "Incorrect source count")
    first = next(iter(plans))
    check(values["primary_n"] == len(populations[first]), "Incorrect primary denominator")
    same_number(values["primary_p"], tests["tests"][first]["p"], "Incorrect primary p value")
    plotted = spec.get("plot_test", first)
    check(tests["plot_test"] == plotted and tests["plot_members"] == memberships[plotted], "Wrong plotted test")
    main = tests["tests"][plotted]
    graph(out, names, populations[plotted], memberships[plotted],
          features=len(main["columns"]) if main["method"] == "exploratory" else None)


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
    absent = inputs.is_missing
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


def source_audit(raw, survey, spec, observed, roster, plans, feed):
    """Re-read possible mirrors from the frozen source inventory, independent of the published ledger."""
    def pair(source):
        return source["file"], source.get("table")
    primary = pair(feed)
    linked = pair(spec["roster"]) if spec.get("roster") else None
    others = {pair(p["after_source"]) for p in plans.values() if "after_source" in p}
    tables = {}
    child = linked if spec.get("cardinality") == "1:m" else primary
    child_rows = roster if child == linked else observed
    original = set(child_rows[0][1]) if child_rows else set()
    for item in survey["tables"]:
        source = item["origin"]
        key = pair(source)
        if key in others:
            continue
        if key == primary:
            records = observed
        elif key == linked:
            records = roster
        elif key[1] is None and Path(key[0]).suffix.casefold() not in (".csv", ".tsv"):
            continue  # SQL projection from an earlier draft
        else:
            records = list(source_rows(raw, source, survey["sha256"]))
        headings = list(records[0][1]) if records else list(item["columns"])
        if key == child or (not feed.get("sql") and set(headings) == original):
            headings, records = inputs.derive(headings, records, spec.get("derive"))
        tables[key] = headings, records
    if primary not in tables:
        fields = list(observed[0][1]) if observed else []
        tables[primary] = inputs.derive(fields, observed, spec.get("derive"))
    mirrors = crosscheck.compare_tables(tables, spec, inputs, others)
    sides = (tables[primary], tables[linked] if linked else ([], []))
    return sides[0][1], sides[1][1], mirrors, sides[::-1] if spec.get("cardinality") == "1:m" else sides


def verify(raw, work, out):
    edition_path = work / "study-edition.json"
    if edition_path.is_file():
        edition = json.loads(file_at(work, "study-edition.json").read_bytes())
        for name in edition["artifacts"]:
            file_at(out, name)
        # A deliberately narrow whitelist can omit the members, analyses or ledgers.
        # Recreate only those private roles in a disposable directory from the locked checkpoints.
        spec = json.loads(file_at(work, "study_spec.json").read_bytes())
        case = delivery.read_object(file_at(raw, "case.json"))
        allowed = delivery.permitted(case, spec, field.plans(spec))
        needed = ("contrasts", "values", "members", "cleaned", "analyzed", "exclusion_details", "exclusions",
                  "reconciliation", "findings")
        private = {delivery.contract_name(spec.get("outputs", {}).get(k, delivery.DEFAULTS[k])) for k in needed}
        if allowed is not None and not private <= allowed and any(not (out / n).is_file() for n in private):
            _audit_limited(raw, work, out, case, spec, allowed, edition)
        else:
            _reconstruct(raw, work, out)
    else:
        _reconstruct(raw, work, out)
    # Check the sealed byte stream only after scientific checks, so a changed
    # observation, test probability or plotted member receives a specific diagnosis.
    if edition_path.is_file():
        for name, digest in edition["artifacts"].items():
            check(hashlib.sha256(file_at(out, name).read_bytes()).hexdigest() == digest,
                  "Changed published evidence " + name)


def _audit_limited(raw, work, out, case, plan, allowed, edition):
    core = companion("harvest_trace")
    study = core.field.normalize(plan)
    core.validate(study)
    hashes = core.snapshot(raw)
    check(hashes == core.load(file_at(work, "sources.json"))["sha256"], "Source snapshot changed")
    tables = core.prepare(core.catalog(raw, hashes, study), raw, study)
    headings = list(tables[core.pair(study["observations"])][0])
    if study.get("roster"):
        headings.extend(tables[core.pair(study["roster"])][0])
    study = core.field.study_defaults(study, headings, case.get("units"))
    if case.get("units"):
        study.setdefault("units", case["units"])
    required = core.contract(case.get("output_contract", {}))[1]
    required.update(delivery.requirements({"required_files": case.get("required_files")})[1])
    names = core.published_names(study, out.resolve(), required)
    render = any(delivery.output_role(k).endswith(("svg", "png")) and n in allowed for k, n in names.items())
    template = core.report_source(work, study)
    products, _, _, tail, _ = core.bundle(raw, tables, study, work, hashes, True, render, names, allowed, template)
    check(tail == edition["checkpoint_sha256"], "Changed checkpoint chain")
    core.seal_replay(products, names, allowed, study, hashes, template, tail, edition.get("replay_values", {}))
    check({names[k] for k in products if names[k] in allowed} == set(edition["artifacts"]), "Incomplete release")
    with delivery.crop_workspace() as shadow:
        for k, data in products.items():
            # Audit the actual public bytes first. Only private roles come from reconstruction.
            if names[k] in allowed:
                data = file_at(out, names[k]).read_bytes()
            delivery.atomic_write(core.file_in(shadow, names[k]), data)
        _reconstruct(raw, work, shadow)
        for k, data in products.items():
            if names[k] in allowed:
                check(file_at(out, names[k]).read_bytes() == data, "Changed publication " + names[k])


def audit_wide(out, names, sides, observed, roster, spec, evidence, approved=None):
    """Reconstruct source membership and compare every original and transformed cell in source order."""
    (child_header, child_rows), (parent_header, parent_rows) = sides
    columns, extra, source = inputs.wide_layout(child_header, parent_header, spec)
    child, parent = dict(child_rows), dict(parent_rows)
    key, qc, arm = spec["identity"], spec["quality"], spec["arm"]
    by_id = {}
    for pos, r in roster:
        by_id.setdefault(r[key], []).append(pos)
    repeats = Counter(r[key] for _, r in observed)
    longitudinal = any(q.get("time") for q in field.plans(spec).values())
    passed = {s.strip().casefold() for s in spec["pass_values"]}
    count = 0
    with file_at(out, names["cleaned"]).open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        check(next(reader, None) == columns, "Changed cleaned table header")
        for pos, r in observed:
            label = r[key]
            matches = by_id.get(label, [])
            if approved is not None:
                if pos not in approved:
                    continue
            elif inputs.is_missing(label) or (repeats[label] > 1 and not longitudinal) or (
                    spec["roster"] and len(matches) != 1):
                continue
            other = parent[matches[0]] if matches else {}
            if approved is None:
                if qc and any(qc in v and v[qc].strip().casefold() not in passed for v in (r, other)):
                    continue
                if arm in r and arm in other and r[arm] != other[arm]:
                    continue
            actual = next(reader, None)
            check(actual is not None and len(actual) == len(columns), "Missing cleaned row " + str(pos))
            for col, value in zip(columns, actual):
                expected = (str(pos) if col == source else other[extra[col]] if col in extra
                            else child[pos][key] if col == key else r[col])
                check(value == str(expected), f"Changed cleaned record {pos} column {col}")
            count += 1
        check(next(reader, None) is None, "Unexpected additional cleaned row")
    if evidence is not None:
        check(evidence.get("cleaned_rows") == count and evidence.get("cleaned_columns") == columns,
              "Changed cleaned table dimensions")


def audit_chain(work, out, names, spec, survey, case):
    """Authenticate the source-to-report links separately from the artifact map."""
    edition = (delivery.read_object(file_at(work, "study-edition.json"))
               if (work / "study-edition.json").is_file() else None)
    def digest(data):
        return hashlib.sha256(data).hexdigest()
    if edition:
        check(digest(delivery.packed_json(spec)) == edition["configuration"], "Changed study configuration")
    run = digest(delivery.packed_json({"sources": survey["sha256"], "plan": spec}))
    root = work / "checkpoints" / run
    previous = run
    stages = {}
    for stage in ("01-intake", "02-screening", "03-analysis", "04-figure", "05-report"):
        full = stage if (root / (stage + ".json")).is_file() else stage + "-descriptive"
        data = file_at(work, f"checkpoints/{run}/{full}.json").read_bytes()
        record = json.loads(data)
        check(record["stage"] == full and record["run"] == run and record["previous_sha256"] == previous,
              "Broken checkpoint link " + stage)
        previous = digest(data)
        stages[stage] = record["evidence"]
    if edition:
        check(previous == edition["checkpoint_sha256"], "Changed report checkpoint")
    for stage, fields in (("02-screening", {"cleaned": "cleaned", "accepted": "analyzed"}),
                          ("03-analysis", {"contrasts": "contrasts"}),
                          ("05-report", {"report": "findings", "values": "values", "reconciliation": "reconciliation"})):
        for label, key in fields.items():
            check(digest(file_at(out, names[key]).read_bytes()) == stages[stage][label],
                  "Checkpoint mismatch " + names[key])
    plans = field.plans(spec)
    allowed = delivery.permitted(case, spec, plans)
    generated = stages["04-figure"]["files"]
    for key, sha in generated.items():
        path = names[key] if key in names else "figures/" + ".".join(key.split(":")[1:])
        if allowed is None or path in allowed:
            check(digest(file_at(out, path).read_bytes()) == sha, "Figure checkpoint mismatch " + path)
    template = None
    if "report_template" in spec:
        template = file_at(work, spec["report_template"]).read_bytes().decode("utf-8")
    check(template == stages["05-report"]["report_template"], "Changed report_template")
    if template is not None:
        core = companion("harvest_trace")
        required = delivery.requirements(case.get("output_contract", {}))[1]
        required.update(delivery.requirements({"required_files": case.get("required_files")})[1])
        mapping = delivery.publication_map(spec["outputs"], required, plans)
        _, released = core.figure_links(mapping, generated, allowed, plans)
        def read(key):
            return json.loads(file_at(out, names[key]).read_bytes())
        body = core.reporting.render(template, read("values"), read("contrasts"), read("reconciliation"), released)
        text = file_at(out, names["findings"]).read_bytes().decode("utf-8")
        check(text.startswith(body.rstrip("\n") + "\n\n" + core.reporting.APPENDIX + "\n"),
              "Template and rendered report disagree")


def _reconstruct(raw, work, out):
    try:
        from scipy import stats
    except (ImportError, OSError):
        stats = None
    survey = json.loads(delivery.read_text(file_at(work, "sources.json")))
    check(delivery.file_map(raw) == survey["sha256"], "Source snapshot changed")
    spec = field.normalize(json.loads(delivery.read_text(file_at(work, "study_spec.json"))))
    feed = dict(spec["observations"])
    if "sql" in spec:
        feed["sql"] = spec["sql"]
    observed = list(source_rows(raw, feed, survey["sha256"]))
    roster = list(source_rows(raw, spec["roster"], survey["sha256"])) if spec.get("roster") else []
    headings = [key for rows in (observed, roster) if rows for key in rows[0][1]]
    case = delivery.read_object(file_at(raw, "case.json"))
    spec = field.study_defaults(spec, headings, case.get("units"))
    if case.get("units"):
        spec.setdefault("units", case["units"])
    names = {k: spec.get("outputs", {}).get(k, v) for k, v in delivery.DEFAULTS.items()}
    plans = field.plans(spec)
    delivery.verify_copies(raw, work, out, names, plans)
    observed, roster, mirrors, sides = source_audit(raw, survey, spec, observed, roster, plans, feed)
    observed, roster = audit_linkage(observed, roster, spec, out, names)
    original_n = len(observed)
    observed, ledger, removed = inputs.clean(observed, spec)
    evidence = None
    if (out / names["reconciliation"]).is_file():
        evidence = json.loads(file_at(out, names["reconciliation"]).read_bytes())
        check(ledger == evidence["cleaning_ledger"], "Changed cleaning evidence")
        check(mirrors == evidence["mirrors"], "Mirror multiplicities or summaries changed")
        for rule in crosscheck.declared(spec):
            filename = crosscheck.source(rule)["file"]
            if filename in survey["sha256"]:
                actual = hashlib.sha256(file_at(raw, filename).read_bytes()).hexdigest()
                check(actual == survey["sha256"][filename], "SQL source changed")
        def resolve(base, name):
            if name not in survey["sha256"]:
                # select_rows emits the same missing-file diagnosis as the producer.
                if not isinstance(name, str) or any(p in ("", ".", "..") for p in name.split("/")) or re.search(r"[:\\]", name):
                    raise ValueError("Unsafe SQL source")
                if not (base / name).exists():
                    return base / name
                raise ValueError("Unexpected SQL source")
            return file_at(base, name)
        values, contrasts = [json.loads(file_at(out, names[k]).read_bytes()) for k in ("values", "contrasts")]
        replay = crosscheck.evaluate(raw, resolve, inputs, spec, mirrors, values, contrasts)
        for k in replay:
            check(replay[k] == evidence[k], "Reconciliation result changed " + k)
    if plans:
        audit_wide(out, names, sides, observed, roster, spec, evidence)
        audit_tests(observed, roster, plans, spec, raw, survey["sha256"], out, names, stats, removed, evidence)
        return audit_chain(work, out, names, spec, survey, case)
    key, group, response, quality = (spec[k] for k in ("identity", "arm", "reading", "quality"))
    valid = {v.strip().casefold() for v in spec["pass_values"]}

    absent = inputs.is_missing
    groups = {}
    for record, row in roster:
        groups.setdefault(row[key], []).append((record, row))
    freq = Counter(row[key] for _, row in observed)
    expected, excluded = {}, [(r["side"], str(r["record"]), r["id"], r["reason"]) for r in removed]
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

    audit_wide(out, names, sides, observed, roster, spec, evidence, {int(x) for x in expected})
    actual = read_csv("analyzed")
    rejected = [(r["side"], r["record"], r["id"], r["reason"]) for r in read_csv("exclusions")]
    check(Counter(rejected) == Counter(excluded), "Wrong exclusion ledger")
    if evidence is not None:
        log = [{"side": side, "record": int(pos), "id": label, "reason": why}
               for side, pos, label, why in excluded[len(removed):]]
        check(evidence["funnels"] == {"all": inputs.funnel(observed, log)}, "Changed screening flow")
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
    check(values["input_n"] == original_n and values["excluded_n"] == original_n - len(expected),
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
            if stats is not None:
                audit_welch(pair, a, b, stats)
        if stats is None or min(map(len, series)) < 2:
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

    audit_chain(work, out, names, spec, survey, case)


def main():
    parser = argparse.ArgumentParser(description="Independently recompute published results from raw observations.")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        verify(*(delivery.safe_root(p, directory=True) for p in (args.source, args.scratch, args.publish)))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("Independent recomputation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
