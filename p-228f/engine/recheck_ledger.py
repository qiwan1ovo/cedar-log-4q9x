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


def verify(raw, work, out):
    spec = document(work, "clean_spec.json")
    intake = document(work, "intake.json")
    name, relation = spec["dataset"], spec["relation"]
    profile = next((p for p in intake["tables"] if (p["dataset"], p["relation"]) == (name, relation)), {})
    source = raw_rows(raw, name, relation, intake["fingerprints"][name],
                      spec.get("encoding") or profile.get("encoding"), spec.get("separator") or profile.get("separator"))
    with file(out, spec.get("lineage_name", "cell_lineage.csv")).open(encoding="utf8", newline="") as stream:
        evidence = csv.DictReader(stream)
        with file(out, spec.get("table_name", "cleaned.csv")).open(encoding="utf8", newline="") as table:
            accepted = list(csv.DictReader(table))
        seen = set()
        for start, end, columns, row in source:
            require(len(columns) == len(row), "Ragged source")
            for i, value in enumerate(row, 1):
                cell = next(evidence, None)
                require(cell is not None and (int(cell["row"]), int(cell["line_end"]), int(cell["column"]),
                        cell["raw_field"], cell["raw"]) == (start, end, i, columns[i-1], value),
                        f"Source coordinate drift at {start}, {i}")
                if cell["disposition"] != "kept":
                    continue
                index = int(cell["output_row"]) - 2
                require(0 <= index < len(accepted), "Invalid output coordinate")
                seen.add(index)
                field = cell["field"]
                require(accepted[index][field] == cell["value"], "Cleaned table differs from ledger")
                rule = spec["measures"].get(field)
                if rule is None:
                    continue
                token = value.translate({i: i-65248 for i in range(65281, 65375)})
                token = re.sub("[\u200b\u200c\u200d\ufeff\u2060]", "", token).strip().replace("−", "-")
                unit = rule.get("from_unit", "")
                if unit and token.endswith(unit):
                    token = token[:-len(unit)].strip()
                if cell.get("bound_field"):
                    require(accepted[index][cell["bound_field"]] == cell["bound"], "Bound differs from ledger")
                interval = bool(cell["interval_flags"])
                if cell.get("bound_direction"):
                    require(token.startswith(cell["bound_direction"]) and not cell["value"], "Censoring changed")
                    limit = token[1:].strip().lower()
                    original = rule.get("lod" if token.startswith("<") else "uloq", "") if limit in (
                        "lod", "loq", "uloq") else limit
                    original = str(original)
                    require(bool(original) == bool(cell["bound"]), "Missing or invented boundary")
                    parts, outputs = [original], [cell["bound"]]
                elif interval:
                    expr = r"\.\.|[~–—至;]|\s+-\s+"
                    if rule.get("decimal_mark", ".") != ",":
                        expr += "|,"
                    parts = re.split(expr, token.strip("[]()"))
                    outputs = cell["value"].strip("[]()").split(", ") if cell["value"] else []
                else:
                    parts = token.split("±")
                    outputs = [cell["value"], cell["spread_value"]]
                    if cell["spread_field"]:
                        require(accepted[index][cell["spread_field"]] == outputs[1], "Dispersion changed")
                for j, (part, shown) in enumerate(zip(parts, outputs)):
                    if not shown:
                        continue
                    part = part.strip()
                    if unit and part.endswith(unit):
                        part = part[:-len(unit)].strip()
                    part = re.sub(r"\s*[×x·]\s*10\s*\^?", "e", part)
                    part = part.translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
                    number = Decimal(part.replace(",", "."))
                    scaled = Fraction(number) * Fraction(cell["multiplier"]) / Fraction(cell["divisor"])
                    if j == 0 or interval:
                        scaled += Fraction(cell["offset"])
                    displayed = Fraction(shown)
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
        require(next(evidence, None) is None and seen == set(range(len(accepted))), "Incomplete coverage")


def main():
    parser = argparse.ArgumentParser(description="Recompute published measurements from the original trial table.")
    parser.add_argument("--source", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        verify(args.source, args.scratch, args.publish)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
