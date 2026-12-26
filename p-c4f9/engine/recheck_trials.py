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
    if "sql" in feed:
        cols, records = analysis_inputs.select_rows(path, feed["sql"])
        for position, fields in records:
            yield position, dict(zip(cols, fields))
        return
    relation = feed.get("relation", feed.get("table"))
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


def verify(raw, work, out):
    seal = json.loads(delivery.read_text(file_at(work, "before-inference.json")))
    submitted = json.loads(delivery.read_text(file_at(work, "stat_spec.json")))
    fingerprint = hashlib.sha256(json.dumps(submitted, ensure_ascii=False).encode("utf-8")).hexdigest()
    check(seal.get("stage") == "confirmed" and seal["decisions"] == submitted and
          seal["plan_sha256"] == fingerprint, "Decisions are not sealed")
    spec = seal["effective"]
    feed = dict(spec["feed"])
    if "sql" in spec:
        feed["sql"] = spec["sql"]
    rows = list(source_rows(raw, feed, seal["files"]))
    check(rows, "No observations available")
    _, rows = analysis_inputs.derive(list(rows[0][1]), rows, submitted.get("derive"), spec.get("missing_codes", ()))
    receipt_root = out if (out / "result.json").is_file() else work
    public = json.loads(file_at(receipt_root, "result.json").read_bytes())
    result = analysis_inputs.checked_receipt(work, public, delivery)
    dataset = spec.get("estimate_file", "estimates.json")
    saved = json.loads((file_at(out, dataset) if dataset in result["exports"] else
                        file_at(work, "review/estimates.json")).read_bytes())
    if dataset not in result["exports"]:
        check(result["analyses"] == saved, "Embedded analyses differ from review")
    codes = {m.strip().casefold() for m in spec.get("missing_codes", ["", "NA", "N/A", "NULL", "ND",
                                                                      "<LOD", "-999", "NAN"])}

    def absent(token):
        v = token.strip().casefold()
        return not v or v in codes or ("-999" in codes and number(v) == -999) or re.match(r"<\s*(lod|loq|\d|\.)", v)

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
            values = [number(row[k]) if spec["columns"][k]["role"] == "numeric" else row[k] for k in names]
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
            check(close(sum(deltas)/n, item["mean_difference"]) and
                  close(statistics.median(deltas), item["median_difference"]), "Pair differences disagree")
            try:
                from scipy import stats
            except ImportError as exc:
                raise ValueError("Checking paired inference requires SciPy") from exc
            half = stats.t.ppf(.975, n-1) * statistics.stdev(deltas) / math.sqrt(n)
            check(all(close(v, item["mean_difference"]+sign*half)
                      for v, sign in zip(item["difference_ci95"], (-1, 1))), "Paired interval disagrees")
            test = (stats.ttest_1samp(deltas, 0.) if q["primary"] == "paired_t"
                    else stats.wilcoxon([v for v in deltas if v != 0]))
            check(close(item["p"], test.pvalue), "Paired probability disagrees")
        else:
            n = len(accepted)
        check(n == item["n"] and sorted(refused) == [v["record"] for v in item["excluded"]]
              and ids == item["included_records"], "Independent record totals disagree")
        if kind == "paired":
            continue
        if kind == "correlation":
            x, y = zip(*accepted)
            if q["primary"] == "spearman":
                def ranks(obs):
                    counts = Counter(obs)
                    preceding = 0
                    midpoints = {}
                    for v in sorted(counts):
                        midpoints[v] = preceding + (counts[v]+1)/2
                        preceding += counts[v]
                    return [midpoints[v] for v in obs]
                x, y = ranks(x), ranks(y)
            xm, ym = statistics.fmean(x), statistics.fmean(y)
            covariance = math.fsum((a-xm)*(b-ym) for a, b in zip(x, y)) / (n-1)
            r = covariance / statistics.stdev(x) / statistics.stdev(y)
            check(close(r, item["r"]), "Correlation differs from raw observations")
            if n > 3:
                distance = statistics.NormalDist().inv_cdf(.975) / math.sqrt(n-3)
                expected = ([r, r] if abs(r) >= 1-1e-15 else
                            [math.tanh(math.atanh(r) + d) for d in (-distance, distance)])
                check(len(item["ci95"]) == 2 and all(close(a, b) for a, b in zip(expected, item["ci95"])),
                      "Fisher-z bounds disagree")
            else:
                check(item["ci95"] is None, "Unsupported Fisher interval")
            families[family].append(item)
            continue
        if kind == "groups":
            means = {}
            for level in q["levels"]:
                vals = [value for value, group in accepted if group == level]
                means[level] = statistics.fmean(vals)
                check(len(vals) == item["sizes"][level] and close(means[level], item["means"][level])
                      and close(statistics.stdev(vals), item["sd"][level]), "Independent group summary disagrees")
            pairs = sorted(item["pairwise"], key=lambda row: row["p"])
            check(len(pairs) == math.comb(len(means), 2), "Missing group comparison")
            adjusted = 0.0
            for i, pair in enumerate(pairs):
                difference = means[pair["left"]] - means[pair["right"]]
                adjusted = max(adjusted, min(1., (len(pairs)-i)*pair["p"]))
                check(close(difference, pair["difference"]) and close(adjusted, pair["holm"]),
                      "Independent mean contrast or Holm adjustment disagrees")
        elif kind == "binary":
            counts = Counter((arm, value == q["event"]) for value, arm in accepted)
            table = [[counts[g, True], counts[g, False]] for g in q["levels"]]
            (a, b), (c, d) = table
            check(table == item["table"] and close((a*d-b*c)/((a+b)*(c+d)), item["rd"])
                  and (a*d/(b*c) if b*c else None) == item["odds_ratio"], "Independent event counts disagree")
        else:
            try:
                import numpy as np
            except ImportError as exc:
                raise ValueError("Rechecking regression requires NumPy") from exc
            matrix = np.asarray(accepted)
            design = np.column_stack([np.ones(len(matrix)), matrix[:, 1:]])
            fit = np.linalg.lstsq(design, matrix[:, 0], rcond=None)[0]
            labels = ["intercept"] + q["predictors"]
            check(np.allclose(fit, [item["coefficients"][k] for k in labels], rtol=1e-8, atol=1e-10),
                  "Independent SVD refit disagrees")
            pinv = np.linalg.pinv(design)
            leverage = np.einsum("ij,ji->i", design, pinv)
            adjusted = (matrix[:, 0] - design @ fit) / (1 - leverage)
            hc3 = np.sqrt(np.diag((pinv * adjusted**2) @ pinv.T))
            check(np.allclose(hc3, [item["hc3"][k] for k in labels], rtol=1e-7, atol=1e-10),
                  "Independent HC3 standard errors disagree")

    for family in families:
        adjusted = 0.
        for i, item in enumerate(sorted(family, key=lambda t: t["p"])):
            adjusted = max(adjusted, min(1., item["p"] * (len(family)-i)))
            check(close(adjusted, item["holm"]) and len(family) == item["family_size"],
                  "Correlation Holm family disagrees")


def main():
    parser = argparse.ArgumentParser(description="Independently recompute published results from raw observations.")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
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
