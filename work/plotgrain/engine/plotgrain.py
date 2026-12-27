import sys; sys.dont_write_bytecode = True

import argparse
import importlib.util
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import statistics
import warnings
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)
_print = importlib.util.spec_from_file_location("plate_review", Path(__file__).with_name("plate_review.py"))
proof = importlib.util.module_from_spec(_print)
_print.loader.exec_module(proof)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "chart-encoding.schema.json"
COLORS = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000")
MARKS = ("o", "s", "^", "D", "v", "P", "X", "h")
HATCHES = ("///", "\\\\\\", "...", "xx", "++", "oo", "||", "--")
DASHES = ("-", "--", "-.", ":", (0, (7, 2)), (0, (2, 2, 5, 2)), (0, (5, 2, 1, 2, 1, 2)), (0, (1, 3)))
COLORS += ("#8C564B", "#6A51A3", "#00838F", "#B35806", "#A63666", "#4D7C0F", "#5577A6", "#655E55")
MARKS += ("<", ">", "*", "p", "8", "d", "H", (7, 0, 0))
HATCHES += ("///...", "xx--", "OO", "**", "++..", "oo||", "///xx", "\\\\++")
EDGE = "#182730"
EPOCH = datetime(1970, 1, 1)
AMBIGUOUS = ("Multiple tables or numeric measures. Check task.md and the data dictionary for the "
             "target table, variable, grouping, units and chart type.")
CJK_FACES = ("Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans CJK TC", "Noto Serif CJK SC",
             "Source Han Sans SC", "Source Han Sans CN", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei",
             "Droid Sans Fallback", "AR PL UMing CN", "Microsoft YaHei", "SimHei", "PingFang SC",
             "Hiragino Sans GB", "SimSun", "Microsoft JhengHei", "Arial Unicode MS")
SQL_EXT = {".db", ".sqlite", ".sqlite3", ".db3"}
MISSING = {"", "NA", "N/A", "NAN", "NULL", "ND", "<LOD", "-999"}
CATEGORY = re.compile(r"(cultivar|variety|genotype|treatment|strain|group|factor|batch|class|replicate|"
                      r"品种|处理|批次|基因型|(?:^|[_\W])(?:code|id|plot|block|rep)(?:$|[_\W]))", re.I)
SUFFIXES = {"svg": ".svg", "png": ".png", "pdf": ".pdf", "caption": ".caption.txt", "points": ".points.json"}


class Incomplete(Exception):
    """A required output or an integrity check needs attention."""


def demand(condition, detail, exception=ValueError):
    if not condition:
        raise exception(detail)


def distinct(items):
    values = {}
    for key, val in items:
        demand(key not in values, "Duplicate JSON property " + key)
        values[key] = val
    return values


def read(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=distinct,
                      parse_constant=lambda v: int(v))


def serialize(record):
    return (json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")


def store_bytes(dest, payload):
    delivery.atomic_write(dest, payload if isinstance(payload, bytes) else serialize(payload))


def beneath(root, relative):
    demand(isinstance(relative, str) and not re.search(r"[:\\\x00-\x1f]", relative),
           "Use forward slashes in relative filenames")
    path = root
    for part in relative.split("/"):
        demand(part not in {"", ".", ".."} and not part.endswith((" ", ".")), "Invalid path " + relative)
        path /= part
        demand(not path.is_symlink() and path.resolve().is_relative_to(root), "Unsafe path " + relative)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    manifest = {}
    for item in sorted(root.rglob("*")):
        demand(not item.is_symlink(), "Linked inputs are unsupported")
        if item.is_file():
            key = item.relative_to(root).as_posix()
            h = hashlib.sha256()
            with beneath(root, key).open("rb") as f:
                for block in iter(lambda: f.read(1048576), b""):
                    h.update(block)
            manifest[key] = h.hexdigest()
    return manifest


def requirements(case, mandatory_only=False):
    keys, files = delivery.requirements(case.get("output_contract", {}), mandatory_only=mandatory_only)
    extra = {k: case[k] for k in ("required_fields", "required_files") if k in case}
    fields, paths = delivery.requirements(extra, mandatory_only=mandatory_only)
    return keys | fields, files | paths


def check_spec(spec):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    error = next(Draft202012Validator(read(SCHEMA)).iter_errors(spec), None)
    if error:
        raise ValueError(f"{error.json_path} {error.message}")


def complete_plan(spec, tables, case=None):
    """Apply display defaults without guessing channels or replacing a stated sample size."""
    spec = delivery.normalize_plan(spec, case or {})
    check_spec(spec)
    spec.setdefault("responses", {})
    for number, plot in enumerate(spec["plots"], 1):
        feed = plot["feed"]
        choices = [rel for name, rel in tables if name == feed["file"]]
        if "relation" not in feed:
            demand(len(choices) == 1, "Select one inventoried relation in " + feed["file"])
            feed["relation"] = choices[0]
        key = feed["file"], feed["relation"]
        demand(key in tables, "Choose an inventoried file and exact SQLite relation")
        x, y = plot["horizontal"], plot.setdefault("vertical", None)
        mode = plot["mode"]
        plot.setdefault("stem", "crop" if number == 1 else f"crop{number}")
        plot.setdefault("split", None)
        plot.setdefault("origin", 0)
        plot.setdefault("palette", "Okabe-Ito")
        plot.setdefault("dpi", 320)
        plot.setdefault("whiskers", "none")
        plot.setdefault("xlabel", x + " / " + plot["split"] if plot["split"] and
                        mode in ("bar", "strip", "count", "box", "violin") else x)
        if mode == "count" or (mode == "stacked" and y is None):
            default_ylabel = "Observations"
        elif mode == "hist":
            default_ylabel = "Frequency"
        elif mode == "ecdf":
            default_ylabel = "Cumulative fraction"
        else:
            default_ylabel = y
        plot.setdefault("ylabel", default_ylabel)
        if mode == "heatmap":
            val = plot.get("value")
            default_headline = f"{val} by {x} and {y}" if val else f"Counts by {x} and {y}"
        elif mode == "stacked":
            base = y or "Counts"
            default_headline = f"{base} by {x} and {plot['split']}" if plot["split"] else f"{base} by {x}"
        else:
            default_headline = f"{y} by {x}" if y else f"Distribution of {x}"
        plot.setdefault("headline", default_headline)
        plot.setdefault("names", {})
        if "N" not in plot:
            plot["N"] = len(observations(plot, tables[key])[0])
    check_spec(spec)
    return spec


def text_table(path):
    with io.StringIO(delivery.read_text(path), newline="") as stream:
        reader = csv.reader(stream, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
        columns = next(reader, [])
        rows = []
        for row in reader:
            if not row:
                row = [""] * len(columns)
            demand(len(row) == len(columns), f"Ragged data in {path.name}, line {reader.line_num}")
            rows.append((reader.line_num, dict(zip(columns, row))))
    demand(columns and all(c.strip() for c in columns) and len(set(columns)) == len(columns),
           "Missing or duplicate headers in " + path.name)
    return columns, rows


def sqlite_tables(path):
    # immutable prevents SQLite creating shared-memory sidecars. Require a closed snapshot.
    for ending in ("-wal", "-journal"):
        log = path.with_name(path.name + ending)
        demand(not log.exists() or not log.stat().st_size, "Supply a checkpointed SQLite snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        demand(db.execute("PRAGMA query_only").fetchone()[0] == 1, "Read-only guard failed")
        db.execute("PRAGMA trusted_schema=OFF")
        schema = db.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        for table, ddl in schema:
            if table.lower().startswith("sqlite_") or re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl or "", re.I):
                continue
            quoted = '"' + table.replace('"', '""') + '"'
            cols = [c[0] for c in db.execute("SELECT * FROM " + quoted + " LIMIT 0").description]
            order = ", ".join(str(i + 1) for i in range(len(cols)))
            query = "SELECT * FROM " + quoted + " ORDER BY " + order
            rows = []
            for i, values in enumerate(db.execute(query), 1):
                tokens = ["" if v is None else str(v) if not isinstance(v, bytes) else "<BLOB>" for v in values]
                rows.append((i, dict(zip(cols, tokens))))
            yield table, cols, rows


def date_number(token):
    text = token.strip().replace("/", "-")
    if re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?", text):
        try:
            return (datetime.fromisoformat(text) - EPOCH).total_seconds() / 86400
        except ValueError:
            pass
    return None


def date_label(x):
    value = EPOCH + timedelta(days=x)
    return value.isoformat(" ") if value.time() != EPOCH.time() else value.date().isoformat()


def missing_codes(plot):
    codes = {v.strip().upper().replace("−", "-") for v in plot.get("missing_tokens", [])}
    demand(not any(decimal_value(v) == 0 for v in codes), "A measured zero cannot be a missing token")
    return MISSING | codes


def missing(token, codes=MISSING):
    text = token.strip().upper().replace("−", "-")
    if text in codes:
        return True
    try:
        return float(text) == -999
    except (ValueError, OverflowError):
        return False


def decimal_value(token):
    if missing(token):
        return None
    try:
        n = float(token.replace("−", "-"))
    except (ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def characterize(columns, rows):
    stats = {}
    for col in columns:
        values = [r[col] for _, r in rows]
        observed = [v for v in values if not missing(v)]
        numbers = [decimal_value(v) for v in observed]
        numeric = sum(x is not None for x in numbers)
        leading_zero = bool(
            observed and numeric == len(observed)
            and any(re.fullmatch(r"0\d+", v.strip()) for v in observed)
        )
        nonnumeric_only = bool(observed and numeric == 0)
        date = nonnumeric_only and any(date_number(v) is not None for v in observed)
        identifier = bool(CATEGORY.search(col)) or leading_zero
        coded = not date and (identifier or nonnumeric_only)
        # Small consecutive integer codes (e.g. X1 in 1..3) are drafting hints only,
        # never blocking explicit numeric axes like years (2020..2024) or doses (10, 20, 30).
        values_set = {x for x in numbers if x is not None}
        consecutive = (
            numeric == len(observed) and 2 <= len(values_set) <= 8
            and len(observed) >= 2 * len(values_set) and min(values_set) in (0, 1)
            and all(x.is_integer() for x in values_set)
            and max(values_set) - min(values_set) + 1 == len(values_set)
        )
        quantitative = re.search(
            r"day|time|week|year|month|dose|rate|level|hour|temp|spad|yield|age|conc|depth|height|weight|mass|area|"
            r"日|天|年|月|小时|温度|浓度|剂量|产量",
            col, re.I,
        )
        factor_like = coded or bool(consecutive and not quantitative)
        role = "date" if date else "coded" if identifier else "factor" if factor_like else "numeric"
        stats[col] = {"measured": numeric, "missing": len(values) - len(observed),
                      "role": role, "non_missing": len(observed), "zero": numbers.count(0),
                      "markers": sorted({v.strip() or '""' for v in values if missing(v)}),
                      "range_or_examples": ([min(values_set), max(values_set)] if role == "numeric" and numeric
                                            else list(dict.fromkeys(observed))[:3]),
                      "distinct": len(set(observed)), "coded": coded, "leading_zero": leading_zero,
                      "factor_like": factor_like,
                      "nonnumeric": len(observed) - numeric}
    return stats


def survey(raw, fingerprints):
    catalog = {}
    for name in fingerprints:
        path = raw / name
        ext = path.suffix.lower()
        if ext in SQL_EXT:
            tables = sqlite_tables(path)
        elif ext in {".csv", ".tsv"}:
            tables = [(None, *text_table(path))]
        else:
            continue
        for relation, columns, rows in tables:
            catalog[name, relation] = (columns, rows, characterize(columns, rows))
    demand(catalog, "No CSV, TSV or ordinary SQLite table was found")
    return catalog


def is_date_axis(plot, table, codes):
    x = plot["horizontal"]
    if codes == MISSING:
        return table[2][x]["role"] == "date"
    # A numeric sentinel can mask a date column during the initial inventory.
    values = {row[x] for _, row in table[1] if not missing(row[x], codes)}
    return all(decimal_value(v) is None for v in values) and any(date_number(v) is not None for v in values)


def observations(plot, table):
    columns, rows, stats = table
    x, y, hue, mode = (plot[k] for k in ("horizontal", "vertical", "split", "mode"))
    wide, val, codes = plot.get("y_cols"), plot.get("value"), missing_codes(plot)
    categorical = mode in {"bar", "strip", "count", "box", "violin", "stacked"}
    if wide:
        demand(len({x, y, hue}) == 3 and not val, "Choose distinct x, series_name and value_name")
    channels = [x, *wide] if wide else [v for v in (x, y, hue, val) if v is not None]
    demand(set(channels) <= set(columns), "Column selection is absent from the chosen table")
    demand(len(set(channels)) == len(channels), "Each channel requires a distinct column")
    date_axis = mode in {"trend", "scatter"} and is_date_axis(plot, table, codes)
    numeric_x = not categorical and mode != "heatmap"
    measures = [val] if mode == "heatmap" else wide or [y]
    for key in measures + ([x] if numeric_x and not date_axis else []):
        if wide and key in wide:
            # Treatment names are measured columns in wide data. Keep identifier safeguards.
            demand(not stats[key]["leading_zero"] and not re.search(r"(?:^|[_\W])(?:id|code)(?:$|[_\W])", key, re.I),
                   f"{key} is a code or identifier, not a measurement")
            continue
        if key is not None:
            demand(not stats[key]["coded"], f"{key} is a code or identifier, not a measurement")
            demand(stats[key]["measured"], "No finite observations in " + key)
    included, excluded, pairs = [], [], {}
    for ordinal, row in rows:
        for source in wide or [None]:
            # Keep the source column and row identity even for rejected wide-table cells.
            target = source or (val if mode == "heatmap" else y)
            record = {"record": ordinal}
            if source:
                record["source_column"] = source
            bad = {}
            xv = (date_number(row[x]) if date_axis else decimal_value(row[x])) if numeric_x else row[x]
            for col in ([x, source] if source else channels):
                token = row[col]
                if missing(token, codes):
                    bad[col] = {"kind": "missing", "token": token}
                elif (col == x and xv is None) or (col == target and decimal_value(token) is None):
                    bad[col] = {"kind": "invalid_number", "token": token}
            if x not in bad:
                record["x"] = xv.strip() if mode == "heatmap" else xv
            group = source or (row[hue] if hue else "All")
            if mode == "heatmap":
                if y not in bad:
                    record["band"] = row[y].strip()
            elif categorical and mode != "stacked":
                if x not in bad and (source or hue not in bad):
                    label = row[x] if not hue else row[x] + " / " + group
                    pair = row[x], group
                    demand(pairs.setdefault(label, pair) == pair, "Ambiguous combined category labels")
                    record["band"] = label
            elif source or hue not in bad:
                record["band"] = group
            if bad:
                if target in bad and "x" in record and "band" in record:
                    record["state"] = "sampled_missing"
                excluded.append(dict(record, causes=bad))
                continue
            value = decimal_value(row[target]) if target else None
            if mode == "heatmap":
                record.update(y=record["band"], z=value)
            else:
                record["y"] = value
            included.append(record)
    demand(included, "No complete observations")
    return included, excluded


def ambiguous(tables):
    return len(tables) > 1 or any(sum(s["role"] == "numeric" and s["measured"] > 0
                                      for s in stats.values()) > 1 for _, _, stats in tables.values())


def draft(catalog, required):
    choices = [(key, tbl) for key, tbl in catalog.items() if tbl[1] and
               any(s["missing"] < len(tbl[1]) for s in tbl[2].values())]
    demand(choices, "The available tables contain no observations")
    (name, relation), table = choices[0]
    headers, rows, stats = table
    measured = [k for k in headers if stats[k]["measured"] and not stats[k].get("factor_like", stats[k]["coded"])]
    factors = [k for k in headers if k not in measured and stats[k]["role"] != "date" and 0 < stats[k]["distinct"] <= len(COLORS)]
    factors.sort(key=lambda k: (not stats[k].get("factor_like", stats[k]["coded"]), stats[k]["distinct"]))
    if factors and measured:
        mode, x, y = "strip", factors[0], measured[0]
    elif len(measured) >= 2:
        mode, x, y = "scatter", measured[0], measured[1]
    elif measured:
        mode, x, y = "ecdf", measured[0], None
    else:
        mode, x, y = "count", (factors or [k for k in headers if stats[k]["distinct"]])[0], None
    plot = {"feed": {"file": name, "relation": relation}, "mode": mode,
            "horizontal": x, "vertical": y, "split": None, "whiskers": "none", "origin": 0,
            "palette": "Okabe-Ito", "dpi": 320, "stem": "crop", "xlabel": x,
            "ylabel": y or ("Observations" if mode == "count" else "Cumulative fraction"),
            "headline": f"{y} by {x}" if y else f"Distribution of {x}"}
    names = {}
    for kind, ending in SUFFIXES.items():
        matches = [p for p in required if p.lower().endswith(ending)]
        if kind == "caption" and not matches:
            matches = [p for p in required if p.lower().endswith((".txt", ".md"))]
        if len(matches) == 1:
            names[kind] = matches[0]
    if names:
        plot["names"] = names
    plot["N"] = len(observations(plot, table)[0])
    return {"plots": [plot], "responses": {}}


def uncertainty(values, whiskers, group="All"):
    if whiskers == "none":
        return None
    demand(len(values) > 1, f'{group} has n={len(values)}. {whiskers} needs at least two observations '
           'per displayed estimate. Use whiskers="none" or a strip plot.')
    sd = statistics.stdev(values)
    if whiskers == "SD":
        return sd
    se = sd / math.sqrt(len(values))
    if whiskers == "SE":
        return se
    try:
        from scipy.stats import t
    except (ImportError, OSError):
        return se * proof.t975(len(values) - 1)
    return se * float(t.ppf(0.975, len(values) - 1))


def _quantile(sorted_vals, q):
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo]))


def _box_summary(values):
    sv = sorted(float(v) for v in values)
    q1, med, q3 = _quantile(sv, 0.25), _quantile(sv, 0.5), _quantile(sv, 0.75)
    iqr = q3 - q1
    lo_fence, hi_fence = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inliers = [v for v in sv if lo_fence <= v <= hi_fence] or sv
    fliers = [v for v in sv if v < lo_fence or v > hi_fence]
    return {"min": sv[0], "q1": q1, "median": med, "q3": q3, "max": sv[-1],
            "mean": statistics.fmean(sv), "whislo": inliers[0], "whishi": inliers[-1],
            "fliers": fliers, "n": len(sv)}


def _ols(xs, ys):
    n = len(xs)
    if n < 2:
        return None
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    sxx = math.fsum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    sxy = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = math.fsum((y - my) ** 2 for y in ys)
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = 1.0 if syy == 0 else (sxy * sxy) / (sxx * syy)
    return {"slope": slope, "intercept": intercept, "r2": r2,
            "x_min": min(xs), "x_max": max(xs), "n": n}


def _hist_edges(xs, requested_bins):
    x_min, x_max = min(xs), max(xs)
    if x_min == x_max:
        return [x_min - 0.5, x_max + 0.5]
    if isinstance(requested_bins, int):
        nbins = requested_bins
    else:
        nbins = max(5, min(15, int(math.ceil(math.log2(len(xs)) + 1))))
    step = (x_max - x_min) / nbins
    return [x_min + k * step for k in range(nbins + 1)]


def _ordered_axis(values):
    unique = list(dict.fromkeys(values))
    parsed = [decimal_value(v) for v in unique]
    if unique and all(p is not None for p in parsed):
        return [u for _, u in sorted(zip(parsed, unique), key=lambda pair: pair[0])]
    return unique


def _normalize_annotations(raw):
    if not raw:
        return []
    out = []
    if isinstance(raw, dict):
        for group, label in raw.items():
            if label is not None and str(label).strip():
                out.append({"kind": "group", "group": str(group), "label": str(label).strip()})
        return out
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            label = item.get("label", item.get("text", item.get("significance", item.get("p"))))
            if label is None or not str(label).strip():
                continue
            label = str(label).strip()
            groups = item.get("groups") or item.get("pair")
            if isinstance(groups, list) and len(groups) == 2:
                out.append({"kind": "pair", "a": str(groups[0]), "b": str(groups[1]), "label": label})
            elif "a" in item and "b" in item:
                out.append({"kind": "pair", "a": str(item["a"]), "b": str(item["b"]), "label": label})
            elif "from" in item and "to" in item:
                out.append({"kind": "pair", "a": str(item["from"]), "b": str(item["to"]), "label": label})
            elif any(k in item for k in ("group", "band", "category")):
                grp = item.get("group", item.get("band", item.get("category")))
                out.append({"kind": "group", "group": str(grp), "label": label})
            elif "x" in item and "y" in item:
                out.append({"kind": "xy", "x": float(item["x"]), "y": float(item["y"]), "label": label})
    return out


def derive(plot, table, fingerprint):
    rows, excluded = observations(plot, table)
    mode = plot["mode"]
    measure = "z" if mode == "heatmap" else "x" if mode in {"hist", "ecdf"} else "y"
    policy = plot.get("gap_policy", "break_missing")
    valid, rejected = defaultdict(list), defaultdict(list)
    for r in rows:
        valid[r["band"]].append(r)
    for r in excluded:
        if "band" in r:
            rejected[r["band"]].append(r)
    evidence = summarize(plot, rows, valid)
    evidence.update(feed=plot["feed"], source_sha256=fingerprint, mode=mode, N=len(rows),
                    whiskers=plot["whiskers"], included=rows, excluded=excluded)
    grid = {r["x"] for r in rows} | {r["x"] for r in excluded if r.get("state") == "sampled_missing"}

    def totals(kept, removed):
        reasons = Counter(c["kind"] for r in removed for c in r["causes"].values())
        return dict(raw_records=len(kept) + len(removed), measured_zero_count=sum(r[measure] == 0 for r in kept),
                    excluded_summary=dict(reasons))

    evidence.update(totals(rows, excluded), raw_rows=len(table[1]), missing_tokens=sorted(missing_codes(plot)),
                    gap_policy=policy)
    if mode in {"trend", "scatter"} and is_date_axis(plot, table, set(evidence["missing_tokens"])):
        evidence["date_ticks"] = [[x, date_label(x)] for x in sorted(grid)]
    for band in evidence["bands"]:
        label = band["label"]
        band.update(totals(valid[label], rejected[label]), gaps=[], absent=[])
        if mode == "trend":
            measured = {r["x"] for r in valid[label]}
            sampled = {r["x"] for r in rejected[label] if r.get("state") == "sampled_missing"}
            band["absent"] = sorted(grid - measured - sampled)
            if policy != "connect":
                band["gaps"] = [{"x": x, "reason": "sampled_missing" if x in sampled else "absent"}
                                for x in sorted(grid - measured) if x in sampled or policy == "break_shared_x"]
    return evidence


def summarize(plot, rows, buckets):
    n, mode = len(rows), plot["mode"]
    demand(n == plot["N"], f"Declared N={plot['N']} but {n} complete records were found")
    extra_meta = {}
    if mode == "heatmap":
        x_cats = _ordered_axis([r["x"] for r in rows])
        y_cats = _ordered_axis([r["y"] for r in rows])
        demand(len(x_cats) <= 30 and len(y_cats) <= 30, "Heatmap dimensions exceed 30 categories per axis")
        val_col = plot.get("value")
        agg = plot.get("agg", "mean" if val_col else "count")
        cells = defaultdict(list)
        for r in rows:
            cells[(r["x"], r["y"])].append(r["z"])
        bands, all_vals = [], []
        for yi, yc in enumerate(y_cats):
            glyphs = []
            row_n = 0
            for xi, xc in enumerate(x_cats):
                vals = cells.get((xc, yc), [])
                if not vals:
                    continue
                row_n += len(vals)
                if val_col is None or agg == "count":
                    cval = float(len(vals))
                elif agg == "sum":
                    cval = float(math.fsum(vals))
                else:
                    cval = float(statistics.fmean(vals))
                all_vals.append(cval)
                glyphs.append([xi, yi, cval, len(vals)])
            bands.append({"label": yc, "n": row_n, "color": COLORS[yi % len(COLORS)],
                          "redundancy": "cell", "glyphs": glyphs})
        extra_meta = {"x_categories": x_cats, "y_categories": y_cats, "value_column": val_col,
                      "agg": agg, "vmin": min(all_vals), "vmax": max(all_vals)}
        return {"glyph_order": ["x_index", "y_index", "value", "n"], "bands": bands, **extra_meta}

    if mode == "stacked":
        x_cats = list(dict.fromkeys(r["x"] for r in rows))
        seg_cats = list(dict.fromkeys(r["band"] for r in rows))
        demand(max(len(seg_cats), len(x_cats)) <= 16, "More than 16 categories. Facet by treatment or split into separate panels")
        agg = plot.get("agg", "sum" if plot["vertical"] else "count")
        cells = defaultdict(list)
        for r in rows:
            cells[(r["x"], r["band"])].append(r["y"])
        bottoms = [0.0] * len(x_cats)
        bands = []
        for i, seg in enumerate(seg_cats):
            glyphs = []
            seg_n = 0
            for xi, xc in enumerate(x_cats):
                vals = cells.get((xc, seg), [])
                seg_n += len(vals)
                if not vals:
                    height = 0.0
                elif plot["vertical"] is None or agg == "count":
                    height = float(len(vals))
                elif agg == "mean":
                    height = float(statistics.fmean(vals))
                else:
                    height = float(math.fsum(vals))
                demand(height >= 0, "Stacked bar values must be non-negative from a zero baseline")
                glyphs.append([xi, height, bottoms[xi], len(vals)])
                bottoms[xi] += height
            bands.append({"label": seg, "n": seg_n, "color": COLORS[i],
                          "redundancy": HATCHES[i], "glyphs": glyphs})
        extra_meta = {"categories": x_cats, "agg": agg}
        ann = _normalize_annotations(plot.get("annotations"))
        if ann:
            extra_meta["annotations"] = ann
        return {"glyph_order": ["x", "y", "bottom", "n"], "bands": bands, **extra_meta}

    limit = 16 if mode in {"strip", "bar", "count", "box", "violin"} else 8
    demand(len(buckets) <= limit, f"More than {limit} groups. Facet by treatment or split into separate panels")
    if mode == "strip":
        ordinates = [item["y"] for item in rows]
        close = (max(ordinates) - min(ordinates)) * .045
    bin_edges = _hist_edges([item["x"] for item in rows], plot.get("bins")) if mode == "hist" else None
    if bin_edges is not None:
        extra_meta["bin_edges"] = bin_edges
    bands = []
    for i, (label, observations_here) in enumerate(buckets.items()):
        values = [point["y"] for point in observations_here]
        glyphs = []
        band_extra = {}
        if mode == "count":
            glyphs.append([i, len(values), None, len(values)])
        elif mode == "bar":
            glyphs.append([i, statistics.fmean(values), uncertainty(values, plot["whiskers"], label), len(values)])
        elif mode == "box":
            summary = _box_summary(values)
            glyphs.append([i, summary["median"], summary["q3"] - summary["q1"], len(values)])
            band_extra["summary"] = summary
        elif mode == "violin":
            summary = _box_summary(values)
            glyphs.append([i, summary["median"], summary["q3"] - summary["q1"], len(values)])
            band_extra["summary"] = summary
            band_extra["values"] = sorted(float(v) for v in values)
        elif mode == "hist":
            nbins = len(bin_edges) - 1
            counts = [0] * nbins
            for item in observations_here:
                xv = item["x"]
                idx = nbins - 1
                for k in range(nbins):
                    if xv < bin_edges[k + 1] or k == nbins - 1:
                        idx = k
                        break
                counts[idx] += 1
            for k, count in enumerate(counts):
                center = 0.5 * (bin_edges[k] + bin_edges[k + 1])
                width = bin_edges[k + 1] - bin_edges[k]
                glyphs.append([center, count, width, count])
        elif mode == "strip":
            clusters = []
            for value in sorted(values):
                if not clusters or value - clusters[-1][-1] > close:
                    clusters.append([])
                clusters[-1].append(value)
            for cluster in clusters:
                step = min(.028 * len(buckets), .64 / max(1, len(cluster) - 1))
                slots = sorted(range(len(cluster)), key=lambda k: abs(2*k - len(cluster) + 1))
                for slot, y in zip(slots, cluster):
                    x = i + step * (slot - (len(cluster) - 1) / 2)
                    glyphs.append([x, y, None, 1])
        elif mode == "trend":
            grouped = defaultdict(list)
            for record in observations_here:
                grouped[record["x"]].append(record["y"])
            for x, series in sorted(grouped.items()):
                glyphs.append([x, statistics.fmean(series), uncertainty(series, plot["whiskers"], f"{label} at x={x}"), len(series)])
            demand(len(grouped) >= 2, f"Trend {label} needs at least two different ordered coordinates")
        elif mode == "scatter":
            glyphs = [[p["x"], p["y"], None, 1] for p in observations_here]
            if plot.get("fit") == "ols":
                reg = _ols([p["x"] for p in observations_here], [p["y"] for p in observations_here])
                if reg is not None:
                    band_extra["regression"] = reg
        elif mode == "ecdf":
            counts = Counter(p["x"] for p in observations_here)
            cumulative = 0
            for x, count in sorted(counts.items()):
                cumulative += count
                glyphs.append([x, cumulative / len(observations_here), None, count])
        symbol = HATCHES[i] if mode in ("bar", "count", "box", "violin", "hist") else MARKS[i]
        bands.append({"label": label, "n": len(observations_here), "color": COLORS[i],
                      "redundancy": symbol, "glyphs": glyphs, **band_extra})
    ann = _normalize_annotations(plot.get("annotations"))
    if ann:
        extra_meta["annotations"] = ann
    return {"glyph_order": ["x", "y", "half_width", "n"], "bands": bands, **extra_meta}


def describe(plot, evidence):
    mode = plot["mode"]
    summary = {
        "strip": "Each marker represents one record. Horizontal offsets separate records within a class.",
        "count": "Bar height counts records in each class. Bars start at zero.",
        "bar": "Bars show arithmetic means from a zero baseline.",
        "trend": "Markers show arithmetic means at the observed coordinates. Lines connect adjacent measurements.",
        "scatter": "Each marker shows a complete pair of measurements.",
        "ecdf": "Each step gives the fraction of observations at or below its horizontal coordinate.",
        "box": "Boxes span the interquartile range (Q1–Q3) with median bars and 1.5×IQR whiskers.",
        "violin": "Violins show kernel density distributions with embedded medians and extrema.",
        "hist": f"Histogram bars start at zero across {max(1, len(evidence.get('bin_edges', [])) - 1)} equal-width bins.",
        "heatmap": (f"Heatmap cells summarize {evidence.get('value_column') or 'record counts'} "
                    f"({evidence.get('agg', 'mean')}) across {len(evidence.get('x_categories', []))}×"
                    f"{len(evidence.get('y_categories', []))} categories."),
        "stacked": f"Stacked bars accumulate non-negative segments ({evidence.get('agg', 'sum')}) from a zero baseline.",
    }[mode]
    if mode in ("bar", "trend"):
        summary += " " + {"SD": "Whiskers span one sample standard deviation (SD) on either side.",
                          "SE": "Whiskers span one standard error (SE) on either side.",
                          "CI95": "Whiskers show two-sided 95% Student t intervals for the means (CI95).",
                          "none": "No uncertainty intervals are shown."}[plot["whiskers"]]
    if mode == "scatter" and plot.get("fit") == "ols":
        fits = [f"{b['label']} R² = {b['regression']['r2']:.3f}" for b in evidence["bands"] if b.get("regression")]
        if fits:
            summary += " OLS fit: " + ", ".join(fits) + "."
    labels = ", ".join(f"{b['label']} (n = {b['n']})" for b in evidence["bands"])
    src = plot["feed"]["file"]
    if plot["feed"]["relation"] is not None:
        src += " / " + plot["feed"]["relation"]
    chinese = {
        "strip": "每个点对应一条记录，横向错开仅用于避免重叠。",
        "count": "柱高表示记录数，柱形从零开始。",
        "bar": "柱高为算术均值，柱形从零开始。",
        "trend": "同一坐标的点为算术均值，按坐标顺序连线。",
        "scatter": "每个点表示一对完整测量值。",
        "ecdf": "阶梯表示不超过横轴取值的累计比例。",
        "box": "箱体表示四分位距（Q1–Q3），中线为中位数，须线为 1.5 倍四分位距范围。",
        "violin": "小提琴图展示分布密度、中位数及极值。",
        "hist": "直方图柱形从零开始，统计等宽区间频数。",
        "heatmap": "热图以矢量色块与数值标注展示二维矩阵汇总值。",
        "stacked": "堆叠柱状图从零基线累加各分组非负分量。",
    }[mode]
    interval = {"none": "无误差棒。", "SD": "误差棒为均值上下一个样本标准差。",
                "SE": "误差棒为均值上下一个标准误。",
                "CI95": "误差棒为均值的双侧 95% Student t 置信区间。"}[plot["whiskers"]]
    raw, zeros = evidence["raw_rows"], evidence["measured_zero_count"]
    reasons = evidence["excluded_summary"]
    missing_n, invalid_n = reasons.get("missing", 0), reasons.get("invalid_number", 0)
    gaps = sum(len(b["gaps"]) for b in evidence["bands"])
    en = f"Measured zeros retained = {zeros}. " if zeros else ""
    zh = f"保留实测零值 {zeros} 个。" if zeros else ""
    if gaps:
        en += f"Line breaks at {gaps} missing coordinates. "
        zh += f"按缺测规则在 {gaps} 个横轴位置断线。"
    if evidence.get("annotations"):
        en += "Check the supplied annotations against the original statistical tests. "
        zh += "外部标注须与原始统计检验核对。"
    en += "Group mean differences alone do not establish statistical significance."
    zh += "组间均值差异本身不代表统计学显著性。"
    return (f"{plot['headline']}. {plot['ylabel']} by {plot['xlabel']}. {summary}\n"
            f"raw_rows = {raw}. N = {evidence['N']} complete records. {labels}. "
            f"Excluded {len(evidence['excluded'])} incomplete or invalid records. "
            f"Reasons (cells): missing markers = {missing_n}, invalid numbers = {invalid_n}. "
            f"Source file {src}. {en}\n\n"
            f"{plot['headline']}。横轴为 {plot['xlabel']}，纵轴为 {plot['ylabel']}。{chinese}{interval}\n"
            f"原始行数 {raw}，有效记录 N = {evidence['N']}，分组为 {labels}。排除 {len(evidence['excluded'])} 条不完整或无效记录。"
            f"按单元格计，缺失标记 {missing_n} 个，非法数值 {invalid_n} 个。数据来自 {src}。{zh}\n").encode("utf-8")


def tone(color):
    rgb = [int(color[i:i+2], 16) for i in (1, 3, 5)]
    return round(sum(c * w for c, w in zip(rgb, (.299, .587, .114))), 1)


def bar_ink(color):
    return "#FFFFFF" if tone(color) < 110 else EDGE


def _heatmap_color(value, vmin, vmax):
    """Luminance-monotonic colorblind-safe ramp for vector heatmap cells."""
    stops = ((13, 59, 102), (58, 134, 200), (144, 208, 232), (244, 236, 153))
    t = 0.5 if vmax <= vmin else max(0.0, min(1.0, (value - vmin) / (vmax - vmin)))
    pos = t * (len(stops) - 1)
    idx = min(len(stops) - 2, int(pos))
    frac = pos - idx
    rgb = tuple(round(stops[idx][c] + frac * (stops[idx + 1][c] - stops[idx][c])) for c in range(3))
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _fmt_cell(val):
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.3g}"


def _draw_annotations(ax, plot, evidence, group_tops):
    ann = evidence.get("annotations") or []
    if not ann:
        return
    ylo, yhi = ax.get_ylim()
    span = max(1e-6, yhi - ylo)
    mode = plot["mode"]
    if mode == "stacked":
        cat_idx = {c: i for i, c in enumerate(evidence.get("categories", []))}
    else:
        cat_idx = {b["label"]: i for i, b in enumerate(evidence["bands"])}
    max_y = yhi
    pair_level = 0
    for idx, item in enumerate(ann):
        if item["kind"] == "group":
            pos = cat_idx.get(item["group"])
            if pos is None:
                continue
            y = group_tops.get(pos, yhi * 0.9) + span * 0.04
            t = ax.text(pos, y, item["label"], ha="center", va="bottom", fontsize=9.5,
                        fontweight="bold", color=EDGE, zorder=6)
            t.set_gid(f"grain-annot-{idx}")
            max_y = max(max_y, y + span * 0.12)
        elif item["kind"] == "pair":
            ia, ib = cat_idx.get(item["a"]), cat_idx.get(item["b"])
            if ia is None or ib is None:
                continue
            x0, x1 = min(ia, ib), max(ia, ib)
            base = max(group_tops.get(k, yhi * 0.85) for k in range(x0, x1 + 1))
            y = base + span * (0.07 + 0.12 * pair_level)
            h = span * 0.03
            line, = ax.plot([x0, x0, x1, x1], [y, y + h, y + h, y], color=EDGE, linewidth=1.1, zorder=6)
            line.set_gid(f"grain-annot-bar-{idx}")
            t = ax.text((x0 + x1) / 2, y + h + span * 0.015, item["label"], ha="center", va="bottom",
                        fontsize=9, fontweight="bold", color=EDGE, zorder=6)
            t.set_gid(f"grain-annot-{idx}")
            pair_level += 1
            max_y = max(max_y, y + h + span * 0.13)
        elif item["kind"] == "xy":
            t = ax.text(item["x"], item["y"], item["label"], ha="center", va="bottom",
                        fontsize=9.5, fontweight="bold", color=EDGE, zorder=6)
            t.set_gid(f"grain-annot-{idx}")
            max_y = max(max_y, item["y"] + span * 0.10)
    if max_y > yhi:
        ax.set_ylim(ylo, max_y)


def render(plot, evidence, work, notices=None):
    cache = beneath(work, "font-cache")
    cache.mkdir(exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(cache)
    try:
        import matplotlib as mpl
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.patches import Rectangle
        from matplotlib import font_manager
    except (ImportError, OSError):
        return proof.draft_svg(plot, evidence), None, None
    cfg = {"path.simplify": False, "pdf.fonttype": 42, "svg.fonttype": "none", "svg.hashsalt": "plotgrain-1", "text.usetex": False,
           "font.family": ["DejaVu Sans"], "font.size": 10.5,
           "axes.labelcolor": EDGE, "axes.edgecolor": EDGE, "text.color": EDGE,
           "xtick.color": EDGE, "ytick.color": EDGE, "hatch.linewidth": 0.9,
           "axes.spines.right": False, "axes.spines.top": False, "axes.unicode_minus": True}
    if "text.parse_math" in mpl.rcParams:
        cfg["text.parse_math"] = False
    faces = {f.name for f in font_manager.fontManager.ttflist}
    families = [face for face in CJK_FACES if face in faces]
    labels = [plot[k] for k in ("headline", "xlabel", "ylabel", "split", "value") if plot.get(k)]
    labels.extend(b["label"] for b in evidence["bands"])
    for key in ("categories", "x_categories", "y_categories"):
        labels.extend(evidence.get(key, ()))
    labels.extend(v["label"] for v in evidence.get("annotations", ()))
    cjk = any(re.search(r"[\u3400-\u9fff\uf900-\ufaff]", t) for t in labels)
    if cjk:
        cfg["font.family"].extend(families)
    with mpl.rc_context(cfg), warnings.catch_warnings(record=True) as caught:
        warnings.filterwarnings("once" if cjk else "error", message=r"Glyph .* missing from .*")
        fig = Figure(figsize=(7.5, 4.8), dpi=100, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        bands, mode = evidence["bands"], plot["mode"]
        ax.set_axisbelow(True)
        if mode != "heatmap":
            ax.yaxis.grid(True, color="#D9E2E7", linewidth=0.65)
        ax.tick_params(length=3.5, pad=5, width=0.8)
        title = ax.set_title(plot["headline"], loc="left", fontweight="bold", fontsize=14, pad=18)
        sample = ax.set_title(f"N = {evidence['N']}", loc="right", fontsize=10, pad=18)
        ax.set_xlabel(plot["xlabel"], labelpad=10)
        ax.set_ylabel(plot["ylabel"], labelpad=11)
        all_bounds = [0.0]
        group_tops = {}
        if mode == "heatmap":
            x_cats = evidence["x_categories"]
            y_cats = evidence["y_categories"]
            vmin, vmax = evidence["vmin"], evidence["vmax"]
            cell_font = 9.0 if max(len(x_cats), len(y_cats)) <= 8 else 7.5
            first_rect = None
            for b in bands:
                for xi, yi, val, _ in b["glyphs"]:
                    fill = _heatmap_color(val, vmin, vmax)
                    rect = Rectangle((xi - 0.5, yi - 0.5), 1.0, 1.0, facecolor=fill,
                                     edgecolor="#FFFFFF", linewidth=1.2)
                    if first_rect is None:
                        rect.set_gid("grain-heatmap")
                        first_rect = rect
                    ax.add_patch(rect)
                    ink = "#FFFFFF" if tone(fill) < 135 else EDGE
                    ax.text(xi, yi, _fmt_cell(val), ha="center", va="center",
                            color=ink, fontsize=cell_font, fontweight="bold")
            ax.set_xlim(-0.5, len(x_cats) - 0.5)
            ax.set_ylim(-0.5, len(y_cats) - 0.5)
            ax.set_xticks(range(len(x_cats)))
            rotate = max(map(len, x_cats)) > 10 or sum(map(len, x_cats)) > 52
            ax.set_xticklabels(x_cats, rotation=32 if rotate else 0, ha="right" if rotate else "center")
            ax.set_yticks(range(len(y_cats)))
            ax.set_yticklabels(y_cats)
            ax.spines["top"].set_visible(True)
            ax.spines["right"].set_visible(True)
            fig.tight_layout(rect=[0.0, 0.0, 0.84, 1.0], pad=1.65)
            pos = ax.get_position()
            # Vector legend ramp beside the heatmap (zero raster <image> elements).
            cax = fig.add_axes([0.86, pos.y0, 0.028, pos.height])
            nsteps = 24
            for k in range(nsteps):
                v = vmin + (vmax - vmin) * (k + 0.5) / nsteps
                cax.add_patch(Rectangle((0, k / nsteps), 1.0, 1.0 / nsteps + 0.005,
                                        facecolor=_heatmap_color(v, vmin, vmax), edgecolor="none"))
            cax.set_xlim(0, 1)
            cax.set_ylim(0, 1)
            cax.set_xticks([])
            cax.yaxis.tick_right()
            cax.set_yticks([0.0, 0.5, 1.0])
            cax.set_yticklabels([_fmt_cell(vmin), _fmt_cell(0.5 * (vmin + vmax)), _fmt_cell(vmax)], fontsize=8.5)
            cax.set_title(evidence.get("value_column") or "Count", fontsize=8.5, pad=6)
        else:
            for i, b in enumerate(bands):
                marks = proof.trend_points(b) if mode == "trend" else b["glyphs"]
                xs, ys, errs, _ = zip(*marks)
                color = b["color"]
                if mode in {"bar", "count"}:
                    artist = ax.bar(xs, ys, width=0.60, bottom=0, color=color, edgecolor=bar_ink(color),
                                    linewidth=1, hatch=b["redundancy"])[0]
                    artist.set_gid("grain-band-" + str(i))
                    top_val = ys[0] + (errs[0] or 0)
                    all_bounds.extend([ys[0] - (errs[0] or 0), top_val])
                    group_tops[i] = max(group_tops.get(i, top_val), top_val)
                elif mode == "stacked":
                    bars = ax.bar(xs, ys, width=0.60, bottom=errs, color=color, edgecolor=bar_ink(color),
                                  linewidth=1, hatch=b["redundancy"], label=b["label"])
                    best = max(range(len(ys)), key=lambda k: ys[k])
                    for j, bar in enumerate(bars):
                        bar.set_gid(f"grain-band-{i}" if j == best else f"grain-bar-{i}-{j}")
                    for xi, h, bot in zip(xs, ys, errs):
                        top_val = bot + h
                        all_bounds.append(top_val)
                        group_tops[int(xi)] = max(group_tops.get(int(xi), 0.0), top_val)
                elif mode == "hist":
                    nb = len(bands)
                    sub_xs, sub_ws = [], []
                    for cx, w in zip(xs, errs):
                        if nb == 1:
                            sub_xs.append(cx)
                            sub_ws.append(w * 0.94)
                        else:
                            sw = (w * 0.88) / nb
                            sub_xs.append(cx - 0.5 * w * 0.88 + sw * (i + 0.5))
                            sub_ws.append(sw)
                    bars = ax.bar(sub_xs, ys, width=sub_ws, bottom=0, color=color, edgecolor=bar_ink(color),
                                  linewidth=1, hatch=b["redundancy"], label=b["label"])
                    best = max(range(len(ys)), key=lambda k: ys[k])
                    for j, bar in enumerate(bars):
                        bar.set_gid(f"grain-band-{i}" if j == best else f"grain-bar-{i}-{j}")
                    all_bounds.extend(ys)
                elif mode == "box":
                    s = b["summary"]
                    stats_item = {"med": s["median"], "q1": s["q1"], "q3": s["q3"],
                                  "whislo": s["whislo"], "whishi": s["whishi"], "fliers": s["fliers"]}
                    bp = ax.bxp([stats_item], positions=[i], widths=0.55, patch_artist=True,
                                boxprops=dict(facecolor=color, edgecolor=bar_ink(color), linewidth=1.1,
                                              hatch=b["redundancy"]),
                                medianprops=dict(color=bar_ink(color), linewidth=1.8),
                                whiskerprops=dict(color=EDGE, linewidth=1.3),
                                capprops=dict(color=EDGE, linewidth=1.3),
                                flierprops=dict(marker="o", markerfacecolor=color, markeredgecolor=EDGE, markersize=5))
                    bp["boxes"][0].set_gid("grain-band-" + str(i))
                    group_tops[i] = max(s["max"], s["whishi"])
                elif mode == "violin":
                    s = b["summary"]
                    vals = b["values"]
                    if len(vals) >= 2 and min(vals) < max(vals):
                        vp = ax.violinplot([vals], positions=[i], widths=0.66, showmeans=False,
                                           showmedians=True, showextrema=True)
                        body = vp["bodies"][0]
                        body.set_facecolor(color)
                        body.set_edgecolor(bar_ink(color))
                        body.set_hatch(b["redundancy"])
                        body.set_alpha(0.95)
                        body.set_linewidth(1.0)
                        body.set_gid("grain-band-" + str(i))
                        for key in ("cmedians", "cbars", "cmins", "cmaxes"):
                            if key in vp:
                                vp[key].set_color(EDGE)
                                vp[key].set_linewidth(1.4)
                    else:
                        v0 = vals[0]
                        poly, = ax.fill([i - 0.25, i, i + 0.25, i], [v0, v0 + 0.05, v0, v0 - 0.05],
                                        facecolor=color, edgecolor=bar_ink(color), hatch=b["redundancy"], linewidth=1.0)
                        poly.set_gid("grain-band-" + str(i))
                    group_tops[i] = s["max"]
                else:
                    style = DASHES[i] if mode in ("trend", "ecdf") else "none"
                    if mode == "ecdf":
                        xs, ys = (xs[0], *xs), (0, *ys)
                    lbl = b["label"]
                    if mode == "scatter" and b.get("regression"):
                        lbl = f"{lbl} (R²={b['regression']['r2']:.2f})"
                    artist, = ax.plot(xs, ys, color=color, marker=b["redundancy"], markersize=7.5,
                                      markeredgewidth=1.1, markeredgecolor=EDGE, linestyle=style,
                                      linewidth=1.7, label=lbl, zorder=3,
                                      drawstyle="steps-post" if mode == "ecdf" else "default")
                    artist.set_gid("grain-band-" + str(i))
                    if mode == "strip":
                        group_tops[i] = max(ys)
                    if mode == "scatter" and b.get("regression"):
                        reg = b["regression"]
                        fx = [reg["x_min"], reg["x_max"]]
                        fy = [reg["slope"] * x0 + reg["intercept"] for x0 in fx]
                        fit_line, = ax.plot(fx, fy, color=color, linestyle=DASHES[i], linewidth=1.8, zorder=4)
                        fit_line.set_gid("grain-fit-" + str(i))
                errors = [(x, y, e) for x, y, e, _ in marks
                          if e is not None and all(map(math.isfinite, (x, y, e)))] if mode in {"bar", "trend"} else []
                if errors:
                    ex, ey, widths = zip(*errors)
                    bars = ax.errorbar(ex, ey, yerr=widths, fmt="none", capsize=5,
                                       ecolor=EDGE, elinewidth=1.4, capthick=1.4, zorder=5)
                    bars[2][0].set_gid("grain-error-" + str(i))
            if mode in ("count", "bar", "strip", "box", "violin", "stacked"):
                ticks = evidence["categories"] if mode == "stacked" else [b["label"] for b in bands]
                ax.set_xticks(range(len(ticks)))
                rotate = len(ticks) > 8 or max(map(len, ticks)) > 12 or sum(map(len, ticks)) > 62
                ax.set_xticklabels(ticks, rotation=(55 if len(ticks) > 8 else 32) if rotate else 0,
                                   fontsize=8.5 if len(ticks) > 8 else 10.5, ha="right" if rotate else "center")
                ax.set_xlim(-0.58, len(ticks) - 0.42)
                if mode == "stacked" and plot["split"]:
                    ax.legend(frameon=False, loc="upper left", bbox_to_anchor=(1.015, 1),
                              borderaxespad=0, title=plot["split"], fontsize=8 if len(bands) > 8 else 10.5)
            else:
                ax.margins(x=0.065, y=0.10)
                if mode == "trend":
                    # NaN ordinates do not extend Matplotlib's autoscaled domain at the endpoints.
                    for b in bands:
                        for gap in b["gaps"]:
                            ax.update_datalim([(gap["x"], 0)], updatey=False)
                    ax.autoscale_view()
                if evidence.get("date_ticks"):
                    ticks = evidence["date_ticks"]
                    spacing = (ticks[-1][0] - ticks[0][0]) / (4 if plot["split"] else 5)
                    selected = [ticks[0]]
                    for tick in ticks[1:-1]:
                        if tick[0] - selected[-1][0] >= spacing and ticks[-1][0] - tick[0] >= spacing:
                            selected.append(tick)
                    if len(ticks) > 1:
                        selected.append(ticks[-1])
                    ax.set_xticks([t[0] for t in selected])
                    ax.set_xticklabels([t[1].replace(" ", "\n") for t in selected], fontsize=8.5)
                if plot["split"] or (mode == "scatter" and any(b.get("regression") for b in bands)):
                    ax.legend(frameon=False, loc="upper left", bbox_to_anchor=(1.015, 1),
                              borderaxespad=0, title=plot["split"] or ("OLS fit" if mode == "scatter" else None))
            if mode in ("count", "bar", "hist", "stacked"):
                ax.axhline(0, color=EDGE, linewidth=1.1, gid="grain-origin")
                lo, hi = min(all_bounds), max(all_bounds)
                ax.set_ylim(lo * 1.14, hi * 1.14 if hi else (1 if lo == 0 else 0))
            elif mode == "ecdf":
                ax.set_ylim(-0.03, 1.05)
            _draw_annotations(ax, plot, evidence, group_tops)
            fig.tight_layout(pad=1.65)
        fig.canvas.draw()
        proof.tag_axes(ax)
        renderer = fig.canvas.get_renderer()
        demand(not title.get_window_extent(renderer).overlaps(sample.get_window_extent(renderer)),
               "Shorten the headline to leave room for the sample size")
        labels = [t.get_window_extent(renderer) for t in ax.get_xticklabels() if t.get_visible()]
        demand(not any(a.overlaps(b) for a, b in zip(labels, labels[1:])),
               "Horizontal labels overlap. Shorten labels or split this figure")
        framed = ax.get_tightbbox(renderer)
        demand(framed.xmin >= -1 and framed.ymin >= -1 and framed.xmax <= fig.bbox.width+1
               and framed.ymax <= fig.bbox.height+1, "Figure text exceeds the canvas")
        ylabels = [t.get_window_extent(renderer) for t in ax.get_yticklabels() if t.get_visible()]
        demand(not any(a.overlaps(b) for a, b in zip(ylabels, ylabels[1:])), "Vertical labels overlap")
        svg, png, pdf = io.BytesIO(), io.BytesIO(), io.BytesIO()
        fig.savefig(svg, format="svg", metadata={"Date": None, "Creator": "Plotgrain"})
        fig.savefig(png, format="png", dpi=max(301, plot["dpi"]), pil_kwargs={"compress_level": 2},
                    metadata={"Software": "Plotgrain"})
        fig.savefig(pdf, format="pdf", metadata={"CreationDate": None, "ModDate": None, "Creator": "Plotgrain"})
        fig.clear()
        if notices is not None and cjk and (not families or any("Glyph " in str(w.message) for w in caught)):
            notices.append({"code": "cjk_font_fallback", "plot": plot["stem"], "fonts": cfg["font.family"],
                            "message": "Incomplete CJK font coverage. SVG text retained. Check PNG/PDF glyphs "
                                       "and install Noto Sans CJK SC before publication."})
    return svg.getvalue(), png.getvalue(), pdf.getvalue()


def examine(plot, evidence, svg, png, notices):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Install Pillow for image verification") from exc
    with Image.open(io.BytesIO(png)) as image:
        demand(image.format == "PNG" and image.n_frames == 1, "Expected a static PNG")
        nominal = max(301, plot["dpi"])
        dpi = image.info.get("dpi", (0, 0))
        demand(min(dpi) >= 300 and all(abs(d - nominal) < .03 for d in dpi), "PNG resolution is incorrect")
        demand(all(abs(q * nominal - actual) <= 1 for q, actual in zip((7.5, 4.8), image.size)),
               "PNG physical dimensions changed")
        gray = image.convert("L")
        low, high = gray.getextrema()
        demand(high - low >= 40, "Blank or unreadable PNG")
        if high - low < 120:
            notices.append("Review the PNG grayscale contrast.")
        dimensions = list(image.size)
        ink_box = gray.point([255] * 245 + [0] * 11).getbbox()
        demand(ink_box, "Blank PNG")
        if min(ink_box[0], ink_box[1], image.width - ink_box[2], image.height - ink_box[3]) <= 1:
            notices.append("Inspect ink close to the outer PNG edge.")
    root = ET.fromstring(svg)
    proof.check_geometry(plot, evidence, root)
    ids = {node.get("id"): node for node in root.iter() if node.get("id")}
    ns = "{http://www.w3.org/2000/svg}"
    demand(root.tag == ns + "svg" and root.find(".//" + ns + "image") is None,
           "A vector plot with editable text is required")
    labels = {"".join(t.itertext()) for t in root.iter(ns + "text")}
    mode = plot["mode"]
    required = {plot["headline"], plot["xlabel"], plot["ylabel"], f"N = {evidence['N']}"}
    if mode == "heatmap":
        required.update(evidence.get("x_categories", []))
        required.update(evidence.get("y_categories", []))
    elif mode == "stacked":
        required.update(evidence.get("categories", []))
        if plot["split"]:
            required.update(b["label"] for b in evidence["bands"])
    elif plot["split"] or mode in {"strip", "bar", "count", "box", "violin"}:
        if mode == "scatter" and any(b.get("regression") for b in evidence["bands"]):
            pass
        else:
            required.update(b["label"] for b in evidence["bands"])
    for item in evidence.get("annotations", []):
        required.add(item["label"])
    demand(required <= labels, f"Missing editable labels: {sorted(required-labels)}")
    if mode == "heatmap":
        demand("grain-heatmap" in ids, "Missing vector heatmap layer")
        return {"dimensions": dimensions, "dpi": round(min(dpi), 3), "live_labels": len(labels),
                "gray_levels": [], "distinct_geometries": len(evidence.get("x_categories", [])) * len(evidence.get("y_categories", [])),
                "png_ink_bounds": list(ink_box)}
    hatched = mode in {"bar", "count", "box", "violin", "hist", "stacked"}
    origin_required = mode in {"bar", "count", "hist", "stacked"}
    demand(not origin_required or "grain-origin" in ids, "Missing zero line")
    shapes, pigment = set(), []
    for pos, band in enumerate(evidence["bands"]):
        name = "grain-band-" + str(pos)
        demand(name in ids, "Missing graphical layer " + name)
        group = ids[name]
        markup = ET.tostring(group, encoding="unicode").lower()
        expected = COLORS[pos]
        if hatched:
            pattern_id = re.search(r"fill:\s*url\(#([^)]+)\)", markup)
            demand(pattern_id and pattern_id.group(1) in ids, "Graphic has no independent hatch")
            mark = ids[pattern_id.group(1)]
            markup += ET.tostring(mark, encoding="unicode").lower()
            edge = bar_ink(expected)
            if abs(tone(expected) - tone(edge)) < 70:
                notices.append("Review the grayscale hatch contrast.")
            correct = expected.lower() in markup
        else:
            ref = next(group.iter(ns + "use"), None)
            demand(ref is not None, "Series has no marker")
            token = ref.get("{http://www.w3.org/1999/xlink}href", ref.get("href", ""))
            mark = ids.get(token.lstrip("#"))
            demand(mark is not None, "Marker is unresolved")
            markup += ET.tostring(mark, encoding="unicode").lower()
            edge = EDGE
            implicit = expected == "#000000" and "fill:" not in ref.get("style", "") and "fill" not in ref.attrib
            correct = expected.lower() in markup or implicit
        demand(correct and edge.lower() in markup,
               "Unexpected palette or missing high-contrast edge")
        geometry = tuple(p.get("d") for p in mark.iter(ns + "path") if p.get("d"))
        demand(geometry and geometry not in shapes, "Groups share the same grayscale encoding")
        shapes.add(geometry)
        pigment.append(tone(expected))
        demand(("grain-error-" + str(pos) in ids) == (plot["whiskers"] != "none"),
               "Error bars disagree with the declared type")
        if mode == "scatter" and band.get("regression"):
            demand("grain-fit-" + str(pos) in ids, "Missing OLS regression fit line")
    return {"dimensions": dimensions, "dpi": round(min(dpi), 3), "live_labels": len(labels),
            "gray_levels": pigment, "distinct_geometries": len(shapes), "png_ink_bounds": list(ink_box)}


def targets(plot):
    paths = {k: plot["stem"] + suffix for k, suffix in SUFFIXES.items()}
    paths.update({k: name for k, name in plot.get("names", {}).items() if k in SUFFIXES})
    for kind, path in paths.items():
        ending = (".txt", ".md") if kind == "caption" else (".json",) if kind == "points" else ("." + kind,)
        demand(path.lower().endswith(ending), "Mismatched extension for " + kind)
    return paths


def products(spec, tables, fingerprints, work, out, verify, notices, manifest=None):
    planned, paths = [], {"result.json"}
    for plot in spec["plots"]:
        feed = plot["feed"]
        key = feed["file"], feed["relation"]
        demand(key in tables, "Choose an inventoried file and exact SQLite relation")
        names = targets(plot)
        for dest in names.values():
            beneath(out, dest)
            demand(dest.casefold() not in paths, "Conflicting output names")
            paths.add(dest.casefold())
        points = derive(plot, tables[key], fingerprints[feed["file"]])
        planned.append((plot, names, points))
    files, record = {}, []
    for plot, names, points in planned:
        if plot["mode"] in {"bar", "strip", "count", "box", "violin", "stacked"} and max(
                len(points["bands"]), len(points.get("categories", []))) > 8:
            notices.append(f'{plot["stem"]}: more than eight categories. Check label spacing and grayscale readability.')
        parts = {"caption": describe(plot, points), "points": serialize(points)}
        if verify:
            # Recompute observations and captions, then inspect the actual released artwork.
            # Only the files in the print manifest belong to this edition, even after a rerun.
            for kind in ("svg", "png", "pdf", "caption", "points"):
                filename = names[kind]
                if kind in ("png", "pdf") and filename not in manifest:
                    continue
                path = beneath(out, filename)
                demand(path.is_file() and filename in manifest, "Missing " + filename, Incomplete)
                saved = path.read_bytes()
                if kind in parts:
                    demand(saved == parts[kind], "Data mismatch: " + filename, Incomplete)
                parts[kind] = saved
            demand(("png" in parts) == ("pdf" in parts), "Incomplete synchronized prints", Incomplete)
            png = parts.get("png")
        else:
            svg, png, pdf = render(plot, points, work, notices)
            parts["svg"] = svg
            if pdf is not None:
                parts.update(pdf=pdf, png=png)
        # The native receipt independently binds the print set to the full plot and raw data.
        binding = sha(serialize({"plot": plot, "products": {k: sha(v) for k, v in parts.items()}}))
        if png is not None:
            inspection = examine(plot, points, parts["svg"], parts["png"], notices)
            inspection["pdf"] = proof.check_pdf(parts["pdf"], notices)
        else:
            inspection = {"pdf": "unavailable", "png": "unavailable", "svg": "unverified draft"}
            ET.fromstring(parts["svg"])
        files.update({names[k]: data for k, data in parts.items()})
        record.append({"print_binding_sha256": binding, "source_sha256": points["source_sha256"], "N": points["N"], "omitted": len(points["excluded"]), "mode": plot["mode"],
                       "groups": {b["label"]: b["n"] for b in points["bands"]},
                       "whiskers": plot["whiskers"], "files": {k: names[k] for k in parts}, "checks": inspection})
    return files, record


def _open_contract(case):
    rules = case.get("output_contract")
    if delivery.permitted(case) is not None:
        return False
    if not isinstance(rules, dict) or not rules or rules == {"allowed_files": []}:
        return True
    for schema in delivery.result_schemas(rules):
        if schema.get("additionalProperties") is False:
            return False
    bindings, _ = delivery.contract_bindings(case)
    _, req_files = delivery.requirements(rules)
    extra_req = delivery.requirements({k: case[k] for k in ("required_files",) if k in case})[1]
    return not bindings and not req_files and not extra_req


def _build_report_md(case, spec, files, record):
    lines = [f"# Plotgrain Figure Report ({case['case_id']})", ""]
    for panel, row in zip(spec["plots"], record):
        lines.extend([
            f"## {panel['headline']}",
            f"- Mode: `{row['mode']}` | Complete N = {row['N']} (excluded: {row['omitted']})",
            f"- Channels: x=`{panel['horizontal']}`, y=`{panel.get('vertical')}`, split=`{panel.get('split')}`",
            f"- Source: `{panel['feed']['file']}` | Source SHA-256 {row['source_sha256']}",
            f"- Groups: " + ", ".join(f"{k} (n={v})" for k, v in row["groups"].items()),
            f"- Print files: " + ", ".join(sorted(row["files"].values())),
            "",
            files[row["files"]["caption"]].decode("utf-8").strip(),
            "",
        ])
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def _build_reproduce_py(spec, fingerprints):
    template = '''import sys; sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

SOURCES = __SOURCES__
PLAN = json.loads(__PLAN__)


def main():
    parser = argparse.ArgumentParser(description="Reproduce verified Plotgrain figures from locked sources.")
    parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
    parser.add_argument("--finalize-values", type=Path, help="Answers supplied separately after the original build")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    roots = (args.kit_home.resolve(), Path.cwd(), Path(__file__).resolve().parent)
    engine = next((p / "engine" / "plotgrain.py" for p in roots if (p / "engine" / "plotgrain.py").is_file()), None)
    if engine is None:
        parser.error("Supply --kit-home pointing to the Plotgrain package directory")
    raw = args.source.resolve()
    for rel, expected in SOURCES.items():
        path = raw / rel
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Source mismatch for {rel}")
    args.scratch, args.publish = args.scratch.resolve(), args.publish.resolve()
    for a, b in ((raw, args.scratch), (raw, args.publish), (args.scratch, args.publish)):
        if a.is_relative_to(b) or b.is_relative_to(a):
            parser.error("Choose disjoint source, scratch and publish directories")
    args.scratch.mkdir(parents=True, exist_ok=True)
    plan_path = args.scratch / "viz_spec.json"
    if plan_path.is_symlink():
        parser.error("Refusing to write a linked plan")
    plan_path.write_bytes((json.dumps(PLAN, ensure_ascii=False, indent=2) + "\\n").encode("utf-8"))
    subprocess.run(
        [sys.executable, "-B", str(engine), "run", "--source", str(raw),
         "--scratch", str(args.scratch), "--publish", str(args.publish), "--plan", str(plan_path),
         *(["--finalize-values", str(args.finalize_values.resolve())] if args.finalize_values else [])],
        check=True,
    )


if __name__ == "__main__":
    main()
'''
    return (template
            .replace("__SOURCES__", repr(dict(sorted(fingerprints.items()))), 1)
            .replace("__PLAN__", repr(serialize(spec).decode("utf-8")), 1)
            .encode("utf-8"))


def contract_exports(case, spec, files, record, result, out, verify, fingerprints=None, required=None):
    """Publish requested file variants from this build only and bind receipt fields."""
    bindings, candidates = delivery.contract_bindings(case)
    first = record[0]["files"]
    stem = spec["plots"][0]["stem"]
    summaries = [{"title": p["headline"], "source": p["feed"], "N": r["N"],
                  "mode": r["mode"], "groups": r["groups"], "omitted": r["omitted"],
                  "whiskers": r["whiskers"], "source_sha256": r["source_sha256"],
                  "bands": json.loads(files[r["files"]["points"]])["bands"]}
                 for p, r in zip(spec["plots"], record)]
    for key, (kind, name, requested) in bindings.items():
        if kind in ("object", "array"):
            result[key] = summaries if kind == "array" else {"case_id": case["case_id"], "plots": summaries}
            continue
        if kind == "summary":
            if name == "result.json":
                result[key] = requested
                continue
            payload = serialize({"case_id": case["case_id"], "plots": summaries})
            fallback, suffixes = stem + ".summary.json", (".json",)
        elif kind == "report":
            payload = _build_report_md(case, spec, files, record)
            fallback, suffixes = stem + ".report.md", (".md", ".txt")
        elif kind == "reproduce":
            payload = _build_reproduce_py(spec, fingerprints or {})
            fallback, suffixes = "reproduce.py", (".py",)
        elif kind in first:
            fallback = first[kind]
            payload = files[fallback]
            suffixes = {"caption": (".txt", ".md"), "points": (".json",)}.get(kind, ("." + kind,))
        else:
            continue  # The missing print remains an integrity failure.
        if key.endswith("_md"):
            suffixes = (".md",)
        if key.endswith("_txt"):
            suffixes = (".txt",)
        if not name:
            choices = [p for p in candidates if p.lower().endswith(suffixes) and
                       p != "result.json" and (p == fallback or p not in files)]
            name = choices[0] if len(choices) == 1 else fallback
            if not name.lower().endswith(suffixes):
                name = stem + "." + kind + suffixes[0]
        demand(name.lower().endswith(suffixes), "Wrong file extension for " + key)
        demand(name.casefold() != "result.json", "The receipt path is reserved")
        if name in files:
            demand(files[name] == payload, "Conflicting deliverables: " + name)
        else:
            demand(name.casefold() not in {p.casefold() for p in files}, "Case-conflicting path: " + name)
            path = beneath(out, name)
            if verify:
                demand(path.is_file() and path.read_bytes() == payload, "Changed deliverable: " + name, Incomplete)
            files[name] = payload
        result[key] = requested or name
    open_mode = _open_contract(case)
    req_set = set(required or ())
    if open_mode or "report.md" in req_set:
        if "report.md" not in files:
            payload = _build_report_md(case, spec, files, record)
            path = beneath(out, "report.md")
            if verify:
                demand(path.is_file() and path.read_bytes() == payload, "Changed deliverable: report.md", Incomplete)
            files["report.md"] = payload
    if open_mode or "reproduce.py" in req_set:
        if "reproduce.py" not in files:
            payload = _build_reproduce_py(spec, fingerprints or {})
            path = beneath(out, "reproduce.py")
            if verify:
                demand(path.is_file() and path.read_bytes() == payload, "Changed deliverable: reproduce.py", Incomplete)
            files["reproduce.py"] = payload


def inspect_field(raw, work):
    fingerprints = inventory(raw)
    case = read(raw / "case.json") if "case.json" in fingerprints else {}
    needed, files = requirements(case, mandatory_only=True)
    notes = [name for name in fingerprints if Path(name).suffix.lower() in {".md", ".txt", ".json"}]
    lines = ["# Plot sources", "Task and dictionary files — " + ", ".join(notes), "", "Required fields — " + ", ".join(sorted(needed)),
             "Required files — " + ", ".join(sorted(files)), ""]
    lines.extend(f"- {name} ({digest})" for name, digest in fingerprints.items())
    starter = {"plots": [], "responses": {}}
    tables = {}
    if any(Path(name).suffix.lower() in SQL_EXT | {".csv", ".tsv"} for name in fingerprints):
        tables = survey(raw, fingerprints)
        if ambiguous(tables):
            lines.extend(["", "**WARNING — " + AMBIGUOUS + "**"])
        for (name, relation), (columns, rows, stats) in tables.items():
            lines.extend(["", f"## {name}" + (f" / {relation}" if relation else ""),
                          f"{len(rows)} records. Fields — " + ", ".join(columns)])
            lines.extend(["", "|Column|Role|Non-missing|Missing|Markers|Measured zeros|Distinct|Range or examples|",
                          "|---|---|---:|---:|---|---:|---:|---|"])
            for col, st in stats.items():
                fields = (col, st["role"], st["non_missing"], st["missing"], ", ".join(st["markers"]) or "—",
                          st["zero"], st["distinct"], ", ".join(str(v)[:60] for v in st["range_or_examples"]))
                lines.append("|" + "|".join(str(v).replace("|", r"\|").replace("\n", " ") for v in fields) + "|")
        try:
            starter = draft(tables, files)
            starter["plots"][0]["names"] = delivery.print_names(case)
        except ValueError as exc:
            lines.extend(["", f"No automatic plot. {exc}"])
    store_bytes(beneath(work, "plot_digest.md"), ("\n".join(lines) + "\n").encode("utf8"))
    store_bytes(beneath(work, "plot.starter.json"), starter)
    summary_lines = [
        f"plotgrain inspect: case_id={case.get('case_id', raw.name)}",
        f"sources={len(fingerprints)} tables={len(tables)} draft_plots={len(starter['plots'])}",
        f"digest={work / 'plot_digest.md'}",
        f"starter={work / 'plot.starter.json'}",
    ]
    if ambiguous(tables):
        summary_lines.append("WARNING — " + AMBIGUOUS)
    for (name, rel), (cols, rows, _) in list(tables.items())[:4]:
        tag = f"{name}/{rel}" if rel else name
        summary_lines.append(f"  table {tag}: {len(rows)} rows, cols={', '.join(cols[:8])}")
    print("\n".join(" ".join(line.splitlines()) for line in summary_lines))
    return 0


def conduct(args):
    raw, work, out = [path.resolve() for path in (args.source, args.scratch, args.publish)]
    for a, b in ((raw, work), (raw, out), (work, out)):
        demand(delivery.disjoint(a, b), "Input, scratch and output must be disjoint")
    if args.stage == "inspect":
        return inspect_field(raw, work)
    case = read(beneath(raw, "case.json"))
    wanted, required = requirements(case)
    result = dict.fromkeys(wanted)
    result.update(case_id=case["case_id"], status="partial", issues=[], warnings=[], plots=[])
    receipt = beneath(out, "result.json")
    verify = args.stage == "verify"
    release = delivery.Receipt(receipt, result, required, store_bytes, case.get("output_contract"))
    if not verify:
        release.save()
    try:
        brief = delivery.read_text(beneath(raw, "task.md"))
        for name in required:
            beneath(out, name)
        inventory_file = beneath(work, "column-survey.json")
        spec_file = beneath(work, "viz_spec.json")
        stamp = beneath(work, "print-run.json")
        fingerprints = inventory(raw)
        release.sources = fingerprints
        initialize = args.stage == "init" or (args.stage == "build" and not inventory_file.exists())
        if not initialize:
            demand(read(inventory_file)["fingerprints"] == fingerprints, "Source changed since init", Incomplete)
        tables = survey(raw, fingerprints)
        if initialize:
            profiles = [{"file": name, "relation": rel, "records": len(rows), "fields": stats}
                        for (name, rel), (_, rows, stats) in tables.items()]
            store_bytes(inventory_file, {"fingerprints": fingerprints, "profiles": profiles,
                                         "task": brief, "deliverables": sorted(required),
                                         "automatic": args.stage != "init"})
        if args.stage == "init" or (args.stage == "build" and not spec_file.is_file()):
            spec = draft(tables, required)
            spec["plots"][0]["names"] = delivery.print_names(case)
            check_spec(spec)
            store_bytes(spec_file, spec)
            demand(inventory(raw) == fingerprints, "Source changed during intake", Incomplete)
        if args.stage == "init":
            release.save()
            print(" ".join(f"plotgrain init: case_id={case['case_id']} tables={len(tables)} spec={spec_file}".splitlines()))
            return 0
        approved = read(spec_file)
        spec = complete_plan(approved, tables, case)
        if ambiguous(tables) and isinstance(approved.get("plots"), list) and len(spec["plots"]) == 1:
            try:
                auto = draft(tables, required)["plots"][0]
            except ValueError:
                auto = None
            if auto and all(approved["plots"][0].get(k) == v for k, v in auto.items() if k != "names"):
                result["warnings"].append("Automatic draft uses the first usable table and early columns. " + AMBIGUOUS)
        protected = delivery.SYSTEM_FIELDS | {"all_present", "missing_files", "provenance",
                                              "case_id", "status", "issues", "sources", "artifacts", "N", "plots"}
        forbidden = protected.intersection(spec["responses"])
        demand(not forbidden, "Computed evidence fields cannot be supplied in responses: " + ", ".join(sorted(forbidden)))
        delivery.protect(spec["responses"])
        result.update(spec["responses"])
        for plot in spec["plots"]:
            release.expected.update(targets(plot).values())
        edition = {}
        if verify:
            demand(stamp.is_file(), "Missing print manifest", Incomplete)
            edition = read(stamp)
            for name, expected in edition.get("prints", {}).items():
                saved = beneath(out, name)
                demand(saved.is_file() and sha(saved.read_bytes()) == expected,
                       "Missing or changed plot artifact: " + name, Incomplete)
        files, record = products(spec, tables, fingerprints, work, out, verify, result["warnings"],
                                 edition.get("prints", {}))
        contract_exports(case, spec, files, record, result, out, verify, fingerprints, required)
        if any(item["checks"]["pdf"] == "unavailable" for item in record):
            result["issues"].append("Matplotlib unavailable. SVG drafts, coordinates and captions retained. "
                                    "PDF, PNG and rendered layout checks are pending.")
        if any(item["checks"]["pdf"] == "structure only" for item in record):
            result["warnings"].append("No PDF rasterizer. PDF structure and the high-resolution PNG were checked.")
        result["plots"] = record
        result["N"] = record[0]["N"] if len(record) == 1 else [p["N"] for p in record]
        demand(inventory(raw) == fingerprints, "Inputs changed during production", Incomplete)
        seal = {"instructions": sha(serialize(spec)), "prints": {n: sha(b) for n, b in files.items()}}
        unknown = sorted(k for k in wanted if k not in release.optional and result.get(k) is None)
        absent = sorted(required - set(files) - {"result.json"})
        if unknown:
            result["issues"].append("Unanswered fields: " + ", ".join(unknown))
        if absent:
            result["issues"].append("Missing files: " + ", ".join(absent))
        release.expected.update(files)
        release.unavailable.update(release.expected - files.keys())
        if verify:
            demand(stamp.is_file() and stamp.read_bytes() == serialize(seal), "Build stamp changed", Incomplete)
            release.refresh()
            previous = delivery.original(read(receipt))
            demand(previous.get("status") in ("partial", "completed"), "Unexpected release status", Incomplete)
            previous["status"] = "partial"
            result["warnings"].extend(w for w in previous.get("warnings", [])
                                      if isinstance(w, dict) and w.get("code") == "cjk_font_fallback")
            def stable_fields(receipt_data):
                copy = dict(receipt_data)
                copy.pop("warnings", None)
                copy["plots"] = [dict(row, checks={k: v for k, v in row["checks"].items() if k != "pdf"})
                                 for row in copy["plots"]]
                return serialize(copy)
            demand(stable_fields(previous) == stable_fields(result), "Result fields changed", Incomplete)
            checker = Path(__file__).with_name("recheck_series.py")
            reader = importlib.util.spec_from_file_location("recheck_series", checker)
            review = importlib.util.module_from_spec(reader)
            reader.loader.exec_module(review)
            try:
                review.verify(raw, work, out, allow_draft=any(r["checks"]["pdf"] == "unavailable" for r in record))
            except Exception as exc:
                raise Incomplete("Independent verification failed. " + str(exc)) from exc
            if not result["issues"]:
                result["status"] = "completed"
        else:
            for dest, data in files.items():
                store_bytes(beneath(out, dest), data)
            store_bytes(stamp, seal)
        absent_on_disk = release.save(final=True)
        out_lines = [
            f"plotgrain {args.stage}: case_id={case['case_id']} status={result['status']} N={result['N']}",
            f"plots={len(record)} artifacts={len(files)} output={out}",
        ]
        for panel, row in zip(spec["plots"][:4], record[:4]):
            out_lines.append(f"  {panel['stem']}: mode={row['mode']} N={row['N']} groups={len(row['groups'])}")
        if result["warnings"]:
            out_lines.append(f"warnings={len(result['warnings'])}: {result['warnings'][0]}")
        if result["issues"]:
            out_lines.append(f"issues={len(result['issues'])}: {result['issues'][0]}")
        print("\n".join(" ".join(line.splitlines()) for line in out_lines))
        return absent_on_disk or int(bool(result["issues"]))
    except Exception as exc:
        result["issues"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Plotgrain publication figures with source and print audits.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for verb, help_text in (("inspect", "Discover sources and write plot.starter.json"),
                            ("init", "Profile source tables and draft viz_spec.json"),
                            ("build", "Prepare figures, captions and plotted coordinates"),
                            ("run", "Build and independently verify a complete print set"),
                            ("finalize", "Verify again with any open contract answers"),
                            ("verify", "Recompute from original tables and inspect saved artifacts")):
        sub = commands.add_parser(verb, help=help_text, description=help_text)
        sub.add_argument("--source", "--input", type=Path, default=Path("/input"))
        sub.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        sub.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
        sub.add_argument("--spec", "--plan", type=Path, help="Approved JSON plan")
        sub.add_argument("--finalize-values", type=Path, help="Additional contract answers if needed")
    args = parser.parse_args()
    try:
        return conduct(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage == "verify" or isinstance(exc, Incomplete) else 2


def main():
    return delivery.dispatch("plotgrain", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
