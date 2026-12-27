import sys
sys.dont_write_bytecode = True

import argparse
import ast
import importlib.util
import csv
import copy
import hashlib
import io
import itertools
import json
import math
import re
import sqlite3
import statistics
import subprocess
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)
_inputs = importlib.util.spec_from_file_location("analysis_inputs", Path(__file__).with_name("analysis_inputs.py"))
api = importlib.util.module_from_spec(_inputs)
_inputs.loader.exec_module(api)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "estimand-lock.schema.json"
ABSENT = ["", "NA", "N/A", "#N/A", "NULL", "ND", "<LOD", "-999", "NAN", "?", "MISSING", "."]
CODES = re.compile(r"cultivar|genotype|accession|treatment|variety|regime|group|class|batch|"
                   r"(?:^|[_ -])(?:code|arm|block|factor|sex|site)(?:$|[_ -])|品种|处理|组别|批次", re.I)
IDENTIFIER = re.compile(r"(?:^|[_ -])(?:id|uuid|plot_id|barcode|tag)(?:$|[_ -])|编号|条码", re.I)
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")


class Hold(Exception):
    """An unresolved review or an integrity mismatch prevents completion."""


def require(valid, message, error=ValueError):
    if not valid:
        raise error(message)


class EstimabilityError(ValueError):
    """The reviewed design is valid, but its sample cannot identify an estimate."""


def estimable(valid, message):
    require(valid, message, EstimabilityError)


def dependencies():
    global np, st, brentq, quad, gammaincc
    try:
        import numpy as np
        from scipy import stats as st
        from scipy.optimize import brentq
        from scipy.integrate import quad
        from scipy.special import gammaincc
    except ImportError as exc:
        raise ValueError("Inference requires NumPy and SciPy with contingency.odds_ratio") from exc


def unique(items):
    obj = {}
    for key, value in items:
        require(key not in obj, "Duplicate JSON property " + key)
        obj[key] = value
    return obj


def read(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=unique,
                      parse_constant=lambda invalid: int(invalid))


def blob(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)
            + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    delivery.atomic_write(path, value if isinstance(value, bytes) else blob(value))


def relative(root, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Use relative paths")
    p = root
    for part in name.split("/"):
        require(part not in ("", ".", "..") and not part.endswith((" ", ".")), "Invalid path " + name)
        p /= part
        require(not p.is_symlink() and p.resolve().is_relative_to(root), "Link or escape " + name)
    return p


def snapshot(base):
    state = {}
    for p in sorted(base.rglob("*")):
        require(not p.is_symlink(), "Linked inputs are unsupported")
        if p.is_file():
            name = p.relative_to(base).as_posix()
            state[name] = digest(relative(base, name).read_bytes())
    return state


def contract(case):
    rules = case.get("output_contract", {})
    if isinstance(rules, dict):
        rules = {k: v for k, v in rules.items() if k != "allowed_files"}
    return delivery.requirements(rules)[0], delivery.requirements(rules, mandatory_only=True)[1]


def whitelist(case):
    return delivery.permitted(case)


def normalize_source(plan):
    """Resolve shorthand without changing the reviewed file or the order of derivations."""
    spec = copy.deepcopy(plan)
    require(isinstance(spec, dict), "Use a JSON plan object")
    feed = next((spec[k] for k in ("feed", "file", "source", "data") if spec.get(k)), None)
    if isinstance(feed, str):
        feed = {"file": feed}
    if isinstance(feed, dict):
        for key in ("path", "source", "data"):
            if "file" not in feed and key in feed:
                feed["file"] = feed[key]
        if isinstance(feed.get("file"), str):
            feed["file"] = feed["file"].removeprefix("/input/")
        for key in ("table", "relation"):
            if key in spec:
                feed.setdefault(key, spec[key])
        require("table" not in feed or "relation" not in feed or feed["table"] == feed["relation"],
                "Choose one SQLite relation")
        spec["feed"] = feed
    return spec


def schema_check(spec):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    candidate = normalize_source(spec)
    if "feed" not in candidate and isinstance(candidate.get("questions"), list) and candidate["questions"]:
        # The legacy schema requires a top-level feed. A self-contained trial plan
        # may instead bind every question. The validation copy never changes the plan.
        independent = []
        for q in candidate["questions"]:
            require(isinstance(q, dict) and "method" in q and (q.get("feed") or q.get("source")),
                    "Supply a top-level feed or a source for every trial question")
            source = normalize_source(q).get("feed")
            require(isinstance(source, dict) and source.get("file"), "Specify a file for every question")
            independent.append(source)
        candidate["feed"] = independent[0]
    error = next(Draft202012Validator(read(SCHEMA)).iter_errors(candidate), None)
    if error:
        raise ValueError(f"{error.json_path} {error.message}")


def sources(base, files):
    for path in sorted(files):
        p = relative(base, path)
        ext = p.suffix.casefold()
        if ext in (".csv", ".tsv"):
            with io.StringIO(delivery.read_text(p), newline="") as stream:
                parser = csv.reader(stream, delimiter="\t" if ext == ".tsv" else ",", strict=True)
                header = next(parser, [])
                rows = []
                for row in parser:
                    rows.append((parser.line_num, row or [""] * len(header)))
                yield path, None, header, rows
        elif ext in (".sqlite", ".db", ".sqlite3", ".db3"):
            for suffix in ("-wal", "-journal"):
                sidecar = p.with_name(p.name + suffix)
                require(not sidecar.exists() or not sidecar.stat().st_size,
                        "Provide a closed, checkpointed SQLite snapshot")
            with closing(sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                db.execute("PRAGMA query_only=ON")
                require(db.execute("PRAGMA query_only").fetchone()[0] == 1, "SQLite read-only guard failed")
                db.execute("PRAGMA trusted_schema=OFF")
                tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
                for table, ddl in tables.fetchall():
                    if table.startswith("sqlite_") or re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl or "", re.I):
                        continue
                    name = '"' + table.replace('"', '""') + '"'
                    header = [d[0] for d in db.execute("SELECT * FROM " + name + " LIMIT 0").description]
                    order = ",".join(str(i + 1) for i in range(len(header)))
                    cursor = db.execute("SELECT * FROM " + name + " ORDER BY " + order)
                    rows = []
                    for i, row in enumerate(cursor, 1):
                        require(not any(isinstance(x, bytes) for x in row), "Export BLOB columns separately")
                        rows.append((i, ["" if x is None else str(x) for x in row]))
                    yield path, table, header, rows


def number(text):
    token = text.strip().replace("−", "-")
    if not NUMBER.fullmatch(token):
        return None
    value = float(token)
    return value if math.isfinite(value) else None


def omitted(text, codes):
    token = text.strip()
    return (not token or token.casefold() in codes or
            ("-999" in codes and measurement_number(token) == -999) or
            bool(re.match(r"^<\s*(?:lod|loq|\d|\.)", token, re.I)))


INTEGER_REVIEW = (
    "Review 2–6 distinct integers (integer_levels). They may encode categorical codes/groups "
    "or measure discrete continuous quantities such as age_days. Declare factor or numeric in column_roles. "
    "2–6 个不同整数可能是分组/分类编码，也可能是以整数记录的连续量（如 age_days）。"
)
# Restrict automatic recognition to measurement syntax. A prose percentage such as
# “95% CI” is never a source of physical units, and a typo like “38.O” is invalid.
_UNIT_ATOM = (r"(?:[fpnuµμmcdhkMGT]?(?:g|m|L|l|mol|Pa|J|W|Hz|S|V|A|N|K|s)|ha|t|"
              r"°[CF]|℃|℉|%|‰|ppm|ppb|SPAD|d|day[s]?|h|min|yr|year[s]?|"
              r"kg|bu|acre|plot|plant|seed|grain|株|粒|天|克|千克|公斤|吨|亩|公顷|米|厘米|毫米)")
_UNIT_TERM = _UNIT_ATOM + r"(?:\^?[+-]?[123]|[²³]|⁻[¹²³])?"
_UNIT_PATTERN = _UNIT_TERM + r"(?:(?:\s*[/·*]\s*|\s+)" + _UNIT_TERM + r"){0,5}"
_MEASURED = re.compile(r"(" + NUMBER.pattern + r")\s*(" + _UNIT_PATTERN + r")")
_HEADER_UNIT = re.compile(r"[（(\[]\s*(" + _UNIT_PATTERN + r")\s*[）)\]]\s*$")


def _measurement_parts(token):
    value = number(token)
    if value is not None:
        return value, None
    match = _MEASURED.fullmatch(token.strip().replace("−", "-"))
    return (number(match[1]), match[2]) if match else (None, None)


def measurement_number(token):
    return _measurement_parts(token)[0]


def numeric_tokens(header, rows, roles, units=None):
    """Make a projection for derivation only. Preserve raw record numbers and row shape."""
    def clean(field, token):
        if roles.get(field) != "numeric":
            return token
        if len((units or {}).get(field, ())) > 1:
            return ""
        value, suffix = _measurement_parts(token)
        return str(value) if suffix and value is not None else token

    result = []
    for i, row in rows:
        if isinstance(row, dict):
            result.append((i, {field: clean(field, token) for field, token in row.items()}))
        else:
            result.append((i, [clean(field, token) for field, token in zip(header, row)]))
    return result


def derive_dependencies(plan):
    """Trace raw operands for unit checks, without evaluating expressions."""
    steps = plan.get("derive") or {}
    if isinstance(steps, list):
        require(all(isinstance(s, dict) and {"column", "expression"} <= s.keys() for s in steps),
                "Use an ordered list of column and expression")
        steps = [(s["column"], s["expression"]) for s in steps]
    else:
        require(isinstance(steps, dict), "Use an object or ordered list for derive")
        steps = steps.items()
    dependencies = {}
    for field, expression in steps:
        require(isinstance(expression, str) and len(expression) <= 512, "Invalid derive expression")
        try:
            tree = ast.parse(expression.strip(), mode="eval")
        except (SyntaxError, RecursionError, ValueError) as exc:
            raise ValueError("Invalid derive expression") from exc
        calls = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
        fields = {v.id for v in ast.walk(tree) if isinstance(v, ast.Name) and v not in calls}
        fields.update(v.value for v in ast.walk(tree) if isinstance(v, ast.Constant) and isinstance(v.value, str))
        dependencies[field] = {raw for name in fields for raw in dependencies.get(name, {name})}
    return dependencies


def _unit_set(labels):
    """Collapse typographic variants only. SI prefix case and scale remain significant."""
    units = {}
    for label in labels:
        require(isinstance(label, str), "Use text for measurement units")
        label = label.strip()
        if not label or label == "unit unspecified":
            continue
        key = re.sub(r"\s*([/·*])\s*", r"\1", label).replace("µ", "u").replace("μ", "u")
        key = key.replace("²", "2").replace("³", "3").replace("−", "-").replace("^", "")
        units.setdefault(key, label)
    return sorted(units.values())


def _unit_targets(question):
    if question.get("method") in {"paired_t", "wilcoxon"} and not (
            question.get("group") or question.get("factor") or question.get("time")):
        return [question.get("before"), question.get("after")]
    return [question.get("outcome", question.get("y"))]


def _bound_unit_columns(plan, question, declared, numeric, header):
    """One feed at a time. An explicit owner removes a generic column from the fallback pool."""
    bindings = {}

    def bind(field, column):
        if field not in numeric or column is None:
            return
        require(isinstance(column, str) and column in header, f"Unknown unit_column for {field}")
        bindings.setdefault(field, set()).add(column)

    for field in numeric:
        meta = declared.get(field)
        if isinstance(meta, dict):
            bind(field, meta.get("unit_column"))
    mapping = plan.get("unit_column")
    if isinstance(mapping, dict):
        for field, column in mapping.items():
            bind(field, column)
    elif mapping is not None:
        for field in numeric:
            bind(field, mapping)
    for item in [*plan.get("questions", []), question]:
        mapping = item.get("unit_column")
        if isinstance(mapping, dict):
            for field, column in mapping.items():
                bind(field, column)
        elif mapping is not None:
            for field in _unit_targets(item):
                bind(field, mapping)
    return bindings


def measurement_units(plan, header, raw_rows, roles, missing, question=None):
    """Collect metadata, per-row unit columns and suffixes before any numeric aggregation."""
    q = question or {}
    declared = plan.get("column_roles", plan.get("columns", {}))
    supplied = plan.get("units", {})
    require(isinstance(declared, dict) and isinstance(supplied, dict), "Use a column-to-unit mapping for units")
    names = {name.casefold(): name for name in header}
    dependencies = derive_dependencies(plan)
    numeric = [field for field, role in roles.items() if role == "numeric"]
    numeric += [field for field in dependencies if field not in roles]
    bindings = _bound_unit_columns(plan, q, declared, numeric, header)
    reserved = {key for columns in bindings.values() for key in columns}
    units = {}
    for field in numeric:
        meta = declared.get(field, {})
        meta = meta if isinstance(meta, dict) else {}
        labels = [meta.get("unit", ""), supplied.get(field, "")]
        heading = _HEADER_UNIT.search(field.replace("−", "-"))
        if heading:
            labels.append(heading[1])
        if field in _unit_targets(q):
            labels.append(q.get("unit", ""))
        if field in bindings:
            unit_fields = sorted(bindings[field])
        else:
            unit_fields = [names[k] for k in (field.casefold()+"_unit", field.casefold()+"_units") if k in names]
            if not unit_fields and field in header:
                unit_fields = [names[k] for k in ("unit", "units") if k in names and names[k] not in reserved]
        if field in header:
            col = header.index(field)
            positions = [(key, header.index(key)) for key in unit_fields if key != field]
            for _, row in raw_rows:
                token = row[field] if isinstance(row, dict) else row[col]
                if omitted(token, missing):
                    continue
                _, suffix = _measurement_parts(token)
                if suffix:
                    labels.append(suffix)
                for key, pos in positions:
                    label = row[key] if isinstance(row, dict) else row[pos]
                    if not omitted(label, missing):
                        labels.append(label)
        units[field] = _unit_set(labels)
    # Arithmetic does not establish a derived unit. A mixed operand does invalidate the result.
    for field, operands in dependencies.items():
        conflicting = [v for k in sorted(operands) if len(units.get(k, ())) > 1 for v in units[k]]
        if conflicting:
            units[field] = _unit_set(units.get(field, []) + conflicting)
    return units


def question_unit(q, units):
    """Check each variable separately. Only a paired subtraction needs like units across columns."""
    outcomes = _unit_targets(q)
    labels = _unit_set([q.get("unit", "")] + [u for k in outcomes for u in units.get(k, [])])
    checks = [(" / ".join(str(k) for k in outcomes if k), labels)]
    if q.get("kind") in {"regression", "correlation"} or q.get("method") in {"ols", "pearson", "spearman"}:
        predictors = q.get("predictors", [q.get("predictor", q.get("x"))])
        require(isinstance(predictors, list), "Specify predictors as a list")
        checks += [(k, units.get(k, [])) for k in predictors]
    mixed = [f"{k} ({', '.join(values)})" for k, values in checks if len(values) > 1]
    if mixed:
        return "unit conflict", "检测到多种单位（" + "、".join(mixed) + "），请先按数据字典统一单位后再分析。"
    return (labels[0] if labels else "unit unspecified"), None


def inspect_columns(header, rows, codes):
    require(header and len(set(header)) == len(header) and all(h.strip() for h in header),
            "Headers must be unique and nonempty")
    require(all(len(row) == len(header) for _, row in rows), "Ragged source table")
    audit = {}
    for idx, field in enumerate(header):
        observed = [r[idx] for _, r in rows if not omitted(r[idx], codes)]
        parsed = [_measurement_parts(v) for v in observed]
        measured = bool(_HEADER_UNIT.search(field.replace("−", "-"))) or any(u for _, u in parsed)
        counts = Counter(observed)
        values = [v for v, _ in parsed if v is not None]
        integral = bool(values) and all(x.is_integer() for x in values)
        small = integral and 1 < len(set(values)) <= 6
        zero_padded = any(re.fullmatch(r"0\d+", v) for v in observed)
        clues = []
        if CODES.search(field):
            clues.append("category_name")
        if IDENTIFIER.search(field):
            clues.append("identifier_name")
        if small:
            clues.append("integer_levels")
        if zero_padded:
            clues.append("leading_zero")
        if re.search(r"(?:^|_)units?$", field, re.I):
            role = "ignore"
            clues.append("unit_metadata")
        elif not observed:
            role = "ignore"
        elif "category_name" in clues:
            role = "factor"
        elif "identifier_name" in clues:
            role = "identifier"
        elif measured and values:
            role = "numeric"
        elif (small and len(set(values)) * 2 <= len(values)
              or zero_padded or not values or len(values) * 2 < len(observed)):
            role = "factor"
        else:
            role = "numeric"
        audit[field] = {"suggested": role, "alerts": clues, "distinct": len(counts),
                        "missing": len(rows) - len(observed), "numeric": len(values),
                        "examples": list(counts)[:8]}
    return audit


def catalog(base, files, missing):
    audited, matrices = [], {}
    codes = {x.strip().casefold() for x in missing}
    for file, relation, header, rows in sources(base, files):
        audit = inspect_columns(header, rows, codes)
        audited.append({"feed": {"file": file, "relation": relation}, "size": len(rows), "columns": audit})
        matrices[file, relation] = (audit, [(i, dict(zip(header, row))) for i, row in rows])
    require(audited, "Supply a CSV, TSV or ordinary SQLite table")
    return audited, matrices


def proposal(audited, files):
    chosen = next((item for item in audited if item["size"]), audited[0])
    suggested = {name: {"role": entry["suggested"], "confirmed": False, "unit": ""}
                 for name, entry in chosen["columns"].items()}
    spec = {"feed": chosen["feed"], "columns": suggested, "questions": [],
            "responses": {}, "missing_codes": ABSENT}
    for option, suffix in (("report_file", ".md"), ("estimate_file", ".json")):
        candidates = [v for v in files if v != "result.json" and v.lower().endswith(suffix)]
        candidates = [x for x in candidates if x not in {"analysis_spec.json", "members.json"}]
        if len(candidates) == 1:
            spec[option] = candidates[0]
    return spec


def prepare(raw, state, submitted, warnings, quality=None):
    """Resolve the chosen projection and freeze exploratory decisions before inference."""
    spec = normalize_source(submitted)
    feed, codes = spec["feed"], spec.get("missing_codes", ABSENT)
    require("relation" not in feed or "table" not in feed or feed["relation"] == feed["table"],
            "Choose one SQLite relation")
    feed.setdefault("relation", feed.get("table"))
    key = feed["file"], feed["relation"]
    omitted_codes = {v.strip().casefold() for v in codes}
    sql = spec.get("sql", feed.get("sql"))
    require("sql" not in spec or "sql" not in feed, "Declare SQL only once")
    if sql:
        header, records = api.select_rows(relative(raw, key[0]), sql)
        rows = [(i, dict(zip(header, values))) for i, values in records]
    else:
        _, tables = catalog(raw, state, codes)
        require(key in tables, "Choose an audited source")
        audit, rows = tables[key]
        header = list(audit)
    audit = inspect_columns(header, [(i, [r[h] for h in header]) for i, r in rows], omitted_codes)
    columns = spec.setdefault("columns", {})
    for field, declaration in spec.get("column_roles", {}).items():
        declaration = {"role": declaration} if isinstance(declaration, str) else declaration
        require(isinstance(declaration, dict) and "role" in declaration, f"Invalid role for {field}")
        columns[field] = {**columns.get(field, {}), "confirmed": True, **declaration}
        role = declaration["role"]
        columns[field]["role"] = {"categorical": "factor", "group": "factor", "continuous": "numeric",
                                  "id": "identifier", "outcome": "numeric", "predictor": "numeric"}.get(role, role)
    for item in columns.values():
        # A handwritten role is a declaration. The starter's explicit false still requires review.
        item.setdefault("confirmed", True)
        item.setdefault("unit", "")
    spec.setdefault("responses", {})
    spec.setdefault("questions", [])
    deps = derive_dependencies(spec)
    if spec.get("mode") == "auto":
        warnings.append("The exploratory screen selected questions by column name, coding and sample support. Use them to generate hypotheses.")
        for name, entry in audit.items():
            if not columns.get(name, {}).get("confirmed"):
                columns[name] = {"role": entry["suggested"], "confirmed": True, "unit": ""}
    for name in deps:
        if not columns.get(name, {}).get("confirmed"):
            columns[name] = {"role": "numeric", "confirmed": True, "unit": ""}
        columns[name].setdefault("rationale", "Declared numeric expression")
    roles = {k: v["role"] for k, v in columns.items()}
    # Resolve units on original tokens, never on derived or already filtered observations.
    metadata = dict(spec, column_roles=columns)
    units = measurement_units(metadata, header, rows, roles, omitted_codes)
    for q in spec["questions"]:
        if q.get("unit_column") is not None or spec.get("unit_column") is not None:
            local = measurement_units(metadata, header, rows, roles, omitted_codes, q)
            for field in [q["outcome"], *q.get("predictors", []), q.get("predictor")]:
                if field in local:
                    units[field] = local[field]
    for field, values in units.items():
        if len(values) == 1:
            columns[field]["unit"] = values[0]
    for q in spec["questions"]:
        q.pop("unit_conflict", None)
        unit, conflict = question_unit(q, units)
        if conflict:
            q["unit_conflict"] = conflict
            warnings.append(f"{q['tag']} unavailable. {conflict}")
        elif unit != "unit unspecified":
            q["unit"] = unit
    if spec["questions"] and all(q.get("unit_conflict") for q in spec["questions"]):
        raise ValueError(" ".join(q["unit_conflict"] for q in spec["questions"]))
    ledgers = raw_ledgers(spec, rows, units)
    spec["raw_quality_counts"] = {k[:-4]: count for k, (_, count) in ledgers.items()}
    if quality is not None:
        quality.update(ledgers)
    if deps:
        base = numeric_tokens(header, rows, roles, units)
        header, expanded = api.derive(header, base, spec["derive"], codes)
        # Raw strings, including unit suffixes, remain part of exact-row identity.
        rows = [(i, {**derived, **raw_row}) for (i, raw_row), (_, derived) in zip(rows, expanded)]
        audit.update(inspect_columns(list(deps), [(i, [r[h] for h in deps]) for i, r in rows], omitted_codes))
    derived_blanks = [(i, field, "", "derived_missing_or_domain", "") for i, row in rows
                      for field in deps if not row[field].strip()]
    spec["derived_quality_counts"] = {"missing": len(derived_blanks)}
    if quality is not None and deps:
        quality["derived_quality.csv"] = ledger_bytes(derived_blanks)
    if spec.get("mode") == "auto" and not spec["questions"]:
        measurements = [k for k in header if columns[k]["role"] == "numeric" and audit[k]["distinct"] > 1
                        and len(units.get(k, [])) <= 1]
        factors = [k for k in header if columns[k]["role"] == "factor"
                   and 2 <= audit[k]["distinct"] <= 12 and not IDENTIFIER.search(k)]
        factors.sort(key=lambda k: (not bool(CODES.search(k)), "integer_levels" not in audit[k]["alerts"]))
        for factor, outcome in itertools.product(factors, measurements):
            levels = {}
            for _, row in rows:
                if not omitted(row[factor], omitted_codes) and not omitted(row[outcome], omitted_codes):
                    value = measurement_number(row[outcome])
                    if value is not None:
                        levels.setdefault(row[factor], set()).add(value)
            if len(levels) == audit[factor]["distinct"] and all(len(v) >= 2 for v in levels.values()):
                spec["questions"].append({"tag": "group_means", "kind": "groups", "factor": factor,
                                          "levels": list(levels), "outcome": outcome, "primary": "welch_anova",
                                          "estimand": f"Compare mean {outcome} across {factor} levels"})
                break
        if not spec["questions"] and len(measurements) >= 2:
            x, y = measurements[:2]
            spec["questions"].append({"tag": "association", "kind": "correlation", "predictor": x,
                                      "outcome": y, "primary": "spearman",
                                      "estimand": f"Rank correlation between {x} and {y}"})
        require(spec["questions"], "No supported automatic contrast. Declare roles and questions explicitly.")
    schema_check(spec)
    return spec, gate(spec, {key: (audit, rows)}, warnings)


def gate(spec, tables, warnings=None):
    feed, columns = spec["feed"], spec["columns"]
    key = (feed["file"], feed["relation"])
    require(key in tables, "Choose an audited source")
    audit, rows = tables[key]
    require(set(columns) == set(audit), "Stage 0 requires every raw column", Hold)
    pending = [k for k, v in columns.items() if not v["confirmed"]]
    require(not pending, "Confirm raw-column semantics: " + ", ".join(pending), Hold)
    require(spec["questions"], "Declare an estimand and a primary method before inference", Hold)
    for field, review in columns.items():
        clues = audit[field]["alerts"]
        if review["role"] == "numeric":
            blocked = any(q.get("unit_conflict") and field in {
                q["outcome"], q.get("predictor"), *q.get("predictors", [])} for q in spec["questions"])
            estimable(audit[field]["numeric"] > 0 or blocked or len(spec["questions"]) > 1,
                      f"No numeric observations for {field}")
            if field not in spec.get("column_roles", {}):
                require(not set(clues).intersection({"identifier_name", "leading_zero"})
                        and not re.search(r"(?:^|[_ -])code$|品种编码", field, re.I),
                        f"{field} is flagged as an identifier or category")
            if clues and not review.get("rationale") and warnings is not None:
                warnings.append(f"Review numeric coding for {field}. Low-cardinality readings may be treatment codes.")
    seen = set()
    for question in spec["questions"]:
        require("kind" in question, "Use a trial.plan.json plan for method-based questions")
        name, kind, y = (question[k] for k in ("tag", "kind", "outcome"))
        require(name not in seen, "Duplicate analysis tag")
        seen.add(name)
        required = {y: "factor" if kind == "binary" else "numeric"}
        if kind == "regression":
            predictors = question["predictors"]
            require(y not in predictors and "intercept" not in predictors, "Invalid regression predictors")
            required.update({col: "numeric" for col in predictors})
        elif kind == "correlation":
            require(question["predictor"] != y, "Choose distinct correlation variables")
            required[question["predictor"]] = "numeric"
        else:
            if kind == "paired":
                require(question["subject"] not in {y, question["factor"]}, "Choose an independent subject key")
                required[question["subject"]] = "identifier"
            require(question["factor"] != y, "Outcome and grouping variable coincide")
            required[question["factor"]] = "factor"
        for col, role in required.items():
            require(col in columns and columns[col]["role"] == role, f"{col} must be confirmed as {role}")
    return rows


def complete(rows, question, spec, *, allow_empty=False):
    outcome = question["outcome"]
    fields = [outcome] + (question["predictors"] if question["kind"] == "regression"
                          else [question["predictor"]] if question["kind"] == "correlation"
                          else [question["factor"]])
    if question["kind"] == "paired":
        fields.append(question["subject"])
    codes = {v.casefold().strip() for v in spec.get("missing_codes", ABSENT)}
    kept, dropped = [], []
    for position, row in rows:
        data, reasons = {}, {}
        for col in fields:
            token = row[col]
            if omitted(token, codes):
                reasons[col] = "missing_or_censored"
            elif spec["columns"][col]["role"] == "numeric":
                data[col] = measurement_number(token)
                if data[col] is None:
                    reasons[col] = "invalid_number"
            else:
                data[col] = token
        if "factor" in question:
            group = question["factor"]
            if group in data and data[group] not in question["levels"]:
                reasons[group] = "outside_declared_levels"
        if reasons:
            dropped.append({"record": position, "reasons": reasons})
        else:
            kept.append((position, data))
    if question["kind"] == "paired":
        subject, factor = question["subject"], question["factor"]
        pairs = {}
        for position, row in kept:
            key = row[subject]
            visits = pairs.setdefault(key, {})
            require(row[factor] not in visits, f"Repeated subject and visit: {key} / {row[factor]}")
            visits[row[factor]] = position
        orphans = {positions[k] for positions in pairs.values() if len(positions) != 2 for k in positions}
        kept = [(i, r) for i, r in kept if i not in orphans]
        dropped.extend({"record": i, "reasons": {subject: "unpaired_subject"}} for i in orphans)
        dropped.sort(key=lambda x: x["record"])
    if not allow_empty:
        estimable(kept, "No complete cases for " + question["tag"])
    return kept, dropped


def ledger_bytes(entries):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["record", "column", "token", "reason", "detail"])
    writer.writerows(entries)
    return stream.getvalue().encode("utf-8"), len(entries)


def raw_ledgers(spec, rows, units=None):
    """Inspect original tokens and positions before deriving any model matrices."""
    logs = {name: [] for name in ("missing", "duplicates", "outliers", "mismatches")}
    codes = {v.casefold().strip() for v in spec.get("missing_codes", ABSENT)}
    derived = set(derive_dependencies(spec))
    identifiers = [c for c, review in spec["columns"].items()
                   if review["role"] == "identifier" and c not in derived]
    by_row, by_identifier = {}, {}
    numbers = {c: [] for c, review in spec["columns"].items() if review["role"] == "numeric"}
    for record, row in rows:
        if derived:
            row = {k: v for k, v in row.items() if k not in derived}
        by_row.setdefault(tuple(row.items()), []).append(record)
        key = tuple(row[c] for c in identifiers)
        if key and not any(omitted(v, codes) for v in key):
            by_identifier.setdefault(key, []).append(record)
        for column, token in row.items():
            if omitted(token, codes):
                logs["missing"].append((record, column, token, "missing_or_censored", ""))
            elif column in numbers:
                value = measurement_number(token)
                if value is None:
                    logs["mismatches"].append((record, column, token, "invalid_number", ""))
                else:
                    numbers[column].append((record, token, value))
        for question in spec["questions"]:
            factor = question.get("factor")
            if factor in row and not omitted(row[factor], codes) and row[factor] not in question["levels"]:
                logs["mismatches"].append((record, factor, row[factor], "outside_declared_levels",
                                           question["tag"]))
    for mapping, cause in ((by_row, "same_raw_row"), (by_identifier, "repeated_identifier")):
        for key, positions in mapping.items():
            if len(positions) > 1:
                for record in positions:
                    logs["duplicates"].append((record, "|".join(identifiers) if mapping is by_identifier else "",
                                               json.dumps(key, ensure_ascii=False, allow_nan=False), cause, str(positions[0])))
    for column, raw in numbers.items():
        if len(raw) < 4 or len((units or {}).get(column, [])) > 1:
            continue
        lo, _, hi = statistics.quantiles([v for _, _, v in raw], method="inclusive")
        lower, upper = lo - 1.5 * (hi-lo), hi + 1.5 * (hi-lo)
        for record, token, value in raw:
            if value < lower or value > upper:
                logs["outliers"].append((record, column, token, "outside_column_iqr_fence", f"{lower}..{upper}"))
    return {name + ".csv": ledger_bytes(entries) for name, entries in logs.items()}


def review_raw(work, out, spec, rows, required, verify, ledgers=None):
    if ledgers is None:
        ledgers = raw_ledgers(spec, rows)
    summary, exports = {}, {}
    for name, (content, count) in ledgers.items():
        location = "audit/" + name
        path = relative(work, location)
        if verify:
            require(path.is_file() and path.read_bytes() == content, "Raw audit drift in " + name, Hold)
        else:
            write(path, content)
        if name != "derived_quality.csv":
            summary[name[:-4]] = {"records": count, "sha256": digest(content), "scratch": location}
        for requested in required:
            if Path(requested).name.casefold() == name:
                exports[requested] = content
                relative(out, requested)
    return summary, exports


def sample_support(question, eligible, excluded):
    """Counts and sample moments do not depend on an estimable sampling variance."""
    kind, outcome = question["kind"], question["outcome"]
    n = len(eligible) // (2 if kind == "paired" else 1)
    entry = {"n": n, "excluded": len(excluded)}

    def moments(seq):
        return {"n": len(seq), "mean": statistics.fmean(seq) if seq else None,
                "sd": statistics.stdev(seq) if len(seq) > 1 else None,
                "zero_variance": len(seq) > 1 and min(seq) == max(seq)}

    if kind == "groups":
        entry["groups"] = {label: moments([r[outcome] for _, r in eligible if r[question["factor"]] == label])
                           for label in question["levels"]}
    elif kind == "binary":
        entry["events"] = sum(r[outcome] == question["event"] for _, r in eligible)
        entry["event_counts"] = {}
        for label in question["levels"]:
            sample = [r[outcome] for _, r in eligible if r[question["factor"]] == label]
            entry["event_counts"][label] = {"n": len(sample), "events": sample.count(question["event"])}
    elif kind == "paired":
        delta = [pair["difference"] for pair in paired_records(question, eligible)]
        entry["differences"] = dict(moments(delta), median=statistics.median(delta) if delta else None,
                                    nonzero_n=sum(v != 0 for v in delta))
        entry["direction"] = " minus ".join(question["levels"])
        if n:
            entry["outcome_mean"] = statistics.fmean(r[outcome] for _, r in eligible)
    else:
        predictors = question["predictors"] if kind == "regression" else [question["predictor"]]
        entry["measurements"] = {c: moments([r[c] for _, r in eligible]) for c in [outcome, *predictors]}
        if n:
            entry["outcome_mean"] = entry["measurements"][outcome]["mean"]
    if not n:
        entry["reason"] = "No complete cases for " + question["tag"]
    return entry


def descriptive_review(spec, rows):
    """A dependency-free record of sample support, even if an inferential model is unavailable."""
    review = {}
    for question in spec["questions"]:
        tag = question["tag"]
        if question.get("unit_conflict"):
            review[tag] = {"n": 0, "reason": question["unit_conflict"]}
            continue
        try:
            eligible, excluded = complete(rows, question, spec, allow_empty=True)
            review[tag] = sample_support(question, eligible, excluded)
        except ValueError as exc:
            review[tag] = {"n": 0, "reason": str(exc)}
    return review


def result_of(test, **extra):
    value, p = float(test.statistic), float(test.pvalue)
    if not math.isfinite(value) or not math.isfinite(p):
        return {"statistic": None, "p": None, "reason": "Undefined for these observations", **extra}
    return {"statistic": value, "p": p, **extra}


def normality(values):
    if len(values) < 3 or len(values) > 5000 or min(values) == max(values):
        return {"statistic": None, "p": None, "reason": "Requires 3 to 5000 nonconstant observations"}
    return result_of(st.shapiro(values))


def omnibus(samples):
    sizes = np.array([len(a) for a in samples], dtype=float)
    means = np.array([np.mean(a) for a in samples])
    variances = np.array([np.var(a, ddof=1) for a in samples])
    k = len(samples)
    df1 = k - 1
    estimable(all(v > 0 for v in variances), "Each group needs positive sample variance")
    weights = sizes / variances
    total = weights.sum()
    weighted_center = np.dot(weights, means) / total
    correction = np.sum((1 - weights / total) ** 2 / (sizes - 1)) / (k * k - 1)
    f = np.dot(weights, (means - weighted_center) ** 2) / (df1 * (1 + 2 * (k - 2) * correction))
    df2 = 1 / (3 * correction)
    welch = {"statistic": float(f), "p": float(st.f.sf(f, df1, df2)), "df": [df1, float(df2)]}
    return {"anova": result_of(st.f_oneway(*samples), df=[df1, int(sizes.sum()) - k]),
            "welch": welch, "kruskal": result_of(st.kruskal(*samples), df=df1)}


def pair_summary(left, right, a, b):
    n, m = len(a), len(b)
    diff = float(np.mean(a) - np.mean(b))
    va, vb = float(np.var(a, ddof=1)), float(np.var(b, ddof=1))
    se = math.sqrt(va/n + vb/m)
    dof = se**4 / ((va/n)**2 / (n-1) + (vb/m)**2 / (m-1))
    margin = se * float(st.t.ppf(.975, dof))
    df = n + m - 2
    correction = math.exp(math.lgamma(df / 2) - .5 * math.log(df / 2) - math.lgamma((df - 1) / 2))
    pooled = math.sqrt(((n - 1) * va + (m - 1) * vb) / df)
    g = correction * diff / pooled
    # Invert the noncentral t distribution for the population standardized contrast.
    scale = math.sqrt(1/n + 1/m)
    observed = diff / (pooled * scale)

    def endpoint(probability):
        # Symmetry avoids unstable opposite tails. For t >= 0 the lower
        # endpoint in noncentrality cannot be below the normal .025 quantile.
        target = probability if observed >= 0 else 1 - probability
        magnitude = abs(observed)

        def residual(shift):
            if magnitude <= 200:
                prob = st.nct.cdf(magnitude, df, shift)
                if math.isfinite(prob):
                    return prob - target
            # For extreme effects integrate over the independent normal variate
            # instead of evaluating a noncentral-t tail at huge noncentrality.
            def density(z):
                t = max(0., z + shift) / magnitude
                return math.exp(-z*z/2) * gammaincc(df/2, df*t*t/2) / math.sqrt(2*math.pi)
            return quad(density, -10, 10, epsabs=1e-12, points=[0])[0] - target

        upper = magnitude + 3
        for _ in range(12):
            if residual(upper) <= 0:
                break
            upper *= 1.5
        root = brentq(residual, -3, upper)
        return float(root * scale * (1 if observed >= 0 else -1))

    return {"left": left, "right": right, "difference": diff, "df": dof, "t": diff / se,
            "difference_ci95": [diff - margin, diff + margin], "g": g,
            "ci95": [endpoint(.975), endpoint(.025)],
            "p": float(2 * st.t.sf(abs(diff / se), dof))}


def grouped(q, kept):
    levels = q["levels"]
    samples = {key: np.array([r[q["outcome"]] for _, r in kept if r[q["factor"]] == key])
               for key in levels}
    sparse = [k for k, a in samples.items() if len(a) < 2]
    estimable(not sparse, "Fewer than two observations in " + ", ".join(sparse) +
            ". Inspect descriptive-review.json before choosing a supported analysis.")
    constant = [k for k, a in samples.items() if np.ptp(a) == 0]
    estimable(not constant, "Zero variance in " + ", ".join(constant) +
            ". Welch weights are undefined. Inspect descriptive-review.json. No group was removed.")
    arrays = list(samples.values())
    diagnostic = {k: normality(a) for k, a in samples.items()}
    deviations = [np.abs(v - np.median(v)) for v in arrays]
    if all(np.ptp(v) == 0 for v in deviations):
        levene = {"p": None, "statistic": None, "reason": "No within-group spread in absolute deviations"}
    else:
        levene = result_of(st.levene(*arrays, center="median"), center="median")
    tests = omnibus(arrays)
    pairs = [pair_summary(x, y, samples[x], samples[y]) for x, y in itertools.combinations(levels, 2)]
    running = 0.0
    for i, pair in enumerate(sorted(pairs, key=lambda item: item["p"])):
        running = max(running, min(1.0, (len(pairs) - i) * pair["p"]))
        pair["holm"] = running
    threshold = .05
    results = [name for name in ("anova", "welch", "kruskal") if tests[name]["p"] < threshold]
    return {"levels": levels, "sizes": {k: len(v) for k, v in samples.items()},
            "means": {k: float(v.mean()) for k, v in samples.items()},
            "sd": {k: float(v.std(ddof=1)) for k, v in samples.items()},
            "shapiro": diagnostic, "levene": levene, **tests, "pairwise": pairs,
            "sensitivity": {"threshold": threshold, "discordant": 0 < len(results) < 3,
                            "below_threshold": results}}


def wilson(count, size):
    z = float(st.norm.ppf(.975))
    p = count/size
    denom = 1 + z*z/size
    midpoint = (p + z*z/(2*size)) / denom
    radius = z * math.sqrt((p * (1-p) + z*z/(4*size)) / size) / denom
    return midpoint - radius, midpoint + radius


def binary(q, kept):
    levels, event = q["levels"], q["event"]
    observed = {row[q["outcome"]] for _, row in kept}
    estimable(len(observed) >= 2, "The binary outcome has only one observed level")
    require(len(observed) == 2 and event in observed, "Declare the event in a two-level binary outcome")
    table = []
    for level in levels:
        outcomes = [row[q["outcome"]] for _, row in kept if row[q["factor"]] == level]
        estimable(outcomes, "Empty exposure arm " + level)
        count = outcomes.count(event)
        table.append([count, len(outcomes) - count])
    (a, b), (c, d) = table
    x, y = a/(a+b), c/(c+d)
    rd = x-y
    lx, ux = wilson(a, a+b)
    ly, uy = wilson(c, c+d)
    low = rd - math.hypot(x-lx, uy-y)
    high = rd + math.hypot(ux-x, y-ly)
    exact = st.contingency.odds_ratio(table, kind="conditional").confidence_interval(.95)
    odds = a*d/(b*c) if b*c else None
    changes = []
    for i, count in enumerate((a, b, c, d)):
        if count:
            reduced = [a, b, c, d]
            reduced[i] -= 1
            u, v, w, z = reduced
            if u + v and w + z:
                changes.append(u/(u+v) - w/(w+z))
    return {"table": table, "levels": levels, "event": event, "risks": [x, y],
            "rd": rd, "rd_ci95": [low, high], "odds_ratio": odds,
            "odds_limit": "infinite" if odds is None else "finite",
            "odds_ci95": [float(exact.low), float(exact.high) if math.isfinite(exact.high) else None],
            "fisher": {"p": float(st.fisher_exact(table, alternative="two-sided").pvalue)},
            "sensitivity": {"leave_one_out_rd": [min(changes), max(changes)] if changes else None}}


def linear(x, y):
    n, p = x.shape
    estimable(n > p and np.linalg.matrix_rank(x) == p, "Insufficient residual df or rank-deficient predictors")
    basis, upper = np.linalg.qr(x, mode="reduced")
    inverse = np.linalg.solve(upper, basis.T)
    beta = inverse @ y
    fitted = x @ beta
    residual = y - fitted
    rss = float(residual @ residual)
    h = np.sum(basis**2, axis=1)
    estimable(rss > np.finfo(float).eps**2 * max(float(y @ y), 1e-280) * 100,
            "Essentially exact fit, uncertainty unavailable")
    estimable(np.max(h) < 1 - 1e-10, "A unit leverage leaves HC3 undefined")
    robust = inverse * (residual / (1 - h))
    se = np.sqrt(np.sum(robust**2, axis=1))
    estimable(np.min(se) > 0, "Degenerate robust uncertainty")
    cooks = residual**2 * h / (p * rss/(n-p) * (1 - h)**2)
    return beta, se, cooks, fitted, rss


def regression(q, kept):
    labels = ["intercept"] + q["predictors"]
    y = np.array([r[q["outcome"]] for _, r in kept])
    x = np.array([[1.] + [r[k] for k in q["predictors"]] for _, r in kept])
    n, p = x.shape
    estimable(n > p + 1, "Insufficient observations for RESET-2")
    beta, se, cooks, fitted, rss = linear(x, y)
    df = n - p
    half = float(st.t.ppf(.975, df)) * se
    influence = cooks > 4/n
    flagged = [kept[i][0] for i in range(n) if influence[i]]
    refit = {"excluded_records": flagged, "n": int(sum(~influence))}
    try:
        clean, uncertainty = linear(x[~influence], y[~influence])[:2]
        refit.update(coefficients=dict(zip(labels, clean.tolist())), hc3=dict(zip(labels, uncertainty.tolist())),
                     changes=dict(zip(labels, (clean - beta).tolist())))
    except ValueError as exc:
        refit["unavailable"] = str(exc)
    try:
        squared = (fitted - fitted.mean()) ** 2
        augmented = np.column_stack([x, squared])
        extra, errors, _, _, full = linear(augmented, y)
        f = max(0., (rss-full) / (full/(df-1)))
        robust = float((extra[-1] / errors[-1])**2)
        reset = {"statistic": f, "df": [1, df-1], "p": float(st.f.sf(f, 1, df-1)),
                 "hc3_p": float(st.f.sf(robust, 1, df-1))}
    except ValueError as exc:
        reset = {"statistic": None, "p": None, "reason": str(exc)}
    centered = y - y.mean()
    tss = float(centered @ centered)
    estimable(tss > 0, "Regression outcome has zero variance")
    return {"r_squared": 1 - rss/tss, "adj_r_squared": 1 - (rss/df)/(tss/(n-1)),
            "statistic": dict(zip(labels, (beta/se).tolist())),
            "coefficients": dict(zip(labels, beta.tolist())), "hc3": dict(zip(labels, se.tolist())),
            "ci95": {k: [float(b-d), float(b+d)] for k, b, d in zip(labels, beta, half)},
            "p": dict(zip(labels, (2 * st.t.sf(np.abs(beta/se), df)).tolist())),
            "residual_df": df, "residual_shapiro": normality(y-fitted),
            "records": [i for i, _ in kept], "cooks_d": cooks.tolist(), "influence_cutoff": 4/n,
            "refit": refit, "reset2": reset}


def paired_records(q, kept):
    by_subject = {}
    for record, row in kept:
        by_subject.setdefault(row[q["subject"]], {})[row[q["factor"]]] = (record, row[q["outcome"]])
    left, right = q["levels"]
    return [{"subject": key, "records": [values[left][0], values[right][0]],
             "difference": values[left][1] - values[right][1]} for key, values in sorted(by_subject.items())]


def paired(q, kept):
    left, right = q["levels"]
    pairs = paired_records(q, kept)
    delta = [pair["difference"] for pair in pairs]
    n = len(delta)
    estimable(n >= 2, "Paired inference requires at least two complete subjects")
    mean = statistics.fmean(delta)
    se = statistics.stdev(delta) / math.sqrt(n)
    half = float(st.t.ppf(.975, n-1)) * se
    if q["primary"] == "paired_t":
        estimable(se > 0, "Paired t requires nonconstant differences")
        t = mean / se
        test = {"statistic": t, "df": n-1, "p": float(2 * st.t.sf(abs(t), n-1))}
    else:
        nonzero = [d for d in delta if d]
        estimable(nonzero, "All paired differences are zero. Signed ranks are undefined.")
        test = result_of(st.wilcoxon(nonzero, alternative="two-sided"), nonzero_n=len(nonzero))
    estimable(test["p"] is not None, "Undefined paired test")
    return {"pairs": pairs, "levels": [left, right], "mean_difference": mean,
            "median_difference": statistics.median(delta), "difference_ci95": [mean-half, mean+half],
            "difference_shapiro": normality(delta), q["primary"]: test, "p": test["p"]}


def correlation(q, kept):
    x = [r[q["predictor"]] for _, r in kept]
    y = [r[q["outcome"]] for _, r in kept]
    estimable(len(x) >= 3 and min(x) != max(x) and min(y) != max(y),
            "Correlation needs three complete records and two nonconstant measurements")
    method = q["primary"]
    result = result_of((st.pearsonr if method == "pearson" else st.spearmanr)(x, y))
    estimable(result["p"] is not None, "Undefined correlation")
    r = result["statistic"]
    limits = None
    if len(x) > 3:
        if abs(r) >= 1 - 1e-15:
            limits = [r, r]
        else:
            z, width = math.atanh(r), float(st.norm.ppf(.975)) / math.sqrt(len(x) - 3)
            limits = [math.tanh(z-width), math.tanh(z+width)]
    return {"predictor": q["predictor"], "r": r, "ci95": limits, "ci_method": "fisher_z",
            "p": result["p"], method: result}


def estimate(q, rows, spec):
    kept, dropped = complete(rows, q, spec)
    fn = {"groups": grouped, "binary": binary, "regression": regression,
          "paired": paired, "correlation": correlation}[q["kind"]]
    data = fn(q, kept)
    if q["primary"] == "welch_anova":
        data["welch_anova"] = data["welch"]
    return dict(data, n=len(data.get("pairs", kept)), included_records=[i for i, _ in kept],
                excluded=dropped, estimand=q["estimand"], primary=q["primary"], kind=q["kind"],
                outcome=q["outcome"], unit=q.get("unit") or spec["columns"][q["outcome"]]["unit"] or "unit unspecified")


def adjust_correlations(items):
    tests = sorted((a for a in items if a["kind"] == "correlation" and a.get("p") is not None),
                   key=lambda a: a["p"])
    adjusted = 0.
    for i, test in enumerate(tests):
        adjusted = max(adjusted, min(1., (len(tests) - i) * test["p"]))
        test["holm"] = adjusted
        test["family_size"] = len(tests)


def assess_question(q, rows, spec, removed=()):
    """Only data-level failures can become limited results. Structural failures propagate."""
    if q.get("unit_conflict"):
        result = dict(status="unavailable", reason=q["unit_conflict"], n=0, descriptives={},
                      included_records=[], excluded=[{"record": i, "reasons": {"units": "mixed_units"}}
                                                       for i, _ in rows],
                      kind=q["kind"], primary=q["primary"], estimand=q["estimand"],
                      outcome=q["outcome"], unit="unit conflict")
    else:
        try:
            result = estimate(q, rows, spec)
        except (EstimabilityError, ArithmeticError, np.linalg.LinAlgError) as exc:
            kept, dropped = complete(rows, q, spec, allow_empty=True)
            support = sample_support(q, kept, dropped)
            result = dict(status="unavailable", reason=str(exc), n=support["n"], descriptives=support,
                          included_records=[i for i, _ in kept], excluded=dropped, kind=q["kind"],
                          primary=q["primary"], estimand=q["estimand"], outcome=q["outcome"],
                          unit=q.get("unit") or spec["columns"][q["outcome"]]["unit"] or "unit unspecified")
            if q["kind"] == "paired":
                delta = support["differences"]
                result.update(pairs=paired_records(q, kept), mean_difference=delta["mean"],
                              median_difference=delta["median"], nonzero_n=delta["nonzero_n"])
    if removed:
        result["excluded"].extend({"record": i, "reasons": {"row": "exact_duplicate"}} for i in removed)
        result["excluded"].sort(key=lambda e: e["record"])
        if result.get("descriptives"):
            result["descriptives"]["excluded"] = len(result["excluded"])
    return result


def analyze(spec, rows):
    unique_rows, duplicates, seen = [], [], set()
    for i, row in rows:
        key = tuple(row.items())
        if key in seen:
            duplicates.append(i)
        else:
            unique_rows.append((i, row))
            seen.add(key)
    outputs, sensitivity = {}, []
    keep = spec.get("duplicates", "keep") == "keep"
    for q in spec["questions"]:
        data = assess_question(q, rows if keep else unique_rows, spec, () if keep else duplicates)
        outputs[q["tag"]] = data
        if data.get("status") == "unavailable":
            continue
        if duplicates and keep:
            check = {"removed_records": duplicates}
            try:
                check["result"] = estimate(q, unique_rows, spec)
                sensitivity.append(check["result"])
            except (EstimabilityError, ArithmeticError, np.linalg.LinAlgError) as exc:
                check["unavailable"] = str(exc)
            data["duplicate_sensitivity"] = check
    if outputs and all(a.get("status") == "unavailable" for a in outputs.values()):
        raise EstimabilityError(" ".join(a["reason"] for a in outputs.values()))
    adjust_correlations(outputs.values())
    adjust_correlations(sensitivity)
    return outputs


def fmt(value):
    return "unavailable" if value is None else f"{value:.7g}"


def quality_note(spec):
    raw, derived = (spec.get(key, {}) for key in ("raw_quality_counts", "derived_quality_counts"))
    return (f"Original columns had {raw.get('missing', 0)} missing or censored cells. "
            f"Derived columns had {derived.get('missing', 0)} blanks from unavailable operands "
            "or undefined expressions, counted separately.")


def descriptive_prose(spec, support):
    lines = ["# Descriptive review", "", quality_note(spec), "",
             "NumPy or SciPy was unavailable. No inferential test or confidence interval was calculated.", ""]
    for question in spec["questions"]:
        entry = support[question["tag"]]
        lines.extend(["## " + question["tag"], "", question["estimand"], "",
                      f"Complete observations for this question total {entry['n']}."])
        if "groups" in entry:
            lines += ["", "| Group | n | Mean | SD |", "| --- | ---: | ---: | ---: |"]
            for label, group in entry["groups"].items():
                safe = label.replace("|", "&#124;").replace("\n", " ").replace("\r", " ")
                lines.append(f"| {safe} | {group['n']} | {fmt(group['mean'])} | {fmt(group['sd'])} |")
        elif "events" in entry:
            lines.append(f"The specified event occurred in {entry['events']} observations.")
        elif "outcome_mean" in entry:
            lines.append(f"The unadjusted outcome mean was {fmt(entry['outcome_mean'])}.")
        else:
            lines.append(entry["reason"])
        lines.append("")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def bounds(pair):
    return "[" + ", ".join("unbounded" if v is None else fmt(v) for v in pair) + "]"


def prose(spec, estimates):
    lines = ["# Statistical analysis estimates", "", f"case_id = {spec.get('case_id', '—')}", "", quality_note(spec), "",
             "Paired analyses count complete pairs. The Holm correction covers all correlations in this plan.",
             "Use exploratory results to generate hypotheses." if spec.get("mode") == "auto" else "The primary methods were locked before inference.", "",
             "| Question | Primary method | Included | Excluded rows |", "| --- | --- | ---: | ---: |"]
    for tag, item in estimates.items():
        label = tag.replace("|", "&#124;").replace("\n", " ")
        lines.append(f"| {label} | {item['primary']} | {item['n']} | {len(item['excluded'])} |")
    lines += ["",
             "Each question uses complete observations for its own variables. "
             "Missing and censored measurements were excluded without imputation.",
             "The specified primary method governs interpretation. Companion tests assess sensitivity.",
             "A nonsignificant result does not establish equivalence. Associations alone cannot establish causation.",
             "Intervals describe uncertainty in estimates. They do not describe individual observations.",
             "配对差衡量样本内变化，不能替代独立处理组间差。n 为完整配对数，符号秩检验只使用 nonzero_n 对非零差值。", ""]
    for question in spec["questions"]:
        tag = question["tag"]
        item = estimates[tag]
        lines += [f"## {tag}", "", f"Estimand — {item['estimand']}",
                  f"Outcome — {item['outcome']} ({item['unit'] or 'unit unspecified'}). "
                  f"Primary method — {item['primary']}. N = {item['n']}. Excluded {len(item['excluded'])}.", ""]
        threshold = question.get("practical_threshold", spec.get("practical_threshold"))
        lines.append("未预设实际意义阈值，统计显著性不能单独证明差异具有实际或科学决策意义。"
                     if threshold is None else f"预设实际意义阈值为 {threshold}，请结合估计区间判断。")
        if item.get("status") == "unavailable":
            support = item["descriptives"]
            lines += ["Unavailable. " + item["reason"]]
            for label, desc in sorted(support.get("groups", {}).items()):
                lines.append(f"- {label}, n = {desc['n']}, mean = {fmt(desc['mean'])}, SD = {fmt(desc['sd'])}.")
            if "differences" in support:
                diff = support["differences"]
                lines.append(f"{support['direction']}, {diff['n']} complete pairs, "
                             f"{diff['nonzero_n']} nonzero differences, mean change = {fmt(diff['mean'])}.")
            for label, desc in sorted(support.get("measurements", {}).items()):
                lines.append(f"- {label}, n = {desc['n']}, mean = {fmt(desc['mean'])}.")
            for label, counts in sorted(support.get("event_counts", {}).items()):
                lines.append(f"- {label}, {counts['events']} events among {counts['n']} observations.")
            lines.extend(["Check the recorded units and sample support before interpreting this question.", ""])
            continue
        if item["kind"] == "groups":
            lines += ["| Group | n | Mean | SD | Shapiro–Wilk p |", "| --- | ---: | ---: | ---: | ---: |"]
            for level in item["levels"]:
                label = level.replace("|", "&#124;").replace("\n", " ").replace("\r", " ")
                lines.append(f"| {label} | {item['sizes'][level]} | {fmt(item['means'][level])} | "
                             f"{fmt(item['sd'][level])} | {fmt(item['shapiro'][level]['p'])} |")
            primary = item[item["primary"]]
            effect = "rank distributions" if item["primary"] == "kruskal" else "group means"
            wording = "provided evidence of differences in" if primary["p"] < .05 else "did not resolve differences in"
            lines += ["", f"The prespecified {item['primary']} test {wording} {effect} "
                      f"(p = {fmt(primary['p'])})."]
            if any(v["p"] is not None and v["p"] < .05 for v in item["shapiro"].values()):
                lines.append("Some groups showed departures from normality. Interpret the rank analysis separately.")
            if item["levene"]["p"] is not None and item["levene"]["p"] < .05:
                lines.append("The variance diagnostic flagged unequal spread. Check the Welch result alongside ANOVA.")
            lines += ["", f"Median-centered Levene p = {fmt(item['levene']['p'])}."]
            for test, label in [("anova","ANOVA"), ("welch","Welch ANOVA"), ("kruskal","Kruskal–Wallis")]:
                entry = item[test]
                df = entry["df"]
                degrees = ", ".join(fmt(v) for v in df) if isinstance(df, list) else str(df)
                lines.append(f"{label} statistic = {fmt(entry['statistic'])}, df = {degrees}, p = {fmt(entry['p'])}.")
            lines += ["Kruskal–Wallis compares ranks. Differences in distribution shape or spread may affect it, "
                      "so the test alone cannot establish a median difference.",
                      "The three tests " + ("differ" if item["sensitivity"]["discordant"] else "agree") +
                      " in whether p falls below 0.05.", "",
                      "Pairwise mean contrasts use two-sided Welch tests with Holm adjustment within this question. "
                      "Hedges’ g uses the pooled SD. The unadjusted 95% standardized-effect intervals invert "
                      "the noncentral t distribution under a common-variance model.", ""]
            for pair in item["pairwise"]:
                lines.append(f"- {pair['left']} minus {pair['right']}, difference {fmt(pair['difference'])} "
                             f"(95% CI {bounds(pair['difference_ci95'])}), g = {fmt(pair['g'])} "
                             f"(95% CI {bounds(pair['ci95'])}), raw p = {fmt(pair['p'])}, "
                             f"Holm p = {fmt(pair['holm'])}.")
        elif item["kind"] == "binary":
            a, b = item["levels"]
            odds = fmt(item["odds_ratio"]) if item["odds_ratio"] is not None else "infinite"
            lines += [f"Event {item['event']}. Risks for {a} and {b} are {fmt(item['risks'][0])} and "
                      f"{fmt(item['risks'][1])}, respectively. Two-sided Fisher p = {fmt(item['fisher']['p'])}.",
                      f"Risk difference ({a} minus {b}) = {fmt(item['rd'])} "
                      f"(Newcombe 95% CI {bounds(item['rd_ci95'])}). Sample odds ratio = {odds} "
                      f"(conditional exact 95% CI {bounds(item['odds_ci95'])})."]
            change = item["sensitivity"]["leave_one_out_rd"]
            lines.append("Leave-one-out risk difference range " + (bounds(change) if change else "unavailable") + ".")
        elif item["kind"] == "paired":
            a, b = item["levels"]
            lines += [f"Matching on {question['subject']} yielded {item['n']} complete pairs for {a} minus {b}. "
                      f"The mean paired difference was {fmt(item['mean_difference'])} with a 95% t interval of "
                      f"{bounds(item['difference_ci95'])}.",
                      f"Median difference = {fmt(item['median_difference'])}. Two-sided p = {fmt(item['p'])}."]
            if item["primary"] == "wilcoxon":
                lines.append(f"The signed-rank test used {item['wilcoxon']['nonzero_n']} nonzero differences. The interval describes the mean difference only.")
        elif item["kind"] == "correlation":
            interval = bounds(item["ci95"]) if item["ci95"] else "unavailable for this sample size"
            lines += [f"The correlation between {item['predictor']} and {item['outcome']} was {fmt(item['r'])}. "
                      f"The approximate Fisher-z 95% interval was {interval}.",
                      f"Raw two-sided p = {fmt(item['p'])}. Across {item['family_size']} correlations, Holm-adjusted"
                      f" p = {fmt(item['holm'])}. Correlation alone cannot establish causality."]
            if item["primary"] == "spearman":
                lines.append("Small samples or many tied ranks can reduce the accuracy of this approximate interval.")
        else:
            lines += ["OLS uses HC3 standard errors and residual-df t intervals.",
                      f"R² = {fmt(item['r_squared'])}, adjusted R² = {fmt(item['adj_r_squared'])}, "
                      f"residual df = {item['residual_df']}.", ""]
            for key, value in item["coefficients"].items():
                unit = spec["columns"].get(key, {}).get("unit")
                label = key + (f" ({unit})" if unit else "")
                lines.append(f"- {label}, coefficient {fmt(value)}, HC3 SE {fmt(item['hc3'][key])}, "
                             f"95% CI {bounds(item['ci95'][key])}, t = {fmt(item['statistic'][key])}, p = {fmt(item['p'][key])}.")
            fit = item["refit"]
            flagged = ", ".join(map(str, fit["excluded_records"])) or "none"
            lines += ["", f"Ramsey RESET-2 p = {fmt(item['reset2']['p'])}. "
                      f"Residual Shapiro–Wilk p = {fmt(item['residual_shapiro']['p'])}.",
                      f"Cook’s D above 4/N ({fmt(item['influence_cutoff'])}) flagged records "
                      f"{flagged}. The primary fit retains those observations."]
            if "coefficients" in fit:
                lines.append(f"Sensitivity refit N = {fit['n']}. " +
                             ", ".join(f"{k} = {fmt(v)}" for k, v in fit["coefficients"].items()) + ".")
            else:
                lines.append("Sensitivity refit unavailable. " + fit["unavailable"])
        if "duplicate_sensitivity" in item:
            sensitivity = item["duplicate_sensitivity"]
            lines.append(f"The primary analysis retained duplicates. The sensitivity analysis removed {len(sensitivity['removed_records'])} identical rows.")
            if "result" in sensitivity:
                alternate = sensitivity["result"]
                if item["kind"] == "regression":
                    values = ", ".join(f"{k} coefficient {fmt(v)}" for k, v in alternate["coefficients"].items())
                else:
                    values = "primary test p = " + fmt(alternate[item["primary"]]["p"])
                lines.append(f"After deduplication, n = {alternate['n']} and {values}.")
            else:
                lines.append("No estimate was available after deduplication. " + sensitivity["unavailable"])
        lines.append("")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


def verify_independently(raw, work, out):
    checker = Path(__file__).with_name("recheck_trials.py")
    spec = importlib.util.spec_from_file_location("trial_audit", checker)
    auditor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(auditor)
    try:
        auditor.verify(raw, work, out)
    except Exception as exc:
        raise Hold("Independent verification failed. " + str(exc)) from exc


def reproduction(submitted, state):
    """Freeze the ordered input plan without copying raw observations."""
    program = '''import sys
sys.dont_write_bytecode = True

import argparse
import runpy
from pathlib import Path

PLAN = @PLAN@
EXPECTED = @INPUTS@


def main():
    args = argparse.ArgumentParser(description="Replay reviewed field analyses in separate directories.")
    home = Path("/skills/weekly-skill")
    args.add_argument("--kit-home", type=Path, default=home if (home / "engine").is_dir() else Path.cwd())
    args.add_argument("--source", "--input", type=Path, default=Path("/input"))
    args.add_argument("--scratch", "--work", type=Path, default=Path("/app/replay-work"))
    args.add_argument("--publish", "--output", type=Path, default=Path("/app/replay-output"))
    options = args.parse_args()
    engine = runpy.run_path(str(options.kit_home / "engine" / "landrace_inference.py"))
    if engine["snapshot"](options.source.resolve()) != EXPECTED:
        raise ValueError("Raw observations differ from the recorded input")
    for step in ("init", "build", "verify"):
        options.step = step
        if step == "build":
            target = engine["relative"](options.scratch.resolve(), "stat_spec.json")
            engine["write"](target, PLAN.encode("utf-8"))
        if engine["execute"](options):
            raise ValueError("Incomplete replay during " + step)


if __name__ == "__main__":
    main()
'''
    return program.replace("@INPUTS@", repr(state), 1).replace(
        "@PLAN@", repr(json.dumps(submitted, ensure_ascii=False, indent=2, allow_nan=False) + "\n"), 1).encode("utf-8")


def execute(args):
    raw, work, out = (d.resolve() for d in (args.source, args.scratch, args.publish))
    for a, b in itertools.combinations([raw, work, out], 2):
        require(not a.is_relative_to(b) and not b.is_relative_to(a), "Use separate directory trees")
    case = read(relative(raw, "case.json"))
    fields, required = contract(case)
    allowed = whitelist(case)
    receipt = relative(out if allowed is None or "result.json" in allowed else work, "result.json")
    reply = dict.fromkeys(fields)
    reply.update(case_id=case["case_id"], status="partial", issues=[], warnings=[], exports={}, analyses={})
    verify = args.step == "verify"
    release = delivery.Receipt(receipt, reply, required, write, case.get("output_contract"))
    release.publish_root = out
    if not verify:
        release.save()
    try:
        if allowed is not None:
            for name in allowed:
                relative(out, name)
            require(required <= allowed, "Required files conflict with allowed_files")
        task = delivery.read_text(relative(raw, "task.md"))
        state = snapshot(raw)
        release.sources = state
        for filename in required:
            relative(out, filename)
        record = relative(work, "raw-columns.json")
        decisions = relative(work, "stat_spec.json")
        sealed = relative(work, "before-inference.json")
        if args.step == "init":
            audit, _ = catalog(raw, state, ABSENT)
            draft = proposal(audit, required | (allowed or set()))
            if case.get("mode") == "auto" or case.get("auto_explore") is True:
                draft["mode"] = "auto"
            schema_check(draft)
            write(record, {"files": state, "tables": audit, "brief": task,
                           "automatic": bool((delivery._CONTEXT or {}).get("automatic"))})
            write(decisions, draft)
            write(sealed, {"stage": "unconfirmed"})
            release.save()
            return 0
        require(read(record)["files"] == state, "Input changed since Stage 0", Hold)
        submitted = read(decisions)
        schema_check(submitted)
        codes = submitted.get("missing_codes", ABSENT)
        require(not any(number(token) == 0 for token in codes), "Zero cannot be a missing code")
        quality = {}
        spec, rows = prepare(raw, state, submitted, reply["warnings"], quality)
        spec["case_id"] = case["case_id"]
        for key in ("raw_quality_counts", "derived_quality_counts"):
            reply[key] = spec[key]
        lock = {"stage": "confirmed", "files": state, "decisions": submitted, "effective": spec,
                "plan_sha256": digest(json.dumps(submitted, ensure_ascii=False, allow_nan=False).encode("utf-8"))}
        previous = read(sealed)
        if verify or previous != {"stage": "unconfirmed"}:
            require(blob(previous) == blob(lock), "Analysis decisions changed. Reinitialize for a new plan.", Hold)
        ledgers_to_export = {"audit/" + name for name in quality}
        summary, ledgers = review_raw(work, out, spec, rows, required | (
            ledgers_to_export if allowed is None else allowed), verify, quality)
        if summary["outliers"]["records"]:
            reply["warnings"].append("Observations outside the IQR fences were retained with their record numbers.")
        if summary["mismatches"]["records"]:
            reply["warnings"].append("Invalid values or unspecified group levels were excluded only for the affected questions.")
        reply["raw_audit"] = summary
        support = descriptive_review(spec, rows)
        review = relative(work, "descriptive-review.json")
        if verify:
            require(review.is_file() and review.read_bytes() == blob(support), "Sample review changed", Hold)
        else:
            write(review, support)
        require(set(spec["responses"]) <= fields - {"case_id", "status", "issues", "warnings", "exports", "analyses", "raw_audit",
                                                     "raw_quality_counts", "derived_quality_counts"},
                "Only unreserved contract keys can be supplied")
        delivery.protect(spec["responses"])
        reply.update(spec["responses"])
        unanswered = sorted(k for k in fields if k not in release.optional and reply[k] is None)
        require(not unanswered, "Unanswered fields " + ", ".join(unanswered), Hold)
        dataset = spec.get("estimate_file", "estimates.json")
        report = spec.get("report_file", "interpretation.md")
        require(dataset.casefold() not in {"result.json", "analysis_spec.json", "members.json"}, "Output name reserved")
        estimate_path, report_path = relative(out, dataset), relative(out, report)
        if not verify and previous == {"stage": "unconfirmed"}:
            write(sealed, lock)
        try:
            dependencies()
        except ValueError as exc:
            # Keep a previously published inferential edition intact if the environment changes.
            release.unavailable.add(dataset)
            if not estimate_path.exists():
                text = descriptive_prose(spec, support)
                partial = {report: text, **ledgers}
                if allowed is not None:
                    partial = {k: v for k, v in partial.items() if k in allowed}
                release.expected.update({dataset, *partial})
                reply["exports"] = {name: digest(data) for name, data in partial.items()}
                require(snapshot(raw) == state and read(decisions) == submitted, "Input or plan changed", Hold)
                for name, data in partial.items():
                    path = relative(out, name)
                    if verify:
                        require(path.is_file() and path.read_bytes() == data, "Descriptive review changed", Hold)
                    else:
                        write(path, data)
            raise Hold(str(exc) + ". Group counts and descriptive results remain in descriptive-review.json.") from exc
        answers = analyze(spec, rows)
        limits = [f"{k} unavailable. {a['reason']}" for k, a in answers.items() if a.get("status") == "unavailable"]
        if limits:
            reply["warnings"].extend(w for w in limits if w not in reply["warnings"])
            reply["uncertainty"] = " ".join(limits)
        for name, item in answers.items():
            if item.get("status") == "unavailable":
                continue
            if item.get("duplicate_sensitivity"):
                reply["warnings"].append(f"{name} retained identical records. A sensitivity analysis assessed deduplication.")
            if item["kind"] == "correlation" and item["ci95"] is None:
                reply["warnings"].append(f"{name} had just three complete observations. The Fisher-z interval is unavailable.")
        estimates = blob(answers)
        members = {name: {"included_records": item["included_records"], "excluded": item["excluded"],
                          "n": item["n"], "pairs": item.get("pairs", [])} for name, item in answers.items()}
        products = {dataset: estimates, report: prose(spec, answers), "members.json": blob(members),
                    "analysis_spec.json": (json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"),
                    "reproduce.py": reproduction(submitted, state), **ledgers}
        bindings = delivery.bind_products(case, products, answers, dataset, report)
        require(not bindings.keys() & spec["responses"].keys(), "Computed output fields are reserved")
        reply.update(bindings)
        gaps = required - products.keys() - {"result.json"}
        require(not gaps, "Unbound files " + ", ".join(sorted(gaps)), Hold)
        if allowed is not None:
            products = {k: v for k, v in products.items() if k in allowed}
            extra = [p.relative_to(out).as_posix() for p in out.rglob("*")
                     if p.is_file() and p.relative_to(out).as_posix() not in allowed]
            require(not extra, "Unlisted output files found. Choose a clean publish directory.", Hold)
        if dataset not in products:
            private = relative(work, "review/estimates.json")
            if verify:
                require(private.is_file() and private.read_bytes() == estimates, "Private estimates changed", Hold)
            else:
                write(private, estimates)
        reply["analyses"] = {name: value if value.get("status") == "unavailable" else
                             {k: value[k] for k in ("n", "primary", "estimand", "unit")}
                             for name, value in answers.items()} if dataset in products else answers
        reply["exports"] = {name: digest(data) for name, data in products.items()}
        require(products or allowed is None or "result.json" in allowed, "No permitted evidence", Hold)
        release.expected.update(products)
        if receipt.parent == out:
            release.expected.add("result.json")
        if verify:
            release.refresh()
            earlier = delivery.original(read(receipt))
            require(earlier.get("status") in ("partial", "completed"), "Invalid previous status", Hold)
            earlier["status"] = "partial"
            require(blob(earlier) == blob(reply), "Result fields changed", Hold)
            verify_independently(raw, work, out)
            for name, data in products.items():
                path = relative(out, name)
                require(path.is_file() and path.read_bytes() == data, "Published output changed: " + name, Hold)
        require(snapshot(raw) == state and read(decisions) == submitted, "Input or plan changed during analysis", Hold)
        if verify:
            reply["status"] = "completed"
        else:
            for name, data in products.items():
                write(relative(out, name), data)
        absent_on_disk = release.save(final=True)
        return absent_on_disk
    except Exception as exc:
        reply["issues"].append(str(exc))
        reply["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Confirm raw variables, lock estimands and audit crop statistics.")
    commands = parser.add_subparsers(dest="step", required=True)
    for action, description in (("init", "Profile raw columns without inference"),
                                ("build", "Seal reviewed decisions and estimate effects"),
                                ("verify", "Recompute headline effects and check published files")):
        cmd = commands.add_parser(action, help=description, description=description)
        cmd.add_argument("--source", "--input", type=Path, default=Path("/input"))
        cmd.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        cmd.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return execute(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.step == "verify" or isinstance(exc, Hold) else 2


def main():
    return delivery.dispatch("landrace_inference", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
