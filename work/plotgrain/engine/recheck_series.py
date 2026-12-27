import sys; sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import importlib.util

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)
_plate = importlib.util.spec_from_file_location("plate_review", Path(__file__).with_name("plate_review.py"))
proof = importlib.util.module_from_spec(_plate)
_plate.loader.exec_module(proof)


def require(valid, what):
    if not valid:
        raise ValueError(what)


def file(root, name):
    require(delivery.present(root, name), "Missing or invalid path " + str(name))
    return root / name


def document(root, name):
    return json.loads(delivery.read_text(file(root, name)))


def raw_rows(root, name, relation, digest, encoding=None, delimiter=None):
    source = file(root, name)
    require(hashlib.sha256(source.read_bytes()).hexdigest() == digest, "Raw data changed")
    if relation is None:
        data = source.read_bytes()
        text = data.decode(encoding) if encoding else delivery.decode(data)
        sep = delimiter or ("\t" if source.suffix.lower() == ".tsv" else ",")
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
        columns = next(reader)
        while True:
            start = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            yield start, reader.line_num, columns, row or [""] * len(columns)
        return
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        ddl = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (relation,)).fetchone()
        require(ddl and not re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl[0] or "", re.I), "Use an ordinary table")
        quote = lambda s: '"' + s.replace('"', '""') + '"'
        table = quote(relation)
        columns = [col[0] for col in db.execute("SELECT * FROM " + table + " LIMIT 0").description]
        sql = "SELECT * FROM " + table + " ORDER BY " + ",".join(str(i+1) for i in range(len(columns)))
        for i, row in enumerate(db.execute(sql), 1):
            yield i, i, columns, ["" if x is None else "<BLOB>" if isinstance(x, bytes) else str(x) for x in row]


def number(text):
    try:
        x = float(text.strip().replace("−", "-"))
    except (ValueError, OverflowError):
        return None
    return x if math.isfinite(x) and x != -999 else None


def _quantile(sorted_vals, q):
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo]))


def _ordered_axis(values):
    unique = list(dict.fromkeys(values))
    parsed = [number(v) for v in unique]
    if unique and all(p is not None for p in parsed):
        return [u for _, u in sorted(zip(parsed, unique), key=lambda pair: pair[0])]
    return unique


DEFAULT_MISSING = {"", "NA", "N/A", "NAN", "NULL", "ND", "<LOD", "-999"}
EPOCH = datetime(1970, 1, 1)


def day(text):
    text = text.strip().replace("/", "-")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?", text):
        return None
    try:
        value = datetime.fromisoformat(text)
        return (value - EPOCH).total_seconds() / 86400
    except ValueError:
        return None


def replay(plot, source, data):
    """Classify original cells again, before consulting any saved points or gaps."""
    mode, x, y = plot["mode"], plot["horizontal"], plot.get("vertical")
    split, val, wide = plot.get("split"), plot.get("value"), plot.get("y_cols")
    tokens = DEFAULT_MISSING | {t.strip().upper().replace("−", "-") for t in plot.get("missing_tokens", [])}
    require(all(number(t) != 0 for t in tokens), "Measured zero cannot be a missing token")

    def missing(text):
        literal = text.strip().upper().replace("−", "-")
        try:
            return literal in tokens or float(literal) == -999
        except ValueError:
            return False

    rows = [(line, dict(zip(cols, cells))) for _, line, cols, cells in source]
    categorical = mode in ("strip", "bar", "count", "box", "violin")
    factor_x = categorical or mode in ("heatmap", "stacked")
    axis = number
    if mode in ("trend", "scatter"):
        observed = {row[x] for _, row in rows if not missing(row[x])}
        if any(day(s) is not None for s in observed) and all(number(s) is None for s in observed):
            axis = day
    series, kept, omitted = defaultdict(list), [], []
    for line, row in rows:
        for measure in wide or [y]:
            group = None if wide else split
            target = val if mode == "heatmap" else measure
            causes = {}
            for k in (x, measure, group, val):
                if k is None:
                    continue
                if missing(row[k]):
                    causes[k] = {"kind": "missing", "token": row[k]}
                elif ((k == x and not factor_x and axis(row[k]) is None)
                      or (k == target and number(row[k]) is None)):
                    causes[k] = {"kind": "invalid_number", "token": row[k]}
            record = {"record": line}
            if wide:
                record["source_column"] = measure
            if x not in causes:
                record["x"] = (row[x].strip() if mode == "heatmap" else row[x]) if factor_x else axis(row[x])
            if mode == "heatmap":
                if y not in causes:
                    record["band"] = row[y].strip()
            elif group not in causes and (not categorical or x not in causes):
                label = measure if wide else row[group] if group else "All"
                if categorical:
                    label = row[x] + (" / " + label if split else "")
                record["band"] = label
            if causes:
                record["causes"] = causes
                if "band" in record and "x" in record and target in causes:
                    record["state"] = "sampled_missing"
                omitted.append(record)
                continue
            value = number(row[target]) if target else None
            if mode == "heatmap":
                record.update(y=record["band"], z=value)
            else:
                record["y"] = value
            kept.append(record)
            series[record["band"]].append((record["x"], value))
    require(data["included"] == kept and data["excluded"] == omitted, "Row drift")
    require(data["missing_tokens"] == sorted(tokens), "Missing token drift")
    require(data["raw_rows"] == len(rows) and data["raw_records"] == len(kept) + len(omitted), "Raw count drift")
    policy = plot.get("gap_policy", "break_missing")
    require(data["gap_policy"] == policy, "Gap policy drift")
    failed, zeroes = defaultdict(list), Counter()
    field = "z" if mode == "heatmap" else "x" if mode in ("hist", "ecdf") else "y"
    for r in kept:
        zeroes[r["band"]] += r[field] == 0
    for r in omitted:
        failed[r.get("band")].append(r)
    shared = {r["x"] for r in kept} | {r["x"] for r in omitted if r.get("state") == "sampled_missing"}
    if axis is day:
        def stamp(n):
            value = EPOCH + timedelta(days=n)
            return value.isoformat(" ") if value.time() != datetime.min.time() else value.date().isoformat()
        require(data["date_ticks"] == [[n, stamp(n)] for n in sorted(shared)], "Date axis drift")

    def summary(rejected):
        return Counter(c["kind"] for r in rejected for c in r["causes"].values())

    require(data["excluded_summary"] == summary(omitted) and data["measured_zero_count"] == sum(zeroes.values()),
            "Zero or exclusion count drift")
    for band in data["bands"]:
        name = band["label"]
        rejects = failed[name]
        require(band["raw_records"] == len(series[name]) + len(rejects)
                and band["measured_zero_count"] == zeroes[name] and band["excluded_summary"] == summary(rejects),
                "Band audit drift: " + name)
        gaps, absent = [], []
        if mode == "trend":
            valid = {a for a, _ in series[name]}
            missed = {r["x"] for r in rejects if r.get("state") == "sampled_missing"}
            absent = sorted(shared - valid - missed)
            for a in sorted(shared - valid):
                if policy == "break_shared_x" or (policy == "break_missing" and a in missed):
                    gaps.append({"x": a, "reason": "sampled_missing" if a in missed else "absent"})
        require(band["gaps"] == gaps and band["absent"] == absent, "Gap or absent coordinates drift: " + name)
    return kept, series


def expectations(rules, plot, data):
    """The task constraints are conjunctive; a panel cannot override a global requirement."""
    def check(key, valid):
        require(valid, "Expectation failed: " + key)

    feed = plot["feed"]
    if "expected_source" in rules:
        wanted = rules["expected_source"]
        if isinstance(wanted, str):
            wanted = {"file": wanted}
        check("expected_source", wanted["file"].removeprefix("/input/") == feed["file"]
              and all(wanted.get(k, feed["relation"]) == feed["relation"] for k in ("relation", "table")))
    if "expected_columns" in rules:
        cols = rules["expected_columns"]
        channels = {"horizontal": plot["horizontal"]}
        if plot.get("y_cols"):
            channels["y_cols"] = plot["y_cols"]
        else:
            channels.update(vertical=plot.get("vertical"), split=plot.get("split"))
            if plot["mode"] == "heatmap":
                channels["value"] = plot.get("value")
        if isinstance(cols, list):
            used = {c for v in channels.values() for c in (v if isinstance(v, list) else [v])}
            check("expected_columns", set(cols) <= used)
        else:
            keys = {"x": "horizontal", "y": "vertical", "group": "split", "hue": "split", "z": "value"}
            check("expected_columns", all(channels.get(keys.get(k, k)) == v for k, v in cols.items()))
    if "expected_groups" in rules:
        check("expected_groups", set(rules["expected_groups"]) == {b["label"] for b in data["bands"]})
    check("min_valid_n", data["N"] >= rules.get("min_valid_n", 0))
    check("exact_valid_n", data["N"] == rules.get("exact_valid_n", data["N"]))
    if "expected_whiskers" in rules:
        check("expected_whiskers", rules["expected_whiskers"].upper() == plot["whiskers"].upper())
    if rules.get("require_zero_baseline"):
        check("require_zero_baseline", plot["mode"] in ("bar", "count", "hist", "stacked"))
    if rules.get("preserve_measured_zero"):
        measure = "z" if plot["mode"] == "heatmap" else "x" if plot["mode"] in ("ecdf", "hist") else "y"
        check("preserve_measured_zero", data["measured_zero_count"] == sum(r[measure] == 0 for r in data["included"]))
    for request in rules.get("require_gap_breaks", []):
        item = request if isinstance(request, dict) else {"x": request}
        x = item["x"]
        if isinstance(x, str):
            x = day(x) if data.get("date_ticks") else number(x)
        check("require_gap_breaks", any(g["x"] == x for b in data["bands"]
              if b["label"] == item.get("group", b["label"]) for g in b["gaps"]))


def check_prints(out, plot, data, caption, contract, allow_draft):
    names, stem = plot["names"], plot["stem"]
    src = plot["feed"]["file"]
    if plot["feed"]["relation"] is not None:
        src += " / " + plot["feed"]["relation"]
    counts = data["excluded_summary"]
    gaps = sum(len(b["gaps"]) for b in data["bands"])
    terms = [f"Source file {src}.", f"raw_rows = {data['raw_rows']}", f"N = {data['N']} complete records",
             f"Excluded {len(data['excluded'])} incomplete or invalid records.",
             f"missing markers = {counts.get('missing', 0)}, invalid numbers = {counts.get('invalid_number', 0)}"]
    if data["measured_zero_count"]:
        terms.append(f"Measured zeros retained = {data['measured_zero_count']}.")
    if gaps:
        terms.append(f"Line breaks at {gaps} missing coordinates.")
    if plot["mode"] in ("trend", "bar"):
        terms.append("No uncertainty intervals" if plot["whiskers"] == "none" else f"({plot['whiskers']})")
    if not data.get("annotations"):
        terms.append("Group mean differences alone do not establish statistical significance.")
    for term in terms:
        require(term in caption, "Caption drift: " + term)
    root = ET.parse(file(out, names.get("svg", stem + ".svg"))).getroot()
    if allow_draft:
        return
    proof.check_geometry(plot, data, root)
    ns = "{http://www.w3.org/2000/svg}"
    labels = {"".join(t.itertext()) for t in root.iter(ns + "text")}
    require(f"N = {data['N']}" in labels, "SVG sample count drift")
    if plot.get("split") or plot["mode"] in ("bar", "count", "box", "violin", "strip", "heatmap"):
        for band in data["bands"]:
            label = band["label"]
            if plot["mode"] == "scatter" and band.get("regression"):
                label += f" (R²={band['regression']['r2']:.2f})"
            require(label in labels, "SVG group label drift: " + label)
    from PIL import Image
    with Image.open(file(out, names.get("png", stem + ".png"))) as image:
        dpi = max(301, plot.get("dpi", 320))
        require(image.format == "PNG" and image.n_frames == 1
                and all(abs(d - dpi) < .03 for d in image.info.get("dpi", [0]))
                and all(abs(a - b * dpi) <= 1 for a, b in zip(image.size, (7.5, 4.8))), "PNG size or DPI drift")
        if not contract:
            image.verify()
            return
        gray = image.convert("L")
        low, high = gray.getextrema()
        require(high - low >= 40, "Blank PNG")
        if plot["mode"] in ("strip", "scatter", "trend"):
            scale = dpi / 72
            for layer in root.iter(ns + "g"):
                if layer.get("id", "").startswith("grain-band-"):
                    for use in layer.iter(ns + "use"):
                        i, j = (round(float(use.get(k)) * scale) for k in ("x", "y"))
                        require(gray.crop((i-3, j-3, i+4, j+4)).getextrema()[0] < 245, "PNG marker drift")


def verify(raw, work, out, allow_draft=False):
    survey = document(work, "column-survey.json")
    case = document(raw, "case.json")
    plan = delivery.normalize_plan(document(work, "viz_spec.json"), case)
    for position, plot in enumerate(plan["plots"], 1):
        plot.setdefault("stem", "crop" if position == 1 else f"crop{position}")
        plot.setdefault("whiskers", "none")
        feed, mode = plot["feed"], plot["mode"]
        name = feed["file"]
        names = plot.get("names", {})
        if delivery.permitted(case) is not None and not allow_draft:
            prints = {"points": ".points.json", "caption": ".caption.txt", "png": ".png", "svg": ".svg"}
            if any(not delivery.present(out, names.get(k, plot["stem"] + suffix)) for k, suffix in prints.items()):
                raise ValueError("Restricted delivery. Run plotgrain.py verify to check the complete print set.")
        data = document(out, names.get("points", plot["stem"] + ".points.json"))
        caption = delivery.read_text(file(out, names.get("caption", plot["stem"] + ".caption.txt")))
        relations = [p["relation"] for p in survey["profiles"] if p["file"] == name]
        require("relation" in feed or len(relations) == 1, "Select an unambiguous trial table")
        if "relation" not in feed:
            feed["relation"] = relations[0]
        digest = survey["fingerprints"][name]
        require(data["source_sha256"] == digest and data["feed"] == feed and data["mode"] == mode
                and data["whiskers"] == plot["whiskers"], "Source or chart drift")
        source = raw_rows(raw, name, feed["relation"], digest)
        kept, series = replay(plot, source, data)
        require(len(kept) == data["N"] == plot.get("N", len(kept)) and f"N = {len(kept)} " in caption, "Sample count drift")
        for band in data["bands"]:
            label, n = band["label"], band["n"]
            require(n == len(series[label]) and f"{label} (n = {n})" in caption, "Group count drift")
        for spec in (plan, plot):
            if spec.get("expectations"):
                expectations(spec["expectations"], plot, data)
        check_estimates(plot, data, kept, series)
        check_prints(out, plot, data, caption, plan.get("expectations") or plot.get("expectations"), allow_draft)


def check_estimates(plot, data, kept, series):
    mode, y, val = plot["mode"], plot.get("vertical"), plot.get("value")
    if mode == "heatmap":
        x_cats = _ordered_axis([r["x"] for r in kept])
        y_cats = _ordered_axis([r["y"] for r in kept])
        require(data["x_categories"] == x_cats and data["y_categories"] == y_cats, "Heatmap axis drift")
        require(y_cats == [b["label"] for b in data["bands"]], "Heatmap row order drift")
        agg = plot.get("agg", "mean" if val else "count")
        cells = defaultdict(list)
        for r in kept:
            cells[(r["x"], r["y"])].append(r["z"])
        for yi, (yc, band) in enumerate(zip(y_cats, data["bands"])):
            expected_marks = []
            for xi, xc in enumerate(x_cats):
                vals = cells.get((xc, yc), [])
                if not vals:
                    continue
                cval = float(len(vals)) if (val is None or agg == "count") else (
                    math.fsum(vals) if agg == "sum" else math.fsum(vals) / len(vals))
                expected_marks.append((xi, yi, cval, len(vals)))
            require(len(band["glyphs"]) == len(expected_marks), "Heatmap cell count drift")
            for exp, got in zip(expected_marks, band["glyphs"]):
                require(got[0] == exp[0] and got[1] == exp[1] and got[3] == exp[3]
                        and math.isclose(got[2], exp[2], abs_tol=1e-12), "Heatmap value drift")
        return
    if mode == "stacked":
        x_cats = list(dict.fromkeys(r["x"] for r in kept))
        seg_cats = list(dict.fromkeys(r["band"] for r in kept))
        require(data["categories"] == x_cats and seg_cats == [b["label"] for b in data["bands"]], "Stacked axis drift")
        agg = plot.get("agg", "sum" if y else "count")
        cells = defaultdict(list)
        for r in kept:
            cells[(r["x"], r["band"])].append(r["y"])
        bottoms = [0.0] * len(x_cats)
        for seg, band in zip(seg_cats, data["bands"]):
            require(len(band["glyphs"]) == len(x_cats), "Stacked segment length drift")
            for xi, (xc, got) in enumerate(zip(x_cats, band["glyphs"])):
                vals = cells.get((xc, seg), [])
                height = 0.0 if not vals else (
                    float(len(vals)) if (y is None or agg == "count") else (
                        math.fsum(vals) / len(vals) if agg == "mean" else math.fsum(vals)))
                require(got[0] == xi and got[3] == len(vals)
                        and math.isclose(got[1], height, abs_tol=1e-12)
                        and math.isclose(got[2], bottoms[xi], abs_tol=1e-12), "Stacked height drift")
                bottoms[xi] += height
        return
    require(list(series) == [b["label"] for b in data["bands"]], "Series order changed")
    if mode == "hist":
        all_xs = [r["x"] for r in kept]
        x_min, x_max = min(all_xs), max(all_xs)
        if x_min == x_max:
            edges = [x_min - 0.5, x_max + 0.5]
        else:
            nb = plot["bins"] if isinstance(plot.get("bins"), int) else max(5, min(15, int(math.ceil(math.log2(len(all_xs)) + 1))))
            step = (x_max - x_min) / nb
            edges = [x_min + k * step for k in range(nb + 1)]
        require(len(data["bin_edges"]) == len(edges)
                and all(math.isclose(a, b, abs_tol=1e-12) for a, b in zip(data["bin_edges"], edges)),
                "Histogram bin edge drift")
    if mode == "strip":
        ys = [r["y"] for r in kept]
        close = .045 * (max(ys) - min(ys))
    for index, band in enumerate(data["bands"]):
        label = band["label"]
        values = series[label]
        marks = band["glyphs"]
        if mode == "count":
            require(marks == [[index, len(values), None, len(values)]], "Wrong count or category position")
        elif mode in ("bar", "trend"):
            buckets = defaultdict(list)
            for a, b in values:
                buckets[index if mode == "bar" else a].append(b)
            require(len(marks) == len(buckets), "Wrong number of estimates")
            for (a, sample), glyph in zip(sorted(buckets.items()), marks):
                mean = math.fsum(sample) / len(sample)
                require(glyph[0] == a and glyph[3] == len(sample)
                        and math.isclose(glyph[1], mean, abs_tol=1e-13), "Estimate drift")
                kind = plot["whiskers"]
                if kind == "none":
                    require(glyph[2] is None, "Unexpected error bar")
                else:
                    require(len(sample) > 1, "Insufficient observations: " + label)
                    variance = math.fsum((v-mean)**2 for v in sample)/(len(sample)-1)
                    expected = math.sqrt(variance / (1 if kind == "SD" else len(sample)))
                    if kind == "CI95":
                        expected *= proof.t975(len(sample) - 1)
                    require(glyph[2] is not None and math.isclose(glyph[2], expected, abs_tol=1e-12),
                            f"Error bar drift ({kind})")
        elif mode in ("box", "violin"):
            sv = sorted(v[1] for v in values)
            q1, med, q3 = _quantile(sv, 0.25), _quantile(sv, 0.5), _quantile(sv, 0.75)
            s = band.get("summary", {})
            require(math.isclose(marks[0][1], med, abs_tol=1e-12)
                    and math.isclose(s["q1"], q1, abs_tol=1e-12)
                    and math.isclose(s["q3"], q3, abs_tol=1e-12)
                    and math.isclose(s["min"], sv[0], abs_tol=1e-12)
                    and math.isclose(s["max"], sv[-1], abs_tol=1e-12), "Distribution summary drift")
            if mode == "violin":
                require(band.get("values") == sv, "Violin sample drift")
        elif mode == "hist":
            nb = len(edges) - 1
            counts = [0] * nb
            for xv, _ in values:
                idx = nb - 1
                for k in range(nb):
                    if xv < edges[k + 1] or k == nb - 1:
                        idx = k
                        break
                counts[idx] += 1
            require(len(marks) == nb and [m[1] for m in marks] == counts, "Histogram count drift")
            for mark, lo, hi in zip(marks, edges, edges[1:]):
                require(mark[0] == (lo + hi) / 2 and mark[2] == hi - lo and mark[3] == mark[1],
                        "Histogram bin position or width drift")
        elif mode == "strip":
            # Check the symmetric centre-first offsets as a multiset, also for tied observations.
            ordered = sorted(y for _, y in values)
            start, expected = 0, []
            for end in range(1, len(ordered) + 1):
                if end < len(ordered) and ordered[end] - ordered[end-1] <= close:
                    continue
                size = end - start
                spacing = min(.028 * len(series), .64 / max(1, size - 1))
                offsets = sorted((j - (size-1)/2 for j in range(size)), key=abs)
                expected.extend((index + dx*spacing, y) for dx, y in zip(offsets, ordered[start:end]))
                start = end
            require(Counter(expected) == Counter((m[0], m[1]) for m in marks), "Observation drift")
        elif mode == "scatter":
            require(Counter(values) == Counter((m[0], m[1]) for m in marks), "Pair drift")
            if plot.get("fit") == "ols" and band.get("regression"):
                xs_v = [v[0] for v in values]
                ys_v = [v[1] for v in values]
                mx, my = math.fsum(xs_v) / len(xs_v), math.fsum(ys_v) / len(ys_v)
                sxx = math.fsum((u - mx) ** 2 for u in xs_v)
                sxy = math.fsum((u - mx) * (v - my) for u, v in zip(xs_v, ys_v))
                slope = sxy / sxx
                intercept = my - slope * mx
                reg = band["regression"]
                require(math.isclose(reg["slope"], slope, abs_tol=1e-11)
                        and math.isclose(reg["intercept"], intercept, abs_tol=1e-11), "OLS fit drift")
        else:
            freq = Counter(v[0] for v in values)
            require(len(marks) == len(freq), "ECDF grid drift")
            total = 0
            for (a, n), mark in zip(sorted(freq.items()), marks):
                total += n
                require(mark[0] == a and mark[1] == total / len(values), "ECDF drift")


def main():
    parser = argparse.ArgumentParser(description="Recompute published measurements from the original trial table.")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        verify(args.source, args.scratch, args.publish)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
