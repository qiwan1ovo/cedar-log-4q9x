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
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import importlib.util

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)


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
        columns = [col[1] for col in db.execute("PRAGMA table_info(" + table + ")")]
        sql = "SELECT * FROM " + table + " ORDER BY " + ",".join(str(i+1) for i in range(len(columns)))
        for i, row in enumerate(db.execute(sql), 1):
            yield i, i, columns, ["" if x is None else "<BLOB>" if isinstance(x, bytes) else str(x) for x in row]


def number(text):
    try:
        x = float(text.strip().replace("−", "-"))
    except (ValueError, OverflowError):
        return None
    return x if math.isfinite(x) and x != -999 else None


def verify(raw, work, out):
    survey = document(work, "column-survey.json")
    plan = delivery.normalize_plan(document(work, "viz_spec.json"), document(raw, "case.json"))
    for position, plot in enumerate(plan["plots"], 1):
        plot.setdefault("stem", "crop" if position == 1 else f"crop{position}")
        plot.setdefault("whiskers", "none")
        feed, mode = plot["feed"], plot["mode"]
        name = feed["file"]
        names = plot.get("names", {})
        data = document(out, names.get("points", plot["stem"] + ".points.json"))
        caption = delivery.read_text(file(out, names.get("caption", plot["stem"] + ".caption.txt")))
        relations = [p["relation"] for p in survey["profiles"] if p["file"] == name]
        require("relation" in feed or len(relations) == 1, "Select an unambiguous trial table")
        relation = feed["relation"] if "relation" in feed else relations[0]
        source = raw_rows(raw, name, relation, survey["fingerprints"][name])
        x, y, group = plot["horizontal"], plot.get("vertical"), plot.get("split")
        categorical = mode in ("strip", "bar", "count")
        series, omitted, kept = defaultdict(list), [], []
        for _, line, columns, cells in source:
            row = dict(zip(columns, cells))
            invalid = False
            for key in (x, y, group):
                if key is None:
                    continue
                literal = row[key].strip().upper().replace("−", "-")
                if literal in ("", "NA", "N/A", "NAN", "NULL", "ND", "<LOD"):
                    invalid = True
                try:
                    invalid = invalid or float(literal) == -999
                except ValueError:
                    pass
                if key == y or (key == x and not categorical):
                    invalid = invalid or number(literal) is None
            if invalid:
                omitted.append(line)
                continue
            label = row[x] if categorical else row[group] if group else "All"
            if categorical and group:
                label = row[x] + " / " + row[group]
            point = (row[x] if categorical else number(row[x]), number(row[y]) if y else None)
            kept.append({"record": line, "x": point[0], "y": point[1], "band": label})
            series[label].append(point)
        require(data["included"] == kept and [v["record"] for v in data["excluded"]] == omitted, "Row drift")
        require(len(kept) == data["N"] == plot.get("N", len(kept)) and f"N = {len(kept)} " in caption, "Sample count drift")
        require(list(series) == [b["label"] for b in data["bands"]], "Series order changed")
        for band in data["bands"]:
            label = band["label"]
            values = series[label]
            marks = band["glyphs"]
            require(band["n"] == len(values) and f"{label} (n = {len(values)})" in caption, "Group count drift")
            if mode == "count":
                require(len(marks) == 1 and marks[0][1] == len(values), "Wrong count")
            elif mode in ("bar", "trend"):
                buckets = defaultdict(list)
                for a, b in values:
                    buckets[0 if categorical else a].append(b)
                require(len(marks) == len(buckets), "Wrong number of estimates")
                for (a, sample), glyph in zip(sorted(buckets.items()), marks):
                    mean = math.fsum(sample) / len(sample)
                    require((categorical or glyph[0] == a) and glyph[3] == len(sample)
                            and math.isclose(glyph[1], mean, abs_tol=1e-13), "Estimate drift")
                    if plot["whiskers"] in ("SD", "SE"):
                        variance = math.fsum((v-mean)**2 for v in sample)/(len(sample)-1)
                        expected = math.sqrt(variance / (len(sample) if plot["whiskers"] == "SE" else 1))
                        require(math.isclose(glyph[2], expected, abs_tol=1e-12), "Error bar drift")
            elif mode == "strip":
                require(sorted(v[1] for v in values) == sorted(m[1] for m in marks), "Observation drift")
            elif mode == "scatter":
                require(Counter(values) == Counter((m[0], m[1]) for m in marks), "Pair drift")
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
