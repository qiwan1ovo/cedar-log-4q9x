import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import argparse
import importlib.util
import codecs
import csv
import hashlib
import io
import json
import re
import sqlite3
import subprocess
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


def validate(spec):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    issue = next(Draft202012Validator(read(SCHEMA)).iter_errors(spec), None)
    if issue:
        raise ValueError(f"{issue.json_path} {issue.message}")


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
        self.columns = [normalized(c) for c in self.columns]
        demand(self.columns and all(c.strip() for c in self.columns), "Missing field name")
        demand(len(self.columns) == len(set(self.columns)), "Duplicate field name")
        for start, end, cells in self.records:
            demand(len(cells) == len(self.columns), f"{self.name} lines {start}-{end}: wrong field count")


def decode(data, setting):
    for mark, codec in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                        (codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
                        (codecs.BOM_UTF16_BE, "utf-16")):
        if data.startswith(mark):
            demand(setting in (None, codec) or codec == "utf-8-sig" and setting == "utf-8",
                   "Encoding conflicts with BOM")
            return data.decode(codec), codec, mark.hex(), False
    if setting:
        return data.decode(setting), setting, "", False
    try:
        return data.decode("utf-8"), "utf-8", "", False
    except UnicodeDecodeError:
        for codec in ("gb18030", "cp1252", "latin-1"):
            try:
                return data.decode(codec), codec, "", True
            except UnicodeDecodeError:
                continue
    raise ValueError("Unknown source encoding")


def delimited(path, name, order):
    text, codec, bom, provisional = decode(path.read_bytes(), order.get("encoding"))
    delim = order.get("separator")
    if not delim:
        default = {".tsv": "\t", ".tab": "\t", ".psv": "|"}.get(path.suffix.lower(), ",")
        head = text.partition("\n")[0]
        widths = {d: len(next(csv.reader([head], delimiter=d), [])) for d in (",", "\t", ";", "|")}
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


def as_decimal(text, mark="."):
    token = normalized(str(text)).replace("−", "-")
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
    if unit and token.endswith(unit):
        token = token[:-len(unit)].strip()
    match = re.fullmatch(r"([+−-]?(?:\d+(?:[.,]\d*)?|[.,]\d+))\s*[×x·]\s*10\s*\^?([⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹+−\d-]+)", token)
    if match:
        exponent = match[2].translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
        return match[1] + "e" + exponent
    return token


def category(raw, rule):
    if raw is None:
        return "sql_null"
    token = normalized(raw)
    folded = token.casefold()
    if not token:
        return "empty"
    if folded in ("nd", "n.d.", "not detected", "未检出"):
        return "not_detected"
    if re.fullmatch(r"<\s*(?:lod|loq|[+]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:e[+-]?\d+)?)", folded):
        return "below_limit"
    if re.fullmatch(r">\s*(?:uloq|[+]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:e[+-]?\d+)?)", folded):
        return "above_limit"
    if as_decimal(token, rule.get("decimal_mark", ".")) == 0:
        return "valid"
    if folded in ("na", "n/a", "null", "缺失"):
        return "missing"
    if as_decimal(token, rule.get("decimal_mark", ".")) == -999 or token in (normalized(str(v)) for v in rule.get("sentinels", ())):
        return "sentinel"
    if GARBLED.search(raw):
        return "corrupt"
    return "valid"


def profile(table, spec):
    fields = {}
    for pos, field in enumerate(table.columns):
        counts = Counter()
        zeros = pairs = numeric = intervals = 0
        rule = spec["measures"].get(field, {})
        for _, _, cells in table.records:
            raw = normalized(cells[pos])
            entry = raw.split("±", 1)[0] if raw is not None else None
            entry = scientific(entry, rule)
            tag = category(entry, rule)
            pairs += "±" in (raw or "")
            if tag == "valid":
                center = as_decimal(entry, rule.get("decimal_mark", "."))
                zeros += center == 0
                numeric += center is not None
                if field in spec["measures"] and center is None:
                    if interval(entry, rule):
                        intervals += 1
                    else:
                        tag = "corrupt"
            counts[tag] += 1
        fields[field] = {"tokens": dict(counts), "zero_count": zeros,
                         "plus_minus_count": pairs, "interval_count": intervals, "numeric_candidates": numeric}
    return dict(table.format_info, dataset=table.name, relation=table.relation,
                row_count=len(table.records), fields=fields)


def auto_batches(columns):
    return [field for field in columns if BATCH.fullmatch(field.strip())]


def draft(raw, files, case):
    delivery.read_text((raw / "task.md"))
    if "environment/resources.yaml" in files:
        delivery.read_text((raw / "environment/resources.yaml"))
    instructions = case.get("workorder", {})
    if "workorder.json" in files:
        standalone = read(raw / "workorder.json")
        demand(not instructions or standalone == instructions, "Conflicting work orders")
        instructions = standalone
    spec = {"dataset": None, "relation": None, "mode": "records", "key": [], "batches": [],
            "encoding": None, "separator": None, "measures": {}, "responses": {}}
    spec.update(instructions)
    validate(spec)
    profiles, failures = [], {}
    for name in sorted(files):
        source = child(raw, name)
        ext = source.suffix.lower()
        try:
            if ext in SQL:
                profiles.extend(profile(t, spec) for t in database(source, name))
            elif ext in DELIMITED:
                opts = spec if spec["dataset"] in (None, name) else {}
                profiles.append(profile(delimited(source, name, opts), spec))
        except (ValueError, csv.Error, sqlite3.Error) as exc:
            failures[name] = str(exc)
    eligible = [p for p in profiles if spec["dataset"] in (None, p["dataset"])
                and spec["relation"] in (None, p["relation"])]
    if len(eligible) == 1 and (spec["dataset"] or not failures):
        chosen = eligible[0]
        spec["dataset"], spec["relation"] = chosen["dataset"], chosen["relation"]
        spec["batches"] = list(dict.fromkeys(spec["batches"] + auto_batches(chosen["fields"])))
        for name, rule in spec["measures"].items():
            if chosen["fields"].get(name, {}).get("plus_minus_count"):
                rule.setdefault("spread", name + "_spread")
    validate(spec)
    return spec, {"fingerprints": files, "tables": profiles, "unreadable": failures}


def select_table(raw, spec):
    name = spec["dataset"]
    demand(name, "Choose a dataset from intake.json", Unresolved)
    source = child(raw, name)
    ext = source.suffix.lower()
    if ext in SQL:
        demand(spec["relation"], "Choose a database relation", Unresolved)
        table = next(database(source, name, spec["relation"]), None)
        demand(table is not None, "Unknown relation")
    else:
        demand(ext in DELIMITED and spec["relation"] is None, "Invalid delimited source")
        table = delimited(source, name, spec)
    demand(not table.format_info["confirm_encoding"], "Set the confirmed input encoding", Unresolved)
    demand(table.records, "The selected table has no data rows", Unresolved)
    return table


# Multipliers reference grams, moles, litres, metres and square metres.
UNITS = {spelling: (dimension, exponent) for dimension, prefixes in {
    "mass": {"kg": 3, "g": 0, "mg": -3, "µg": -6, "ng": -9, "t": 6},
    "amount": {"mol": 0, "mmol": -3, "µmol": -6, "nmol": -9},
    "volume": {"L": 0, "mL": -3, "µL": -6, "m³": 3},
    "length": {"m": 0, "cm": -2, "mm": -3, "µm": -6, "km": 3},
    "area": {"ha": 4, "m²": 0, "cm²": -4, "mm²": -6},
    "pressure": {"Pa": 0, "kPa": 3, "MPa": 6},
    "count": {"1": 0},
    "power": {"W": 0, "mW": -3, "µW": -6, "kW": 3, "MW": 6},
}.items() for spelling, exponent in prefixes.items()}


def components(unit):
    text = normalized(unit).replace("μ", "µ").replace("ug", "µg").replace("umol", "µmol")
    text = {"M": "mol/L", "mM": "mmol/L", "µM": "µmol/L", "uM": "µmol/L",
            "nM": "nmol/L", "%": "g/100g"}.get(text, text)
    text = re.sub(r"[\s·]+([A-Za-zµ]+)(?:⁻¹|\^-1|-1)$", r"/\1", text)
    text = re.sub(r"[\s·]*([a-zA-Zµ]+)(?:⁻²|\^-2|-2)$", r"/\1²", text)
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
    shift: Decimal = Decimal(0)


def conversion(rule):
    a, b = rule.get("from_unit"), rule.get("to_unit")
    if a == b:
        demand("molar_mass" not in rule, "No molar mass applies to this conversion")
        return Scale()
    if {a, b} == {"K", "°C"}:
        demand("molar_mass" not in rule, "No molar mass applies to temperature")
        return Scale(shift=Decimal("-273.15" if a == "K" else "273.15"))
    src, base_a, pow_a = components(a)
    dst, base_b, pow_b = components(b)
    demand(base_a == base_b, "Incompatible unit denominators")
    factor = Decimal(1).scaleb(pow_a - pow_b)
    if src == dst:
        demand("molar_mass" not in rule, "Molar mass only converts amount and mass")
        return Scale(factor)
    demand({src, dst} == {"mass", "amount"}, "Incompatible physical units")
    mw = exact_setting(rule.get("molar_mass", "0"))
    demand(mw > 0, "Supply a positive molar_mass in g/mol")
    if src == "amount":
        sign, digits, exponent = mw.as_tuple()
        return Scale(Decimal((sign, digits, exponent + pow_a - pow_b)))
    return Scale(factor, mw)


def compile_rules(table, spec):
    rules = spec["measures"]
    identifiers = list(dict.fromkeys(spec["key"] + spec["batches"] + auto_batches(table.columns)))
    dates = set(spec.get("date_columns", []))
    demand(not dates.intersection(rules), "Date fields cannot be numeric measures")
    if spec.get("deduplication") == "authoritative":
        demand(spec.get("authority_field") in table.columns and spec.get("authority_order"),
               "Specify authority_field and authority_order")
    unknown = (set(identifiers) | set(rules) | dates) - set(table.columns)
    demand(not unknown, "Unknown fields " + repr(sorted(unknown)))
    demand(not set(identifiers).intersection(rules), "Identifiers must stay as strings")
    scales, spreads = {}, []
    for field, rule in rules.items():
        if "spread" not in rule and any("±" in (cells[table.columns.index(field)] or "")
                                       for _, _, cells in table.records):
            rule = dict(rule, spread=field + "_spread")
            rules[field] = rule
        if "spread" in rule:
            extra = rule["spread"]
            demand(extra not in table.columns + spreads, "Spread field collides with " + extra)
            spreads.append(extra)
        if "lod" in rule or "uloq" in rule or any(
                category(scientific(values[table.columns.index(field)], rule), rule) in ("below_limit", "above_limit")
                for _, _, values in table.records):
            extra = field + "_bound"
            demand(extra not in table.columns + spreads, "Bound field collision " + extra)
            spreads.append(extra)
        if "lod" in rule and "uloq" in rule:
            demand(exact_setting(rule["lod"]) <= exact_setting(rule["uloq"]), "Reversed detection limits")
        low = exact_setting(rule["minimum"]) if "minimum" in rule else Decimal("-Infinity")
        high = exact_setting(rule["maximum"]) if "maximum" in rule else Decimal("Infinity")
        demand(low <= high, "Reversed quality bounds")
        scales[field] = (conversion(rule), low, high)
    return identifiers if spec["key"] else [], spreads, scales


def shown(value, places):
    if places is None:
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    quantum = Decimal(1).scaleb(-int(places))
    return format(value.quantize(quantum, rounding=ROUND_HALF_EVEN), "f")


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
        converted = [scalar(part, rule, scale) for part in endpoints]
        left, right = [entry[0] for entry in converted]
        trace = dict(left)
        trace["interval_flags"] = "|".join(r["flag"] for r in (left, right))
        trace["rounding"] = left["rounding"] or right["rounding"]
        if not left["value"] or not right["value"]:
            trace.update(value="", flag="incomplete_interval")
        elif as_decimal(endpoints[0], rule.get("decimal_mark", ".")) > as_decimal(
                endpoints[1], rule.get("decimal_mark", ".")):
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
        direction = "<" if key == "below_limit" else ">"
        limit = raw[1:].strip()
        if limit.casefold() in ("lod", "loq", "uloq"):
            limit = str(rule.get("lod" if direction == "<" else "uloq", ""))
            mark = "."
        else:
            mark = rule.get("decimal_mark", ".")
        trace["bound_direction"] = direction
        if limit:
            boundary = as_decimal(limit, mark)
            demand(boundary is not None, "Invalid detection limit")
            affine = scale[0]
            with localcontext() as ctx:
                ctx.prec = max(100, sum(len(x.as_tuple().digits) + abs(x.as_tuple().exponent)
                                       for x in (boundary, affine.multiplier, affine.divisor, affine.shift))
                               + int(rule.get("places", 0)) + 40)
                ctx.clear_flags()
                trace["bound"] = shown(boundary * affine.multiplier / affine.divisor + affine.shift, rule.get("places"))
                if ctx.flags[Inexact]:
                    trace["rounding"] = "half_even" if "places" in rule else "inexact_division"
        return trace, (key, raw)
    if key != "valid" and "±" not in (raw or ""):
        return trace, (key, raw)
    parts = [s.strip() for s in raw.split("±")]
    if len(parts) > 2:
        trace["flag"] = "corrupt"
        return trace, ("corrupt", raw)
    affine, low, high = scale
    signature = []
    for i, part in enumerate(parts):
        flag_key, dest = ("spread_flag", "spread_value") if i else ("flag", "value")
        part = scientific(part, rule)
        status = category(part, rule)
        value = as_decimal(part, rule.get("decimal_mark", "."))
        if status == "valid" and (value is None or (i and value < 0)):
            status = "corrupt"
        trace[flag_key] = status
        if status != "valid":
            signature.append((status, part))
            continue
        signature.append(("numeric", value))
        with localcontext() as arithmetic:
            # Reserve room for sub-unit digits, affine offsets, large coefficients,
            # requested trailing zeros and terminating quotients of powers of 2 or 5.
            operands = (value, affine.multiplier, affine.divisor, affine.shift)
            span = sum(len(d.as_tuple().digits) + abs(d.as_tuple().exponent) for d in operands)
            extra = affine.divisor.as_integer_ratio()[0].bit_length()
            arithmetic.prec = max(80, span + extra + int(rule.get("places", 0)) + 8)
            arithmetic.clear_flags()
            converted = value * affine.multiplier / affine.divisor
            if not i:
                converted += affine.shift
                if not low <= converted <= high:
                    trace["flag"] = "range"
            trace[dest] = shown(converted, rule.get("places"))
            if arithmetic.flags[Inexact]:
                trace["rounding"] = "half_even" if "places" in rule else "inexact_division"
    # Compare numeric inputs before display rounding. Every row shares the same scale.
    return trace, tuple(signature)


def as_csv(columns, records):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue().encode("utf-8")


AUDIT = ["dataset", "relation", "row", "line_end", "column", "field", "raw_field", "raw", "normalized", "interval_flags", "value",
         "flag", "spread_field", "spread_value", "spread_flag", "from_unit", "to_unit", "molar_mass",
         "multiplier", "divisor", "offset", "rounding", "disposition", "output_row", "bound_field", "bound", "bound_direction"]


def clean(table, spec):
    key, spreads, scales = compile_rules(table, spec)
    rows, cells, groups = [], [], defaultdict(list)
    strategy = spec.get("deduplication", "equal")
    notices = [f"{name} lists 0 as missing. A true zero is preserved."
               for name, rule in spec["measures"].items()
               if any(as_decimal(token, rule.get("decimal_mark", ".")) == 0 for token in rule.get("sentinels", []))]
    flags = Counter()
    for start, end, originals in table.records:
        source = dict(zip(table.columns, originals))
        result, identity, log = {}, [], []
        for position, (field, raw) in enumerate(source.items(), 1):
            rule = spec["measures"].get(field)
            trace, signature = transform(raw, rule, scales.get(field))
            if rule is None:
                date = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})", normalized(raw) or "")
                if date and 1 <= int(date[1]) <= 12 and 1 <= int(date[2]) <= 12 and int(date[1]) != int(date[2]):
                    trace["flag"] = "ambiguous_date"
                    trace["value"] = raw
                    signature = ("date", raw)
            identity.append(signature)
            flags[trace["flag"]] += 1
            result[field] = trace["value"]
            if rule is not None:
                if field + "_bound" in spreads:
                    trace["bound_field"] = field + "_bound"
                    result[trace["bound_field"]] = trace.get("bound", "")
                if "spread" in rule:
                    result[rule["spread"]] = trace["spread_value"]
                affine = scales[field][0]
                trace.update(from_unit=rule.get("from_unit", ""), to_unit=rule.get("to_unit", ""),
                             molar_mass=rule.get("molar_mass", ""), multiplier=str(affine.multiplier),
                             divisor=str(affine.divisor), offset=str(affine.shift),
                             spread_field=rule.get("spread", ""))
            trace.update(dataset=table.name, relation=table.relation, row=start, line_end=end,
                         column=position, field=field, raw_field=table.format_info["raw_columns"][position-1], raw=raw)
            log.append(trace)
            cells.append(trace)
        item = {"raw": source, "clean": result, "line": start, "cells": log,
                "identity": tuple(identity), "state": "kept", "reason": ""}
        rows.append(item)
        if key:
            pk = tuple(result[column] for column in key)
            if any(category(v, {}) != "valid" for v in pk):
                item.update(state="conflict", reason="incomplete_key")
            else:
                groups[pk].append(item)
    for group in groups.values():
        if len(group) == 1:
            continue
        different = len({item["identity"] for item in group}) > 1
        if different and strategy in ("equal", "keep_conflicts"):
            for item in group:
                item.update(state="kept" if strategy == "keep_conflicts" else "conflict",
                            reason="key_disagreement")
            continue

        def priority(item):
            order = spec.get("authority_order", [])
            source = item["raw"].get(spec.get("authority_field"))
            rank = order.index(source) if strategy == "authoritative" and source in order else len(order)
            valid = sum(c["flag"] in ("valid", "range", "ambiguous_date", "above_limit", "below_limit")
                        for c in item["cells"])
            return rank, -valid, json.dumps(item["raw"], ensure_ascii=False, sort_keys=True)

        winner = min(group, key=priority)
        for item in group:
            item["winner"] = winner["line"]
            item["reason"] = strategy if different else "equivalent"
            if item is not winner:
                item["state"] = "duplicate"

    kept, conflicts, lineage = [], [], []
    reason, origin = "reason", "source_row"
    while reason in table.columns:
        reason = "_" + reason
    while origin in table.columns:
        origin = "_" + origin
    for row in rows:
        coordinate = ""
        if row["state"] == "kept":
            kept.append(row["clean"])
            coordinate = str(len(kept) + 1)
        elif row["state"] == "conflict":
            conflicts.append({**row["raw"], reason: row["reason"], origin: row["line"]})
        lineage.append({"dataset": table.name, "relation": table.relation, "row": row["line"],
                        "line_end": row["cells"][0]["line_end"], "disposition": row["state"],
                        "reason": row["reason"], "selected_source_row": row.get("winner", ""),
                        "output_row": coordinate})
        for trace in row["cells"]:
            trace.update(disposition=row["state"], output_row=coordinate)
    if flags["ambiguous_date"]:
        notices.append(f'{flags["ambiguous_date"]} ambiguous date values retain their original spelling.')
    if flags["range"]:
        notices.append(f'{flags["range"]} out-of-range measurements were flagged and retained.')
    if any(row["reason"] == "key_disagreement" for row in rows):
        notices.append("Conflicting plot keys are documented in row_lineage.csv.")
    if any(name != "valid" for name in flags):
        notices.append("Flagged cells retain their original coordinates without imputation.")
    stats = {"dataset": table.name, "deduplication": strategy, "warnings": notices, "relation": table.relation, "mode": spec["mode"],
             "effective_key": key, "input_rows": len(rows), "retained": len(kept),
             "duplicates": len(rows) - len(kept) - len(conflicts),
             "quarantined": len(conflicts), "source_cells": len(cells), "flags": dict(flags),
             "conflict_reason_column": reason, "conflict_row_column": origin,
             "transforms": spec["measures"]}
    table_name = spec.get("table_name", "cleaned.csv")
    audit_name = spec.get("lineage_name", "cell_lineage.csv")
    demand(len({table_name.casefold(), audit_name.casefold(), "conflicts.csv", "row_lineage.csv"}) == 4,
           "Export collision")
    products = {table_name: as_csv(table.columns + spreads, kept), audit_name: as_csv(AUDIT, cells),
                "row_lineage.csv": as_csv(["dataset", "relation", "row", "line_end", "disposition", "reason",
                                           "selected_source_row", "output_row"], lineage),
                "conflicts.csv": as_csv(table.columns + [origin, reason], conflicts)}
    ledgers = quality_ledgers(cells, lineage, spec)
    demand(not set(map(str.casefold, ledgers)).intersection(map(str.casefold, products)), "Quality ledger collision")
    products.update(ledgers)
    stats["quality_ledgers"] = {name: len(list(csv.DictReader(io.StringIO(data.decode("utf8")))))
                                for name, data in ledgers.items()}
    if stats["quality_ledgers"]["outliers.csv"]:
        notices.append("Review flagged plot measurements against their field sheets. All observed values were retained.")
    return products, stats


def quality_ledgers(cells, lineage, spec):
    """Four disjoint audit purposes. A value may be both range flagged and an outlier."""
    from statistics import median
    fields = ["dataset", "row", "column", "field", "raw", "flag", "value", "output_row"]
    rows = {"missing.csv": [], "invalid.csv": [], "outliers.csv": []}
    samples = defaultdict(list)
    for cell in cells:
        quality = {k: cell.get(k, "") for k in fields}
        flag = cell["flag"]
        if flag in {"empty", "missing", "sentinel", "not_detected", "below_limit", "above_limit", "sql_null"}:
            rows["missing.csv"].append(quality)
        elif flag in {"corrupt", "incomplete_interval", "reversed_interval", "ambiguous_date", "range"}:
            rows["invalid.csv"].append(quality)
        if cell.get("spread_flag") not in (None, "", "valid"):
            status = cell["spread_flag"]
            target = "invalid.csv" if status == "corrupt" else "missing.csv"
            rows[target].append(dict(quality, field=cell["spread_field"], flag=status, value=cell["spread_value"]))
        if (cell["field"] in spec["measures"] and cell["disposition"] == "kept"
                and flag in {"valid", "range"} and not cell.get("interval_flags")):
            samples[cell["field"]].append((Decimal(cell["value"]), quality))
    for column, items in samples.items():
        if len(items) < 4:
            continue
        ordered = sorted(v for v, _ in items)
        center = median(ordered)
        mad = median([abs(v-center) for v in ordered])

        def quartile(at):
            position = Decimal(len(ordered)-1) * at / 4
            lo = int(position)
            return ordered[lo] + (ordered[lo+1]-ordered[lo]) * (position-lo)

        lower, upper = quartile(1), quartile(3)
        stretch = Decimal("1.5") * (upper-lower)
        for value, item in items:
            tukey = not lower-stretch <= value <= upper+stretch
            z = Decimal("0.67448975") * (value-center)/mad if mad else None
            if tukey or z is not None and abs(z) > Decimal("3.5"):
                rows["outliers.csv"].append(dict(item, tukey=tukey, modified_z=str(z) if z is not None else ""))
    output = {name: as_csv(fields + (["tukey", "modified_z"] if name == "outliers.csv" else []), records)
              for name, records in rows.items()}
    output["duplicates.csv"] = as_csv(
        ["dataset", "relation", "row", "line_end", "disposition", "reason", "selected_source_row", "output_row"],
        [r for r in lineage if r["reason"] and r["reason"] != "incomplete_key"])
    return output


def reopen(path):
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def reconcile(out, spec, table, stats):
    audit = reopen(child(out, spec.get("lineage_name", "cell_lineage.csv")))
    accepted = reopen(child(out, spec.get("table_name", "cleaned.csv")))
    rejected = reopen(child(out, "conflicts.csv"))
    expected = {(str(n), str(c)): (name, raw or "", str(end))
                for n, end, row in table.records
                for c, (name, raw) in enumerate(zip(table.columns, row), 1)}
    seen, written, quarantined = set(), set(), set()
    dispositions = {}
    for cell in audit:
        coord = cell["row"], cell["column"]
        demand(coord not in seen and expected.get(coord) ==
               (cell["field"], cell["raw"], cell["line_end"]), "Cell provenance mismatch", Unresolved)
        seen.add(coord)
        state = cell["disposition"]
        line = cell["output_row"]
        demand(dispositions.setdefault(coord[0], (state, line)) == (state, line),
               "Inconsistent row fate", Unresolved)
        if state == "kept":
            target = int(line) - 2
            demand(0 <= target < len(accepted) and accepted[target][cell["field"]] == cell["value"],
                   "Cleaned cell does not match its lineage", Unresolved)
            if cell["spread_field"]:
                demand(accepted[target][cell["spread_field"]] == cell["spread_value"],
                       "Dispersion mismatch", Unresolved)
            if cell["bound_field"]:
                demand(accepted[target][cell["bound_field"]] == cell["bound"], "Bound mismatch", Unresolved)
            written.add(target)
        else:
            demand(state in ("duplicate", "conflict") and not line, "Invalid exclusion", Unresolved)
            if state == "conflict":
                quarantined.add(coord[0])
    demand(seen == expected.keys() and written == set(range(len(accepted))),
           "Incomplete coordinate coverage", Unresolved)
    source_rows = {str(n): row for n, _, row in table.records}
    for record in rejected:
        row = record[stats["conflict_row_column"]]
        demand(row in quarantined and record[stats["conflict_reason_column"]] and
               [record[c] for c in table.columns] == [value or "" for value in source_rows[row]],
               "Conflict provenance mismatch", Unresolved)
        quarantined.remove(row)
    demand(not quarantined and len(accepted) + len(rejected) + stats["duplicates"] == len(table.records),
           "Row accounting discrepancy", Unresolved)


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


def run(args):
    raw, work, out = (path.resolve() for path in (args.source, args.scratch, args.publish))
    for a, b in ((raw, work), (work, out), (raw, out)):
        demand(not a.is_relative_to(b) and not b.is_relative_to(a), "Directories must be disjoint")
    case = read(child(raw, "case.json"))
    fields, required = commitments(case.get("output_contract", {}))
    report = dict.fromkeys(fields)
    report.update(case_id=case["case_id"], status="partial", accounting={}, issues=[], exports={})
    checking = args.stage == "verify"
    allowed = delivery.allowed_files(case)
    result = child(out if allowed is None or "result.json" in allowed else work, "result.json")
    release = delivery.Receipt(result, report, required, save, case.get("output_contract"))
    release.publish_root = out
    if not checking:
        release.save()
    try:
        intake = child(work, "intake.json")
        lock = child(work, "clean_spec.json")
        edition = child(work, "release.json")
        files = fingerprints(raw)
        release.sources = files
        if args.stage == "init":
            spec, overview = draft(raw, files, case)
            save(intake, overview)
            save(lock, spec)
            release.save()
            return 0
        demand(read(intake)["fingerprints"] == files, "Source drift since init", Unresolved)
        spec = read(lock)
        validate(spec)
        for option in ("table_name", "lineage_name"):
            if option in spec:
                child(out, spec[option])
        demand(set(spec["responses"]) <= fields - {"case_id", "status", "accounting", "issues", "exports"},
               "Unexpected or protected response key")
        delivery.protect(spec["responses"])
        report.update(spec["responses"])
        missing = sorted(field for field in fields if field not in release.optional and report[field] is None)
        demand(not missing, "Supply values for " + ", ".join(missing), Unresolved)
        table = select_table(raw, spec)
        with localcontext() as arithmetic:
            arithmetic.prec = 80
            arithmetic.rounding = ROUND_HALF_EVEN
            products, stats = clean(table, spec)
        report["accounting"] = stats
        report["warnings"] = (report.get("warnings") or []) + stats["warnings"]
        products["report.md"] = narrative(stats)
        products["clean_spec.json"] = lock.read_bytes()
        products["reproduce.py"] = delivery.replay(Path(__file__).name, lock.name, lock.read_bytes(), files)
        complete = products
        if allowed is not None:
            demand(required <= allowed, "Required file excluded by allowed_files", Unresolved)
            products = {k: v for k, v in products.items() if k in allowed}
            demand(set(products).intersection({spec.get("table_name", "cleaned.csv"),
                   spec.get("lineage_name", "cell_lineage.csv"), "conflicts.csv", "report.md", "row_lineage.csv",
                   *stats["quality_ledgers"]}),
                   "No scientific product allowed", Unresolved)
            demand(not any(f.is_file() and f.relative_to(out).as_posix() not in allowed
                           for f in out.rglob("*")), "Unexpected file outside allowed_files", Unresolved)
        gaps = required - set(products) - {"result.json"}
        demand(not gaps, "Unbound files: " + ", ".join(sorted(gaps)), Unresolved)
        targets = {name: child(out, name) for name in products}
        report["exports"] = {key: sha(data) for key, data in products.items()}
        stamp = {"work_order": sha(lock.read_bytes()), "exports": report["exports"],
                 "source": files[table.name]}
        demand(fingerprints(raw) == files, "Source changed during cleaning", Unresolved)
        release.expected.update(products)
        if checking:
            demand(read(edition) == stamp, "Work order or edition changed", Unresolved)
            release.refresh()
            prior = delivery.original(read(result))
            demand(prior.get("status") in ("partial", "completed"), "Invalid result state", Unresolved)
            prior["status"] = "partial"
            demand(payload(prior) == payload(report), "Result fields have drifted", Unresolved)
            checker = Path(__file__).with_name("recheck_ledger.py")
            with crop_workspace() as temp:
                mirror = Path(temp)
                for name, content in complete.items():
                    if name in targets:
                        demand(targets[name].read_bytes() == content, "Edited output " + name, Unresolved)
                    if name.endswith(".csv"):
                        save(child(mirror, name), content)
                reader = importlib.util.spec_from_file_location("recheck_ledger", checker)
                review = importlib.util.module_from_spec(reader)
                reader.loader.exec_module(review)
                try:
                    review.verify(raw, work, mirror)
                except Exception as exc:
                    raise Unresolved("Independent verification failed. " + str(exc)) from exc
                reconcile(mirror, spec, table, stats)
            report["status"] = "completed"
        else:
            for name, path in targets.items():
                save(path, products[name])
            save(edition, stamp)
        absent_on_disk = release.save(final=True)
        return absent_on_disk
    except Exception as exc:
        report["issues"].append(str(exc))
        report["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Clean crop measurements with traceable Decimal operations.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for verb, message in (("init", "Profile source tables and prepare a work order"),
                          ("build", "Transform cells and isolate inconsistent keys"),
                          ("verify", "Reconcile every saved cell with its source")):
        stage = commands.add_parser(verb, help=message, description=message)
        stage.add_argument("--source", type=Path, default=Path("/input"))
        stage.add_argument("--scratch", type=Path, default=Path("/app/work"))
        stage.add_argument("--publish", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage == "verify" or isinstance(exc, Unresolved) else 2


def main():
    return delivery.dispatch("furrow_cells", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
