import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import codecs
import csv
import hashlib
import io
import json
import re
import sqlite3
from fractions import Fraction
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, Inexact, ROUND_HALF_EVEN, localcontext
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "cell-rules.schema.json"
SQL = {".db", ".sqlite", ".sqlite3"}
DELIMITED = {".csv", ".tsv", ".tab", ".psv"}
NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
GARBLED = re.compile(r"\ufffd|锟斤拷|Ã[\x80-\xbf]|Â[\x80-\xbf]|â€|ï»¿|[\x00-\x08\x0b\x0c\x0e-\x1f]")
BATCH = re.compile(r"(?:.*[_ -])?(?:batch|lot|run|harvest|season|replicate|block|year)"
                   r"(?:[_ -]?(?:id|no|code|number|name|date|time|label|\d+))?|"
                   r"(?:批次|区组|年度)(?:[_ -]?(?:号|编号|名称|日期|id))?", re.I)


class Unresolved(Exception):
    """A choice or an integrity discrepancy prevents release."""


def demand(test, message, error=ValueError):
    if not test:
        raise error(message)


def object_map(pairs):
    data = {}
    for key, value in pairs:
        demand(key not in data, "Duplicate JSON key " + key)
        data[key] = value
    return data


def read(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=object_map,
                      parse_constant=lambda invalid: int(invalid))


def payload(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
            + "\n").encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def child(base, name):
    demand(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Bad relative path")
    path = base
    for piece in name.split("/"):
        demand(piece not in ("", ".", "..") and not piece.endswith((" ", ".")), "Unsafe path " + name)
        path /= piece
        demand(not path.is_symlink() and path.resolve().is_relative_to(base), "Path escapes root")
    return path


def save(path, data):
    delivery.atomic_write(path, data if isinstance(data, bytes) else payload(data))


def fingerprints(root):
    files = {}
    for path in sorted(root.rglob("*")):
        demand(not path.is_symlink(), "Linked input")
        if path.is_file():
            name = path.relative_to(root).as_posix()
            files[name] = sha(child(root, name).read_bytes())
    return files


def commitments(contract):
    return delivery.requirements(contract)


def first(mapping, *names, default=None):
    return next((mapping[k] for k in names if mapping.get(k) is not None), default)


def column_list(names):
    if isinstance(names, str):
        names = [names]
    demand(isinstance(names, list) and all(isinstance(s, str) and normalized(s) for s in names),
           "Expected column names")
    return list(dict.fromkeys(map(normalized, names)))


def source_options(item):
    if isinstance(item, str):
        item = {"dataset": item}
    demand(isinstance(item, dict), "A source needs a filename")
    file = first(item, "dataset", "file", "source", "data", "path")
    if isinstance(file, dict):
        return source_options({**{k: v for k, v in item.items() if k not in ("source", "data")}, **file})
    table = item.get("table")
    relation = first(item, "relation", "sqlite_table")
    if file is None:
        file = table
    elif file != table and table and str(file).lower().endswith(tuple(SQL)):
        relation = relation or table
    if isinstance(file, str):
        file = file.removeprefix("/input/")
    demand(file is None or isinstance(file, str) and file, "Choose a source filename")
    sep = first(item, "separator", "delimiter")
    return {"dataset": file, "relation": relation, "encoding": item.get("encoding"),
            "separator": "\t" if sep in ("tab", "\\t") else sep}


def measurement(item, defaults):
    if isinstance(item, str):
        item = {"to_unit": item}
    demand(isinstance(item, dict), "Expected a measurement rule")
    rule = {**defaults, **item}
    for key, names in {"from_unit": ("from", "unit", "source_unit"),
                       "to_unit": ("to", "target_unit"), "minimum": ("min",),
                       "maximum": ("max",), "places": ("decimals",),
                       "sentinels": ("missing_values", "missing_tokens")}.items():
        val = first(item, key, *names)
        if val is not None:
            rule[key] = val
    if "from_unit" in rule:
        rule.setdefault("to_unit", rule["from_unit"])
    for name in ("from_unit", "to_unit", "spread"):
        if name in rule:
            demand(isinstance(rule[name], str) and normalized(rule[name]), "Expected a name for " + name)
            rule[name] = normalized(rule[name])
    demand(type(rule.get("places", 0)) is int and 0 <= rule.get("places", 0) <= 100,
           "places must be an integer from 0 to 100")
    demand(rule.get("decimal_mark", ".") in (".", ","), "Use decimal_mark . or ,")
    demand(isinstance(rule.get("sentinels", []), list), "sentinels must be a list")
    for flag in ("allow_zero_as_missing", "scale_only"):
        demand(type(rule.get(flag, False)) is bool, flag + " must be a boolean")
    return rule


def validate(spec):
    """Check operational choices after aliases are resolved. Notes may use arbitrary keys."""
    demand(spec["mode"] in ("records", "long", "aggregate"), "Use wide, long or aggregate")
    demand(spec.get("deduplication", "equal") in
           ("equal", "exact", "hold", "most_complete", "authority", "authoritative", "keep_conflicts"),
           "Unknown duplicate policy")
    demand(isinstance(spec["responses"], dict), "responses must be an object")
    if spec["mode"] == "long":
        demand(len({spec["analyte"], spec["value"], spec["unit_column"]}) == 3,
               "Long tables need distinct analyte, value and unit columns")


# Fold ASCII-width variants only. Preserve superscripts, Greek symbols and SI case.
WIDTH = {i: i - 0xfee0 for i in range(0xff01, 0xff5f)}
WIDTH.update({ord(c): None for c in "\u200b\u200c\u200d\u2060\ufeff"})
WIDTH[0x3000] = 32


def normalized(text):
    return text.translate(WIDTH).strip() if text is not None else None


@dataclass
class Table:
    name: str
    relation: object
    columns: list
    records: list
    format_info: dict

    def __post_init__(self):
        self.format_info["raw_columns"] = list(self.columns)
        demand(self.columns, "Missing header row")
        names = [normalized(c) for c in self.columns]
        # Reserve actual headings before allocating names to blanks and repeats.
        reserved, used = set(names), set()
        self.columns = []
        for pos, name in enumerate(names, 1):
            base = candidate = name or f"column_{pos}"
            index = 1
            while candidate in used or (candidate != name and candidate in reserved):
                index += 1
                candidate = f"{base}__{index}"
            self.columns.append(candidate)
            used.add(candidate)
        for start, end, cells in self.records:
            demand(len(cells) == len(self.columns), f"{self.name} lines {start}-{end}: wrong field count")


def decode(data, setting):
    if setting:
        setting = codecs.lookup(setting).name
    for mark, codec in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                        (codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
                        (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(mark):
            compatible = {"utf-8-sig": "utf-8", "utf-16": "utf-16-le" if mark[0] == 255 else "utf-16-be",
                          "utf-32": "utf-32-le" if mark[0] == 255 else "utf-32-be"}
            demand(setting in (None, codec, compatible[codec]), "Encoding conflicts with BOM")
            return data.decode(codec), codec, mark.hex(), False
    if setting:
        return data.decode(setting), setting, "", False
    # A BOM-less UTF-16 sheet can also be valid UTF-8 with embedded NULs.
    # Locate the NUL lane of separators and newlines before trying UTF-8.
    sample = data[:16384]
    if b"\0" in sample and len(data) % 2 == 0:
        for lane, codec in enumerate(("utf-16-le", "utf-16-be")):
            pairs = zip(sample[lane::2], sample[1-lane::2])
            if any(b == 0 and a in b",\t;|\r\n" for a, b in pairs):
                try:
                    return data.decode(codec), codec, "", False
                except UnicodeDecodeError:
                    continue
    try:
        return data.decode("utf-8"), "utf-8", "", False
    except UnicodeDecodeError:
        for codec in ("gb18030", "cp1252", "latin-1"):
            try:
                return data.decode(codec), codec, "", codec != "gb18030"
            except UnicodeDecodeError:
                continue
    raise ValueError("Unknown source encoding")


def delimited(path, name, order):
    text, codec, bom, provisional = decode(path.read_bytes(), order.get("encoding"))
    delim = order.get("separator")
    if not delim:
        default = {".tsv": "\t", ".tab": "\t", ".psv": "|"}.get(path.suffix.lower(), ",")
        widths = {d: len(next(csv.reader(io.StringIO(text, newline=""), delimiter=d), []))
                  for d in (",", "\t", ";", "|")}
        delim = max(widths, key=lambda d: (widths[d], d == default))
    stream = csv.reader(io.StringIO(text, newline=""), delimiter=delim, strict=True)
    columns = next(stream, [])
    records = []
    while True:
        start = stream.line_num + 1
        cells = next(stream, None)
        if cells is None:
            break
        records.append((start, stream.line_num, cells or [""] * len(columns)))
    return Table(name, None, columns, records, {"encoding": codec, "bom": bom, "separator": delim,
                 "confirm_encoding": provisional, "mojibake_suspects": len(GARBLED.findall(text))})


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def database(path, name, requested=None):
    for ending in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + ending)
        demand(not sidecar.exists() or not sidecar.stat().st_size, "Use a checkpointed database snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
        for table, definition in tables.fetchall():
            if (table.startswith("sqlite_") or requested is not None and table != requested
                    or re.search(r"CREATE\s+VIRTUAL\s+TABLE", definition or "", re.I)):
                continue
            cols = [c[1] for c in db.execute("PRAGMA table_info(" + quoted(table) + ")")]
            projection = ", ".join(f"CAST({quoted(c)} AS TEXT)" for c in cols)
            cursor = db.execute("SELECT " + projection + " FROM " + quoted(table))
            records = [(n, n, list(row)) for n, row in enumerate(cursor, 2)]
            yield Table(name, table, cols, records, {"encoding": "SQLite text", "bom": "",
                        "separator": None, "confirm_encoding": False,
                        "mojibake_suspects": sum(bool(GARBLED.search(v or "")) for _, _, r in records for v in r)})


EXPONENT_CHARACTERS = str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789")
POWER_FORM = re.compile(r"([+\-−]?(?:\d+(?:[.,]\d*)?|[.,]\d+))\s*[×x·]\s*10\s*\^?\s*"
                        r"([⁻⁺+−-]?[⁰¹²³⁴⁵⁶⁷⁸⁹0-9]+)")


def power_form(token):
    match = POWER_FORM.fullmatch(token)
    return match[1] + "e" + match[2].translate(EXPONENT_CHARACTERS) if match else token


def as_decimal(text, mark="."):
    token = power_form(normalized(str(text))).replace("−", "-")
    if mark == ",":
        if "." in token:
            return None
        token = token.replace(",", ".")
    if not NUMERIC.fullmatch(token):
        return None
    if len(token) > 4096 or re.search(r"[eE][+-]?\d{6,}", token):
        return None
    value = Decimal(token)
    return value if abs(value.adjusted()) <= 4096 else None


def scientific(text, rule):
    if text is None:
        return None
    token = normalized(text)
    unit = rule.get("from_unit")
    if unit and unit != "1" and token.endswith(unit):
        prefix = token[:-len(unit)]
        # A unit suffix must be complete. A millimetre reading cannot shed
        # its two letters in successive passes through a metre rule.
        if prefix and (prefix[-1].isspace() or prefix[-1].isdigit() or prefix[-1] in ".)]"):
            token = prefix.strip()
    return power_form(token)


def category(raw, rule):
    if raw is None:
        return "sql_null"
    token = normalized(raw)
    folded = token.casefold()
    if not token:
        return "empty"
    if folded in ("nd", "n.d.", "not detected", "未检出"):
        return "not_detected"
    mark = rule.get("decimal_mark", ".")
    if token[0] in "<>":
        limit = token[1:].strip()
        names = ("lod", "loq") if token[0] == "<" else ("uloq",)
        if limit.casefold() in names or as_decimal(limit, mark) is not None:
            return "below_limit" if token[0] == "<" else "above_limit"
    value = as_decimal(token, mark)
    codes = rule.get("sentinels", ())
    if value == 0:
        if rule.get("allow_zero_as_missing") is True and any(
                as_decimal(code, mark) == 0 or as_decimal(code) == 0 for code in codes):
            return "sentinel"
        return "valid"
    if folded in ("na", "n/a", "null", "缺失"):
        return "missing"
    if value == -999 or token in (normalized(str(v)) for v in codes):
        return "sentinel"
    if GARBLED.search(raw):
        return "corrupt"
    return "valid"


def measured_unit(token):
    """Recognize physical units without case-folding SI prefixes or exponents."""
    if token in TEMP_UNITS or token in {"ppm", "ppb"}:
        return True
    try:
        components(token)
        return True
    except ValueError:
        return False


def heading_parts(field):
    name = re.sub(r"__\d+$", "", field)
    match = re.search(r"(?:\(([^()]+)\)|\[([^\[\]]+)\]|[_ ]([^_ ()\[\]]+))$", name)
    if match:
        unit = next(v for v in match.groups() if v).strip()
        if unit != "1" and measured_unit(unit):
            return name[:match.start()].strip(), unit
    return name, ""


def layout_hints(table, fields, spec):
    labels = {re.sub(r"[\s_.-]+", "", heading_parts(c)[0]).casefold(): c for c in table.columns}
    choices = {"analyte": ("analyte", "analytename", "trait", "parameter", "variable", "indicator", "metric",
                           "item", "test", "measurement", "分析物", "性状", "指标", "项目", "检测项目", "测定项目"),
               "value": ("value", "result", "reading", "measuredvalue", "measurementvalue", "observedvalue",
                         "observation", "数值", "值", "结果", "检测值", "测量值", "观测值", "测定值"),
               "unit_column": ("unit", "units", "unitcolumn", "uom", "measurementunit", "valueunit", "单位", "计量单位")}
    roles = {}
    for key, alternatives in choices.items():
        label = spec.get(key)
        roles[key] = label if label in table.columns else next((labels[k] for k in alternatives if k in labels), None)
    if all(roles.values()):
        analyte, unit = (table.columns.index(roles[key]) for key in ("analyte", "unit_column"))
        observed = defaultdict(set)
        for _, _, cells in table.records:
            name, symbol = normalized(cells[analyte]), normalized(cells[unit])
            if name:
                observed[name].add(symbol or "")
        return dict(roles, layout="long", observed_units={k: sorted(v) for k, v in observed.items()})
    headings = [heading_parts(c)[0].casefold() for c in table.columns]
    mean = any(re.search(r"(?:^|[\W_])(?:mean|avg|average)(?:$|[\W_])|平均|均值", c) for c in headings)
    n = any(k in labels for k in ("n", "count", "samplesize", "replicates", "样本量", "例数", "重复数"))
    dispersion = any(re.search(r"(?:^|[\W_])(?:sd|se|sem|std|stdev)(?:$|[\W_])|标准[差误]", c)
                     for c in headings) or any(v["plus_minus_count"] for v in fields.values())
    return {"layout": "aggregate" if mean or (n and dispersion) else "wide"}


def profile(table, spec):
    fields, units = {}, {}
    for pos, field in enumerate(table.columns):
        counts = Counter()
        zeros = pairs = numeric = intervals = 0
        rule = spec["measures"].get(field, {})
        _, header_unit = heading_parts(field)
        symbols = {header_unit} if header_unit else set()
        for _, _, cells in table.records:
            raw = normalized(cells[pos])
            entry = raw.split("±", 1)[0] if raw is not None else None
            suffix = re.search(r"(?<=[\d⁰¹²³⁴⁵⁶⁷⁸⁹)\]])\s*((?![eEx]\s*[\d+-])[°℃℉%a-zA-Zµμ][^,;±]{0,24})$",
                               raw or "")
            symbol = suffix[1] if suffix and measured_unit(suffix[1]) else header_unit
            if symbol:
                symbols.add(symbol)
            entry = scientific(entry, {"from_unit": symbol, **rule})
            tag = category(entry, rule)
            pairs += "±" in (raw or "")
            if tag == "valid":
                center = as_decimal(entry, rule.get("decimal_mark", "."))
                zeros += center == 0
                numeric += center is not None
                if center is None:
                    ends = interval(entry, rule)
                    if ends and all(as_decimal(scientific(v, rule), rule.get("decimal_mark", ".")) is not None
                                    for v in ends):
                        intervals += 1
                    elif field in spec["measures"]:
                        tag = "corrupt"
            counts[tag] += 1
        if symbols:
            units[field] = sorted(symbols)
        fields[field] = {"tokens": dict(counts), "zero_count": zeros,
                         "plus_minus_count": pairs, "interval_count": intervals, "numeric_candidates": numeric}
    return dict(table.format_info, dataset=table.name, relation=table.relation,
                row_count=len(table.records), columns=table.columns, fields=fields, units=units,
                **layout_hints(table, fields, spec))


def auto_batches(columns):
    return [field for field in columns if BATCH.fullmatch(field.strip())]


def work_order(settings):
    """Normalize short and legacy plans without changing the approved JSON on disk."""
    demand(isinstance(settings, dict), "Use a JSON object for the work order")
    options = settings.get("long")
    cfg = {**settings, **options} if isinstance(options, dict) else dict(settings)
    spec = {**cfg, **source_options(cfg)}
    if cfg.get("sources") is not None:
        demand(isinstance(cfg["sources"], list) and cfg["sources"], "sources must be a nonempty list")
        spec["sources"] = [source_options(source) for source in cfg["sources"]]
    mode = str(first(cfg, "layout", "mode", default="records")).lower()
    if isinstance(options, dict) or ("analyte" in cfg and "value" in cfg and mode in ("wide", "records")):
        mode = "long"
    spec["mode"] = {"wide": "records", "summary": "aggregate", "summaries": "aggregate"}.get(mode, mode)
    spec["key"] = column_list(first(cfg, "key", "keys", "identity", "id", "key_columns", default=[]))
    for key in ("batches", "date_columns"):
        spec[key] = column_list(cfg.get(key, []))
    spec["responses"] = cfg.get("responses", {})
    policy = first(cfg, "deduplication", "duplicate_strategy", "dedup", "duplicate_policy")
    if isinstance(policy, dict):
        for key in ("authority_field", "authority_order"):
            if key in policy:
                spec[key] = policy[key]
        policy = first(policy, "strategy", "policy")
    if policy is not None:
        spec["deduplication"] = str(policy).lower()
    rules = first(cfg, "measures", "measurements", default={})
    if isinstance(rules, list):
        columns = {}
        for entry in rules:
            name = entry if isinstance(entry, str) else first(entry, "column", "field", "name")
            demand(name and name not in columns, "Supply a distinct name for each measurement")
            columns[name] = {} if isinstance(entry, str) else entry
        rules = columns
    demand(isinstance(rules, dict), "Use a measurement mapping or a list of columns")
    defaults = {key: cfg[key] for key in ("allow_zero_as_missing", "decimal_mark") if key in cfg}
    sentinels = first(cfg, "sentinels", "missing_values", "missing_tokens")
    if sentinels is not None:
        defaults["sentinels"] = sentinels
    spec["measures"] = {normalized(k): measurement(v, defaults) for k, v in rules.items()}
    if spec["mode"] == "long":
        for key, names in (("analyte", ("analyte_column",)), ("value", ("value_column",)),
                           ("unit_column", ("unit_col",))):
            col = first(cfg, key, *names, default="unit" if key == "unit_column" else key)
            demand(isinstance(col, str) and col.strip(), "Expected a column for " + key)
            spec[key] = normalized(col)
        targets = first(cfg, "to", "units", "target_units", "analytes", default={})
        demand(isinstance(targets, dict), "Long units must map analyte names to target units")
        spec["units"] = {normalized(k): measurement(v, defaults) for k, v in targets.items()}
        spec["measures"].setdefault(spec["value"], measurement({}, defaults))
    validate(spec)
    return spec


def draft(raw, files, case):
    instructions = case.get("workorder", {})
    if "workorder.json" in files:
        standalone = read(raw / "workorder.json")
        demand(not instructions or standalone == instructions, "Conflicting work orders")
        instructions = standalone
    spec = work_order({"dataset": None, **instructions})
    profiles, failures = [], {}
    options = {src["dataset"]: src for src in spec.get("sources", [])}
    for name in sorted(files):
        source = child(raw, name)
        ext = source.suffix.lower()
        try:
            if ext in SQL:
                profiles.extend(profile(t, spec) for t in database(source, name))
            elif ext in DELIMITED:
                opts = options.get(name, spec if spec["dataset"] in (None, name) else {})
                profiles.append(profile(delimited(source, name, opts), spec))
        except (ValueError, LookupError, csv.Error, sqlite3.Error, OSError) as exc:
            failures[name] = str(exc)
    eligible = [p for p in profiles if spec["dataset"] in (None, p["dataset"])
                and spec["relation"] in (None, p["relation"])]
    if not options and len(eligible) == 1 and (spec["dataset"] or not failures):
        chosen = eligible[0]
        spec["dataset"], spec["relation"] = chosen["dataset"], chosen["relation"]
        spec["batches"] = list(dict.fromkeys(spec["batches"] + auto_batches(chosen["fields"])))
        for name, rule in spec["measures"].items():
            if chosen["fields"].get(name, {}).get("plus_minus_count"):
                rule.setdefault("spread", name + "_spread")
    return spec, {"fingerprints": files, "tables": profiles, "unreadable": failures,
                  "declared": sorted(instructions)}


def numeric_heading(name, profiles):
    """Do not propose measurement rules for plot codes or summary sample sizes."""
    label, _ = heading_parts(name)
    if BATCH.fullmatch(name) or re.search(
            r"(?:^|[\W_])(?:id|key|code|barcode|accession|date|time|no|number|plot|sample|cultivar|"
            r"genotype|rep|block|treatment|group|year|season|site|count)(?:$|[\W_]|id$|code$|no$)|"
            r"编号|代码|日期|小区|样方|样本号|地块|品种|样本量|重复数", label, re.I):
        return False
    if label.casefold() == "n" and profiles[0]["layout"] == "aggregate":
        return False
    for profile_ in profiles:
        field = profile_["fields"][name]
        parsed = field["numeric_candidates"] + field["interval_count"]
        if (parsed and parsed * 2 >= field["tokens"].get("valid", 0)) or (
                field["tokens"].get("below_limit") or field["tokens"].get("above_limit")):
            return True
    return False


def starter(spec, overview):
    """Suggest settings from evidence. Keep alternative relations visible for review."""
    plan = dict(spec)
    tables = overview["tables"]
    declared = set(overview["declared"])
    plan["candidates"] = [
        {k: v for k, v in p.items() if k not in {"fields", "raw_columns", "bom", "mojibake_suspects"}}
        for p in tables]
    selected = [(s["dataset"], s.get("relation")) for s in spec.get("sources", [])]
    if not selected:
        selected = [(plan.get("dataset"), plan.get("relation"))]
    matches = [p for p in tables if any(d in (None, p["dataset"]) and r in (None, p["relation"])
                                       for d, r in selected)]
    if not matches or (overview["unreadable"] and selected == [(None, None)]):
        return plan
    first = matches[0]
    if any(p["columns"] != first["columns"] or p["layout"] != first["layout"] for p in matches):
        return plan

    def input_details(p):
        source = {"dataset": p["dataset"], "relation": p["relation"]}
        if not p["relation"]:
            source.update(encoding=p["encoding"], separator=p["separator"])
        return source

    if not spec.get("sources"):
        if len(matches) == 1:
            plan.update(input_details(first))
        elif len({p["dataset"] for p in matches}) == len(matches):
            plan["sources"] = [input_details(p) for p in matches]
        else:
            return plan
    plan["columns"] = first["columns"]
    plan["batches"] = list(dict.fromkeys(plan["batches"] + auto_batches(plan["columns"])))
    if not {"mode", "layout", "analyte", "long"}.intersection(declared):
        plan["mode"] = {"wide": "records"}.get(first["layout"], first["layout"])
    if plan["mode"] == "long" and first["layout"] == "long":
        for key in ("analyte", "value", "unit_column"):
            plan[key] = first[key]
        if not {"measures", "measurements"}.intersection(declared):
            plan["measures"] = {}
        # Propose a unit found in the sheet. All alternatives stay in candidates.
        targets = dict(plan.get("units") or {})
        for p in matches:
            for analyte, symbols in p["observed_units"].items():
                for symbol in symbols:
                    if symbol:
                        targets.setdefault(analyte, symbol)
        plan["units"] = targets
    elif not {"measures", "measurements"}.intersection(declared):
        plan["measures"] = {}
        for field in first["columns"]:
            if field in plan["key"] + plan["batches"] or not numeric_heading(field, matches):
                continue
            symbols = {s for p in matches for s in p["units"].get(field, [])}
            if len(symbols) > 1:
                continue
            unit = next(iter(symbols), None)
            plan["measures"][field] = {"from_unit": unit, "to_unit": unit} if unit else {}
    return plan


def select_table(raw, spec):
    name = spec["dataset"]
    demand(name, "Choose a dataset from intake.json", Unresolved)
    source = child(raw, name)
    ext = source.suffix.lower()
    if ext in SQL:
        with closing(database(source, name, spec.get("relation"))) as choices:
            table = next(choices, None)
            demand(table is not None, "Unknown relation")
            demand(next(choices, None) is None, "Choose a database relation", Unresolved)
    else:
        demand(ext in DELIMITED and spec.get("relation") is None, "Invalid delimited source")
        table = delimited(source, name, spec)
    demand(not table.format_info["confirm_encoding"], "Set the confirmed input encoding", Unresolved)
    demand(table.records, "The selected table has no data rows", Unresolved)
    return table


# Multipliers reference grams, moles, litres, metres and square metres.
UNITS = {spelling: (dimension, exponent) for dimension, prefixes in {
    "mass": {"kg": 3, "g": 0, "mg": -3, "µg": -6, "ng": -9, "t": 6, "Mg": 6},
    "amount": {"mol": 0, "mmol": -3, "µmol": -6, "nmol": -9},
    "volume": {"L": 0, "mL": -3, "µL": -6, "m³": 3, "cm³": -3, "mm³": -6},
    "length": {"m": 0, "cm": -2, "mm": -3, "µm": -6, "km": 3},
    "area": {"ha": 4, "m²": 0, "cm²": -4, "mm²": -6, "km²": 6},
    "pressure": {"Pa": 0, "hPa": 2, "kPa": 3, "MPa": 6},
    "conductance": {"S": 0, "dS": -1, "mS": -3, "µS": -6},
    "count": {"1": 0},
    "power": {"W": 0, "mW": -3, "µW": -6, "kW": 3, "MW": 6},
}.items() for spelling, exponent in prefixes.items()}

# Degrees per degree Celsius and the reading at the freezing point of water.
TEMP_UNITS = {alias: (Fraction(step), Fraction(origin)) for aliases, step, origin in (
    (("°C", "℃", "degC", "C"), 1, 0), (("K", "°K"), 1, "273.15"),
    (("°F", "℉", "degF", "F"), "9/5", 32)
) for alias in aliases}


def components(unit):
    demand(isinstance(unit, str) and unit, "Provide both source and target units")
    text = normalized(unit).replace("μ", "µ").replace("−", "-")
    text = re.sub(r"\bu(?=mol|g|L|S|m|W)", "µ", text)
    text = {"M": "mol/L", "mM": "mmol/L", "µM": "µmol/L", "uM": "µmol/L",
            "nM": "nmol/L", "%": "g/100g"}.get(text, text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻¹|\^-1|-1)$", r"/\1", text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻²|\^-2|-2)$", r"/\1²", text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻³|\^-3|-3)$", r"/\1³", text)
    if text.startswith("/"):
        text = "1" + text
    text = text.replace("^2", "²").replace("^3", "³").replace("m2", "m²").replace("m3", "m³").replace(" ", "")
    if text == "g/100g":
        return "mass", "mass", -2
    numerator, slash, denominator = text.partition("/")
    demand(numerator in UNITS and (not slash or denominator in UNITS), "Unsupported unit " + unit)
    kind, power = UNITS[numerator]
    basis, base_power = UNITS[denominator] if slash else ("", 0)
    return kind, basis, power - base_power


def exact_setting(text):
    value = as_decimal(text)
    demand(value is not None, "Invalid decimal setting " + str(text))
    return value


@dataclass(frozen=True)
class Scale:
    multiplier: Decimal = Decimal(1)
    divisor: Decimal = Decimal(1)
    shift: object = Decimal(0)  # Some Fahrenheit offsets are recurring decimals.


def conversion(rule):
    a, b = rule.get("from_unit"), rule.get("to_unit")
    if a == b:
        return Scale()
    if a in TEMP_UNITS or b in TEMP_UNITS:
        demand(a in TEMP_UNITS and b in TEMP_UNITS, "Incompatible temperature conversion")
        source_step, source_zero = TEMP_UNITS[a]
        target_step, target_zero = TEMP_UNITS[b]
        ratio = target_step / source_step
        shift = target_zero - ratio * source_zero
        if ratio == 1:
            shift = Decimal(shift.numerator) / Decimal(shift.denominator)
        return Scale(Decimal(ratio.numerator), Decimal(ratio.denominator), shift)
    src, base_a, pow_a = components(a)
    dst, base_b, pow_b = components(b)
    demand(base_a == base_b, "Incompatible unit denominators")
    factor = Decimal(1).scaleb(pow_a - pow_b)
    if src == dst:
        return Scale(factor)
    demand({src, dst} == {"mass", "amount"}, "Incompatible physical units")
    mw = exact_setting(rule.get("molar_mass", "0"))
    demand(mw > 0, "Supply a positive molar_mass in g/mol")
    if src == "amount":
        sign, digits, exponent = mw.as_tuple()
        return Scale(Decimal((sign, digits, exponent + pow_a - pow_b)))
    return Scale(factor, mw)


def load_tables(raw, spec):
    inputs = spec.get("sources", [source_options(spec)])
    tables, selected = [], []
    for source in inputs:
        options = {**spec, **source}
        for key in ("encoding", "separator"):
            options[key] = source[key] or spec.get(key)
        table = select_table(raw, options)
        demand(not tables or table.columns == tables[0].columns,
               "All sources need identical repaired headers in the same order")
        demand(not any(t.name == table.name and t.relation == table.relation for t in tables),
               "A source table was selected twice")
        tables.append(table)
        selected.append({"dataset": table.name, "relation": table.relation,
                         "encoding": table.format_info["encoding"], "separator": table.format_info["separator"]})
    spec["sources"] = selected
    return tables


def compile_scale(rule):
    for name in ("lod", "loq", "uloq"):
        if name in rule:
            exact_setting(rule[name])
    if "uloq" in rule:
        for name in ("lod", "loq"):
            if name in rule:
                demand(exact_setting(rule[name]) <= exact_setting(rule["uloq"]), "Reversed detection limits")
    low = exact_setting(rule["minimum"]) if "minimum" in rule else Decimal("-Infinity")
    high = exact_setting(rule["maximum"]) if "maximum" in rule else Decimal("Infinity")
    demand(low <= high, "Reversed quality bounds")
    demand("to_unit" not in rule or rule.get("from_unit"), "Specify the source unit before conversion")
    affine = conversion(rule)
    if rule.get("scale_only"):
        affine = Scale(affine.multiplier, affine.divisor)
    return affine, low, high


def compile_rules(tables, spec):
    columns, rules = tables[0].columns, spec["measures"]
    identifiers = spec["key"] + spec["batches"] + auto_batches(columns)
    dates = set(spec.get("date_columns", []))
    long = spec["mode"] == "long"
    value = spec["value"] if long else None
    structural = set()
    if long:
        identifiers.append(spec["analyte"])
        structural.update((spec["analyte"], spec["unit_column"]))
    if spec.get("deduplication") in ("authority", "authoritative"):
        demand(spec.get("authority_field") in columns and isinstance(spec.get("authority_order"), list)
               and spec["authority_order"], "Specify authority_field and authority_order")
    unknown = (set(identifiers) | set(rules) | dates | structural) - set(columns)
    demand(not unknown, "Unknown fields " + repr(sorted(unknown)))
    demand(not (set(identifiers) | dates | structural).intersection(rules),
           "Identifiers, dates and unit names cannot be numeric measures")
    extras, scales, bounds = [], {}, set()
    for field, rule in rules.items():
        at = columns.index(field)
        variants = [rule]
        if field == value:
            variants.extend(spec["units"].values())
        else:
            if "to_unit" in rule and not rule.get("from_unit"):
                _, unit = heading_parts(field)
                if unit:
                    rule["from_unit"] = unit
            if spec["mode"] == "aggregate" and re.search(
                    r"(?:^|[_\s])(sd|se|sem|std|stdev)(?:$|[_\s(])|标准差|标准误", field, re.I):
                rule.setdefault("scale_only", True)
                rule.setdefault("role", "spread")
            scales[field] = compile_scale(rule)
        if any("±" in (r[at] or "") for t in tables for _, _, r in t.records):
            rule.setdefault("spread", field + "_spread")
        if "spread" in rule:
            extras.append(rule["spread"])
        if any({"lod", "loq", "uloq"}.intersection(v) for v in variants) or any(
                (normalized(r[at]) or "").startswith(("<", ">")) for t in tables for _, _, r in t.records):
            bounds.add(field)
            extras.extend((field + "_bound", field + "_operator"))
    demand(len(set(columns + extras)) == len(columns + extras), "Derived column name collision")
    return list(dict.fromkeys(identifiers)) if spec["key"] else [], extras, scales, bounds


def long_rule(source, spec, cache):
    analyte = normalized(source[spec["analyte"]]) or ""
    unit = normalized(source[spec["unit_column"]]) or ""
    if (analyte, unit) not in cache:
        base = spec["measures"][spec["value"]]
        rule = {**base, **spec["units"].get(analyte, {})}
        unit_label = unit or rule.get("from_unit")
        if unit_label:
            rule["from_unit"] = unit_label
            rule.setdefault("to_unit", unit_label)
        if "spread" in base:
            rule["spread"] = base["spread"]
        cache[analyte, unit] = rule, compile_scale(rule)
    return analyte, cache[analyte, unit]


def shown(value, places):
    """Round the exact quotient only once, including halfway decimal ties."""
    if places is not None:
        count = int(places)
        rounded = Decimal(round(Fraction(value) * 10 ** count))
        sign, digits, _ = rounded.as_tuple()
        return format(Decimal((sign, digits, -count)), "f")
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def convert_number(value, affine, rule, trace, spread=False):
    """Keep the rational reading for identity and range checks, plus its display spelling."""
    ratio = Fraction(affine.multiplier) / Fraction(affine.divisor)
    shift = Fraction(0) if spread else Fraction(affine.shift)
    exact = Fraction(value) * ratio + shift
    if rule.get("places") is not None:
        text = shown(exact, rule["places"])
        if Fraction(text) != exact:
            trace["rounding"] = "half_even"
        return exact, text

    # Base-ten unit changes can move the decimal point directly in the
    # original coefficient. In particular 1.20 × 10⁻³ retains all three digits.
    sign, digits, exponent = value.as_tuple()
    factor = affine.multiplier.as_tuple()
    if not shift and affine.divisor == 1 and factor.digits == (1,):
        if not value:
            return exact, format(value, "f") if rule.get("decimal_mark", ".") == "." else "0"
        moved = Decimal((sign, digits, exponent + factor.exponent))
        return exact, format(moved, "f") if exponent < 0 else shown(moved, None)

    with localcontext() as ctx:
        # A terminating denominator 2**a * 5**b needs at most max(a,b)
        # fractional places. The bit length is a conservative upper bound.
        numerator = Decimal(exact.numerator)
        ctx.prec = max(100, len(numerator.as_tuple().digits) + exact.denominator.bit_length() + 2)
        ctx.rounding = ROUND_HALF_EVEN
        ctx.clear_flags()
        decimal_value = numerator / Decimal(exact.denominator)
        if ctx.flags[Inexact]:
            trace["rounding"] = "inexact_division"
        return exact, shown(decimal_value, None)


def interval(text, rule):
    """Only unambiguous paired endpoints, with optional open or closed bounds."""
    token = normalized(text) or ""
    bracketed = token.startswith(("[", "(")) and token.endswith(("]", ")"))
    if bracketed:
        token = token[1:-1]
    separator = r"\.\.|[~–—至;]|\s+-\s+"
    if bracketed and rule.get("decimal_mark") != ",":
        separator += "|,"
    parts = re.split(separator, token)
    if len(parts) == 2 and all(parts):
        return parts
    return None


def transform(raw, rule, scale):
    token = normalized(raw)
    if rule is not None:
        token = scientific(token, rule)
    endpoints = interval(token, rule) if rule is not None else None
    if endpoints:
        tokens = [scientific(part, rule) for part in endpoints]
        converted = [scalar(part, rule, scale) for part in tokens]
        left, right = [entry[0] for entry in converted]
        a, b = [as_decimal(part, rule.get("decimal_mark", ".")) for part in tokens]
        trace = {"spread_value": "", "spread_flag": ""}
        trace["interval_flags"] = "|".join(r["flag"] for r in (left, right))
        trace["rounding"] = left["rounding"] or right["rounding"]
        if a is None or b is None or not left["value"] or not right["value"]:
            trace.update(value="", flag="incomplete_interval")
        elif a > b:
            trace.update(value="", flag="reversed_interval")
        else:
            opening, closing = (token[0], token[-1]) if token[0] in "[(" else ("[", "]")
            trace.update(value=opening + left["value"] + ", " + right["value"] + closing,
                         flag="range" if "range" in trace["interval_flags"] else "valid")
        edges = (token[0], token[-1]) if token[0] in "[(" else ("[", "]")
        signature = ("interval", edges, *(pair[1] for pair in converted))
    else:
        trace, signature = scalar(token, rule, scale)
    trace["normalized"] = token
    return trace, signature


def scalar(raw, rule, scale):
    key = category(raw, rule or {})
    trace = {"flag": key, "value": "", "spread_value": "", "spread_flag": "", "rounding": ""}
    if rule is None:
        trace["value"] = "" if raw is None else raw
        return trace, ("text", raw)
    if key in ("below_limit", "above_limit"):
        limit = raw[1:].strip()
        label = limit.casefold() if limit.casefold() in ("lod", "loq", "uloq") else ""
        trace["bound_direction"] = raw[0]
        if label and rule.get(label) in (None, ""):
            return trace, (key, label, None)
        boundary = exact_setting(rule[label]) if label else as_decimal(limit, rule.get("decimal_mark", "."))
        exact, trace["bound"] = convert_number(boundary, scale[0], rule, trace)
        return trace, (key, label, exact)
    if key != "valid" and "±" not in (raw or ""):
        return trace, (key, raw)
    parts = [s.strip() for s in raw.split("±")]
    if len(parts) > 2:
        trace["flag"] = "corrupt"
        return trace, ("corrupt", raw)
    affine, low, high = scale
    dispersion = str(rule.get("role", "")).casefold() in {"sd", "se", "sem", "std", "stdev", "spread"}
    signature = []
    for i, part in enumerate(parts):
        flag_key, dest = ("spread_flag", "spread_value") if i else ("flag", "value")
        part = scientific(part, rule)
        status = category(part, rule)
        value = as_decimal(part, rule.get("decimal_mark", "."))
        if status == "valid" and (value is None or ((i or dispersion) and value < 0)):
            status = "corrupt"
        trace[flag_key] = status
        if status != "valid":
            signature.append((status, part))
            continue
        exact, trace[dest] = convert_number(value, affine, rule, trace, spread=bool(i))
        if not i and not low <= exact <= high:
            trace["flag"] = "range"
        signature.append(("numeric", exact))
    return trace, tuple(signature)


def as_csv(columns, records):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue().encode("utf-8")


AUDIT = ["dataset", "relation", "row", "line_end", "column", "field", "raw_field", "raw", "normalized",
         "analyte", "interval_flags", "value", "flag", "spread_field", "spread_value", "spread_flag",
         "from_unit", "to_unit", "molar_mass", "multiplier", "divisor", "offset", "rounding",
         "disposition", "output_row", "bound_field", "bound", "bound_direction", "operator_field"]
ROW_FIELDS = ["dataset", "relation", "row", "line_end", "disposition", "reason", "selected_dataset",
              "selected_relation", "selected_source_row", "output_row"]


def choose_rows(groups, spec):
    strategy = spec.get("deduplication", "equal")
    order = spec.get("authority_order", [])

    def priority(item):
        authority = item["raw"].get(spec.get("authority_field"))
        rank = order.index(authority) if strategy in ("authority", "authoritative") and authority in order else len(order)
        valid = sum(c["flag"] in ("valid", "range", "ambiguous_date", "above_limit", "below_limit")
                    and c["spread_flag"] in ("", "valid") for c in item["cells"])
        return (rank, -valid, json.dumps(item["raw"], ensure_ascii=False, sort_keys=True),
                item["dataset"], item["relation"] or "", item["row"])

    for group in groups.values():
        if len(group) < 2:
            continue
        equal = defaultdict(list)
        for item in group:
            equal[item["identity"]].append(item)
        different = len(equal) > 1
        if different and strategy in ("equal", "hold", "keep_conflicts"):
            for item in group:
                item.update(state="kept" if strategy == "keep_conflicts" else "conflict", reason="key_disagreement")
            continue
        for candidates in (equal.values() if strategy == "exact" else [group]):
            winner = min(candidates, key=priority)
            for item in candidates:
                item["winner"] = (winner["dataset"], winner["relation"], winner["row"])
                item["reason"] = strategy if different else "equivalent"
                if item is not winner:
                    item["state"] = "duplicate"


def clean(tables, spec):
    key, extras, scales, bounds = compile_rules(tables, spec)
    rows, cells, groups, cache = [], [], defaultdict(list), {}
    strategy = spec.get("deduplication", "equal")
    long = spec["mode"] == "long"
    columns = tables[0].columns
    flags = Counter()
    for table in tables:
        for start, end, originals in table.records:
            source = dict(zip(columns, originals))
            location = dict(dataset=table.name, relation=table.relation, row=start, line_end=end)
            result, identity, log = {}, [], []
            analyte = ""
            if long:
                analyte, (reading, reading_scale) = long_rule(source, spec, cache)
            for position, (field, raw) in enumerate(source.items(), 1):
                rule, scale = spec["measures"].get(field), scales.get(field)
                if long and field == spec["value"]:
                    rule, scale = reading, reading_scale
                trace, signature = transform(raw, rule, scale)
                if long and field == spec["unit_column"]:
                    target = reading.get("to_unit", trace["value"])
                    trace.update(value=target, from_unit=normalized(raw), to_unit=target)
                    signature = ("unit", target)
                elif rule is None:
                    date = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})", normalized(raw) or "")
                    if date and 1 <= int(date[1]) <= 12 and 1 <= int(date[2]) <= 12 and int(date[1]) != int(date[2]):
                        trace.update(flag="ambiguous_date", value=raw)
                        signature = ("date", raw)
                else:
                    if field in bounds:
                        trace.update(bound_field=field + "_bound", operator_field=field + "_operator")
                        result[trace["bound_field"]] = trace.get("bound", "")
                        result[trace["operator_field"]] = trace.get("bound_direction", "")
                    if "spread" in rule:
                        result[rule["spread"]] = trace["spread_value"]
                    affine = scale[0]
                    trace.update(from_unit=rule.get("from_unit", ""), to_unit=rule.get("to_unit", ""),
                                 molar_mass=rule.get("molar_mass", ""), multiplier=str(affine.multiplier),
                                 divisor=str(affine.divisor), offset=str(affine.shift),
                                 spread_field=rule.get("spread", ""))
                identity.append(signature)
                flags[trace["flag"]] += 1
                result[field] = trace["value"]
                trace.update(**location, analyte=analyte, column=position, field=field,
                             raw_field=table.format_info["raw_columns"][position-1], raw=raw)
                log.append(trace)
            cells.extend(log)
            item = dict(location, raw=source, clean=result, cells=log, identity=tuple(identity), state="kept", reason="")
            rows.append(item)
            if key:
                pk = tuple(result[column] for column in key)
                if any(category(v, {}) != "valid" for v in pk):
                    item.update(state="conflict", reason="incomplete_key")
                else:
                    groups[pk].append(item)
            elif strategy == "exact":
                groups[item["identity"]].append(item)

    choose_rows(groups, spec)
    kept, conflicts, lineage = [], [], []
    metadata = []
    for name in ("source_row", "reason", "source_dataset", "source_relation"):
        while name in columns + metadata:
            name = "_" + name
        metadata.append(name)
    for row in rows:
        coordinate = ""
        if row["state"] == "kept":
            kept.append(row["clean"])
            coordinate = str(len(kept) + 1)
        elif row["state"] == "conflict":
            origin = [row["row"], row["reason"], row["dataset"], row["relation"]]
            conflicts.append({**row["raw"], **dict(zip(metadata, origin))})
        winner = row.get("winner", ("", "", ""))
        location = {k: row[k] for k in ROW_FIELDS[:4]}
        lineage.append(dict(location, disposition=row["state"], reason=row["reason"], selected_dataset=winner[0],
                            selected_relation=winner[1], selected_source_row=winner[2], output_row=coordinate))
        for trace in row["cells"]:
            trace.update(disposition=row["state"], output_row=coordinate)

    notices = []
    for name, rule in list(spec["measures"].items()) + [(k[0], r) for k, (r, _) in cache.items()]:
        if not rule.get("allow_zero_as_missing") and any(
                as_decimal(token, rule.get("decimal_mark", ".")) == 0 or as_decimal(token) == 0
                for token in rule.get("sentinels", [])):
            notices.append(f"{name} lists 0 as missing. A true zero is preserved.")
    if flags["ambiguous_date"]:
        notices.append(f'{flags["ambiguous_date"]} ambiguous date values retain their original spelling.')
    if flags["range"]:
        notices.append(f'{flags["range"]} out-of-range measurements were flagged and retained.')
    if conflicts:
        notices.append(f"{len(conflicts)} rows have missing or conflicting keys. See conflicts.csv.")
    products = quality_ledgers(cells, lineage, spec)
    counts = {name: sum(1 for _ in csv.DictReader(io.StringIO(data.decode("utf8"))))
              for name, data in products.items()}
    if counts["duplicates.csv"]:
        notices.append(f'{counts["duplicates.csv"]} rows participated in duplicate decisions.')
    if counts["outliers.csv"]:
        notices.append(f'{counts["outliers.csv"]} potential outliers were retained for field review.')
    if counts["invalid_numeric.csv"]:
        notices.append(f'{counts["invalid_numeric.csv"]} invalid measurements or components need review.')
    if counts["missing.csv"]:
        notices.append("Missing and censored readings are recorded without imputation.")
    stats = {"dataset": tables[0].name if len(tables) == 1 else [t.name for t in tables],
             "relation": tables[0].relation if len(tables) == 1 else None,
             "sources": spec["sources"], "mode": spec["mode"], "deduplication": strategy,
             "warnings": list(dict.fromkeys(notices)), "effective_key": key,
             "input_rows": len(rows), "retained": len(kept), "duplicates": len(rows)-len(kept)-len(conflicts),
             "quarantined": len(conflicts), "source_cells": len(cells), "flags": dict(flags),
             "conflict_row_column": metadata[0], "conflict_reason_column": metadata[1],
             "conflict_source_columns": metadata[2:], "quality_ledgers": counts,
             "transforms": spec["measures"]}
    if long:
        stats["analyte_units"] = [{"analyte": a, "from_unit": u, "to_unit": rule.get("to_unit", u)}
                                  for (a, u), (rule, _) in sorted(cache.items())]
    data, audit = as_csv(columns + extras, kept), as_csv(AUDIT, cells)
    products.update({"row_lineage.csv": as_csv(ROW_FIELDS, lineage),
                     "conflicts.csv": as_csv(columns + metadata, conflicts), "cell_audit.csv": audit})
    if spec["mode"] == "aggregate":
        products["summary.csv"] = data
    for name, content in ((spec.get("table_name", "cleaned.csv"), data),
                          (spec.get("lineage_name", "cell_lineage.csv"), audit)):
        demand(name.lower().endswith(".csv") and all(name.casefold() != k.casefold() or
               (name == k and products[k] is content) for k in products), "Export collision: " + name)
        products[name] = content
    return products, stats


def quality_ledgers(cells, lineage, spec):
    from statistics import median
    fields = ["dataset", "relation", "row", "line_end", "column", "field", "analyte", "raw", "flag", "value",
              "from_unit", "to_unit", "bound", "bound_direction", "disposition", "output_row"]
    rows = {"missing.csv": [], "invalid_numeric.csv": [], "outliers.csv": []}
    samples = defaultdict(list)
    for cell in cells:
        quality = {k: cell.get(k, "") for k in fields}
        flag = cell["flag"]
        if flag in {"empty", "missing", "sentinel", "not_detected", "below_limit", "above_limit", "sql_null"}:
            rows["missing.csv"].append(quality)
        elif flag in {"corrupt", "incomplete_interval", "reversed_interval"} and cell["field"] in spec["measures"]:
            rows["invalid_numeric.csv"].append(quality)
        if cell.get("spread_flag") not in (None, "", "valid"):
            status = cell["spread_flag"]
            target = "invalid_numeric.csv" if status == "corrupt" else "missing.csv"
            rows[target].append(dict(quality, field=cell["spread_field"], flag=status, value=cell["spread_value"]))
        if (cell["field"] in spec["measures"] and cell["disposition"] == "kept"
                and flag in {"valid", "range"} and not cell.get("interval_flags")):
            group = cell["field"], cell["analyte"], cell["to_unit"]
            samples[group].append((Fraction(Decimal(cell["value"])), quality))
    for items in samples.values():
        if len(items) < 4:
            continue
        ordered = sorted(v for v, _ in items)
        center = median(ordered)
        mad = median([abs(v-center) for v in ordered])

        def quartile(at):
            position = Fraction((len(ordered)-1) * at, 4)
            lo = int(position)
            return ordered[lo] + (ordered[lo+1]-ordered[lo]) * (position-lo)

        lower, upper = quartile(1), quartile(3)
        stretch = Fraction(3, 2) * (upper-lower)
        for value, item in items:
            tukey = not lower-stretch <= value <= upper+stretch
            z = Fraction("0.67448975") * (value-center)/mad if mad else None
            if tukey or z is not None and abs(z) > Fraction(7, 2):
                shown_z = str(Decimal(z.numerator) / Decimal(z.denominator)) if z is not None else ""
                rows["outliers.csv"].append(dict(item, tukey=tukey, modified_z=shown_z))
    output = {name: as_csv(fields + (["tukey", "modified_z"] if name == "outliers.csv" else []), records)
              for name, records in rows.items()}
    output["invalid.csv"] = output["invalid_numeric.csv"]
    output["duplicates.csv"] = as_csv(ROW_FIELDS, [r for r in lineage if r["reason"] and r["reason"] != "incomplete_key"])
    return output


def reopen(path):
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def reconcile(out, tables, stats):
    raw_rows = {(t.name, t.relation or "", str(start)): [v or "" for v in values]
                for t in tables for start, _, values in t.records}
    lineage = reopen(child(out, "row_lineage.csv"))
    unseen = set(raw_rows)
    quarantined, kept, duplicates = set(), set(), 0
    for row in lineage:
        key = row["dataset"], row["relation"], row["row"]
        demand(key in unseen, "Row provenance mismatch", Unresolved)
        unseen.remove(key)
        state = row["disposition"]
        if state == "kept":
            kept.add(int(row["output_row"]))
        elif state == "conflict":
            quarantined.add(key)
        else:
            chosen = row["selected_dataset"], row["selected_relation"], row["selected_source_row"]
            demand(state == "duplicate" and chosen in raw_rows and chosen != key, "Bad duplicate lineage", Unresolved)
            duplicates += 1
    demand(not unseen and kept == set(range(2, stats["retained"]+2)) and
           duplicates == stats["duplicates"] and len(quarantined) == stats["quarantined"],
           "Row accounting discrepancy", Unresolved)
    dataset, relation = stats["conflict_source_columns"]
    for record in reopen(child(out, "conflicts.csv")):
        key = record[dataset], record[relation], record[stats["conflict_row_column"]]
        demand(key in quarantined and record[stats["conflict_reason_column"]] and
               [record[c] for c in tables[0].columns] == raw_rows[key], "Conflict provenance mismatch", Unresolved)
        quarantined.remove(key)
    demand(not quarantined, "Missing conflict record", Unresolved)


def narrative(stats):
    lines = ["# Field measurement audit", "",
             f"Read {stats['input_rows']} records from {stats['dataset']}. The {stats['deduplication']} policy "
             f"retained {stats['retained']}, merged {stats['duplicates']} and quarantined {stats['quarantined']}.",
             "", "Effective keys are " + (", ".join(stats["effective_key"]) or "unspecified. Each row is independent") + ".", "",
             "| Cell status | Count |", "|---|---:|"]
    lines.extend(f"| {name} | {count} |" for name, count in sorted(stats["flags"].items()))
    lines.extend(["", "| Measurement | Original unit | Output unit | Decimal places |", "|---|---|---|---|"])
    for name, rule in stats["transforms"].items():
        lines.append(f"| {name} | {rule.get('from_unit', 'unspecified')} | {rule.get('to_unit', 'unchanged')} | "
                     f"{rule.get('places', 'unspecified')} |")
    lines.extend(["", "Bounds describe censored observations. A temperature offset applies only to the central reading.", ""])
    lines.extend("- " + notice for notice in stats["warnings"])
    return ("\n".join(lines) + "\n").encode("utf-8")


def inventory(raw, work, files, case, staged=False):
    initial, overview = draft(raw, files, case)
    overview["staged"] = staged
    save(child(work, "intake.json"), overview)
    plan = starter(initial, overview)
    save(child(work, "ledger.starter.json"), plan)
    lines = ["# Crop trial inventory", "", f"Found {len(overview['tables'])} candidate tables.", ""]
    for p in overview["tables"]:
        label = p["dataset"] + (" / " + p["relation"] if p["relation"] else "")
        lines.extend([f"## {label}", "", f"{p['layout']} · {p['row_count']} rows · {p['encoding']}",
                      "", "Columns — " + ", ".join(p["columns"])])
        units = p.get("observed_units", p["units"])
        if units:
            lines.append("Observed units — " + json.dumps(units, ensure_ascii=False))
        lines.append("")
    lines.extend(f"- {name} — {issue}" for name, issue in overview["unreadable"].items())
    keys, paths = delivery.requirements(case.get("output_contract", {}), mandatory_only=True)
    lines.extend(["", "Required fields — " + ", ".join(sorted(keys)),
                  "Required files — " + ", ".join(sorted(paths)), ""])
    save(child(work, "ledger_digest.md"), "\n".join(lines).encode("utf8"))
    return initial, plan


def check_edition(raw, work, out, tables, stats, full, products):
    """Reopen published bytes, independently check raw coordinates and recompute rational values."""
    for name, content in products.items():
        path = child(out, name)
        demand(path.is_file() and path.read_bytes() == content, "Missing or edited output " + name, Unresolved)
    reader = importlib.util.spec_from_file_location("recheck_ledger", Path(__file__).with_name("recheck_ledger.py"))
    review = importlib.util.module_from_spec(reader)
    reader.loader.exec_module(review)
    try:
        with tempfile.TemporaryDirectory(dir=work) as temp:
            mirror = Path(temp)
            for name, content in full.items():
                if name.endswith(".csv"):
                    save(child(mirror, name), content)
            review.verify(raw, work, mirror)
            reconcile(mirror, tables, stats)
    except Exception as exc:
        raise Unresolved("Independent verification failed. " + str(exc)) from exc


def publish(out, products, prior, allowed):
    """Retire only obsolete files whose bytes still match our own last edition."""
    obsolete = {}
    for name, digest in prior.get("exports", {}).items():
        if name not in products and name != "result.json":
            path = child(out, name)
            if path.is_file() and sha(path.read_bytes()) == digest:
                obsolete[name] = path
    if allowed is not None:
        unexpected = set(delivery.file_map(out)) - allowed - obsolete.keys()
        demand(not unexpected, "Unexpected file outside allowed_files: " + ", ".join(sorted(unexpected)), Unresolved)
    for name, content in products.items():
        save(child(out, name), content)
    for path in obsolete.values():
        path.unlink(missing_ok=True)


def execute(args, ctx, result):
    raw, work, out = ctx["source"], ctx["work"], ctx["publish"]
    files, case, allowed = ctx["sources"], ctx["case"], ctx["allowed"]
    checking = args.stage in ("verify", "finalize")
    intake, lock, edition = (child(work, k) for k in ("intake.json", "clean_spec.json", "release.json"))
    if args.stage == "inspect" or (args.stage == "init" and not files):
        inventory(raw, work, files, case)
        print("Review ledger_digest.md, ledger.starter.json and intake.json in", work)
        return 0
    if args.stage == "finalize" and not lock.is_file():
        demand(not ctx["seal"].is_file() or not read(ctx["seal"]).get("legacy_plan"),
               "Missing approved scientific plan", Unresolved)
        return delivery.standalone(ctx, result)

    contract = case.get("output_contract", {})
    fields, required = commitments(contract)
    extra, paths = commitments({k: case[k] for k in ("required_files", "required_fields") if k in case})
    fields.update(extra)
    required.update(paths)
    for path in required:
        delivery.contract_name(path)
    report = dict.fromkeys(fields)
    report.update(case_id=case["case_id"], status="partial", accounting={}, issues=[], exports={})
    release = delivery.Receipt(result, report, required, save, contract)
    release.publish_root, release.sources = out, files
    try:
        supplied = delivery.safe_root(args.plan) if args.plan else None
        if not checking:
            release.save()
        if args.stage == "init":
            initial, _ = inventory(raw, work, files, case, staged=True)
            save(lock, read(supplied) if supplied else initial)
            release.save()
            return 0
        if checking:
            demand(intake.is_file() and lock.is_file() and edition.is_file(), "Build an edition first", Unresolved)
            if supplied:
                demand(payload(read(supplied)) == payload(read(lock)), "Verification requires the approved plan", Unresolved)
        elif not supplied and (work / "plan.json").is_file():
            supplied = child(work, "plan.json")
        overview = read(intake) if intake.is_file() else {}
        staged = args.stage == "build" and not supplied and overview.get("staged", False)
        if checking or staged:
            demand(overview.get("fingerprints") == files, "Source drift since intake", Unresolved)
        elif overview.get("fingerprints") != files or overview.get("staged"):
            _, suggestion = inventory(raw, work, files, case)
            if not supplied and not lock.exists():
                save(lock, suggestion)
        if not checking:
            if supplied:
                demand(supplied.is_file(), "Plan file not found")
                if supplied != lock:
                    save(lock, supplied.read_bytes())
            elif not lock.is_file():
                demand((raw / "workorder.json").is_file() or case.get("workorder"),
                       "Write the reviewed plan and pass --plan FILE", Unresolved)
                save(lock, draft(raw, files, case)[0])
        approved = lock.read_bytes()
        spec = work_order(read(lock))
        for option in ("table_name", "lineage_name"):
            if option in spec:
                child(out, spec[option])
        demand(set(spec["responses"]) <= fields - delivery.SYSTEM_FIELDS, "Unexpected or protected response key")
        delivery.protect(spec["responses"])
        report.update(spec["responses"])
        tables = load_tables(raw, spec)
        with localcontext() as arithmetic:
            arithmetic.prec = 80
            arithmetic.rounding = ROUND_HALF_EVEN
            full, stats = clean(tables, spec)
        report["accounting"] = stats
        report["warnings"] = stats["warnings"]
        full["report.md"] = narrative(stats)
        full["summary.json"] = payload(stats)
        full["clean_spec.json"] = approved
        full["reproduce.py"] = delivery.replay(Path(__file__).name, lock.name, approved, files)
        report.update(delivery.bind_products(case, spec, full, stats))
        products = {k: v for k, v in full.items() if allowed is None or k in allowed}
        demand(products.keys() - {"clean_spec.json", "reproduce.py"}, "No scientific product allowed", Unresolved)
        demand(not (required - products.keys() - {"result.json"}),
               "Unbound or excluded files: " + ", ".join(sorted(required - products.keys() - {"result.json"})), Unresolved)
        demand(allowed is None or required <= allowed, "Required file excluded by allowed_files", Unresolved)
        report["exports"] = {name: sha(data) for name, data in products.items()}
        release.expected.update(products)
        stamp = {"work_order": sha(approved), "exports": report["exports"], "sources": files}
        resolved = child(work, "resolved_plan.json")
        effective = {"work_order": stamp["work_order"], "spec": spec}
        if checking:
            demand(read(edition) == stamp and read(resolved) == effective, "Work order or edition changed", Unresolved)
            if allowed is not None:
                demand(not set(delivery.file_map(out)) - allowed, "Unexpected file outside allowed_files", Unresolved)
            release.refresh()
            prior = delivery.original(read(result))
            demand(prior.get("status") in ("partial", "completed"), "Invalid result state", Unresolved)
            prior["status"] = "partial"
            demand(payload(prior) == payload(report), "Result fields have drifted", Unresolved)
        else:
            save(resolved, effective)
            publish(out, products, read(edition) if edition.is_file() else {}, allowed)
            save(edition, stamp)
        if not staged:
            check_edition(raw, work, out, tables, stats, full, products)
            report["status"] = "completed"
        demand(fingerprints(raw) == files, "Source changed during cleaning", Unresolved)
        status = release.save(final=True)
        if status:
            print("Check output_contract_check.needs_agent_mapping and missing_files in", result, file=sys.stderr)
        else:
            print(f"{report['status']} | rows {stats['input_rows']} | retained {stats['retained']} | "
                  f"duplicates {stats['duplicates']} | quarantined {stats['quarantined']} | {result}")
        return status
    except Exception as exc:
        report["issues"].append(str(exc))
        report["status"] = "partial"
        release.save()
        raise


def main():
    parser = argparse.ArgumentParser(description="Clean crop trial observations and audit every source coordinate.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for verb, help_text in (("inspect", "Profile real inputs and suggest a plan"),
                            ("build", "Clean, verify and publish a reviewed plan"),
                            ("run", "Build and verify in one pass"),
                            ("verify", "Reopen the edition and independently check measurements"),
                            ("init", "Prepare the legacy staged workflow"),
                            ("finalize", "Recheck an edition and supply missing contract values")):
        command = commands.add_parser(verb, help=help_text, description=help_text, allow_abbrev=False)
        command.add_argument("--source", "--input", type=Path, default=Path("/input"))
        command.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        command.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
        command.add_argument("--plan", "--spec", type=Path, help="Reviewed JSON measurement plan")
        command.add_argument("--finalize-values", type=Path, help="Additional evidenced JSON answers")
    argv = sys.argv[1:]
    if argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    args = parser.parse_args(argv)
    try:
        raw, work, out = map(delivery.safe_root, (args.source, args.scratch, args.publish))
        for a, b in ((raw, work), (work, out), (raw, out)):
            demand(not a.is_relative_to(b) and not b.is_relative_to(a), "Directories must be disjoint")
        for root in (work, out):
            for path in root.rglob("*"):
                demand(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)(), "Linked path")
        sources = delivery.file_map(raw)
        case = delivery.read_object(raw / "case.json") if "case.json" in sources else {}
        case.setdefault("case_id", "local")
        allowed = delivery.permitted(case)
        receipt = child(out if allowed is None or "result.json" in allowed else work, "result.json")
        seal = child(work, "delivery_record.json")
        values = {}
        if seal.is_file() and args.stage in ("verify", "finalize"):
            saved = delivery.read_object(seal)
            if sources == saved["sources"]:
                values.update(saved["values"])
        if args.finalize_values:
            overlay = delivery.safe_root(args.finalize_values)
            if overlay.exists():
                values.update(delivery.read_object(overlay))
        demand(not delivery.SYSTEM_FIELDS.intersection(values), "Computed receipt fields are protected")
        ctx = {"source": raw, "work": work, "publish": out, "case": case, "allowed": allowed, "seal": seal,
               "values": values, "sources": sources, "verb": args.stage, "entry": "furrow_cells"}
        delivery._CONTEXT = ctx
        return execute(args, ctx, receipt)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, ArithmeticError, LookupError,
            csv.Error, sqlite3.Error, Unresolved) as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage in ("verify", "finalize") or isinstance(exc, Unresolved) else 2
    finally:
        delivery._CONTEXT = None


if __name__ == "__main__":
    sys.exit(main())
