import sys
sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import math
import re
import sqlite3
import statistics
from collections import Counter
from contextlib import closing
from pathlib import Path

def companion(name):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location("trial_audit_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


delivery = companion("delivery")
analysis_inputs = companion("analysis_inputs")
numerical = companion("trial_checks")
core = companion("landrace_inference")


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
    if expected is not None:
        check(hashlib.sha256(path.read_bytes()).hexdigest() == expected[name], "Source changed " + name)
    if feed.get("sql"):
        cols, records = analysis_inputs.select_rows(path, feed["sql"])
        for position, fields in records:
            yield position, dict(zip(cols, fields))
        return
    relation = feed.get("relation", feed.get("table"))
    if relation is None and path.suffix.lower() in (".csv", ".tsv"):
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
        if relation is None:
            tables = [k for k, ddl in db.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
                      if not k.startswith("sqlite_") and not re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl or "", re.I)]
            check(len(tables) == 1, "Choose a unique table")
            relation = tables[0]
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


def independent_check(raw, plan, answers, resolved, roles, *, assumptions=None):
    return numerical.independent_check(raw, plan, answers, resolved, roles, core, source_rows, assumptions)


def check_report(name, published, expected, answers=None, case_id=None):
    """Identify a changed Markdown value by its table heading or reporting context."""
    actual = published.decode("utf-8").splitlines()
    reference = expected.decode("utf-8").splitlines()
    header, main = [], None
    labels = {"raw p": "p", "adjusted p": "holm p", "95% ci": "ci95",
              "effect size": "effect_size", "n (excluded)": "n", "p": "p"}

    def cells(line):
        return [part.strip() for part in line.strip().strip("|").split("|")]

    for i, line in enumerate(reference):
        row = actual[i] if i < len(actual) else ""
        if line.startswith("|") and i+1 < len(reference) and re.match(r"^\|\s*:?---", reference[i+1]):
            header = cells(line)
            if "Raw p" in header and "Question" in header:
                main = i
        if row != line:
            field = "text"
            if line.startswith("|") and header:
                left, right = cells(line), cells(row)
                col = next((j for j, (a, b) in enumerate(zip(left, right)) if a != b), len(right))
                if col < len(header):
                    field = labels.get(header[col].lower(), header[col])
                    if field == "ci95" and col < len(right):
                        field += "[0]" if left[col].split(",")[0] != right[col].split(",")[0] else "[1]"
                field = left[0] + "." + field
            elif "case_id" in line.lower():
                field = "case_id"
            else:
                offset = next((j for j, (a, b) in enumerate(zip(line, row)) if a != b), len(row))
                hints = re.findall(r"ci95|95% (?:CI|interval)|\bp\b|statistic|mean|df|coefficient",
                                   line[:offset], re.I)
                if hints:
                    field = hints[-1]
            raise ValueError(f"{name} line {i+1}: {field} mismatch")
    check(len(actual) == len(reference), name+" line count mismatch")
    if answers is None:
        return
    check(main is not None, name + " missing trial summary")
    # Validate the visible table against the independently checked fits, including printed precision.
    def formatted(number):
        if isinstance(number, list):
            return ", ".join(map(formatted, number))
        return "—" if number is None else f"{number:.10g}"

    escaped = str(case_id).replace("|", "&#124;").replace("\r", " ").replace("\n", " ").strip()
    if escaped:
        check("case_id = "+escaped in actual, name+".case_id mismatch")
    columns = cells(reference[main])
    for i, (question, item) in enumerate(answers.items(), main+2):
        fields = dict(zip(columns, cells(actual[i])))
        totals = f"{item['n']} ({len(item['excluded_records'])})"
        check(fields.get("N (excluded)") == totals, f"{name} {question}.n mismatch")
        if item.get("status") == "unavailable":
            check(fields.get("Estimate") == "unavailable", f"{name} {question}.status mismatch")
            continue
        estimate = next((item[k] for k in ("difference", "r", "rd", "mean", "eta_squared",
                                            "epsilon_squared", "cramers_v") if k in item), None)
        probability, test, limits = (item.get(k) for k in ("p", "statistic", "ci95"))
        if item["method"] == "ols":
            term = item["predictors"][0]
            estimate = item["coefficients"][term]
            probability, test, limits = probability[term], test[term], limits[term]
        interval = "["+formatted(limits)+"]" if limits else "—"
        visible = {"Estimate": formatted(estimate), "95% CI": interval, "Statistic": formatted(test),
                   "df": formatted(item.get("df")), "Raw p": formatted(probability),
                   "Adjusted p": formatted(item.get("exploratory_holm", item.get("holm")))}
        effect = next((k for k in ("hedges_g", "cliffs_delta", "rank_biserial_r", "hedges_gz",
                                   "cohens_dz", "eta_squared", "epsilon_squared", "cramers_v",
                                   "odds_ratio", "r_squared", "r") if item.get(k) is not None), None)
        visible["Effect Size"] = f"{effect} = {formatted(item[effect])}" if effect else "—"
        for column, value in visible.items():
            check(fields.get(column) == value, f"{name} {question}.{labels.get(column.lower(), column)} mismatch")


def check_publication(work, out, receipt, case_id, answers, products, compact_answers=None):
    """Check each publicly permitted copy before generic checksum failures hide the changed field."""
    expected_receipt = compact_answers if compact_answers is not None else delivery.compact_analyses(answers)
    public = core.read(receipt)
    if "case_id" in public:
        check(public["case_id"] == case_id, "result.json.case_id mismatch")
    for label in ("analyses", "results", "estimates"):
        content = public.get(label)
        if isinstance(content, dict):
            numerical.match(content, expected_receipt, "result.json."+label, exact=True)
        elif isinstance(content, list):
            expected = [dict(value, name=key) for key, value in expected_receipt.items()]
            numerical.match(content, expected, "result.json."+label, exact=True)
    native = analysis_inputs.checked_receipt(work, public, delivery)
    check(native.get("case_id") == case_id, "result.json.case_id mismatch")
    numerical.match(native.get("analyses"), expected_receipt, "result.json.analyses", exact=True)
    for name, expected in products.items():
        if name.lower().endswith(".md") and b"| Question | Source | Method |" in expected:
            check_report(name, file_at(out, name).read_bytes(), expected, answers, case_id)
        elif name.endswith(".json") and b'"analyses"' in expected:
            contract = json.loads(expected)
            if "analyses" in contract and ("source_sha256" in contract or name == "analysis_evidence.json"):
                data = core.read(file_at(out, name))
                check(data.get("case_id") == case_id, name+".case_id mismatch")
                numerical.match(data.get("analyses"), answers, name+".analyses", exact=True)


def check_legacy_report(spec, saved, result, out):
    """Restore the reviewed order, since canonical JSON sorts object keys."""
    ordered = {}
    for q in spec["questions"]:
        item = saved[q["tag"]]
        ordered[q["tag"]] = item
        if q["kind"] != "regression" or item.get("status") == "unavailable":
            continue
        labels = ["intercept", *q["predictors"]]
        for fit in (item, item.get("refit", {}), item.get("duplicate_sensitivity", {}).get("result", {})):
            if "coefficients" in fit:
                fit["coefficients"] = {k: fit["coefficients"][k] for k in labels}
    report = spec.get("report_file", "interpretation.md")
    expected = core.prose(spec, ordered)
    digest = hashlib.sha256(expected).hexdigest()
    for name, checksum in result["exports"].items():
        if name == report or name.lower().endswith(".md") and checksum == digest:
            actual = file_at(out, name).read_bytes()
            check_report(name, actual, expected)
            check(hashlib.sha256(actual).hexdigest() == checksum, name+" checksum mismatch")


def verify(raw, work, out):
    seal = json.loads(delivery.read_text(file_at(work, "before-inference.json")))
    submitted = json.loads(delivery.read_text(file_at(work, "stat_spec.json")))
    fingerprint = hashlib.sha256(json.dumps(submitted, ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
    check(seal.get("stage") == "confirmed" and seal["decisions"] == submitted and
          seal["plan_sha256"] == fingerprint, "Decisions are not sealed")
    spec = seal["effective"]
    feed = dict(spec["feed"])
    if "sql" in spec:
        feed["sql"] = spec["sql"]
    rows = list(source_rows(raw, feed, seal["files"]))
    check(rows, "No observations available")
    check(core.snapshot(raw) == seal["files"], "Source changed since inference")
    if submitted.get("derive"):
        header = list(rows[0][1])
        roles = {k: v["role"] for k, v in spec["columns"].items()}
        parsed = core.numeric_tokens(header, rows, roles)
        _, derived = analysis_inputs.derive(header, parsed, submitted["derive"], spec.get("missing_codes", ()))
        rows = [(i, {**expanded, **raw_row}) for (i, raw_row), (_, expanded) in zip(rows, derived)]
    receipt_root = out if (out / "result.json").is_file() else work
    public = json.loads(file_at(receipt_root, "result.json").read_bytes())
    case = core.read(file_at(raw, "case.json"))
    check("case_id" not in public or public["case_id"] == case["case_id"], "result.json.case_id mismatch")
    result = analysis_inputs.checked_receipt(work, public, delivery)
    check(result.get("case_id") == case["case_id"], "result.json.case_id mismatch")
    dataset = spec.get("estimate_file", "estimates.json")
    saved = json.loads((file_at(out, dataset) if dataset in result["exports"] else
                        file_at(work, "review/estimates.json")).read_bytes())
    if dataset not in result["exports"]:
        check(result["analyses"] == saved, "Embedded analyses differ from review")
    codes = {m.strip().casefold() for m in spec.get("missing_codes", core.ABSENT)}

    def absent(token):
        v = token.strip().casefold()
        return not v or v in codes or ("-999" in codes and core.measurement_number(v) == -999) or re.match(r"<\s*(lod|loq|\d|\.)", v)

    check(set(saved) == {q["tag"] for q in spec["questions"]}, "Question set changed")
    unique, duplicate_records, known = [], [], set()
    for pos, row in rows:
        identity = tuple(sorted(row.items()))
        if identity in known:
            duplicate_records.append(pos)
        else:
            unique.append((pos, row))
        known.add(identity)
    keep = spec.get("duplicates", "keep") == "keep"
    families = [[], []]
    jobs = []
    for q in spec["questions"]:
        item = saved[q["tag"]]
        if item.get("status") == "unavailable":
            core.dependencies()
            support = core.assess_question(q, rows if keep else unique, spec, [] if keep else duplicate_records)
            check(support.get("status") == "unavailable", q["tag"]+".status mismatch")
            numerical.match(item, support, q["tag"])
            saved[q["tag"]] = support  # Restore treatment order for prose rendering.
            continue
        jobs.append((q, item, rows if keep else unique, 0))
        if duplicate_records and keep:
            alternative = item["duplicate_sensitivity"]
            check(alternative["removed_records"] == duplicate_records, "Duplicate identity changed")
            if "result" in alternative:
                jobs.append((q, alternative["result"], unique, 1))
            else:
                check(alternative.get("unavailable"), "Missing sensitivity analysis")
    for q, item, source, family in jobs:
        kind = q["kind"]
        extra = (q["predictors"] if kind == "regression" else [q["predictor"]] if kind == "correlation"
                 else [q["factor"], q["subject"]] if kind == "paired" else [q["factor"]])
        names = [q["outcome"]] + extra
        accepted, ids = [], []
        refused = [] if keep else list(duplicate_records)
        for pos, row in source:
            values = [core.measurement_number(row[k]) if spec["columns"][k]["role"] == "numeric" else row[k] for k in names]
            if (None in values or any(absent(row[k]) for k in names) or
                    ("levels" in q and values[1] not in q["levels"])):
                refused.append(pos)
            else:
                accepted.append(values)
                ids.append(pos)
        if kind == "paired":
            visits = {}
            for pos, (value, level, key) in zip(ids, accepted):
                check((key, level) not in visits, "Repeated visit")
                visits[key, level] = (pos, value)
            a, b = q["levels"]
            complete = sorted(k for (k, level) in visits if level == a and (k, b) in visits)
            deltas = [visits[k, a][1] - visits[k, b][1] for k in complete]
            keys = set(complete)
            refused.extend(pos for pos, (_, _, k) in zip(ids, accepted) if k not in keys)
            ids = sorted(set(ids) - set(refused))
            n = len(deltas)
            check([entry["subject"] for entry in item["pairs"]] == complete, "Pair identity differs")
            for key, pair, difference in zip(complete, item["pairs"], deltas):
                check(pair["records"] == [visits[key, a][0], visits[key, b][0]]
                      and close(difference, pair["difference"]), "Wrong visit or direction")
            ref = numerical.pair_test(deltas, q["primary"])
            test = {k: ref[k] for k in ("p", "statistic", "df", "nonzero_n") if k in ref}
            numerical.match(item, {"mean_difference": ref["difference"], "difference_ci95": ref["ci95"],
                                   "median_difference": ref["median_difference"], "p": ref["p"],
                                   q["primary"]: test}, q["tag"])
        else:
            n = len(accepted)
        where = q["tag"] + (".duplicate_sensitivity" if family else "")
        numerical.match(item, {"n": n, "included_records": ids}, where)
        numerical.match([v["record"] for v in item["excluded"]], sorted(refused), where+".excluded")
        if kind == "paired":
            continue
        if kind == "correlation":
            x, y = zip(*accepted)
            ref = numerical.association(x, y, q["primary"])
            ref[q["primary"]] = {"statistic": ref["r"], "p": ref["p"]}
            numerical.match(item, ref, where)
            families[family].append((where, item, ref["p"]))
        elif kind == "groups":
            groups = {level: [v for v, label in accepted if label == level] for level in q["levels"]}
            for level, values in groups.items():
                numerical.match(item, {"sizes": {level: len(values)}, "means": {level: statistics.fmean(values)},
                                       "sd": {level: statistics.stdev(values)}}, where)
            for method in ("anova", "welch", "kruskal"):
                ref = numerical.group_test(list(groups.values()), method)
                test = {k: ref[k] for k in ("statistic", "df", "p")}
                numerical.match(item[method], test, where+"."+method)
                if method == "welch" and q["primary"] == "welch_anova":
                    numerical.match(item["welch_anova"], test, where+".welch_anova")
            numerical.posthoc(item["pairwise"], groups, "welch_t", where+".pairwise")
        elif kind == "binary":
            counts = Counter((arm, value == q["event"]) for value, arm in accepted)
            table = [[counts[g, True], counts[g, False]] for g in q["levels"]]
            ref = numerical.counts_test(table, "fisher")
            ref["fisher"] = {"p": ref.pop("p")}
            numerical.match(item, ref, where)
        else:
            x = [[1., *row[1:]] for row in accepted]
            numerical.ols(x, [row[0] for row in accepted], ["intercept", *q["predictors"]], ids, item, where)

    for family in families:
        numerical.holm(family, "holm", "family_size")

    check_legacy_report(spec, saved, result, out)
    if dataset in result["exports"]:
        check(hashlib.sha256(file_at(out, dataset).read_bytes()).hexdigest() == result["exports"][dataset],
              dataset+" checksum mismatch")


def main():
    parser = argparse.ArgumentParser(description="Independently recompute published results from raw observations.")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--plan", "--spec", type=Path)
    args = parser.parse_args()
    try:
        if (args.scratch / "trial_seal.json").is_file() or args.plan:
            args.verb = "audit-only"
            if not args.plan:
                stamp = args.scratch / "delivery_record.json"
                saved = core.read(stamp) if stamp.is_file() else {}
                if saved.get("trial_plan"):
                    args.plan = file_at(args.scratch, saved["trial_plan"])
                elif not (args.scratch / "trial.plan.json").is_file() and (args.publish / "trial_plan.json").is_file():
                    args.plan = file_at(args.publish, "trial_plan.json")
            companion("trial_tools").run(args)
        else:
            verify(args.source.resolve(), args.scratch.resolve(), args.publish.resolve())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("Independent recomputation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
