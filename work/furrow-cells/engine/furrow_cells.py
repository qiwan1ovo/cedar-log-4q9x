import sys
sys.dont_write_bytecode = True

import argparse
import codecs
import csv
import datetime
import hashlib
import importlib.util
import io
import json
import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field as dc_field
from decimal import Decimal, Inexact, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

_wb = importlib.util.spec_from_file_location("workbook_io", Path(__file__).with_name("workbook_io.py"))
workbook_io = importlib.util.module_from_spec(_wb)
_wb.loader.exec_module(workbook_io)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "cell-rules.schema.json"
SQL = {".db", ".sqlite", ".sqlite3"}
DELIMITED = {".csv", ".tsv", ".tab", ".psv"}
XLSX = {".xlsx"}
NUMERIC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
THOUSANDS_NUMERIC = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?[0-9]+)?$")
GARBLED = workbook_io.GARBLED_PATTERN
BATCH = re.compile(r"(?:.*[_ -])?(?:batch|lot|run|harvest|season|replicate|block|year)"
                   r"(?:[_ -]?(?:id|no|code|number|name|date|time|label|\d+))?|"
                   r"(?:批次|区组|年度)(?:[_ -]?(?:号|编号|名称|日期|id))?", re.I)
SOURCE_INTAKE_KEYS = (
    "skip_preamble_rows", "skip_blank_rows", "skip_repeated_headers",
    "skip_footer_prefixes", "ragged_rows", "allow_replacement_char",
    "allow_cached_formulas", "repair_mojibake",
)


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
    relation = first(item, "relation", "sqlite_table", "sheet", "worksheet")
    if file is None:
        file = table
    elif file != table and table and str(file).lower().endswith(tuple(SQL | XLSX)):
        relation = relation or table
    if isinstance(file, str):
        file = file.removeprefix("/input/")
    demand(file is None or isinstance(file, str) and file, "Choose a source filename")
    sep = first(item, "separator", "delimiter")
    opts = {"dataset": file, "relation": relation, "encoding": item.get("encoding"),
            "separator": "\t" if sep in ("tab", "\\t") else sep}
    for key in SOURCE_INTAKE_KEYS:
        if key in item and item[key] is not None:
            opts[key] = item[key]
    if "skip_preamble_rows" in opts:
        val = opts["skip_preamble_rows"]
        demand(val == "auto" or (type(val) is int and val >= 0),
               "skip_preamble_rows must be a non-negative integer or 'auto'")
    for flag in ("skip_blank_rows", "skip_repeated_headers", "allow_replacement_char",
                 "allow_cached_formulas", "repair_mojibake"):
        if flag in opts:
            demand(type(opts[flag]) is bool, flag + " must be a boolean")
    if "skip_footer_prefixes" in opts:
        prefixes = opts["skip_footer_prefixes"]
        demand(isinstance(prefixes, list) and all(isinstance(p, str) and p for p in prefixes),
               "skip_footer_prefixes must be a list of non-empty strings")
    if "ragged_rows" in opts:
        demand(opts["ragged_rows"] in ("error", "quarantine", "pad"),
               "ragged_rows must be error, quarantine or pad")
    return opts


def measurement(item, defaults):
    if isinstance(item, str):
        item = {"to_unit": item}
    demand(isinstance(item, dict), "Expected a measurement rule")
    rule = {**defaults, **item}
    for key, names in {"from_unit": ("from", "unit", "source_unit"),
                       "to_unit": ("to", "target_unit"), "minimum": ("min",),
                       "maximum": ("max",), "places": ("decimals",),
                       "significant_digits": ("sig_figs", "sigfigs"),
                       "unit_column": ("unit_col",),
                       "sentinels": ("missing_values", "missing_tokens")}.items():
        val = first(item, key, *names)
        if val is not None:
            rule[key] = val
    if "from_unit" in rule and "to_unit" not in rule:
        rule["to_unit"] = rule["from_unit"]
    for name in ("from_unit", "to_unit", "spread", "unit_column"):
        if name in rule and rule[name] is not None:
            demand(isinstance(rule[name], str) and normalized(rule[name]), "Expected a name for " + name)
            rule[name] = normalized(rule[name])
    if "places" in rule:
        demand(type(rule["places"]) is int and 0 <= rule["places"] <= 100,
               "places must be an integer from 0 to 100")
    if "significant_digits" in rule:
        demand(type(rule["significant_digits"]) is int and 1 <= rule["significant_digits"] <= 100,
               "significant_digits must be an integer from 1 to 100")
    demand(not ("places" in rule and "significant_digits" in rule),
           "Specify either places or significant_digits, not both")
    demand(rule.get("decimal_mark", ".") in (".", ","), "Use decimal_mark . or ,")
    demand(isinstance(rule.get("sentinels", []), list), "sentinels must be a list")
    for flag in ("allow_zero_as_missing", "scale_only", "allow_inline_units", "dimensionless"):
        demand(type(rule.get(flag, False)) is bool, flag + " must be a boolean")
    if "conversions" in rule and rule["conversions"] is not None:
        demand(isinstance(rule["conversions"], dict), "conversions must be an object")
    return rule


def validate(spec):
    """Check operational choices after aliases are resolved. Notes may use arbitrary keys."""
    demand(spec["mode"] in ("records", "long", "aggregate"), "Use wide, long or aggregate")
    demand(spec.get("deduplication", "equal") in
           ("equal", "exact", "hold", "most_complete", "authority", "authoritative", "keep_conflicts"),
           "Unknown duplicate policy")
    demand(isinstance(spec["responses"], dict), "responses must be an object")
    for flag in ("normalize_dates", "normalize_keys", "case_insensitive_keys"):
        if flag in spec and spec[flag] is not None:
            if flag == "normalize_keys":
                demand(spec[flag] in (True, False, "strict", "loose"), "normalize_keys must be boolean, 'strict' or 'loose'")
            else:
                demand(type(spec[flag]) is bool, flag + " must be a boolean")
    if "date_order" in spec and spec["date_order"] is not None:
        demand(str(spec["date_order"]).upper() in ("MDY", "DMY"), "date_order must be MDY or DMY")
    if spec["mode"] == "long":
        demand(len({spec["analyte"], spec["value"], spec["unit_column"]}) == 3,
               "Long tables need distinct analyte, value and unit columns")
        if spec.get("dispersion_column"):
            demand(spec["dispersion_column"] not in {spec["analyte"], spec["value"], spec["unit_column"]},
                   "dispersion_column must be distinct from analyte, value and unit_column")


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
    skipped_records: list = dc_field(default_factory=list)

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
            return data.decode(codec), codec, mark.hex(), False, ""
    if setting:
        return data.decode(setting), setting, "", False, ""
    # A BOM-less UTF-16 sheet can also be valid UTF-8 with embedded NULs.
    # Locate the NUL lane of separators and newlines before trying UTF-8.
    sample = data[:16384]
    if b"\0" in sample and len(data) % 2 == 0:
        for lane, codec in enumerate(("utf-16-le", "utf-16-be")):
            pairs = zip(sample[lane::2], sample[1-lane::2])
            if any(b == 0 and a in b",\t;|\r\n" for a, b in pairs):
                try:
                    return data.decode(codec), codec, "", False, ""
                except UnicodeDecodeError:
                    continue
    try:
        return data.decode("utf-8"), "utf-8", "", False, ""
    except UnicodeDecodeError:
        for codec in delivery.legacy_codec_order(data):
            try:
                fallback_note = codec if codec in ("cp1252", "latin-1") else ""
                provisional = codec == "latin-1"
                return data.decode(codec), codec, "", provisional, fallback_note
            except UnicodeDecodeError:
                continue
    raise ValueError("Unknown source encoding")


def detect_delimiter(text, suffix):
    default = {".tsv": "\t", ".tab": "\t", ".psv": "|"}.get(suffix.lower(), ",")
    non_empty = [line for line in text.splitlines() if line.strip()][:25]
    sample_text = "\n".join(non_empty) + ("\n" if non_empty else "")
    scores = {}
    for delim in (",", "\t", ";", "|"):
        try:
            widths = [len(row) for row in csv.reader(io.StringIO(sample_text, newline=""), delimiter=delim) if row]
        except csv.Error:
            widths = []
        counts = Counter(widths)
        repeated = [(w, c) for w, c in counts.items() if w >= 2 and c >= 2]
        if repeated:
            best_w, best_c = max(repeated, key=lambda item: (item[1], item[0]))
            scores[delim] = (2, best_c, best_w, delim == default)
        else:
            best_w = max(widths) if widths else 0
            scores[delim] = (1 if best_w >= 2 else 0, counts.get(best_w, 0), best_w, delim == default)
    return max(scores, key=scores.get)


def delimited_raw_rows(text, delim):
    stream = csv.reader(io.StringIO(text, newline=""), delimiter=delim, strict=True)
    raw_rows = []
    while True:
        start = stream.line_num + 1
        cells = next(stream, None)
        if cells is None:
            break
        raw_rows.append((start, stream.line_num, cells, False))
    return raw_rows


def delimited(path, name, order):
    text, codec, bom, provisional, fallback = decode(path.read_bytes(), order.get("encoding"))
    delim = order.get("separator") or detect_delimiter(text, path.suffix)
    raw_rows = delimited_raw_rows(text, delim)
    columns, records, skipped, accounting = workbook_io.clean_physical_rows(
        raw_rows, name, None, order, normalized
    )
    rep_chars = text.count("\ufffd")
    info = {
        "encoding": codec, "bom": bom, "separator": delim,
        "confirm_encoding": provisional, "encoding_fallback": fallback,
        "mojibake_suspects": len(GARBLED.findall(text)),
        "replacement_chars": rep_chars,
        "cached_formulas": [],
        "physical_accounting": accounting,
        "repair_mojibake": bool(order.get("repair_mojibake", False)),
    }
    return Table(name, None, columns, records, info, skipped_records=skipped)


def workbook_tables(path, name, order, requested=None):
    allow_formulas = bool(order.get("allow_cached_formulas", False))
    for sheet_name, raw_rows, meta in workbook_io.read_xlsx_sheets(
            path, requested=requested, allow_cached_formulas=allow_formulas):
        columns, records, skipped, accounting = workbook_io.clean_physical_rows(
            raw_rows, name, sheet_name, {**order, "_xlsx_pad_trailing": True}, normalized
        )
        all_cells = list(columns) + [v for _, _, r in records for v in r]
        mojibake_count = sum(len(GARBLED.findall(v or "")) for v in all_cells)
        rep_chars = sum((v or "").count("\ufffd") for v in all_cells)
        info = {
            "encoding": "OOXML xlsx", "bom": "", "separator": None,
            "confirm_encoding": False, "encoding_fallback": "",
            "mojibake_suspects": mojibake_count,
            "replacement_chars": rep_chars,
            "cached_formulas": meta.get("cached_formulas", []),
            "physical_accounting": accounting,
            "repair_mojibake": bool(order.get("repair_mojibake", False)),
        }
        yield Table(name, sheet_name, columns, records, info, skipped_records=skipped)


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
            accounting = {"physical_records": len(records) + 1, "header_records": 1,
                          "data_records": len(records), "skipped_rows": 0, "padded_rows": 0}
            yield Table(name, table, cols, records, {"encoding": "SQLite text", "bom": "",
                        "separator": None, "confirm_encoding": False, "encoding_fallback": "",
                        "mojibake_suspects": sum(bool(GARBLED.search(v or "")) for _, _, r in records for v in r),
                        "replacement_chars": sum((v or "").count("\ufffd") for _, _, r in records for v in r),
                        "cached_formulas": [], "physical_accounting": accounting, "repair_mojibake": False})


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
    elif "," in token:
        if not THOUSANDS_NUMERIC.fullmatch(token):
            return None
        token = token.replace(",", "")
    if not NUMERIC.fullmatch(token):
        return None
    if len(token) > 4096 or re.search(r"[eE][+-]?\d{6,}", token):
        return None
    value = Decimal(token)
    return value if abs(value.adjusted()) <= 4096 else None


INLINE_UNIT_RE = re.compile(
    r"(?<=[\d⁰¹²³⁴⁵⁶⁷⁸⁹)\]])\s*"
    r"([°℃℉%‰a-zA-Zµμ](?:[°℃℉%‰a-zA-Z0-9µμ/·^⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹ ]|-(?=[123](?:\b|$)))*)$"
)
COMP_PREFIX = re.compile(r"^(<=|>=|≤|≥|<|>)\s*(.*)$")
LOD_LABELS = {"lod", "dl", "mdl", "llod", "bdl"}
LOQ_LABELS = {"loq", "rl", "mql", "lloq", "blq"}
ULOQ_LABELS = {"uloq", "ulod", "udl"}
SYMBOLIC_LEFT = {"bdl": "lod", "blq": "loq"}
MISSING_TOKENS = {"na", "n/a", "n.a.", "null", "none", "nr", "not reported", "missing",
                  "缺失", "无", "-", "--", "—", "–", "#n/a"}
ND_TOKENS = {"nd", "n.d.", "not detected", "undetected", "未检出", "未检测到", "trace", "tr", "tr."}
AMBIGUOUS_BARE_SUFFIX = {"min", "d", "day", "h", "hr", "s", "C", "F", "K", "M", "t",
                         "count", "ratio", "index", "dimensionless", "unitless", "AU"}


def custom_unit_names(rule):
    names = set()
    if not rule:
        return names
    for key in (rule.get("conversions") or {}):
        k = normalized(str(key))
        names.add(k.split("->", 1)[0].strip())
    if rule.get("dimensionless"):
        for key in ("from_unit", "to_unit"):
            if rule.get(key):
                names.add(normalized(rule[key]))
    return names


def split_inline_unit(token, custom_units=()):
    """Extract a recognized trailing physical unit from a numeric/bound/bracketed token."""
    if not token:
        return token, None
    match = INLINE_UNIT_RE.search(token)
    if not match:
        return token, None
    candidate = match.group(1).strip()
    if not candidate or candidate == "1":
        return token, None
    if measured_unit(candidate, custom_units):
        prefix = token[:match.start()].strip()
        if prefix:
            return prefix, candidate
    return token, None


def strip_matching_unit(token, unit):
    if not token or not unit or unit == "1":
        return token, False
    if token.endswith(unit):
        prefix = token[:-len(unit)]
        if prefix and (prefix[-1].isspace() or prefix[-1].isdigit() or prefix[-1] in ".)]"):
            return prefix.strip(), True
    return token, False


def scientific(text, rule):
    if text is None:
        return None
    token = normalized(text)
    unit = rule.get("from_unit") if rule else None
    stripped, matched = strip_matching_unit(token, unit)
    if matched:
        token = stripped
    return power_form(token)


def parse_comparator(token, mark="."):
    """Parse <, <=, ≤, >, >=, ≥ or standalone BDL/BLQ into (flag, norm_op, body, label_kind)."""
    if not token:
        return None
    folded = token.casefold()
    if folded in SYMBOLIC_LEFT:
        return ("below_limit", "<", folded, folded)
    match = COMP_PREFIX.match(token)
    if not match:
        return None
    raw_op, body = match.group(1), match.group(2).strip()
    op = {"≤": "<=", "≥": ">="}.get(raw_op, raw_op)
    is_left = op.startswith("<")
    bfold = body.casefold()
    if is_left and bfold in (LOD_LABELS | LOQ_LABELS):
        return ("below_limit", op, body, bfold)
    if not is_left and bfold in ULOQ_LABELS:
        return ("above_limit", op, body, bfold)
    if as_decimal(body, mark) is not None:
        return ("below_limit" if is_left else "above_limit", op, body, "")
    return None


def category(raw, rule):
    if raw is None:
        return "sql_null"
    token = normalized(raw)
    folded = token.casefold()
    if not token:
        return "empty"
    if folded in ND_TOKENS:
        return "not_detected"
    mark = rule.get("decimal_mark", ".")
    comp = parse_comparator(token, mark)
    if comp is not None:
        return comp[0]
    value = as_decimal(token, mark)
    codes = rule.get("sentinels", ())
    if value == 0:
        if rule.get("allow_zero_as_missing") is True and any(
                as_decimal(code, mark) == 0 or as_decimal(code) == 0 for code in codes):
            return "sentinel"
        return "valid"
    if folded in MISSING_TOKENS:
        return "missing"
    if value == -999 or token in (normalized(str(v)) for v in codes):
        return "sentinel"
    if GARBLED.search(raw):
        return "corrupt"
    return "valid"


def measured_unit(token, custom_units=()):
    """Recognize physical units without case-folding SI prefixes or exponents."""
    if not token:
        return False
    if token in TEMP_UNITS or token in DIMENSIONLESS_UNITS or token in custom_units:
        return True
    try:
        components(token)
        return True
    except ValueError:
        return False


def canonical_unit(unit, custom_units=()):
    """Return a canonical dimensional identity so equivalent spellings (ug/L vs µg/L) compare equal."""
    if not unit:
        return None
    norm = normalized(unit)
    if norm in TEMP_UNITS:
        return ("temp", TEMP_UNITS[norm])
    if norm in DIMENSIONLESS_UNITS or norm in custom_units:
        return ("dimless", norm)
    try:
        return ("si", components(norm))
    except ValueError:
        return ("raw", norm)


def heading_parts(field):
    name = re.sub(r"__\d+$", "", field)
    match = re.search(r"(?:\(([^()]+)\)|\[([^\[\]]+)\]|[_ ]([^_ ()\[\]]+))$", name)
    if match:
        unit = next(v for v in match.groups() if v).strip()
        bare_suffix = match.group(3) is not None
        if unit != "1" and measured_unit(unit) and not (bare_suffix and unit in AMBIGUOUS_BARE_SUFFIX):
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
            _, inline = split_inline_unit(raw or "", custom_unit_names(rule))
            symbol = inline or header_unit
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
                    if ends and all(as_decimal(split_inline_unit(scientific(v, rule))[0],
                                               rule.get("decimal_mark", ".")) is not None for v in ends):
                        intervals += 1
                    elif field in spec["measures"]:
                        tag = "corrupt"
            counts[tag] += 1
        if symbols:
            units[field] = sorted(symbols)
        fields[field] = {"tokens": dict(counts), "zero_count": zeros,
                         "plus_minus_count": pairs, "interval_count": intervals, "numeric_candidates": numeric}
    samples = [[("" if v is None else str(v)) for v in cells] for _, _, cells in table.records[:5]]
    return dict(table.format_info, dataset=table.name, relation=table.relation,
                row_count=len(table.records), columns=table.columns, fields=fields, units=units,
                sample_rows=samples, **layout_hints(table, fields, spec))


def auto_batches(columns):
    return [field for field in columns if BATCH.fullmatch(field.strip())]


def work_order(settings):
    """Normalize short and legacy plans without changing the approved JSON on disk."""
    demand(isinstance(settings, dict), "Use a JSON object for the work order")
    if settings.get("tables") is not None:
        demand(isinstance(settings["tables"], list) and settings["tables"], "tables must be a nonempty list")
        shared = {k: v for k, v in settings.items()
                  if k not in ("tables", "table_name", "lineage_name", "dataset", "file", "source",
                               "data", "path", "relation", "sheet", "worksheet", "sources",
                               "measures", "measurements", "key", "keys", "batches", "date_columns")}
        sub_specs = []
        used_names = set()
        for idx, entry in enumerate(settings["tables"], 1):
            demand(isinstance(entry, dict), "Each tables[] entry must be an object")
            merged = {**shared, **entry}
            sub = work_order(merged)
            slug = normalized(str(entry.get("name") or f"table_{idx}"))
            slug_safe = re.sub(r"[^A-Za-z0-9._-]+", "_", slug).strip("_") or f"table_{idx}"
            sub["name"] = slug
            sub.setdefault("table_name", f"cleaned/{slug_safe}.csv")
            sub.setdefault("lineage_name", f"lineage/{slug_safe}_cell_lineage.csv")
            demand(sub["name"] not in used_names, "Duplicate tables[] entry name: " + sub["name"])
            used_names.add(sub["name"])
            sub_specs.append(sub)
        multi = {
            **shared,
            "multi_table": True,
            "tables": sub_specs,
            "responses": settings.get("responses", {}),
            "cross_table_checks": settings.get("cross_table_checks", []),
            "extra_artifacts": settings.get("extra_artifacts", []),
        }
        demand(isinstance(multi["responses"], dict), "responses must be an object")
        demand(isinstance(multi["cross_table_checks"], list), "cross_table_checks must be a list")
        demand(isinstance(multi["extra_artifacts"], list), "extra_artifacts must be a list")
        return multi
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
    if cfg.get("extra_artifacts") is not None:
        demand(isinstance(cfg["extra_artifacts"], list), "extra_artifacts must be a list")
        spec["extra_artifacts"] = list(cfg["extra_artifacts"])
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
    defaults = {key: cfg[key] for key in ("allow_zero_as_missing", "decimal_mark", "conversions",
                                          "allow_inline_units") if key in cfg}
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
        disp_col = first(cfg, "dispersion_column", "stat_type_column")
        if disp_col is not None:
            demand(isinstance(disp_col, str) and normalized(disp_col), "Expected a column for dispersion_column")
            spec["dispersion_column"] = normalized(disp_col)
            disp_vals = cfg.get("dispersion_values") or ["SD", "SE", "SEM", "std", "stdev"]
            demand(isinstance(disp_vals, list) and all(isinstance(v, str) and v.strip() for v in disp_vals),
                   "dispersion_values must be a list of strings")
            spec["dispersion_values"] = [normalized(v) for v in disp_vals]
        targets = first(cfg, "to", "units", "target_units", "analytes", default={})
        demand(isinstance(targets, dict), "Long units must map analyte names to target units")
        spec["units"] = {normalized(k): measurement(v, defaults) for k, v in targets.items()}
        spec["measures"].setdefault(spec["value"], measurement({}, defaults))
    validate(spec)
    return spec


def diagnose_source(source, name, ext, opts):
    """Read-only structural diagnosis for inspect when raw tables contain dirty-table faults."""
    hints, recommended = [], {}
    try:
        if ext in DELIMITED:
            text, codec, _, _, fallback = decode(source.read_bytes(), opts.get("encoding"))
            if fallback:
                hints.append(f"decoded using fallback encoding {fallback}")
                recommended["encoding"] = fallback
            if GARBLED.search(text):
                hints.append("suspected mojibake characters detected")
                recommended["repair_mojibake"] = True
            delim = opts.get("separator") or detect_delimiter(text, source.suffix)
            raw_rows = delimited_raw_rows(text, delim)
            dhints, drec = workbook_io.diagnose_dirty_rows(raw_rows, normalized, is_xlsx=False)
            hints.extend(dhints)
            recommended.update(drec)
        elif ext in XLSX:
            for sheet_name, raw_rows, meta in workbook_io.read_xlsx_sheets(
                    source, allow_cached_formulas=True):
                if meta.get("cached_formulas"):
                    hints.append(f"sheet '{sheet_name}' has {len(meta['cached_formulas'])} formula cell(s)")
                    recommended["allow_cached_formulas"] = True
                dhints, drec = workbook_io.diagnose_dirty_rows(raw_rows, normalized, is_xlsx=True)
                hints.extend(f"[{sheet_name}] {h}" for h in dhints)
                recommended.update(drec)
    except Exception:
        pass
    return hints, recommended


def draft(raw, files, case):
    instructions = case.get("workorder", {})
    if "workorder.json" in files:
        standalone = read(raw / "workorder.json")
        demand(not instructions or standalone == instructions, "Conflicting work orders")
        instructions = standalone
    spec = work_order({"dataset": None, **instructions})
    if spec.get("multi_table"):
        return spec, {"fingerprints": files, "tables": [], "unreadable": {},
                      "diagnostics": {}, "declared": sorted(instructions)}
    profiles, failures, diagnostics = [], {}, {}
    options = {src["dataset"]: src for src in spec.get("sources", [])}
    for name in sorted(files):
        source = child(raw, name)
        ext = source.suffix.lower()
        opts = options.get(name, spec if spec["dataset"] in (None, name) else {})
        try:
            if ext in SQL:
                profiles.extend(profile(t, spec) for t in database(source, name))
            elif ext in DELIMITED:
                tbl = delimited(source, name, opts)
                profiles.append(profile(tbl, spec))
                hints, rec = diagnose_source(source, name, ext, opts)
                if hints:
                    diagnostics[name] = {"hints": hints, "recommended": rec}
            elif ext in XLSX:
                sheets = list(workbook_tables(source, name, opts))
                profiles.extend(profile(t, spec) for t in sheets)
                hints, rec = diagnose_source(source, name, ext, opts)
                if hints:
                    diagnostics[name] = {"hints": hints, "recommended": rec}
        except (ValueError, LookupError, csv.Error, sqlite3.Error, OSError) as exc:
            failures[name] = str(exc)
            if ext in (DELIMITED | XLSX):
                hints, rec = diagnose_source(source, name, ext, opts)
                if hints:
                    diagnostics[name] = {"hints": hints, "recommended": rec}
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
                  "diagnostics": diagnostics, "declared": sorted(instructions)}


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
        {k: v for k, v in p.items() if k not in {"fields", "raw_columns", "bom", "mojibake_suspects",
                                                 "sample_rows", "physical_accounting", "cached_formulas",
                                                 "replacement_chars", "repair_mojibake", "encoding_fallback"}}
        for p in tables]
    if overview.get("diagnostics"):
        plan["diagnostics"] = overview["diagnostics"]
    selected = [(s["dataset"], s.get("relation")) for s in spec.get("sources", [])]
    if not selected:
        selected = [(plan.get("dataset"), plan.get("relation"))]
    matches = [p for p in tables if any(d in (None, p["dataset"]) and r in (None, p["relation"])
                                       for d, r in selected)]
    if not matches or (overview["unreadable"] and selected == [(None, None)]):
        return plan
    first_match = matches[0]
    if any(p["columns"] != first_match["columns"] or p["layout"] != first_match["layout"] for p in matches):
        return plan

    def input_details(p):
        source = {"dataset": p["dataset"], "relation": p["relation"]}
        if not p["relation"]:
            source.update(encoding=p["encoding"], separator=p["separator"])
        return source

    if not spec.get("sources"):
        if len(matches) == 1:
            plan.update(input_details(first_match))
        elif len({p["dataset"] for p in matches}) == len(matches):
            plan["sources"] = [input_details(p) for p in matches]
        else:
            return plan
    plan["columns"] = first_match["columns"]
    plan["batches"] = list(dict.fromkeys(plan["batches"] + auto_batches(plan["columns"])))
    if not {"mode", "layout", "analyte", "long"}.intersection(declared):
        plan["mode"] = {"wide": "records"}.get(first_match["layout"], first_match["layout"])
    if plan["mode"] == "long" and first_match["layout"] == "long":
        for key in ("analyte", "value", "unit_column"):
            plan[key] = first_match[key]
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
        for field in first_match["columns"]:
            if field in plan["key"] + plan["batches"] or not numeric_heading(field, matches):
                continue
            symbols = sorted({s for p in matches for s in p["units"].get(field, [])})
            if len(symbols) > 1:
                _, header_u = heading_parts(field)
                target_u = header_u or symbols[0]
                try:
                    for sym in symbols:
                        conversion({"from_unit": sym, "to_unit": target_u})
                except ValueError:
                    continue
                if header_u:
                    plan["measures"][field] = {"from_unit": header_u, "to_unit": header_u, "allow_inline_units": True}
                else:
                    plan["measures"][field] = {"to_unit": target_u, "allow_inline_units": True}
                continue
            unit = symbols[0] if symbols else None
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
    elif ext in XLSX:
        with closing(workbook_tables(source, name, spec, spec.get("relation"))) as choices:
            table = next(choices, None)
            demand(table is not None, "Unknown worksheet")
            demand(next(choices, None) is None, "Choose a workbook sheet via relation or sheet", Unresolved)
    else:
        demand(ext in DELIMITED and spec.get("relation") is None, "Invalid delimited source")
        table = delimited(source, name, spec)
    demand(not table.format_info["confirm_encoding"], "Set the confirmed input encoding", Unresolved)
    demand(table.records, "The selected table has no data rows", Unresolved)
    return table


def _pow10(exp):
    return Fraction(10 ** exp, 1) if exp >= 0 else Fraction(1, 10 ** (-exp))


def _exact_pow10_exp(ratio):
    """Return integer k if ratio == 10**k exactly, else None."""
    if ratio <= 0:
        return None
    if ratio.denominator == 1:
        n, k = ratio.numerator, 0
        while n > 1 and n % 10 == 0:
            n //= 10
            k += 1
        return k if n == 1 else None
    if ratio.numerator == 1:
        d, k = ratio.denominator, 0
        while d > 1 and d % 10 == 0:
            d //= 10
            k -= 1
        return k if d == 1 else None
    return None


# Exact rational multipliers referencing g, mol, L, m, m², s, J, Pa, S, W and dimensionless count 1.
UNITS = {spelling: (dimension, factor) for dimension, prefixes in {
    "mass": {"t": _pow10(6), "Mg": _pow10(6), "kg": _pow10(3), "g": _pow10(0),
             "mg": _pow10(-3), "µg": _pow10(-6), "ng": _pow10(-9), "pg": _pow10(-12)},
    "amount": {"kmol": _pow10(3), "mol": _pow10(0), "mmol": _pow10(-3),
               "µmol": _pow10(-6), "nmol": _pow10(-9), "pmol": _pow10(-12)},
    "volume": {"m³": _pow10(3), "L": _pow10(0), "dL": _pow10(-1), "cL": _pow10(-2),
               "mL": _pow10(-3), "cm³": _pow10(-3), "µL": _pow10(-6), "mm³": _pow10(-6), "nL": _pow10(-9)},
    "length": {"km": _pow10(3), "m": _pow10(0), "dm": _pow10(-1), "cm": _pow10(-2),
               "mm": _pow10(-3), "µm": _pow10(-6), "nm": _pow10(-9)},
    "area": {"km²": _pow10(6), "ha": _pow10(4), "m²": _pow10(0), "dm²": _pow10(-2),
             "cm²": _pow10(-4), "mm²": _pow10(-6)},
    "time": {"d": Fraction(86400), "day": Fraction(86400), "h": Fraction(3600), "hr": Fraction(3600),
             "min": Fraction(60), "s": Fraction(1), "ms": _pow10(-3), "µs": _pow10(-6), "ns": _pow10(-9)},
    "energy": {"GJ": _pow10(9), "MJ": _pow10(6), "kJ": _pow10(3), "J": _pow10(0), "mJ": _pow10(-3),
               "kcal": Fraction(4184), "cal": Fraction(4184, 1000)},
    "pressure": {"MPa": _pow10(6), "bar": _pow10(5), "atm": Fraction(101325), "kPa": _pow10(3),
                 "hPa": _pow10(2), "mbar": _pow10(2), "Pa": _pow10(0),
                 "mmHg": Fraction(101325, 760), "Torr": Fraction(101325, 760)},
    "conductance": {"S": _pow10(0), "dS": _pow10(-1), "mS": _pow10(-3), "µS": _pow10(-6)},
    "count": {"1": _pow10(0)},
    "power": {"GW": _pow10(9), "MW": _pow10(6), "kW": _pow10(3), "W": _pow10(0),
              "mW": _pow10(-3), "µW": _pow10(-6)},
}.items() for spelling, factor in prefixes.items()}

DIMENSIONLESS_UNITS = {"pH", "OD600", "ratio", "count", "unitless", "index", "dimensionless", "AU", "CFU", "SPAD", "NDVI"}

# Degrees per degree Celsius and the reading at the freezing point of water.
TEMP_UNITS = {alias: (Fraction(step), Fraction(origin)) for aliases, step, origin in (
    (("°C", "℃", "degC", "C"), 1, 0), (("K", "°K"), 1, "273.15"),
    (("°F", "℉", "degF", "F"), "9/5", 32)
) for alias in aliases}


def components(unit):
    demand(isinstance(unit, str) and unit, "Provide both source and target units")
    text = normalized(unit).replace("μ", "µ").replace("−", "-")
    text = re.sub(r"(?<![A-Za-z])u(?=mol|g|L|S|m|W|s(?=$|[/\s·^⁻-])|M(?=$|[/\s·^⁻-]))", "µ", text)
    text = {"M": "mol/L", "mM": "mmol/L", "µM": "µmol/L", "uM": "µmol/L",
            "nM": "nmol/L", "%": "g/100g", "‰": "g/kg",
            "ppm": "mg/kg", "ppb": "µg/kg", "ppt": "ng/kg"}.get(text, text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻¹|\^-1|-1)$", r"/\1", text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻²|\^-2|-2)$", r"/\1²", text)
    text = re.sub(r"(?:^|[\s·]+)([A-Za-zµ]+)(?:⁻³|\^-3|-3)$", r"/\1³", text)
    if text.startswith("/"):
        text = "1" + text
    text = text.replace("^2", "²").replace("^3", "³").replace("m2", "m²").replace("m3", "m³").replace(" ", "")
    if text == "g/100g":
        return "mass", "mass", Fraction(1, 100)
    numerator, slash, denominator = text.partition("/")
    demand(numerator in UNITS and (not slash or denominator in UNITS), "Unsupported unit " + unit)
    kind, num_factor = UNITS[numerator]
    basis, den_factor = UNITS[denominator] if slash else ("", Fraction(1))
    return kind, basis, num_factor / den_factor


def exact_setting(text):
    value = as_decimal(text)
    demand(value is not None, "Invalid decimal setting " + str(text))
    return value


@dataclass(frozen=True)
class Scale:
    multiplier: Decimal = Decimal(1)
    divisor: Decimal = Decimal(1)
    shift: object = Decimal(0)  # Some Fahrenheit offsets are recurring decimals.


def _scale_from_fraction(ratio, shift=Decimal(0)):
    exp = _exact_pow10_exp(ratio)
    if exp is not None:
        return Scale(Decimal(1).scaleb(exp), Decimal(1), shift)
    return Scale(Decimal(ratio.numerator), Decimal(ratio.denominator), shift)


def _custom_conversion(rule, a, b):
    table = rule.get("conversions")
    if not table:
        return None
    for key in (f"{a}->{b}", a):
        if key in table:
            entry = table[key]
            if isinstance(entry, dict):
                if "multiplier" in entry or "divisor" in entry:
                    mult = exact_setting(entry.get("multiplier", "1"))
                    div = exact_setting(entry.get("divisor", "1"))
                    demand(div != 0, "Zero divisor in custom conversion")
                else:
                    mult = exact_setting(entry.get("factor", "1"))
                    div = Decimal(1)
                offset = exact_setting(entry.get("offset", "0"))
                return Scale(mult, div, offset)
            return Scale(exact_setting(entry), Decimal(1), Decimal(0))
    return None


def conversion(rule):
    a, b = rule.get("from_unit"), rule.get("to_unit")
    if a is None and b is None:
        return Scale()
    custom = _custom_conversion(rule, a, b)
    if custom is not None:
        return custom
    if a == b:
        return Scale()
    if rule.get("dimensionless") or a in DIMENSIONLESS_UNITS or b in DIMENSIONLESS_UNITS:
        demand(a == b, "Incompatible dimensionless unit conversion")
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
    src, base_a, fac_a = components(a)
    dst, base_b, fac_b = components(b)
    demand(base_a == base_b, "Incompatible unit denominators")
    ratio = fac_a / fac_b
    if src == dst:
        return _scale_from_fraction(ratio)
    demand({src, dst} == {"mass", "amount"}, "Incompatible physical units")
    mw = exact_setting(rule.get("molar_mass", "0"))
    demand(mw > 0, "Supply a positive molar_mass in g/mol")
    exp = _exact_pow10_exp(ratio)
    if src == "amount":
        if exp is not None:
            sign, digits, exponent = mw.as_tuple()
            return Scale(Decimal((sign, digits, exponent + exp)))
        total = ratio * Fraction(mw)
        return _scale_from_fraction(total)
    if exp is not None:
        return Scale(Decimal(1).scaleb(exp), mw)
    return Scale(Decimal(ratio.numerator), Decimal(ratio.denominator) * mw)


def load_tables(raw, spec):
    inputs = spec.get("sources", [source_options(spec)])
    tables, selected = [], []
    for source in inputs:
        options = {**spec, **source}
        for key in ("encoding", "separator"):
            options[key] = source[key] or spec.get(key)
        for key in SOURCE_INTAKE_KEYS:
            if key not in source and key in spec:
                options[key] = spec[key]
        table = select_table(raw, options)
        demand(not tables or table.columns == tables[0].columns,
               "All sources need identical repaired headers in the same order")
        demand(not any(t.name == table.name and t.relation == table.relation for t in tables),
               "A source table was selected twice")
        tables.append(table)
        meta = {"dataset": table.name, "relation": table.relation,
                "encoding": table.format_info["encoding"], "separator": table.format_info["separator"]}
        for key in SOURCE_INTAKE_KEYS:
            if options.get(key) is not None:
                meta[key] = options[key]
        selected.append(meta)
    spec["sources"] = selected
    return tables


def compile_scale(rule, allow_deferred_unit=False):
    for name in ("lod", "loq", "uloq", "dl", "mdl", "rl", "mql", "ulod"):
        if name in rule:
            exact_setting(rule[name])
    if "uloq" in rule:
        for name in ("lod", "loq"):
            if name in rule:
                demand(exact_setting(rule[name]) <= exact_setting(rule["uloq"]), "Reversed detection limits")
    low = exact_setting(rule["minimum"]) if "minimum" in rule else Decimal("-Infinity")
    high = exact_setting(rule["maximum"]) if "maximum" in rule else Decimal("Infinity")
    demand(low <= high, "Reversed quality bounds")
    if "to_unit" in rule and not rule.get("from_unit"):
        if allow_deferred_unit:
            return None, low, high
        demand(False, "Specify the source unit before conversion")
    affine = conversion(rule)
    if rule.get("scale_only"):
        affine = Scale(abs(affine.multiplier), abs(affine.divisor))
    return affine, low, high


def normalize_key_value(value, spec):
    text = normalized(value) or ""
    mode = spec.get("normalize_keys")
    ci = bool(spec.get("case_insensitive_keys"))
    if not mode and not ci:
        return text
    text = re.sub(r"\s+", " ", text).strip()
    if mode == "loose":
        text = re.sub(r"[\s_-]+", "", text)
    return text.casefold()


def normalize_date_cell(raw, field, spec):
    """Preserve ambiguous numeric dates verbatim; optionally standardize unambiguous dates."""
    if raw is None:
        return None
    token = normalized(raw)
    if not token:
        return None
    in_date_col = field in spec.get("date_columns", [])
    do_norm = in_date_col or bool(spec.get("normalize_dates"))
    order = str(spec.get("date_order") or "").upper()

    # Check numeric slash/dot/dash ambiguous dates (1..12 vs 1..12 unequal).
    amb = re.fullmatch(r"(\d{1,2})([./-])(\d{1,2})\2(\d{2}|\d{4})", token)
    if amb:
        a, _, b, ystr = int(amb[1]), amb[2], int(amb[3]), amb[4]
        if 1 <= a <= 12 and 1 <= b <= 12 and a != b:
            if do_norm and len(ystr) == 4 and order in ("MDY", "DMY"):
                m, d = (a, b) if order == "MDY" else (b, a)
                try:
                    return ("valid", datetime.date(int(ystr), m, d).isoformat())
                except ValueError:
                    return ("corrupt", "")
            return ("ambiguous_date", raw)
        if do_norm and len(ystr) == 4:
            y = int(ystr)
            if a > 12 and 1 <= b <= 12:
                try:
                    return ("valid", datetime.date(y, b, a).isoformat())
                except ValueError:
                    return ("corrupt", "")
            if b > 12 and 1 <= a <= 12:
                try:
                    return ("valid", datetime.date(y, a, b).isoformat())
                except ValueError:
                    return ("corrupt", "")
            if a == b and 1 <= a <= 12:
                try:
                    return ("valid", datetime.date(y, a, b).isoformat())
                except ValueError:
                    return ("corrupt", "")
            return ("corrupt", "")

    if not do_norm:
        return None

    # ISO-like date or datetime: YYYY-MM-DD, YYYY/M/D, YYYY.M.D, YYYY年M月D日, optional time & TZ.
    iso = re.fullmatch(
        r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?"
        r"(?:[T\s]+(\d{1,2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-]\d{2}:?\d{2})?)?",
        token,
    )
    if iso:
        y, m, d = int(iso[1]), int(iso[2]), int(iso[3])
        try:
            date_str = datetime.date(y, m, d).isoformat()
        except ValueError:
            return ("corrupt", "")
        if iso[4] is not None:
            hh, mm, ss = int(iso[4]), int(iso[5]), int(iso[6] or 0)
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                return ("corrupt", "")
            frac = ("." + iso[7]) if iso[7] else ""
            tz = iso[8] or ""
            if tz and tz != "Z" and ":" not in tz:
                tz = tz[:3] + ":" + tz[3:]
            return ("valid", f"{date_str}T{hh:02d}:{mm:02d}:{ss:02d}{frac}{tz}")
        return ("valid", date_str)

    # Named month dates: 25-Mar-2026, 25 Mar 2026, Mar 25, 2026, March 25 2026.
    months = {"jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
              "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
              "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
              "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12}
    dmy = re.fullmatch(r"(\d{1,2})[\s-]+([A-Za-z]+)[\s,-]+(\d{4})", token)
    if dmy and dmy[2].lower() in months:
        try:
            return ("valid", datetime.date(int(dmy[3]), months[dmy[2].lower()], int(dmy[1])).isoformat())
        except ValueError:
            return ("corrupt", "")
    mdy = re.fullmatch(r"([A-Za-z]+)[\s-]+(\d{1,2}),?[\s-]+(\d{4})", token)
    if mdy and mdy[1].lower() in months:
        try:
            return ("valid", datetime.date(int(mdy[3]), months[mdy[1].lower()], int(mdy[2])).isoformat())
        except ValueError:
            return ("corrupt", "")
    return None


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
        if spec.get("dispersion_column"):
            identifiers.append(spec["dispersion_column"])
            structural.add(spec["dispersion_column"])
    unit_col_targets = {}
    for field, rule in rules.items():
        if rule.get("unit_column"):
            ucol = rule["unit_column"]
            structural.add(ucol)
            if rule.get("to_unit"):
                prior = unit_col_targets.setdefault(ucol, rule["to_unit"])
                demand(prior == rule["to_unit"],
                       f"Measures sharing unit_column '{ucol}' must target the same to_unit")
    if spec.get("deduplication") in ("authority", "authoritative"):
        demand(spec.get("authority_field") in columns and isinstance(spec.get("authority_order"), list)
               and spec["authority_order"], "Specify authority_field and authority_order")
    unknown = (set(identifiers) | set(rules) | dates | structural) - set(columns)
    demand(not unknown, "Unknown fields " + repr(sorted(unknown)))
    demand(not (set(identifiers) | dates | structural).intersection(rules),
           "Identifiers, dates and unit names cannot be numeric measures")
    extras, scales, bounds = [], {}, set()
    repair_flag = any(t.format_info.get("repair_mojibake") for t in tables)
    for field, rule in rules.items():
        at = columns.index(field)
        variants = [rule]
        if field == value:
            variants.extend(spec["units"].values())
        else:
            if spec["mode"] == "aggregate" and re.search(
                    r"(?:^|[_\s])(sd|se|sem|std|stdev)(?:$|[_\s(])|标准差|标准误", field, re.I):
                rule.setdefault("scale_only", True)
                rule.setdefault("role", "spread")
            if rule.get("unit_column"):
                scales[field] = compile_scale(rule, allow_deferred_unit=True)
            elif "to_unit" in rule and not rule.get("from_unit"):
                _, header_unit = heading_parts(field)
                if header_unit:
                    rule["_header_unit"] = header_unit
                    scales[field] = compile_scale({**rule, "from_unit": header_unit}, allow_deferred_unit=True)
                else:
                    scales[field] = compile_scale(rule, allow_deferred_unit=True)
            else:
                scales[field] = compile_scale(rule)

        def _cell_text(val):
            txt = normalized(val) or ""
            if repair_flag:
                txt, _ = workbook_io.repair_mojibake_text(txt)
            return txt

        if any("±" in _cell_text(r[at]) for t in tables for _, _, r in t.records):
            rule.setdefault("spread", field + "_spread")
        if "spread" in rule:
            extras.append(rule["spread"])
        has_bound_rule = any(
            {"lod", "loq", "uloq", "dl", "mdl", "rl", "mql", "ulod"}.intersection(v) for v in variants
        )
        has_bound_cell = any(
            parse_comparator(_cell_text(r[at]), rule.get("decimal_mark", ".")) is not None
            or _cell_text(r[at]).startswith(("<", ">", "≤", "≥"))
            for t in tables for _, _, r in t.records
        )
        if has_bound_rule or has_bound_cell:
            bounds.add(field)
            extras.extend((field + "_bound", field + "_operator"))
    demand(len(set(columns + extras)) == len(columns + extras), "Derived column name collision")
    return list(dict.fromkeys(identifiers)) if spec["key"] else [], extras, scales, bounds, unit_col_targets


def long_rule(source, spec, cache):
    analyte = normalized(source[spec["analyte"]]) or ""
    unit = normalized(source[spec["unit_column"]]) or ""
    disp_col = spec.get("dispersion_column")
    is_disp = False
    if disp_col:
        disp_val = (normalized(source[disp_col]) or "").casefold()
        is_disp = disp_val in {v.casefold() for v in spec.get("dispersion_values", [])}
    key = (analyte, unit, is_disp)
    if key not in cache:
        base = spec["measures"][spec["value"]]
        rule = {**base, **spec["units"].get(analyte, {})}
        if is_disp:
            rule["scale_only"] = True
            rule["role"] = "spread"
        unit_label = unit or rule.get("from_unit")
        if unit_label:
            rule["from_unit"] = unit_label
            rule.setdefault("to_unit", unit_label)
        if "spread" in base:
            rule["spread"] = base["spread"]
        cache[key] = rule, compile_scale(rule, allow_deferred_unit=not bool(unit_label))
    return analyte, cache[key]


def shown(value, places):
    """Round the exact quotient only once, including halfway decimal ties."""
    if places is not None:
        count = int(places)
        rounded = Decimal(round(Fraction(value) * 10 ** count))
        sign, digits, _ = rounded.as_tuple()
        return format(Decimal((sign, digits, -count)), "f")
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def shown_sigfigs(exact, sig):
    """Round an exact rational value to k significant digits with ROUND_HALF_EVEN."""
    k = int(sig)
    if exact == 0:
        return "0" if k == 1 else "0." + "0" * (k - 1)
    neg = exact < 0
    mag = abs(exact)
    e = int((mag.numerator.bit_length() - mag.denominator.bit_length()) * 0.3010299956639812)
    while mag >= _pow10(e + 1):
        e += 1
    while mag < _pow10(e):
        e -= 1
    decimals = k - 1 - e
    if decimals >= 0:
        scaled = round(mag * (10 ** decimals))
        if scaled >= 10 ** k:
            e += 1
            decimals = k - 1 - e
            scaled = round(mag * (10 ** decimals)) if decimals >= 0 else round(mag / (10 ** (-decimals)))
        if decimals >= 0:
            digits = tuple(int(ch) for ch in str(scaled))
            return format(Decimal((1 if neg else 0, digits, -decimals)), "f")
    factor = 10 ** (-decimals)
    scaled = round(mag / factor)
    if scaled >= 10 ** k:
        factor *= 10
        scaled = round(mag / factor)
    return ("-" if neg else "") + str(scaled * factor)


def _record_rev(trace, conv_exact, disp_rounded, recoverable):
    revs = trace.setdefault("_rev", [])
    revs.append((conv_exact, disp_rounded, recoverable))


def _finalize_rev(trace):
    revs = trace.pop("_rev", None)
    if not revs:
        trace.setdefault("conversion_exact", "")
        trace.setdefault("display_rounded", "")
        trace.setdefault("recoverable_from_display", "")
        return
    trace["conversion_exact"] = "true" if all(r[0] for r in revs) else "false"
    trace["display_rounded"] = "true" if any(r[1] for r in revs) else "false"
    trace["recoverable_from_display"] = "true" if all(r[2] for r in revs) else "false"


def convert_number(value, affine, rule, trace, spread=False):
    """Keep the rational reading for identity and range checks, plus its display spelling."""
    ratio = Fraction(affine.multiplier) / Fraction(affine.divisor)
    if spread:
        ratio = abs(ratio)
    shift = Fraction(0) if spread else Fraction(affine.shift)
    exact = Fraction(value) * ratio + shift
    nonzero_slope = affine.multiplier != 0

    if rule.get("places") is not None:
        text = shown(exact, rule["places"])
        rounded = Fraction(text) != exact
        if rounded:
            trace["rounding"] = "half_even"
        _record_rev(trace, True, rounded, (not rounded) and nonzero_slope)
        return exact, text

    if rule.get("significant_digits") is not None:
        text = shown_sigfigs(exact, rule["significant_digits"])
        rounded = Fraction(text) != exact
        if rounded:
            trace["rounding"] = "significant_digits"
        _record_rev(trace, True, rounded, (not rounded) and nonzero_slope)
        return exact, text

    # Base-ten unit changes can move the decimal point directly in the
    # original coefficient. In particular 1.20 × 10⁻³ retains all three digits.
    sign, digits, exponent = value.as_tuple()
    factor_val = abs(affine.multiplier) if spread else affine.multiplier
    factor = factor_val.as_tuple()
    if not shift and affine.divisor == 1 and factor.digits == (1,) and factor_val > 0:
        if not value:
            text = format(value, "f") if rule.get("decimal_mark", ".") == "." else "0"
            _record_rev(trace, True, False, nonzero_slope)
            return exact, text
        moved = Decimal((sign, digits, exponent + factor.exponent))
        text = format(moved, "f") if exponent < 0 else shown(moved, None)
        _record_rev(trace, True, False, nonzero_slope)
        return exact, text

    with localcontext() as ctx:
        # A terminating denominator 2**a * 5**b needs at most max(a,b)
        # fractional places. The bit length is a conservative upper bound.
        numerator = Decimal(exact.numerator)
        ctx.prec = max(100, len(numerator.as_tuple().digits) + exact.denominator.bit_length() + 2)
        ctx.rounding = ROUND_HALF_EVEN
        ctx.clear_flags()
        decimal_value = numerator / Decimal(exact.denominator)
        inexact = bool(ctx.flags[Inexact])
        if inexact:
            trace["rounding"] = "inexact_division"
        text = shown(decimal_value, None)
        rounded = Fraction(text) != exact
        _record_rev(trace, not inexact, rounded or inexact, (not rounded) and (not inexact) and nonzero_slope)
        return exact, text


NO_SPACE_RANGE = re.compile(
    r"^([+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d+)?(?:\s*[^\s,;±-][^\s,;±-]{0,14})?)"
    r"-(\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?(?:\s*[^\s,;±-][^\s,;±-]{0,14})?)$"
)


def interval(text, rule):
    """Only unambiguous paired endpoints, with optional open or closed bounds."""
    token = normalized(text) or ""
    if not token:
        return None
    bracketed = token.startswith(("[", "(")) and token.endswith(("]", ")"))
    body = token[1:-1] if bracketed else token
    parts = re.split(r"\.\.|[~–—至;]|\s+-\s+", body)
    if len(parts) == 2 and all(p.strip() for p in parts):
        return [p.strip() for p in parts]
    if bracketed and rule.get("decimal_mark") != ",":
        comma_spaced = re.split(r",\s+", body)
        if len(comma_spaced) == 2 and all(p.strip() for p in comma_spaced):
            return [p.strip() for p in comma_spaced]
        if body.count(",") == 1:
            comma_bare = body.split(",")
            if len(comma_bare) == 2 and all(p.strip() for p in comma_bare):
                return [p.strip() for p in comma_bare]
    # No-space numeric hyphen range like 10-20 or 20-30 °C (never ISO dates or scientific e-3).
    if not bracketed and "±" not in body and body.count("-") <= 2:
        m = NO_SPACE_RANGE.fullmatch(body)
        if m and not re.search(r"[eE]$", m.group(1)):
            left_s, right_s = m.group(1).strip(), m.group(2).strip()
            mark = rule.get("decimal_mark", ".")
            l_core, _ = split_inline_unit(left_s, custom_unit_names(rule))
            r_core, _ = split_inline_unit(right_s, custom_unit_names(rule))
            if as_decimal(l_core, mark) is not None and as_decimal(r_core, mark) is not None:
                return [left_s, right_s]
    return None


def _resolve_unit_and_scale(inline_unit, rule, scale, row_unit=None, unit_col_name=None):
    """Resolve effective (from_unit, to_unit, scale) or return a unit_conflict message."""
    c_units = custom_unit_names(rule)
    to_unit = rule.get("to_unit")
    explicit_from = rule.get("from_unit")
    header_unit = rule.get("_header_unit")

    if unit_col_name:
        if inline_unit and row_unit:
            if canonical_unit(inline_unit, c_units) != canonical_unit(row_unit, c_units):
                return None, None, None, f"inline '{inline_unit}' disagrees with {unit_col_name} '{row_unit}'"
            eff_from = row_unit
        elif inline_unit:
            eff_from = inline_unit
        else:
            eff_from = row_unit or explicit_from
        if not eff_from and to_unit:
            return None, None, None, f"missing source unit for target '{to_unit}'"
    elif explicit_from:
        if inline_unit and canonical_unit(inline_unit, c_units) != canonical_unit(explicit_from, c_units):
            if rule.get("allow_inline_units"):
                eff_from = inline_unit
            else:
                return None, None, None, f"inline '{inline_unit}' disagrees with declared '{explicit_from}'"
        else:
            eff_from = explicit_from
    elif to_unit:
        eff_from = inline_unit or header_unit
        if not eff_from:
            return None, None, None, f"missing source unit for target '{to_unit}'"
    else:
        return explicit_from or "", to_unit or "", scale, ""

    eff_to = to_unit or eff_from
    if scale is not None and scale[0] is not None and eff_from == explicit_from and eff_to == to_unit:
        return eff_from, eff_to, scale, ""
    eff_rule = {**rule, "from_unit": eff_from, "to_unit": eff_to}
    try:
        eff_scale = compile_scale(eff_rule)
    except ValueError as exc:
        return eff_from, eff_to, None, f"incompatible unit '{eff_from}' -> '{eff_to}': {exc}"
    return eff_from, eff_to, eff_scale, ""


def _lookup_limit_threshold(label, rule):
    if label in LOD_LABELS:
        for key in (label, "lod", "dl", "mdl"):
            if rule.get(key) not in (None, ""):
                return rule[key]
        return None
    if label in LOQ_LABELS:
        for key in (label, "loq", "rl", "mql"):
            if rule.get(key) not in (None, ""):
                return rule[key]
        return None
    if label in ULOQ_LABELS:
        for key in (label, "uloq", "ulod"):
            if rule.get(key) not in (None, ""):
                return rule[key]
        return None
    return None


def _conflict_trace(token, detail, from_unit="", to_unit=""):
    return {
        "flag": "corrupt", "value": "", "spread_value": "", "spread_flag": "", "rounding": "",
        "normalized": token, "unit_conflict": detail,
        "from_unit": from_unit, "to_unit": to_unit,
        "conversion_exact": "", "display_rounded": "", "recoverable_from_display": "",
    }, ("unit_conflict", detail, token)


def transform(raw, rule, scale, row_unit=None, unit_col_name=None, repair_mojibake=False):
    if raw is None:
        trace, sig = scalar(None, rule, scale)
        trace["normalized"] = None
        _finalize_rev(trace)
        return trace, sig
    token = normalized(raw)
    repaired = False
    if repair_mojibake:
        token, repaired = workbook_io.repair_mojibake_text(token)
        token = normalized(token)
    if rule is None:
        trace, sig = scalar(token, None, None)
        trace["normalized"] = token
        if repaired:
            trace["mojibake_repaired"] = True
        _finalize_rev(trace)
        return trace, sig

    c_units = custom_unit_names(rule)
    # Check outer unit after closing bracket: e.g. [20, 30] °C
    outer_unit = None
    work_token = token
    if re.search(r"[\])]\s*[^\s]", work_token):
        stripped, u = split_inline_unit(work_token, c_units)
        if u and stripped.startswith(("[", "(")) and stripped.endswith(("]", ")")):
            work_token, outer_unit = stripped, u

    endpoints = interval(work_token, rule)
    if endpoints:
        opening, closing = (work_token[0], work_token[-1]) if work_token[0] in "[(" else ("[", "]")
        parsed_ends = []
        end_units = []
        for part in endpoints:
            core, u = split_inline_unit(part, c_units)
            parsed_ends.append(core)
            end_units.append(u)
        shared_unit = outer_unit
        if shared_unit is None:
            if end_units[0] and end_units[1]:
                if canonical_unit(end_units[0], c_units) == canonical_unit(end_units[1], c_units):
                    shared_unit = end_units[0]
            else:
                shared_unit = end_units[1] or end_units[0]

        end_scales = []
        end_from_units = []
        eff_to = rule.get("to_unit", "")
        for idx in range(2):
            u_choice = end_units[idx] or shared_unit
            ef, et, esc, err = _resolve_unit_and_scale(u_choice, rule, scale, row_unit, unit_col_name)
            if err:
                tr, sig = _conflict_trace(token, err, ef or u_choice or "", et or eff_to)
                if repaired:
                    tr["mojibake_repaired"] = True
                return tr, sig
            end_scales.append(esc)
            end_from_units.append(ef)
            if et:
                eff_to = et

        tokens = [power_form(p) for p in parsed_ends]
        eff_rules = [{**rule, "from_unit": end_from_units[i], "to_unit": eff_to} for i in range(2)]
        converted = [scalar(tokens[i], eff_rules[i], end_scales[i]) for i in range(2)]
        left, right = [entry[0] for entry in converted]
        left_sig, right_sig = converted[0][1], converted[1][1]
        a, b = [as_decimal(part, rule.get("decimal_mark", ".")) for part in tokens]
        trace = {"spread_value": "", "spread_flag": "", "unit_conflict": "",
                 "from_unit": end_from_units[0] if end_from_units[0] == end_from_units[1] else f"{end_from_units[0]}|{end_from_units[1]}",
                 "to_unit": eff_to, "_effective_scale": end_scales[0]}
        for side in (left, right):
            for rev_item in side.get("_rev", []):
                _record_rev(trace, *rev_item)
        trace["interval_flags"] = "|".join(r["flag"] for r in (left, right))
        trace["rounding"] = left["rounding"] or right["rounding"]
        negative_slope = end_scales[0][0].multiplier < 0 and end_scales[1][0].multiplier < 0
        if a is None or b is None or not left["value"] or not right["value"]:
            trace.pop("_rev", None)
            trace.update(value="", flag="incomplete_interval")
            edges = (opening, closing)
            signature = ("interval", edges, left_sig, right_sig)
        elif a > b:
            trace.pop("_rev", None)
            trace.update(value="", flag="reversed_interval")
            edges = (opening, closing)
            signature = ("interval", edges, left_sig, right_sig)
        else:
            if negative_slope:
                # Negative affine slope reverses endpoint order and swaps open/closed brackets.
                new_open = "[" if closing == "]" else "("
                new_close = "]" if opening == "[" else ")"
                trace.update(
                    value=new_open + right["value"] + ", " + left["value"] + new_close,
                    flag="range" if "range" in trace["interval_flags"] else "valid",
                )
                edges = (new_open, new_close)
                signature = ("interval", edges, right_sig, left_sig)
            else:
                trace.update(
                    value=opening + left["value"] + ", " + right["value"] + closing,
                    flag="range" if "range" in trace["interval_flags"] else "valid",
                )
                edges = (opening, closing)
                signature = ("interval", edges, left_sig, right_sig)
        trace["normalized"] = work_token
        if repaired:
            trace["mojibake_repaired"] = True
        _finalize_rev(trace)
        return trace, signature

    # Handle scalar, censored inequality, or center ± spread.
    if "±" in work_token:
        parts = [s.strip() for s in work_token.split("±")]
        if len(parts) > 2:
            tr = {"flag": "corrupt", "value": "", "spread_value": "", "spread_flag": "",
                  "rounding": "", "normalized": work_token, "unit_conflict": ""}
            _finalize_rev(tr)
            return tr, ("corrupt", work_token)
        c_core, c_unit = split_inline_unit(parts[0], c_units)
        s_core, s_unit = split_inline_unit(parts[1], c_units)
        if c_unit and s_unit and canonical_unit(c_unit, c_units) != canonical_unit(s_unit, c_units):
            # Allow °C center with K spread (identical step size) if compatible with target; else conflict.
            c_is_temp = c_unit in TEMP_UNITS and s_unit in TEMP_UNITS
            if not (c_is_temp and TEMP_UNITS[c_unit][0] == TEMP_UNITS[s_unit][0]):
                tr, sig = _conflict_trace(token, f"center unit '{c_unit}' disagrees with spread unit '{s_unit}'",
                                          c_unit, rule.get("to_unit", ""))
                if repaired:
                    tr["mojibake_repaired"] = True
                return tr, sig
        inline_u = c_unit or s_unit
        ef, et, esc, err = _resolve_unit_and_scale(inline_u, rule, scale, row_unit, unit_col_name)
        if err:
            tr, sig = _conflict_trace(token, err, ef or inline_u or "", et or rule.get("to_unit", ""))
            if repaired:
                tr["mojibake_repaired"] = True
            return tr, sig
        eff_rule = {**rule, "from_unit": ef, "to_unit": et}
        trace, signature = scalar(f"{power_form(c_core)} ± {power_form(s_core)}", eff_rule, esc)
        trace.update(from_unit=ef, to_unit=et, _effective_scale=esc, normalized=work_token)
        if repaired:
            trace["mojibake_repaired"] = True
        _finalize_rev(trace)
        return trace, signature

    # Single scalar or comparator token.
    stripped_core, inline_u = split_inline_unit(work_token, c_units)
    # Check non-numeric missing/ND/empty BEFORE enforcing source unit presence.
    prelim = category(stripped_core if inline_u else work_token, rule)
    comp = parse_comparator(stripped_core if inline_u else work_token, rule.get("decimal_mark", "."))
    if prelim in ("empty", "missing", "not_detected", "sentinel", "sql_null") and not inline_u:
        eff_from = row_unit or rule.get("from_unit") or rule.get("_header_unit") or ""
        eff_to = rule.get("to_unit") or eff_from
        eff_scale = scale if (scale and scale[0] is not None) else (Scale(), Decimal("-Infinity"), Decimal("Infinity"))
        trace, signature = scalar(work_token, {**rule, "from_unit": eff_from, "to_unit": eff_to}, eff_scale)
        trace.update(from_unit=eff_from, to_unit=eff_to, _effective_scale=eff_scale, normalized=work_token)
        if repaired:
            trace["mojibake_repaired"] = True
        _finalize_rev(trace)
        return trace, signature

    # Symbolic bound like <LOD / BDL without numeric threshold in rule needs no unit failure if no unit.
    if comp is not None and comp[3] and _lookup_limit_threshold(comp[3], rule) is None and not inline_u:
        eff_from = row_unit or rule.get("from_unit") or rule.get("_header_unit") or ""
        eff_to = rule.get("to_unit") or eff_from
        eff_scale = scale if (scale and scale[0] is not None) else (Scale(), Decimal("-Infinity"), Decimal("Infinity"))
        trace, signature = scalar(work_token, {**rule, "from_unit": eff_from, "to_unit": eff_to}, eff_scale)
        trace.update(from_unit=eff_from, to_unit=eff_to, _effective_scale=eff_scale, normalized=work_token)
        if repaired:
            trace["mojibake_repaired"] = True
        _finalize_rev(trace)
        return trace, signature

    ef, et, esc, err = _resolve_unit_and_scale(inline_u, rule, scale, row_unit, unit_col_name)
    if err:
        tr, sig = _conflict_trace(token, err, ef or inline_u or "", et or rule.get("to_unit", ""))
        if repaired:
            tr["mojibake_repaired"] = True
        return tr, sig
    eff_rule = {**rule, "from_unit": ef, "to_unit": et}
    clean_core = power_form(stripped_core if inline_u else scientific(work_token, eff_rule))
    trace, signature = scalar(clean_core, eff_rule, esc)
    trace.update(from_unit=ef, to_unit=et, _effective_scale=esc, normalized=clean_core)
    if repaired:
        trace["mojibake_repaired"] = True
    _finalize_rev(trace)
    return trace, signature


def scalar(raw, rule, scale):
    key = category(raw, rule or {})
    trace = {"flag": key, "value": "", "spread_value": "", "spread_flag": "", "rounding": "", "unit_conflict": ""}
    if rule is None:
        trace["value"] = "" if raw is None else raw
        return trace, ("text", raw)
    mark = rule.get("decimal_mark", ".")
    if key in ("below_limit", "above_limit"):
        comp = parse_comparator(normalized(raw), mark)
        flag_name, op, body, label = comp
        affine = scale[0]
        neg_slope = affine.multiplier < 0
        if neg_slope:
            op = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}[op]
            flag_name = "above_limit" if flag_name == "below_limit" else "below_limit"
            trace["flag"] = flag_name
        trace["bound_direction"] = op
        if label:
            thresh = _lookup_limit_threshold(label, rule)
            if thresh is None:
                return trace, (flag_name, op, label, None)
            boundary = exact_setting(thresh)
        else:
            boundary = as_decimal(body, mark)
        exact, trace["bound"] = convert_number(boundary, affine, rule, trace)
        # Canonicalize equivalent numeric bounds (e.g. <=500 ug/L vs ≤0.50 mg/L) to identical signature!
        return trace, (flag_name, op, label, exact)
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
        value = as_decimal(part, mark)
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
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue().encode("utf-8")


AUDIT = ["dataset", "relation", "row", "line_end", "column", "field", "raw_field", "raw", "normalized",
         "analyte", "interval_flags", "value", "flag", "spread_field", "spread_value", "spread_flag",
         "from_unit", "to_unit", "molar_mass", "multiplier", "divisor", "offset", "rounding",
         "disposition", "output_row", "bound_field", "bound", "bound_direction", "operator_field",
         "unit_conflict", "conversion_exact", "display_rounded", "recoverable_from_display"]
ROW_FIELDS = ["dataset", "relation", "row", "line_end", "disposition", "reason", "selected_dataset",
              "selected_relation", "selected_source_row", "output_row"]
SKIPPED_FIELDS = ["dataset", "relation", "row", "line_end", "reason", "raw_text"]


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
    key, extras, scales, bounds, unit_col_targets = compile_rules(tables, spec)
    rows, cells, groups, cache = [], [], defaultdict(list), {}
    strategy = spec.get("deduplication", "equal")
    long = spec["mode"] == "long"
    columns = tables[0].columns
    flags = Counter()
    unit_conflicts = []
    mojibake_repaired_count = 0
    key_set = set(key)
    for table in tables:
        repair_moj = bool(table.format_info.get("repair_mojibake", False))
        for start, end, originals in table.records:
            source = dict(zip(columns, originals))
            location = dict(dataset=table.name, relation=table.relation, row=start, line_end=end)
            result, identity, log = {}, [], []
            analyte = ""
            if long:
                analyte, (reading, reading_scale) = long_rule(source, spec, cache)
            # Track whether any measure referencing a wide unit_column had a unit_conflict on this row.
            row_ucol_conflict = set()
            # Pre-evaluate measure cells to know if unit_column had conflict, OR update unit_column after pass.
            cell_traces = {}
            for position, (field, raw) in enumerate(source.items(), 1):
                rule, scale = spec["measures"].get(field), scales.get(field)
                row_unit = None
                ucol_name = None
                if long and field == spec["value"]:
                    rule, scale = reading, reading_scale
                    ucol_name = spec["unit_column"]
                    row_unit = normalized(source[ucol_name]) or ""
                    if repair_moj and row_unit:
                        row_unit, _ = workbook_io.repair_mojibake_text(row_unit)
                elif rule is not None and rule.get("unit_column"):
                    ucol_name = rule["unit_column"]
                    row_unit = normalized(source[ucol_name]) or ""
                    if repair_moj and row_unit:
                        row_unit, _ = workbook_io.repair_mojibake_text(row_unit)
                trace, signature = transform(raw, rule, scale, row_unit=row_unit,
                                             unit_col_name=ucol_name, repair_mojibake=repair_moj)
                if trace.pop("mojibake_repaired", False):
                    mojibake_repaired_count += 1
                if long and field == spec["unit_column"]:
                    raw_u = normalized(raw) or ""
                    if repair_moj and raw_u:
                        raw_u, _ = workbook_io.repair_mojibake_text(raw_u)
                    target = reading.get("to_unit", raw_u)
                    trace.update(value=target, from_unit=raw_u, to_unit=target)
                    signature = ("unit", target)
                elif rule is None:
                    date_res = normalize_date_cell(raw, field, spec)
                    if date_res is not None:
                        d_flag, d_val = date_res
                        trace.update(flag=d_flag, value=d_val)
                        signature = ("date", d_val)
                    elif field in key_set and (spec.get("normalize_keys") or spec.get("case_insensitive_keys")):
                        signature = ("key", normalize_key_value(trace["value"], spec))
                else:
                    if trace.get("unit_conflict"):
                        unit_conflicts.append({
                            "dataset": table.name, "relation": table.relation or "",
                            "row": start, "field": field, "analyte": analyte,
                            "raw": "" if raw is None else str(raw), "detail": trace["unit_conflict"],
                        })
                        if ucol_name:
                            row_ucol_conflict.add(ucol_name)
                    if field in bounds:
                        trace.update(bound_field=field + "_bound", operator_field=field + "_operator")
                        result[trace["bound_field"]] = trace.get("bound", "")
                        result[trace["operator_field"]] = trace.get("bound_direction", "")
                    if "spread" in rule:
                        result[rule["spread"]] = trace["spread_value"]
                    eff_scale = trace.pop("_effective_scale", scale)
                    affine = eff_scale[0] if (eff_scale and eff_scale[0] is not None) else Scale()
                    trace.update(
                        from_unit=trace.get("from_unit", rule.get("from_unit", "")),
                        to_unit=trace.get("to_unit", rule.get("to_unit", "")),
                        molar_mass=rule.get("molar_mass", ""),
                        multiplier=str(affine.multiplier),
                        divisor=str(affine.divisor),
                        offset=str(affine.shift),
                        spread_field=rule.get("spread", ""),
                    )
                trace.update(**location, analyte=analyte, column=position, field=field,
                             raw_field=table.format_info["raw_columns"][position-1], raw=raw)
                cell_traces[field] = (trace, signature, position - 1)
                identity.append(signature)
                log.append(trace)
                result[field] = trace["value"]

            # Update paired wide/aggregate unit_column cells to target to_unit when no conflict occurred.
            for ucol, target_u in unit_col_targets.items():
                if ucol in cell_traces and ucol not in row_ucol_conflict:
                    tr, _, idx = cell_traces[ucol]
                    raw_u = normalized(source[ucol]) or ""
                    if repair_moj and raw_u:
                        raw_u, _ = workbook_io.repair_mojibake_text(raw_u)
                    tr.update(value=target_u, from_unit=raw_u, to_unit=target_u)
                    result[ucol] = target_u
                    identity[idx] = ("unit", target_u)
            if long and spec["unit_column"] in row_ucol_conflict:
                tr, _, idx = cell_traces[spec["unit_column"]]
                raw_u = normalized(source[spec["unit_column"]]) or ""
                tr.update(value=raw_u)
                result[spec["unit_column"]] = raw_u
                identity[idx] = ("unit_conflict_col", raw_u)

            for tr in log:
                flags[tr["flag"]] += 1
            cells.extend(log)
            item = dict(location, raw=source, clean=result, cells=log, identity=tuple(identity), state="kept", reason="")
            rows.append(item)
            if key:
                pk_raw = [result[column] for column in key]
                if any(category(v, {}) != "valid" for v in pk_raw):
                    item.update(state="conflict", reason="incomplete_key")
                else:
                    pk = tuple(normalize_key_value(v, spec) for v in pk_raw)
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

    skipped_all = [rec for t in tables for rec in t.skipped_records]
    cached_formulas = [dict(dataset=t.name, **f) for t in tables for f in t.format_info.get("cached_formulas", [])]
    fallback_encodings = [(t.name, t.format_info["encoding_fallback"]) for t in tables
                          if t.format_info.get("encoding_fallback")]
    rep_chars = sum(t.format_info.get("replacement_chars", 0) for t in tables)

    notices = []
    for name, rule in list(spec["measures"].items()) + [(k[0], r) for k, (r, _) in cache.items()]:
        if not rule.get("allow_zero_as_missing") and any(
                as_decimal(token, rule.get("decimal_mark", ".")) == 0 or as_decimal(token) == 0
                for token in rule.get("sentinels", [])):
            notices.append(f"{name} lists 0 as missing. A true zero is preserved.")
    for fname, enc in fallback_encodings:
        notices.append(f"{fname} was decoded via fallback encoding {enc}; confirm encoding in clean_spec.json.")
    if mojibake_repaired_count:
        notices.append(f"{mojibake_repaired_count} mojibake tokens were reversibly repaired (raw values logged).")
    if rep_chars:
        notices.append(f"{rep_chars} Unicode replacement character(s) (U+FFFD) were found in source text.")
    if cached_formulas:
        coords = ", ".join(f"{f['sheet']}!{f['cell']}" for f in cached_formulas[:5])
        notices.append(f"{len(cached_formulas)} cached Excel formula value(s) read ({coords}); verify formulas externally.")
    if skipped_all:
        by_reason = Counter(r["reason"] for r in skipped_all)
        summary_str = ", ".join(f"{k}={v}" for k, v in sorted(by_reason.items()))
        notices.append(f"{len(skipped_all)} non-data physical row(s) skipped ({summary_str}); see skipped_rows.csv.")
    if unit_conflicts:
        notices.append(f"{len(unit_conflicts)} cell(s) have unit conflicts; values left blank for review.")
    if flags["ambiguous_date"]:
        notices.append(f'{flags["ambiguous_date"]} ambiguous date values retain their original spelling.')
    if flags["range"]:
        notices.append(f'{flags["range"]} out-of-range measurements were flagged and retained.')
    if conflicts:
        notices.append(f"{len(conflicts)} rows have missing or conflicting keys. See conflicts.csv.")
    products, outlier_counts = quality_ledgers(cells, lineage, spec)
    counts = {name: sum(1 for _ in csv.DictReader(io.StringIO(data.decode("utf8"))))
              for name, data in products.items()}
    if skipped_all:
        products["skipped_rows.csv"] = as_csv(SKIPPED_FIELDS, skipped_all)
        counts["skipped_rows.csv"] = len(skipped_all)
    if counts["duplicates.csv"]:
        notices.append(f'{counts["duplicates.csv"]} rows participated in duplicate decisions.')
    if counts["outliers.csv"]:
        notices.append(f'{counts["outliers.csv"]} potential outliers were retained for field review.')
    if counts["invalid_numeric.csv"]:
        notices.append(f'{counts["invalid_numeric.csv"]} invalid measurements or components need review.')
    if counts["missing.csv"]:
        notices.append("Missing and censored readings are recorded without imputation.")

    field_quality = compute_field_quality(cells, spec, outlier_counts)
    physical_accounting = [
        {"dataset": t.name, "relation": t.relation or "", **t.format_info.get("physical_accounting", {})}
        for t in tables
    ]
    stats = {"dataset": tables[0].name if len(tables) == 1 else [t.name for t in tables],
             "relation": tables[0].relation if len(tables) == 1 else None,
             "sources": spec["sources"], "mode": spec["mode"], "deduplication": strategy,
             "warnings": list(dict.fromkeys(notices)), "effective_key": key,
             "input_rows": len(rows), "retained": len(kept), "duplicates": len(rows)-len(kept)-len(conflicts),
             "quarantined": len(conflicts), "source_cells": len(cells), "flags": dict(flags),
             "conflict_row_column": metadata[0], "conflict_reason_column": metadata[1],
             "conflict_source_columns": metadata[2:], "quality_ledgers": counts,
             "field_quality": field_quality, "unit_conflicts": unit_conflicts,
             "skipped_rows": len(skipped_all), "cached_formulas": cached_formulas,
             "mojibake_repaired": mojibake_repaired_count,
             "physical_accounting": physical_accounting,
             "transforms": {k: {rk: rv for rk, rv in v.items() if not rk.startswith("_")}
                            for k, v in spec["measures"].items()}}
    if long:
        stats["analyte_units"] = [{"analyte": a, "from_unit": u, "to_unit": rule.get("to_unit", u),
                                   "dispersion": bool(is_d)}
                                  for (a, u, is_d), (rule, _) in sorted(cache.items())]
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


def compute_field_quality(cells, spec, outlier_counts):
    """Per-measurement quality counts with explicit observation denominators."""
    stats_map = {}
    long = spec["mode"] == "long"

    def _bucket(label):
        return stats_map.setdefault(label, {
            "observations": 0, "measured": 0, "true_zero": 0, "missing_or_empty": 0,
            "sentinel": 0, "not_detected": 0, "left_censored": 0, "right_censored": 0,
            "range_flagged": 0, "stat_outliers": 0, "converted": 0,
            "unit_conflicts": 0, "corrupt_other": 0,
        })

    for cell in cells:
        field = cell["field"]
        if field not in spec["measures"]:
            continue
        label = f"{field}:{cell['analyte']}" if (long and cell.get("analyte")) else field
        b = _bucket(label)
        b["observations"] += 1
        flag = cell["flag"]
        if flag in ("valid", "range"):
            b["measured"] += 1
            if flag == "range":
                b["range_flagged"] += 1
            if cell["value"] and not cell.get("interval_flags"):
                val = as_decimal(cell["value"])
                if val == 0:
                    b["true_zero"] += 1
        elif flag in ("empty", "missing", "sql_null"):
            b["missing_or_empty"] += 1
        elif flag == "sentinel":
            b["sentinel"] += 1
        elif flag == "not_detected":
            b["not_detected"] += 1
        elif flag == "below_limit":
            b["left_censored"] += 1
        elif flag == "above_limit":
            b["right_censored"] += 1
        elif cell.get("unit_conflict"):
            b["unit_conflicts"] += 1
        else:
            b["corrupt_other"] += 1
        fu, tu = cell.get("from_unit", ""), cell.get("to_unit", "")
        if fu and tu and canonical_unit(fu) != canonical_unit(tu) and (
                flag in ("valid", "range") or cell.get("bound")):
            b["converted"] += 1

    for label, cnt in outlier_counts.items():
        if label in stats_map:
            stats_map[label]["stat_outliers"] = cnt
    return stats_map


def quality_ledgers(cells, lineage, spec):
    from statistics import median
    fields = ["dataset", "relation", "row", "line_end", "column", "field", "analyte", "raw", "flag", "value",
              "from_unit", "to_unit", "bound", "bound_direction", "unit_conflict", "disposition", "output_row"]
    rows = {"missing.csv": [], "invalid_numeric.csv": [], "outliers.csv": []}
    samples = defaultdict(list)
    outlier_counts = Counter()
    long = spec["mode"] == "long"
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
                and flag in {"valid", "range"} and cell["value"] and not cell.get("interval_flags")):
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
                label = f"{item['field']}:{item['analyte']}" if (long and item.get("analyte")) else item["field"]
                outlier_counts[label] += 1
    output = {name: as_csv(fields + (["tukey", "modified_z"] if name == "outliers.csv" else []), records)
              for name, records in rows.items()}
    output["invalid.csv"] = output["invalid_numeric.csv"]
    output["duplicates.csv"] = as_csv(ROW_FIELDS, [r for r in lineage if r["reason"] and r["reason"] != "incomplete_key"])
    return output, outlier_counts


def reopen(path):
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def reconcile(out, tables, stats, row_lineage_name="row_lineage.csv", conflicts_name="conflicts.csv",
              skipped_name="skipped_rows.csv"):
    raw_rows = {(t.name, t.relation or "", str(start)): [v or "" for v in values]
                for t in tables for start, _, values in t.records}
    lineage = reopen(child(out, row_lineage_name))
    unseen = set(raw_rows)
    quarantined, kept, duplicates = set(), set(), 0
    kept_keys = set()
    dup_checks = []
    for row in lineage:
        key = row["dataset"], row["relation"], row["row"]
        demand(key in unseen, "Row provenance mismatch", Unresolved)
        unseen.remove(key)
        state = row["disposition"]
        if state == "kept":
            kept.add(int(row["output_row"]))
            kept_keys.add(key)
        elif state == "conflict":
            quarantined.add(key)
        else:
            chosen = row["selected_dataset"], row["selected_relation"], row["selected_source_row"]
            demand(state == "duplicate" and chosen in raw_rows and chosen != key, "Bad duplicate lineage", Unresolved)
            dup_checks.append((key, chosen, row["reason"]))
            duplicates += 1
    for _, chosen, _ in dup_checks:
        demand(chosen in kept_keys, "Duplicate representative was not retained", Unresolved)
    demand(not unseen and kept == set(range(2, stats["retained"]+2)) and
           duplicates == stats["duplicates"] and len(quarantined) == stats["quarantined"],
           "Row accounting discrepancy", Unresolved)
    dataset, relation = stats["conflict_source_columns"]
    for record in reopen(child(out, conflicts_name)):
        key = record[dataset], record[relation], record[stats["conflict_row_column"]]
        demand(key in quarantined and record[stats["conflict_reason_column"]] and
               [record[c] for c in tables[0].columns] == raw_rows[key], "Conflict provenance mismatch", Unresolved)
        quarantined.remove(key)
    demand(not quarantined, "Missing conflict record", Unresolved)
    # Physical record conservation check across all sources.
    total_skipped_expected = sum(len(t.skipped_records) for t in tables)
    for t in tables:
        acc = t.format_info.get("physical_accounting")
        if acc:
            demand(acc["physical_records"] == acc["header_records"] + acc["data_records"] + acc["skipped_rows"],
                   f"Physical row conservation failed for {t.name}", Unresolved)
    if total_skipped_expected:
        skipped_path = child(out, skipped_name)
        demand(skipped_path.is_file(), "Missing skipped_rows.csv for skipped physical records", Unresolved)
        demand(len(reopen(skipped_path)) == total_skipped_expected,
               "Skipped row count mismatch", Unresolved)


def run_cross_table_checks(spec, table_rows_map):
    """Evaluate declared cross-table referential and row-count checks."""
    results = []
    for check in spec.get("cross_table_checks", []):
        rule = str(check.get("rule", "subset")).lower()
        src_name = check["from_table"]
        dst_name = check["to_table"]
        demand(src_name in table_rows_map and dst_name in table_rows_map,
               f"cross_table_checks references unknown table ({src_name} / {dst_name})")
        src_rows = table_rows_map[src_name]
        dst_rows = table_rows_map[dst_name]
        severity = str(check.get("severity", "warning")).lower()
        if rule == "row_count_equal":
            passed = len(src_rows) == len(dst_rows)
            results.append({"rule": rule, "from_table": src_name, "to_table": dst_name,
                            "from_count": len(src_rows), "to_count": len(dst_rows),
                            "passed": passed, "severity": severity, "missing_keys": []})
            continue
        from_key = column_list(check.get("from_key", []))
        to_key = column_list(check.get("to_key", from_key))
        demand(from_key and len(from_key) == len(to_key), "cross_table_checks key lists must match in length")
        src_keys = {tuple(r.get(c, "") for c in from_key) for r in src_rows if all(r.get(c, "") for c in from_key)}
        dst_keys = {tuple(r.get(c, "") for c in to_key) for r in dst_rows if all(r.get(c, "") for c in to_key)}
        if rule == "subset":
            missing = sorted(src_keys - dst_keys)
            passed = not missing
        elif rule == "exact_match":
            missing = sorted((src_keys - dst_keys) | (dst_keys - src_keys))
            passed = not missing
        elif rule == "disjoint":
            missing = sorted(src_keys & dst_keys)
            passed = not missing
        else:
            raise ValueError("Unsupported cross_table_checks rule: " + rule)
        results.append({
            "rule": rule, "from_table": src_name, "to_table": dst_name,
            "from_key": from_key, "to_key": to_key,
            "from_distinct": len(src_keys), "to_distinct": len(dst_keys),
            "passed": passed, "severity": severity,
            "missing_keys": [list(k) for k in missing[:20]],
            "missing_count": len(missing),
        })
    return results


def narrative(stats):
    if stats.get("multi_table"):
        lines = ["# Multi-table field measurement audit", "",
                 f"Processed {len(stats['tables'])} tables ({stats['input_rows']} total rows: "
                 f"{stats['retained']} retained, {stats['duplicates']} merged, {stats['quarantined']} quarantined).",
                 "", "| Table | Output | Input rows | Retained | Duplicates | Quarantined | Unit conflicts |",
                 "|---|---|---:|---:|---:|---:|---:|"]
        for name, sub in stats["tables"].items():
            lines.append(f"| {name} | `{sub['table_name']}` | {sub['input_rows']} | {sub['retained']} | "
                         f"{sub['duplicates']} | {sub['quarantined']} | {len(sub.get('unit_conflicts', []))} |")
        if stats.get("cross_table_checks"):
            lines.extend(["", "## Cross-table checks", "",
                          "| Rule | From | To | Passed | Discrepancies |", "|---|---|---|---|---:|"])
            for chk in stats["cross_table_checks"]:
                lines.append(f"| {chk['rule']} | {chk['from_table']} | {chk['to_table']} | "
                             f"{'yes' if chk['passed'] else 'no'} | {chk.get('missing_count', 0)} |")
        for name, sub in stats["tables"].items():
            lines.extend(["", f"## Table: {name}", ""])
            lines.extend(_field_quality_section(sub))
        if stats.get("warnings"):
            lines.extend(["", "## Warnings", ""])
            lines.extend("- " + notice for notice in stats["warnings"])
        return ("\n".join(lines) + "\n").encode("utf-8")

    lines = ["# Field measurement audit", "",
             f"Read {stats['input_rows']} records from {stats['dataset']}. The {stats['deduplication']} policy "
             f"retained {stats['retained']}, merged {stats['duplicates']} and quarantined {stats['quarantined']}.",
             "", "Effective keys are " + (", ".join(stats["effective_key"]) or "unspecified. Each row is independent") + ".", "",
             "| Cell status | Count |", "|---|---:|"]
    lines.extend(f"| {name} | {count} |" for name, count in sorted(stats["flags"].items()))
    lines.extend(["", "| Measurement | Original unit | Output unit | Precision rule |", "|---|---|---|---|"])
    for name, rule in stats["transforms"].items():
        orig = rule.get("unit_column") and f"col:{rule['unit_column']}" or rule.get("from_unit", "unspecified")
        prec = (f"{rule['places']} dp" if "places" in rule else
                f"{rule['significant_digits']} sig" if "significant_digits" in rule else "exact/unspecified")
        lines.append(f"| {name} | {orig} | {rule.get('to_unit', 'unchanged')} | {prec} |")
    lines.extend(_field_quality_section(stats))
    if stats.get("unit_conflicts"):
        lines.extend(["", "## Unit conflicts", "",
                      "| Source | Row | Field | Raw | Detail |", "|---|---:|---|---|---|"])
        for item in stats["unit_conflicts"][:50]:
            src = item["dataset"] + (f" / {item['relation']}" if item["relation"] else "")
            lines.append(f"| {src} | {item['row']} | {item['field']} | `{item['raw']}` | {item['detail']} |")
    if stats.get("cached_formulas"):
        lines.extend(["", "## Cached Excel formulas", "",
                      "| File | Sheet | Cell | Formula | Cached value |", "|---|---|---|---|---|"])
        for item in stats["cached_formulas"][:50]:
            lines.append(f"| {item['dataset']} | {item['sheet']} | {item['cell']} | `{item['formula']}` | `{item['cached']}` |")
    lines.extend(["",
                  "Bounds describe censored observations without substituting point estimates. "
                  "A temperature offset applies only to the central reading or interval endpoints, never to dispersion. "
                  "Statistical outliers are flagged for sensitivity review rather than deleted automatically.", ""])
    lines.extend("- " + notice for notice in stats["warnings"])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _field_quality_section(stats):
    fq = stats.get("field_quality") or {}
    if not fq:
        return []
    lines = ["", "## Per-field quality summary", "",
             "| Field | N | Measured | True 0 | Missing | Sentinel | ND | Left-cens. | Right-cens. | Range | Outliers | Converted | Unit conflict | Other corrupt |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for label, row in fq.items():
        lines.append(
            f"| {label} | {row['observations']} | {row['measured']} | {row['true_zero']} | "
            f"{row['missing_or_empty']} | {row['sentinel']} | {row['not_detected']} | "
            f"{row['left_censored']} | {row['right_censored']} | {row['range_flagged']} | "
            f"{row['stat_outliers']} | {row['converted']} | {row['unit_conflicts']} | {row['corrupt_other']} |"
        )
    return lines


def _redact_sample_cell(val):
    text = normalized(val) or ""
    if not text:
        return "<empty>"
    if "±" in text:
        return "<num±num>"
    if text[0] in "<>≤≥":
        return "<bound>"
    if text.isdigit():
        return f"<digits:{len(text)}>"
    if as_decimal(text) is not None or as_decimal(text, ",") is not None:
        return "<num>"
    return f"<text:{len(text)}>"


def inventory(raw, work, files, case, staged=False, redact=False):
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
        samples = p.get("sample_rows") or []
        if samples:
            lines.extend(["", "### Sample preview (first " + str(len(samples)) + " rows" +
                          (", redacted" if redact else "") + ")", ""])
            cols = p["columns"]
            lines.append("| " + " | ".join(c.replace("|", "\\|") for c in cols) + " |")
            lines.append("|" + "|".join("---" for _ in cols) + "|")
            for row in samples:
                shown_cells = []
                for cell in row:
                    val = _redact_sample_cell(cell) if redact else cell.replace("\r", " ").replace("\n", " ")
                    if len(val) > 48:
                        val = val[:45] + "..."
                    shown_cells.append(val.replace("|", "\\|"))
                lines.append("| " + " | ".join(shown_cells) + " |")
        lines.append("")
    if overview.get("diagnostics"):
        lines.extend(["## Structural diagnostics & recommended options", ""])
        for name, diag in overview["diagnostics"].items():
            lines.append(f"- **{name}**: " + "; ".join(diag["hints"]))
            if diag.get("recommended"):
                lines.append("  Recommended: `" + json.dumps(diag["recommended"], ensure_ascii=False) + "`")
        lines.append("")
    lines.extend(f"- {name} — {issue}" for name, issue in overview["unreadable"].items())
    keys, paths = delivery.requirements(case.get("output_contract", {}), mandatory_only=True)
    lines.extend(["", "Required fields — " + ", ".join(sorted(keys)),
                  "Required files — " + ", ".join(sorted(paths)), ""])
    save(child(work, "ledger_digest.md"), "\n".join(lines).encode("utf8"))
    return initial, plan


def check_edition(raw, work, out, tables_by_entry, stats, full, products):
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
            if stats.get("multi_table"):
                for name, sub_tables, sub_stats, rl_name, cf_name, sk_name in tables_by_entry:
                    reconcile(mirror, sub_tables, sub_stats, row_lineage_name=rl_name,
                              conflicts_name=cf_name, skipped_name=sk_name)
            else:
                reconcile(mirror, tables_by_entry, stats)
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


def load_registered_artifacts(raw_items, out):
    """Load externally created artifacts to hash, protect, and restore on replay."""
    registered = {}
    for entry in raw_items:
        demand(isinstance(entry, str) and entry.strip(), "Registered artifact entry must be a non-empty string")
        if "=" in entry:
            rel_name, src_str = entry.split("=", 1)
            rel = delivery.contract_name(rel_name.strip())
            src = delivery.safe_root(src_str.strip())
        else:
            rel = delivery.contract_name(entry.strip())
            src = child(out, rel)
        demand(rel != "result.json", "Cannot register result.json as an extra artifact")
        demand(src.is_file() and not src.is_symlink(), "Registered artifact not found: " + entry)
        data = src.read_bytes()
        demand(len(data) > 0, "Registered artifact is empty: " + rel)
        demand(rel not in registered, "Duplicate registered artifact: " + rel)
        registered[rel] = data
    return registered


def build_multi_table(raw, out, spec):
    """Clean a heterogeneous tables[] study, merge ledgers, and run cross-table checks."""
    full = {}
    per_table_stats = {}
    verify_entries = []
    table_rows_map = {}
    all_warnings = []
    total_input = total_retained = total_dups = total_quarantined = total_cells = total_skipped = 0
    combined_flags = Counter()
    all_row_lineage, all_missing, all_invalid, all_outliers, all_dups, all_skipped = [], [], [], [], [], []
    seen_targets = set()

    for sub in spec["tables"]:
        name = sub["name"]
        slug_safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "table"
        t_name = sub["table_name"]
        l_name = sub["lineage_name"]
        rl_name = sub.setdefault("row_lineage_name", f"lineage/{slug_safe}_row_lineage.csv")
        cf_name = sub.setdefault("conflicts_name", f"lineage/{slug_safe}_conflicts.csv")
        sk_name = sub.setdefault("skipped_name", f"lineage/{slug_safe}_skipped_rows.csv")
        for pth in (t_name, l_name, rl_name, cf_name, sk_name):
            child(out, pth)
            demand(pth.casefold() not in seen_targets, "Multi-table path collision: " + pth)
            seen_targets.add(pth.casefold())

        sub_tables = load_tables(raw, sub)
        with localcontext() as arithmetic:
            arithmetic.prec = 80
            arithmetic.rounding = ROUND_HALF_EVEN
            sub_products, sub_stats = clean(sub_tables, sub)

        full[t_name] = sub_products[t_name]
        full[l_name] = sub_products[l_name]
        full[rl_name] = sub_products["row_lineage.csv"]
        full[cf_name] = sub_products["conflicts.csv"]
        if "skipped_rows.csv" in sub_products:
            full[sk_name] = sub_products["skipped_rows.csv"]
            all_skipped.extend(csv.DictReader(io.StringIO(sub_products["skipped_rows.csv"].decode("utf8"))))
        if sub["mode"] == "aggregate" and sub.get("summary_name"):
            child(out, sub["summary_name"])
            full[sub["summary_name"]] = sub_products["summary.csv"]

        all_row_lineage.extend(csv.DictReader(io.StringIO(sub_products["row_lineage.csv"].decode("utf8"))))
        all_missing.extend(csv.DictReader(io.StringIO(sub_products["missing.csv"].decode("utf8"))))
        all_invalid.extend(csv.DictReader(io.StringIO(sub_products["invalid_numeric.csv"].decode("utf8"))))
        all_outliers.extend(csv.DictReader(io.StringIO(sub_products["outliers.csv"].decode("utf8"))))
        all_dups.extend(csv.DictReader(io.StringIO(sub_products["duplicates.csv"].decode("utf8"))))

        table_rows_map[name] = list(csv.DictReader(io.StringIO(sub_products[t_name].decode("utf8"))))
        sub_stats["table_name"] = t_name
        sub_stats["lineage_name"] = l_name
        sub_stats["row_lineage_name"] = rl_name
        sub_stats["conflicts_name"] = cf_name
        per_table_stats[name] = sub_stats
        verify_entries.append((name, sub_tables, sub_stats, rl_name, cf_name, sk_name))

        total_input += sub_stats["input_rows"]
        total_retained += sub_stats["retained"]
        total_dups += sub_stats["duplicates"]
        total_quarantined += sub_stats["quarantined"]
        total_cells += sub_stats["source_cells"]
        total_skipped += sub_stats["skipped_rows"]
        combined_flags.update(sub_stats["flags"])
        all_warnings.extend(f"[{name}] {w}" for w in sub_stats["warnings"])

    cross_checks = run_cross_table_checks(spec, table_rows_map)
    for chk in cross_checks:
        if not chk["passed"]:
            msg = f"Cross-table check '{chk['rule']}' ({chk['from_table']} -> {chk['to_table']}) found {chk.get('missing_count', 1)} discrepancy(s)."
            if chk["severity"] == "error":
                raise Unresolved(msg)
            all_warnings.append(msg)

    q_fields = ["dataset", "relation", "row", "line_end", "column", "field", "analyte", "raw", "flag", "value",
                "from_unit", "to_unit", "bound", "bound_direction", "unit_conflict", "disposition", "output_row"]
    full["row_lineage.csv"] = as_csv(ROW_FIELDS, all_row_lineage)
    full["missing.csv"] = as_csv(q_fields, all_missing)
    full["invalid_numeric.csv"] = as_csv(q_fields, all_invalid)
    full["invalid.csv"] = full["invalid_numeric.csv"]
    full["outliers.csv"] = as_csv(q_fields + ["tukey", "modified_z"], all_outliers)
    full["duplicates.csv"] = as_csv(ROW_FIELDS, all_dups)
    if all_skipped:
        full["skipped_rows.csv"] = as_csv(SKIPPED_FIELDS, all_skipped)

    stats = {
        "multi_table": True,
        "dataset": [sub["dataset"] for sub in spec["tables"]],
        "tables": per_table_stats,
        "cross_table_checks": cross_checks,
        "input_rows": total_input,
        "retained": total_retained,
        "duplicates": total_dups,
        "quarantined": total_quarantined,
        "source_cells": total_cells,
        "skipped_rows": total_skipped,
        "flags": dict(combined_flags),
        "warnings": list(dict.fromkeys(all_warnings)),
        "quality_ledgers": {
            "missing.csv": len(all_missing), "invalid_numeric.csv": len(all_invalid),
            "invalid.csv": len(all_invalid), "outliers.csv": len(all_outliers),
            "duplicates.csv": len(all_dups),
        },
    }
    return full, stats, verify_entries


def execute(args, ctx, result):
    raw, work, out = ctx["source"], ctx["work"], ctx["publish"]
    files, case, allowed = ctx["sources"], ctx["case"], ctx["allowed"]
    checking = args.stage in ("verify", "finalize")
    intake, lock, edition = (child(work, k) for k in ("intake.json", "clean_spec.json", "release.json"))
    if args.stage == "inspect" or (args.stage == "init" and not files):
        inventory(raw, work, files, case, redact=bool(getattr(args, "redact", False)))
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
        demand(set(spec["responses"]) <= fields - delivery.SYSTEM_FIELDS, "Unexpected or protected response key")
        delivery.protect(spec["responses"])
        report.update(spec["responses"])

        if spec.get("multi_table"):
            full, stats, tables_for_check = build_multi_table(raw, out, spec)
        else:
            for option in ("table_name", "lineage_name"):
                if option in spec:
                    child(out, spec[option])
            tables_for_check = load_tables(raw, spec)
            with localcontext() as arithmetic:
                arithmetic.prec = 80
                arithmetic.rounding = ROUND_HALF_EVEN
                full, stats = clean(tables_for_check, spec)

        reg_items = list(spec.get("extra_artifacts") or []) + list(getattr(args, "register_artifacts", None) or [])
        registered = load_registered_artifacts(reg_items, out) if reg_items else {}
        for rel_name, content in registered.items():
            demand(rel_name not in full, "Registered artifact collides with engine output: " + rel_name)
            full[rel_name] = content

        report["accounting"] = stats
        report["warnings"] = stats["warnings"]
        full["report.md"] = narrative(stats)
        full["summary.json"] = payload(stats)
        full["clean_spec.json"] = approved
        full["reproduce.py"] = delivery.replay(
            Path(__file__).name, lock.name, approved, files, extra_artifacts=registered or None
        )
        if not spec.get("multi_table"):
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
        # Strip private _header_unit keys before saving resolved_plan.json cleanly.
        clean_spec_snapshot = json.loads(json.dumps(spec, default=str))
        if not spec.get("multi_table"):
            for r in clean_spec_snapshot.get("measures", {}).values():
                r.pop("_header_unit", None)
        else:
            for sub in clean_spec_snapshot.get("tables", []):
                for r in sub.get("measures", {}).values():
                    r.pop("_header_unit", None)
        effective = {"work_order": stamp["work_order"], "spec": clean_spec_snapshot}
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
            check_edition(raw, work, out, tables_for_check, stats, full, products)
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
        command.add_argument("--register-artifacts", action="append", default=[],
                             help="Register extra artifact relative path or rel_path=source_path")
        if verb == "inspect":
            command.add_argument("--redact", action="store_true",
                                 help="Mask raw cell values into structural shapes in ledger_digest.md")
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
