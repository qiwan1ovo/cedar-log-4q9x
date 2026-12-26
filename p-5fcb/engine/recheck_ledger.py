import sys
sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal, localcontext
from fractions import Fraction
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
        if encoding == "utf-8" and data.startswith(b"\xef\xbb\xbf"):
            encoding = "utf-8-sig"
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
        sql = "SELECT " + ", ".join("CAST(" + quote(c) + " AS TEXT)" for c in columns) + " FROM " + table
        for i, row in enumerate(db.execute(sql), 2):
            yield i, i, columns, ["" if x is None else "<BLOB>" if isinstance(x, bytes) else str(x) for x in row]


def normalized(value):
    value = value.translate({i: i-65248 for i in range(65281, 65375)})
    return re.sub("[\u200b\u200c\u200d\ufeff\u2060]", "", value).strip()


def verify_number(cell, rule, accepted):
    field = cell["field"]
    token = normalized(cell["raw"]).replace("−", "-")
    unit = cell["from_unit"]
    if unit and unit != "1" and token.endswith(unit):
        token = token[:-len(unit)].strip()
    if cell.get("bound_field"):
        require(accepted[cell["bound_field"]] == cell["bound"], "Bound differs from ledger")
        require(accepted[cell["operator_field"]] == cell["bound_direction"], "Inequality changed")
    interval = bool(cell["interval_flags"])
    if cell.get("bound_direction"):
        require(token.startswith(cell["bound_direction"]) and not cell["value"], "Censoring changed")
        limit = token[1:].strip().lower()
        original = str(rule.get(limit, "")) if limit in ("lod", "loq", "uloq") else limit
        require(bool(original) == bool(cell["bound"]), "Missing or invented boundary")
        parts, outputs = [original], [cell["bound"]]
    elif interval:
        expr = r"\.\.|[~–—至;]|\s+-\s+"
        if rule.get("decimal_mark") != ",":
            expr += "|,"
        parts = re.split(expr, token.strip("[]()"))
        outputs = cell["value"].strip("[]()").split(", ") if cell["value"] else []
        if outputs:
            brackets = (token[0], token[-1]) if token.startswith(("(", "[")) else ("[", "]")
            require(len(parts) == len(outputs) == 2 and (cell["value"][0], cell["value"][-1]) == brackets,
                    "Interval changed")
    else:
        parts = token.split("±")
        outputs = [cell["value"], cell["spread_value"]]
        if cell["spread_field"]:
            require(accepted[cell["spread_field"]] == outputs[1], "Dispersion changed")
    for j, (part, shown) in enumerate(zip(parts, outputs)):
        if not shown:
            continue
        part = part.strip()
        if unit and unit != "1" and part.endswith(unit):
            part = part[:-len(unit)].strip()
        part = re.sub(r"\s*[×x·]\s*10\s*\^?\s*", "e", part.replace("−", "-"))
        part = part.translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
        number = Decimal(part.replace(",", "."))
        scaled = Fraction(number) * Fraction(cell["multiplier"]) / Fraction(cell["divisor"])
        if j == 0 or interval:
            scaled += Fraction(cell["offset"])
        else:
            require(number >= 0, "Negative dispersion")
        displayed = Fraction(Decimal(shown))
        if "places" in rule:
            power = 10 ** int(rule["places"])
            require(round(scaled * power) == displayed * power, "Rounding mismatch " + field)
        elif cell["rounding"] == "inexact_division":
            with localcontext() as context:
                context.prec = 70
                require(Decimal(scaled.numerator)/Decimal(scaled.denominator) == +Decimal(shown),
                        "Imprecise conversion " + field)
        else:
            require(scaled == displayed, "Incorrect converted value " + field)


def verify(raw, work, out):
    approved = file(work, "clean_spec.json")
    resolution = document(work, "resolved_plan.json")
    require(hashlib.sha256(approved.read_bytes()).hexdigest() == resolution["work_order"], "Plan changed")
    spec = resolution["spec"]
    intake = document(work, "intake.json")
    with file(out, spec.get("table_name", "cleaned.csv")).open(encoding="utf8", newline="") as table:
        reader = csv.DictReader(table)
        accepted = list(reader)
        fields = reader.fieldnames
    seen = set()
    with file(out, spec.get("lineage_name", "cell_lineage.csv")).open(encoding="utf8", newline="") as stream:
        evidence = csv.DictReader(stream)
        for entry in spec["sources"]:
            name, relation = entry["dataset"], entry["relation"]
            source = raw_rows(raw, name, relation, intake["fingerprints"][name], entry["encoding"], entry["separator"])
            for start, end, columns, row in source:
                require(len(columns) == len(row), "Ragged source")
                values = dict(zip(fields, row))
                fate = None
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
                    if fate[0] != "kept":
                        continue
                    field = cell["field"]
                    require(accepted[index][field] == cell["value"], "Cleaned table differs from ledger")
                    rule = spec["measures"].get(field)
                    if rule is None:
                        continue
                    if spec["mode"] == "long" and field == spec["value"]:
                        analyte = normalized(values[spec["analyte"]])
                        unit = normalized(values[spec["unit_column"]])
                        rule = {**rule, **spec["units"].get(analyte, {})}
                        source_unit = unit or rule.get("from_unit", "")
                        target = rule.get("to_unit", source_unit)
                        require((cell["analyte"], cell["from_unit"], cell["to_unit"],
                                 accepted[index][spec["unit_column"]]) == (analyte, source_unit, target, target),
                                "Analyte or unit mismatch")
                    else:
                        require((cell["from_unit"], cell["to_unit"]) ==
                                (rule.get("from_unit", ""), rule.get("to_unit", "")), "Measurement unit drift")
                    verify_number(cell, rule, accepted[index])
        require(next(evidence, None) is None and seen == set(range(len(accepted))), "Incomplete coverage")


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
