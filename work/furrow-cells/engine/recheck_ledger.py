import sys
sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

_wb = importlib.util.spec_from_file_location("workbook_io", Path(__file__).with_name("workbook_io.py"))
workbook_io = importlib.util.module_from_spec(_wb)
_wb.loader.exec_module(workbook_io)

XLSX = {".xlsx"}
SQL = {".db", ".sqlite", ".sqlite3"}
THOUSANDS_NUMERIC = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:[eE][+-]?[0-9]+)?$")
COMP_PREFIX = re.compile(r"^(<=|>=|≤|≥|<|>)\s*(.*)$")
LOD_LABELS = {"lod", "dl", "mdl", "llod", "bdl"}
LOQ_LABELS = {"loq", "rl", "mql", "lloq", "blq"}
ULOQ_LABELS = {"uloq", "ulod", "udl"}
SYMBOLIC_LEFT = {"bdl", "blq"}
NO_SPACE_RANGE = re.compile(
    r"^([+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d+)?(?:\s*[^\s,;±-][^\s,;±-]{0,14})?)"
    r"-(\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?(?:\s*[^\s,;±-][^\s,;±-]{0,14})?)$"
)
EXPONENT_MAP = str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789")


def require(valid, what):
    if not valid:
        raise ValueError(what)


def file(root, name):
    require(delivery.present(root, name), "Missing or invalid path " + str(name))
    return root / name


def document(root, name):
    return json.loads(delivery.read_text(file(root, name)))


def normalized(value):
    if value is None:
        return ""
    value = value.translate({i: i - 65248 for i in range(65281, 65375)})
    value = value.replace("\u3000", " ")
    return re.sub("[\u200b\u200c\u200d\ufeff\u2060]", "", value).strip()


def _pow10(exp):
    return Fraction(10 ** exp, 1) if exp >= 0 else Fraction(1, 10 ** (-exp))


def _round_sigfigs(exact, sig):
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


def _parse_decimal(part, mark="."):
    text = re.sub(r"\s*[×x·]\s*10\s*\^?\s*", "e", part.replace("−", "-"))
    text = text.translate(EXPONENT_MAP).strip()
    if mark == ",":
        require("." not in text, "Conflicting decimal mark in " + part)
        text = text.replace(",", ".")
    elif "," in text:
        require(bool(THOUSANDS_NUMERIC.fullmatch(text)), "Invalid thousands grouping in " + part)
        text = text.replace(",", "")
    return Decimal(text)


def _strip_unit_suffix(text, unit):
    if not text or not unit or unit == "1":
        return text
    variants = [unit]
    for alt in (unit.replace("µ", "u").replace("μ", "u"), unit.replace("u", "µ")):
        if alt not in variants:
            variants.append(alt)
    for group in (("°C", "℃", "degC", "C"), ("°F", "℉", "degF", "F"), ("K", "°K")):
        if unit in group:
            for alias in group:
                if alias not in variants:
                    variants.append(alias)
    for cand in variants:
        if text.endswith(cand):
            prefix = text[:-len(cand)]
            if prefix and (prefix[-1].isspace() or prefix[-1].isdigit() or prefix[-1] in ".)]"):
                return prefix.strip()
    return text


def _split_interval_body(body, bracketed, mark):
    parts = re.split(r"\.\.|[~–—至;]|\s+-\s+", body)
    if len(parts) == 2 and all(p.strip() for p in parts):
        return [p.strip() for p in parts]
    if bracketed and mark != ",":
        spaced = re.split(r",\s+", body)
        if len(spaced) == 2 and all(p.strip() for p in spaced):
            return [p.strip() for p in spaced]
        if body.count(",") == 1:
            bare = body.split(",")
            if len(bare) == 2 and all(p.strip() for p in bare):
                return [p.strip() for p in bare]
    if not bracketed and "±" not in body:
        m = NO_SPACE_RANGE.fullmatch(body)
        if m:
            return [m.group(1).strip(), m.group(2).strip()]
    return [body]


def _lookup_threshold(label, rule):
    if label in LOD_LABELS:
        for k in (label, "lod", "dl", "mdl"):
            if rule.get(k) not in (None, ""):
                return str(rule[k])
        return ""
    if label in LOQ_LABELS:
        for k in (label, "loq", "rl", "mql"):
            if rule.get(k) not in (None, ""):
                return str(rule[k])
        return ""
    if label in ULOQ_LABELS:
        for k in (label, "uloq", "ulod"):
            if rule.get(k) not in (None, ""):
                return str(rule[k])
        return ""
    return ""


def raw_rows(root, entry, digest):
    name, relation = entry["dataset"], entry.get("relation")
    encoding, delimiter = entry.get("encoding"), entry.get("separator")
    source = file(root, name)
    require(hashlib.sha256(source.read_bytes()).hexdigest() == digest, "Raw data changed")
    ext = source.suffix.lower()
    if ext in XLSX:
        sheets = list(workbook_io.read_xlsx_sheets(
            source, requested=relation, allow_cached_formulas=bool(entry.get("allow_cached_formulas", False))
        ))
        require(len(sheets) == 1, "Expected exactly one worksheet for " + name)
        sheet_name, phys, _ = sheets[0]
        columns, data_records, skipped, acc = workbook_io.clean_physical_rows(
            phys, name, sheet_name, {**entry, "_xlsx_pad_trailing": True}, normalized
        )
        require(acc["physical_records"] == acc["header_records"] + acc["data_records"] + acc["skipped_rows"],
                "Physical row conservation failed for " + name)
        for start, end, row in data_records:
            yield start, end, columns, row, len(skipped)
        return
    if relation is None:
        data = source.read_bytes()
        if encoding == "utf-8" and data.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8-sig"
        text = data.decode(encoding) if encoding else delivery.decode(data)
        sep = delimiter or ("\t" if ext in (".tsv", ".tab") else "|") if ext in (".tsv", ".tab", ".psv") else (delimiter or ",")
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
        phys = []
        while True:
            start = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            phys.append((start, reader.line_num, row, False))
        columns, data_records, skipped, acc = workbook_io.clean_physical_rows(
            phys, name, None, entry, normalized
        )
        require(acc["physical_records"] == acc["header_records"] + acc["data_records"] + acc["skipped_rows"],
                "Physical row conservation failed for " + name)
        for start, end, row in data_records:
            yield start, end, columns, row, len(skipped)
        return
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        ddl = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (relation,)).fetchone()
        require(ddl and not re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl[0] or "", re.I), "Use an ordinary table")
        quote = lambda s: '"' + s.replace('"', '""') + '"'
        table = quote(relation)
        columns = [col[1] for col in db.execute("PRAGMA table_info(" + table + ")")]
        sql = "SELECT " + ", ".join("CAST(" + quote(c) + " AS TEXT)" for c in columns) + " FROM " + table
        for i, row in enumerate(db.execute(sql), 2):
            yield i, i, columns, ["" if x is None else "<BLOB>" if isinstance(x, bytes) else str(x) for x in row], 0


def verify_number(cell, rule, accepted, repair_mojibake=False):
    """Independently recompute rational values, bounds, spreads, and reversibility flags."""
    field = cell["field"]
    mark = rule.get("decimal_mark", ".")
    if cell.get("unit_conflict"):
        require(cell["flag"] == "corrupt" and cell["value"] == "", "Unit conflict cell must stay corrupt and blank")
        return ("unit_conflict", cell["unit_conflict"], cell["raw"])

    token = normalized(cell["raw"])
    if repair_mojibake:
        token, _ = workbook_io.repair_mojibake_text(token)
        token = normalized(token)
    unit = cell["from_unit"]
    units = unit.split("|") if "|" in unit else [unit]
    mult = Fraction(cell["multiplier"] or "1")
    div = Fraction(cell["divisor"] or "1")
    offset = Fraction(cell["offset"] or "0")
    neg_slope = mult < 0

    if accepted is not None and cell.get("bound_field"):
        require(accepted[cell["bound_field"]] == cell["bound"], "Bound differs from ledger")
        require(accepted[cell["operator_field"]] == cell["bound_direction"], "Inequality changed")

    interval_flag = bool(cell["interval_flags"])
    exact_values = []
    revs = []

    def _check_component(part, shown, u_str, is_spread):
        if not shown:
            return None
        cleaned = _strip_unit_suffix(part.strip(), u_str)
        number = _parse_decimal(cleaned, mark)
        ratio = abs(mult / div) if is_spread else (mult / div)
        scaled = Fraction(number) * ratio
        if not is_spread:
            scaled += offset
        else:
            require(number >= 0, "Negative dispersion")
        displayed = Fraction(Decimal(shown))
        is_inexact = False
        if "places" in rule:
            power = 10 ** int(rule["places"])
            require(round(scaled * power) == displayed * power, "Rounding mismatch " + field)
        elif "significant_digits" in rule:
            expected_str = _round_sigfigs(scaled, rule["significant_digits"])
            require(shown == expected_str, "Significant-digit rounding mismatch " + field)
        elif cell["rounding"] == "inexact_division":
            is_inexact = True
            with localcontext() as context:
                context.prec = 70
                require(Decimal(scaled.numerator) / Decimal(scaled.denominator) == +Decimal(shown),
                        "Imprecise conversion " + field)
        else:
            require(scaled == displayed, "Incorrect converted value " + field)
        disp_rounded = (displayed != scaled) or is_inexact
        revs.append((not is_inexact, disp_rounded, (not disp_rounded) and (mult != 0)))
        return scaled

    if cell.get("bound_direction"):
        stripped = _strip_unit_suffix(token, units[0])
        folded = stripped.casefold()
        if folded in SYMBOLIC_LEFT:
            raw_op, body, label = "<", folded, folded
        else:
            m = COMP_PREFIX.match(stripped)
            require(m is not None, "Censoring syntax changed")
            raw_op = {"≤": "<=", "≥": ">="}.get(m.group(1), m.group(1))
            body = m.group(2).strip()
            label = body.casefold() if body.casefold() in (LOD_LABELS | LOQ_LABELS | ULOQ_LABELS) else ""
        expected_op = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}[raw_op] if neg_slope else raw_op
        require(cell["bound_direction"] == expected_op and not cell["value"], "Censoring changed")
        original = _lookup_threshold(label, rule) if label else body
        require(bool(original) == bool(cell["bound"]), "Missing or invented boundary")
        ex = _check_component(original, cell["bound"], units[0], is_spread=False) if original else None
        _check_reversibility_flags(cell, revs)
        return (cell["flag"], expected_op, label, ex)

    if interval_flag:
        work = _strip_unit_suffix(token, units[0]) if re.search(r"[\])]\s*[^\s]", token) else token
        bracketed = work.startswith(("[", "(")) and work.endswith(("]", ")"))
        body = work[1:-1] if bracketed else work
        parts = _split_interval_body(body, bracketed, mark)
        outputs = cell["value"].strip("[]()").split(", ") if cell["value"] else []
        if outputs:
            raw_open, raw_close = (work[0], work[-1]) if bracketed else ("[", "]")
            if neg_slope:
                exp_open = "[" if raw_close == "]" else "("
                exp_close = "]" if raw_open == "[" else ")"
                require(len(parts) == len(outputs) == 2 and (cell["value"][0], cell["value"][-1]) == (exp_open, exp_close),
                        "Interval changed")
                # Negative slope reversed displayed outputs relative to raw endpoints.
                e0 = _check_component(parts[0], outputs[1], units[0], is_spread=False)
                e1 = _check_component(parts[1], outputs[0], units[-1], is_spread=False)
                _check_reversibility_flags(cell, revs)
                return ("interval", (exp_open, exp_close), ("numeric", e1), ("numeric", e0))
            else:
                require(len(parts) == len(outputs) == 2 and (cell["value"][0], cell["value"][-1]) == (raw_open, raw_close),
                        "Interval changed")
                e0 = _check_component(parts[0], outputs[0], units[0], is_spread=False)
                e1 = _check_component(parts[1], outputs[1], units[-1], is_spread=False)
                _check_reversibility_flags(cell, revs)
                return ("interval", (raw_open, raw_close), ("numeric", e0), ("numeric", e1))
        _check_reversibility_flags(cell, revs)
        return ("interval_invalid", cell["flag"], cell["raw"])

    if "±" in token:
        parts = [p.strip() for p in token.split("±")]
        outputs = [cell["value"], cell["spread_value"]]
        if accepted is not None and cell["spread_field"]:
            require(accepted[cell["spread_field"]] == outputs[1], "Dispersion changed")
        sig = []
        for idx, (p, shown) in enumerate(zip(parts, outputs)):
            if shown:
                ex = _check_component(p, shown, units[0], is_spread=bool(idx))
                sig.append(("numeric", ex))
            else:
                sig.append((cell["spread_flag"] if idx else cell["flag"], p))
        _check_reversibility_flags(cell, revs)
        return tuple(sig)

    if accepted is not None and cell["spread_field"]:
        require(accepted[cell["spread_field"]] == cell["spread_value"], "Dispersion changed")
    if cell["value"]:
        ex = _check_component(token, cell["value"], units[0], is_spread=False)
        _check_reversibility_flags(cell, revs)
        return (("numeric", ex),)
    _check_reversibility_flags(cell, revs)
    return (cell["flag"], cell["raw"])


def _check_reversibility_flags(cell, revs):
    if "recoverable_from_display" not in cell:
        return
    if not revs:
        require(cell.get("recoverable_from_display", "") == "", "Unexpected reversibility flag on non-numeric cell")
        return
    exp_exact = "true" if all(r[0] for r in revs) else "false"
    exp_rounded = "true" if any(r[1] for r in revs) else "false"
    exp_rec = "true" if all(r[2] for r in revs) else "false"
    require(cell.get("conversion_exact") == exp_exact, "conversion_exact flag mismatch in " + cell["field"])
    require(cell.get("display_rounded") == exp_rounded, "display_rounded flag mismatch in " + cell["field"])
    require(cell.get("recoverable_from_display") == exp_rec,
            "recoverable_from_display flag mismatch in " + cell["field"])


def _norm_key(val, spec):
    text = normalized(val)
    mode = spec.get("normalize_keys")
    ci = bool(spec.get("case_insensitive_keys"))
    if not mode and not ci:
        return text
    text = re.sub(r"\s+", " ", text).strip()
    if mode == "loose":
        text = re.sub(r"[\s_-]+", "", text)
    return text.casefold()


def verify_single(raw, out, spec, intake, table_name, lineage_name, row_lineage_name, skipped_name):
    with file(out, table_name).open(encoding="utf8", newline="") as table:
        reader = csv.DictReader(table)
        accepted = list(reader)
        fields = reader.fieldnames
    seen = set()
    row_signatures = {}
    row_keys = {}
    total_skipped = 0
    key_cols = set(spec.get("key") or [])
    key_norm_active = bool(spec.get("normalize_keys") or spec.get("case_insensitive_keys"))
    ucol_targets = {}
    for mfield, mrule in (spec.get("measures") or {}).items():
        if mrule.get("unit_column") and mrule.get("to_unit"):
            ucol_targets[mrule["unit_column"]] = mrule["to_unit"]
    disp_col = spec.get("dispersion_column")
    disp_vals = {v.casefold() for v in (spec.get("dispersion_values") or [])}

    with file(out, lineage_name).open(encoding="utf8", newline="") as stream:
        evidence = csv.DictReader(stream)
        for entry in spec["sources"]:
            name, relation = entry["dataset"], entry.get("relation")
            repair_moj = bool(entry.get("repair_mojibake", False))
            source = raw_rows(raw, entry, intake["fingerprints"][name])
            entry_skipped = 0
            for start, end, columns, row, skipped_cnt in source:
                entry_skipped = skipped_cnt
                require(len(columns) == len(row), "Ragged source")
                values = dict(zip(fields, row))
                fate = None
                index = None
                row_sig = []
                row_pk = {}
                for i, value in enumerate(row, 1):
                    cell = next(evidence, None)
                    require(cell is not None and (cell["dataset"], cell["relation"], int(cell["row"]),
                            int(cell["line_end"]), int(cell["column"]), cell["raw_field"], cell["raw"], cell["field"])
                            == (name, relation or "", start, end, i, columns[i-1], value, fields[i-1]),
                            f"Source coordinate drift in {name} at {start}, {i}")
                    current = cell["disposition"], cell["output_row"]
                    if fate is None:
                        fate = current
                        if fate[0] == "kept":
                            index = int(fate[1]) - 2
                            require(0 <= index < len(accepted) and index not in seen, "Invalid output coordinate")
                            seen.add(index)
                        else:
                            require(fate[0] in ("duplicate", "conflict") and not fate[1], "Invalid exclusion")
                    require(fate == current, "Inconsistent row fate")
                    field = cell["field"]
                    accepted_row = accepted[index] if fate[0] == "kept" else None
                    if accepted_row is not None:
                        require(accepted_row[field] == cell["value"], "Cleaned table differs from ledger")
                    rule = spec["measures"].get(field)
                    if rule is None:
                        if field in key_cols:
                            row_pk[field] = _norm_key(cell["value"], spec)
                        if field in key_cols and key_norm_active:
                            row_sig.append(("key", _norm_key(cell["value"], spec)))
                        elif spec["mode"] == "long" and field == spec["unit_column"]:
                            row_sig.append(("unit", cell["value"]))
                        elif field in ucol_targets:
                            row_sig.append(("unit", cell["value"]))
                        else:
                            row_sig.append(("text", cell["value"]))
                        continue
                    eff_rule = dict(rule)
                    if spec["mode"] == "long" and field == spec["value"]:
                        analyte = normalized(values[spec["analyte"]])
                        unit = normalized(values[spec["unit_column"]])
                        if repair_moj and unit:
                            unit, _ = workbook_io.repair_mojibake_text(unit)
                        eff_rule = {**eff_rule, **spec["units"].get(analyte, {})}
                        if disp_col and normalized(values[disp_col]).casefold() in disp_vals:
                            eff_rule["scale_only"] = True
                            eff_rule["role"] = "spread"
                        if not cell.get("unit_conflict"):
                            source_unit = unit or cell["from_unit"] or eff_rule.get("from_unit", "")
                            target = eff_rule.get("to_unit", source_unit)
                            require(cell["analyte"] == analyte and cell["to_unit"] == target,
                                    "Analyte or unit mismatch")
                            if accepted_row is not None:
                                require(accepted_row[spec["unit_column"]] == target, "Long unit column mismatch")
                    elif not cell.get("unit_conflict"):
                        if not eff_rule.get("unit_column") and eff_rule.get("from_unit") and not eff_rule.get("allow_inline_units"):
                            require((cell["from_unit"], cell["to_unit"]) ==
                                    (eff_rule.get("from_unit", ""), eff_rule.get("to_unit", "")),
                                    "Measurement unit drift")
                        elif eff_rule.get("to_unit"):
                            require(cell["to_unit"] == eff_rule["to_unit"], "Measurement target unit drift")
                    sig = verify_number(cell, eff_rule, accepted_row, repair_mojibake=repair_moj)
                    row_sig.append(sig)
                row_key = (name, relation or "", str(start))
                row_signatures[row_key] = tuple(row_sig)
                row_keys[row_key] = row_pk
            total_skipped += entry_skipped
        require(next(evidence, None) is None and seen == set(range(len(accepted))), "Incomplete coverage")

    # Independently prove duplicate merges using unrounded rational row signatures!
    if delivery.present(out, row_lineage_name):
        strategy = spec.get("deduplication", "equal")
        with file(out, row_lineage_name).open(encoding="utf8", newline="") as rl:
            for rec in csv.DictReader(rl):
                if rec["disposition"] != "duplicate":
                    continue
                rk = (rec["dataset"], rec["relation"], rec["row"])
                ck = (rec["selected_dataset"], rec["selected_relation"], rec["selected_source_row"])
                require(rk in row_signatures and ck in row_signatures and rk != ck, "Unknown duplicate source row")
                if rec["reason"] == "equivalent" or strategy in ("equal", "exact", "hold", "keep_conflicts"):
                    require(row_signatures[rk] == row_signatures[ck],
                            f"Forged duplicate merge: {rk} does not match {ck} on exact unrounded values")
                elif key_cols:
                    require(row_keys[rk] == row_keys[ck],
                            f"Duplicate merge across differing keys: {rk} vs {ck}")

    if total_skipped:
        require(delivery.present(out, skipped_name), "Missing skipped_rows.csv")
        with file(out, skipped_name).open(encoding="utf8", newline="") as sf:
            require(len(list(csv.DictReader(sf))) == total_skipped, "Skipped rows count mismatch")


def verify(raw, work, out):
    approved = file(work, "clean_spec.json")
    resolution = document(work, "resolved_plan.json")
    require(hashlib.sha256(approved.read_bytes()).hexdigest() == resolution["work_order"], "Plan changed")
    spec = resolution["spec"]
    intake = document(work, "intake.json")
    if spec.get("multi_table"):
        for sub in spec["tables"]:
            verify_single(
                raw, out, sub, intake,
                table_name=sub["table_name"],
                lineage_name=sub["lineage_name"],
                row_lineage_name=sub["row_lineage_name"],
                skipped_name=sub["skipped_name"],
            )
    else:
        verify_single(
            raw, out, spec, intake,
            table_name=spec.get("table_name", "cleaned.csv"),
            lineage_name=spec.get("lineage_name", "cell_lineage.csv"),
            row_lineage_name="row_lineage.csv",
            skipped_name="skipped_rows.csv",
        )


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
