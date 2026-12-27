import sys
sys.dont_write_bytecode = True

import ast
import bisect
import statistics
from decimal import Decimal, InvalidOperation
import math
import operator
import re
import sqlite3
from contextlib import closing
from pathlib import Path


SQL_FUNCTIONS = set(("abs avg coalesce count date dense_rank first_value ifnull lag last_value lead length "
                     "lower ltrim max min nullif rank replace round row_number rtrim strftime substr "
                     "substring sum total trim typeof upper iif printf group_concat instr sign").split())


def select_rows(path, sql):
    """One bounded query over ordinary tables in a closed local snapshot."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Choose a regular SQLite source file")
    if not isinstance(sql, str) or len(sql) > 16384 or not re.match(r"^\s*(select|with)\b", sql, re.I):
        raise ValueError("SQL must start with SELECT or WITH")
    for suffix in ("-wal", "-journal"):
        side = path.with_name(path.name + suffix)
        if side.is_symlink() or side.exists():
            raise ValueError("Close and checkpoint the SQLite database before reading a WAL or journal")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            if db.execute("PRAGMA query_only").fetchone() != (1,):
                raise ValueError("SQLite read-only mode could not be verified")
            tables = {name for name, ddl in db.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")
                      if not name.lower().startswith("sqlite_") and ddl
                      and not re.search(r"\bvirtual\s+table\b", ddl, re.I)}

            def access(action, first, second, database, origin):
                if action == sqlite3.SQLITE_SELECT:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_READ and database in ("main", None) and first in tables:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in SQL_FUNCTIONS:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            budget = 20000

            def over_budget():
                nonlocal budget
                budget -= 1
                return int(budget <= 0)

            db.set_authorizer(access)
            db.set_progress_handler(over_budget, 1000)
            if hasattr(db, "setlimit"):
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4_000_000)
                db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 512)
            cursor = db.execute(sql)
            header = [item[0] for item in cursor.description or ()]
            if not header or any(not name.strip() for name in header) or len(set(header)) != len(header):
                raise ValueError("SQL results need unique nonempty column names")
            records = []
            for i, row in enumerate(cursor, 1):
                if i*len(header) > 2_000_000 or any(isinstance(value, bytes) for value in row):
                    raise ValueError("Limit SELECT to the required nonbinary observations")
                records.append((i, ["" if value is None else str(value) for value in row]))
            return header, records
    except sqlite3.Error as exc:
        raise ValueError("Read-only SQL rejected: " + str(exc)) from exc


BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
          ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: math.pow}
UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
FUNCTIONS = {"abs": abs, "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp}


def parse_formula(expression, columns):
    if not isinstance(expression, str) or len(expression) > 512:
        raise ValueError("Use a short numeric derive expression")
    try:
        tree = ast.parse(expression.strip(), mode="eval").body
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ValueError("Invalid derive expression") from exc
    if sum(1 for _ in ast.walk(tree)) > 96:
        raise ValueError("Derivation exceeds the expression budget")

    def compile_node(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            try:
                value = float(node.value)
            except OverflowError as exc:
                raise ValueError("Derivation constant too large") from exc
            if math.isfinite(value):
                return lambda read: value
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.BinOp) and type(node.op) in BINARY:
            left, right = compile_node(node.left), compile_node(node.right)
            operation = BINARY[type(node.op)]
            return lambda read: operation(left(read), right(read))
        elif isinstance(node, ast.UnaryOp) and type(node.op) in UNARY:
            operand, operation = compile_node(node.operand), UNARY[type(node.op)]
            return lambda read: operation(operand(read))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and len(node.args) == 1 and not node.keywords):
            key, arg = node.func.id, node.args[0]
            if key in FUNCTIONS:
                operand = compile_node(arg)
                return lambda read: FUNCTIONS[key](operand(read))
            if key != "col" or not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                raise ValueError("Unsupported derive function")
            name = arg.value
        else:
            raise ValueError("Only arithmetic and approved numeric functions are supported in derive")
        if name not in columns:
            raise ValueError("Unknown derive column " + name)
        return lambda read: read(name)

    return compile_node(tree)


def derive(header, records, expressions, missing_codes=()):
    """Evaluate columns in declaration order without ever executing Python source."""
    if not expressions:
        return header, records
    if isinstance(expressions, dict):
        steps = expressions.items()
    elif isinstance(expressions, list) and all(isinstance(x, dict) and {"column", "expression"} <= x.keys()
                                               for x in expressions):
        steps = [(x["column"], x["expression"]) for x in expressions]
    else:
        raise ValueError("Use a derive object or ordered list of column and expression")
    columns, operations = list(header), []
    for name, expression in steps:
        if not isinstance(name, str) or not name.strip() or name in columns:
            raise ValueError("Derived columns must have unique, new names")
        operations.append((name, parse_formula(expression, columns)))
        columns.append(name)
    absent = {str(s).strip().casefold().replace("−", "-") for s in missing_codes}
    absent.discard("0")
    result = []
    for index, values in records:
        row = dict(values) if isinstance(values, dict) else dict(zip(header, values))

        def read(name):
            literal = str(row[name]).strip().replace("−", "-")
            if is_missing(literal) or literal.casefold() in absent:
                raise ValueError("Missing operand")
            numeric = float(literal)
            if not math.isfinite(numeric):
                raise ValueError("Nonfinite or sentinel operand")
            return numeric

        for name, run in operations:
            try:
                number = run(read)
                row[name] = str(number) if math.isfinite(number) else ""
            except (ValueError, ArithmeticError):
                row[name] = ""
        result.append((index, row if isinstance(values, dict) else [row[name] for name in columns]))
    return columns, result


MISSING = frozenset(("", "NA", "N/A", "ND", "NULL", "NONE", "NAN", "<LOD", "<LOQ",
                     ">ULOQ", "未检出", "-999"))
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")


def sentinel(value):
    literal = str(value).strip().replace("−", "-")
    if not literal.startswith("-") or not NUMBER.fullmatch(literal):
        return False
    try:
        return Decimal(literal) == -999
    except InvalidOperation:
        return False


def is_missing(value):
    return value is None or str(value).strip().upper() in MISSING or sentinel(value)


def numeric(value):
    literal = str(value).strip().replace("−", "-")
    if is_missing(value) or not NUMBER.fullmatch(literal):
        return None
    result = float(literal)
    return result if math.isfinite(result) else None


def matches(row, where):
    """A list is a conjunction. Coded strings retain leading zeroes."""
    if isinstance(where, list):
        return all(matches(row, clause) for clause in where)
    if not isinstance(where, dict) or not where:
        raise ValueError("Specify a nonempty filter condition")
    if "column" not in where:
        return all(matches(row, {"column": k, "op": "==", "value": v}) for k, v in where.items())
    key, op = where["column"], where.get("operator", where.get("op", "=="))
    if key not in row or key is None:
        raise ValueError("Unknown filter column " + str(key))
    cell, target = row[key], where.get("value")
    if op == "not_missing":
        return not is_missing(cell)
    if "value" not in where:
        raise ValueError("Filter requires a value")
    if op not in ("==", "!=", "in", "not_in", ">", ">=", "<", "<="):
        raise ValueError("Unsupported filter operator " + str(op))
    if is_missing(cell):
        return False

    def equal(value):
        if type(value) in (int, float):
            return numeric(cell) == value
        return str(cell) == str(value)

    if op in ("in", "not_in"):
        if not isinstance(target, list):
            raise ValueError("Membership requires a list")
        return any(map(equal, target)) == (op == "in")
    if op in ("==", "!="):
        return equal(target) == (op == "==")
    a, b = numeric(cell), numeric(target)
    if b is None:
        raise ValueError("Order comparisons require a finite numeric threshold")
    return a is not None and {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}[op](a, b)


def identify(records, spec):
    if spec["identity"] is not None:
        return records
    if spec.get("roster"):
        raise ValueError("A roster requires a business key")
    # None cannot collide with any real column header. Preserve the physical source record separately.
    return [(pos, {**row, None: "row:" + str(i)}) for i, (pos, row) in enumerate(records, 1)]


def distribution(rows, column):
    nums = [x for _, r in rows if (x := numeric(r[column])) is not None]
    return {"n": len(nums), "mean": statistics.fmean(nums) if nums else None,
            "variance": statistics.variance(nums) if len(nums) > 1 else None}


def percentile(data, q):
    if not data or not 0 <= q <= 1:
        raise ValueError("Quantiles need observations and fractions between zero and one")
    index = q * (len(data) - 1)
    i = math.floor(index)
    return data[i] + (index-i)*(data[math.ceil(index)]-data[i])


def bin_name(rule, column):
    return rule.get("output", rule.get("new_column", rule.get("as", rule.get("target", column + "_bin"))))


def clean(records, spec):
    """Apply declared changes to copies. The internal row key never participates in deduplication."""
    rows = identify(records, spec)
    ledger, rejected = [], []
    key = spec["identity"]
    headers = [c for c in rows[0][1] if c is not None] if rows else []
    for index, rule in enumerate(spec.get("cleaning_steps", []), 1):
        name = rule.get("action", rule.get("type", rule.get("step", rule.get("method", rule.get("op")))))
        prior = rows
        rows = [(i, dict(row)) for i, row in prior]
        changes, removed = [], []
        columns = rule.get("columns", [rule["column"]] if "column" in rule else [])
        if name == "deduplicate":
            columns = rule.get("subset") or list(headers)
        if name == "filter":
            condition = rule.get("where", rule.get("condition", rule))
            if condition is rule and "column" not in condition:
                raise ValueError("A filter needs a column or a where condition")
            clauses = condition if isinstance(condition, list) else [condition]
            columns = list(dict.fromkeys(c for clause in clauses for c in
                           ([clause["column"]] if "column" in clause else list(clause))))
        if not isinstance(columns, list) or not all(c in headers for c in columns):
            raise ValueError("Choose existing cleaning columns for step " + str(index))
        if name in ("impute", "winsorize", "bin") and not columns:
            raise ValueError("Name measurement columns to clean")
        if name in ("impute", "winsorize") and any(c in (key, spec.get("join_key")) for c in columns):
            raise ValueError("Identity or join keys cannot be imputed or winsorized")

        def update(pos, row, column, value):
            old = row.get(column)
            if old != value:
                changes.append({"record": pos, "column": column, "before": old, "after": value})
                row[column] = value

        if name in ("filter", "deduplicate"):
            if name == "deduplicate":
                keep = rule.get("keep", "first")
                if keep not in ("first", "last", "drop_all"):
                    raise ValueError("Invalid deduplication policy")
                groups = {}
                for pos, row in rows:
                    groups.setdefault(tuple(row[c] for c in columns), []).append(pos)
                selected = {v[-1 if keep == "last" else 0] for v in groups.values()
                            if keep != "drop_all" or len(v) == 1}
            for pos, row in rows:
                retain = pos in selected if name == "deduplicate" else matches(row, condition)
                if not retain:
                    removed.append(pos)
                    rejected.append({"side": "observation", "record": pos, "id": row[key],
                                     "reason": "cleaning_" + str(index) + "_" + name})
            drop = set(removed)
            rows = [(p, r) for p, r in rows if p not in drop]
        elif name in ("impute", "winsorize", "bin"):
            for c in columns:
                values = sorted(x for _, r in rows if (x := numeric(r[c])) is not None)
                if name == "impute":
                    strategy = rule.get("strategy", "median")
                    if strategy == "constant":
                        fill = rule.get("value", rule.get("constant", rule.get("fill_value")))
                        if is_missing(fill) or not isinstance(fill, (int, float, str)):
                            raise ValueError("Choose a nonmissing, scalar imputation constant")
                    elif strategy in ("median", "mean") and values:
                        fill = (statistics.median if strategy == "median" else statistics.fmean)(values)
                    else:
                        raise ValueError("No available observations or invalid imputation strategy")
                    flag = "imputed_" + c
                    if flag in headers:
                        raise ValueError("Cannot overwrite " + flag)
                    headers.append(flag)
                    for pos, row in rows:
                        row[flag] = "1" if is_missing(row[c]) else "0"
                        if row[flag] == "1":
                            update(pos, row, c, str(fill))
                elif name == "winsorize":
                    method = rule.get("strategy", rule.get("mode", rule.get("method", "quantile")))
                    if method.lower() == "iqr":
                        a, b = percentile(values, .25), percentile(values, .75)
                        width = float(rule.get("factor", rule.get("multiplier", 1.5)))
                        if not math.isfinite(width) or width < 0:
                            raise ValueError("Invalid IQR factor")
                        lo, hi = a-width*(b-a), b+width*(b-a)
                    elif method in ("quantile", "quantiles", "percentile", "winsorize"):
                        fractions = rule.get("quantiles", [rule.get("lower", rule.get("lower_q", .05)),
                                                           rule.get("upper", rule.get("upper_q", .95))])
                        lo, hi = (percentile(values, float(q)) for q in fractions)
                        if fractions[0] > fractions[1] or lo > hi:
                            raise ValueError("Reversed quantiles")
                    else:
                        raise ValueError("Choose quantile or IQR winsorization")
                    for pos, row in rows:
                        x = numeric(row[c])
                        if x is not None and not lo <= x <= hi:
                            update(pos, row, c, str(min(max(x, lo), hi)))
                else:
                    target = bin_name(rule, c)
                    cuts = rule.get("thresholds", rule.get("cuts", rule.get("bins", rule.get("breaks"))))
                    if not isinstance(cuts, list) or not cuts or not all(numeric(v) is not None for v in cuts):
                        raise ValueError("Give a nonempty, increasing list of bin thresholds")
                    cuts = list(map(float, cuts))
                    labels = list(map(str, rule.get("labels", range(len(cuts)+1))))
                    if (not isinstance(target, str) or not target.strip() or target in headers or
                            sorted(set(cuts)) != cuts or len(labels) != len(cuts)+1 or
                            len(set(labels)) != len(labels) or any(map(is_missing, labels))):
                        raise ValueError("Bins need new column, increasing cuts and distinct labels")
                    headers.append(target)
                    for pos, row in rows:
                        x = numeric(row[c])
                        update(pos, row, target, "" if x is None else labels[bisect.bisect_right(cuts, x)])
        else:
            raise ValueError("Unknown cleaning step " + str(name))
        modified = sorted({e["record"] for e in changes})
        entry = {"step": index, "name": name, "rule": rule, "before_n": len(prior), "after_n": len(rows),
                 "removed_records": removed, "modified_records": modified, "changes": changes,
                 "distributions": {c: {"before": distribution(prior, c), "after": distribution(rows, c)}
                                   for c in columns}}
        if name == "impute":
            entry.update(imputed_n=len(modified), imputed_cells=len(changes))
        ledger.append(entry)
    return rows, ledger, rejected


def funnel(rows, log):
    """Count each rejected source observation only once, in screening order."""
    remaining = {pos for pos, _ in rows}
    reasons = {}
    for entry in log:
        if entry["side"] in ("observation", "before", "pair"):
            reasons.setdefault(entry["reason"], set()).add(entry["record"])
    result = []
    for reason in sorted(reasons, key=lambda r: r not in ("unmatched", "ambiguous_roster")):
        removed = sorted(reasons[reason] & remaining)
        if removed:
            before = len(remaining)
            remaining.difference_update(removed)
            result.append({"name": reason, "before_n": before, "after_n": len(remaining),
                           "removed_records": removed})
    return result

def wide_layout(child, parent, spec):
    """Assign stable headers without overwriting business fields, including duplicate parent labels."""
    columns = list(child)
    for rule in spec.get("cleaning_steps", []):
        action = next((rule[k] for k in ("action", "type", "step", "method", "op") if k in rule), None)
        for column in rule.get("columns", [rule.get("column")]):
            if action == "impute":
                columns.append("imputed_" + column)
            elif action == "bin":
                columns.append(bin_name(rule, column))
    extra = {}
    key = spec.get("join_key", spec["identity"])
    for col in parent:
        if col == key:
            continue
        alias = col
        while alias in columns:
            alias = "parent_" + alias
        columns.append(alias)
        extra[alias] = col
    source = None
    if spec["identity"] is None or (key == spec["identity"] and spec.get("cardinality") in ("1:m", "m:1")):
        source = "source_record"
        while source in columns:
            source = "_" + source
        columns.append(source)
    return columns, extra, source
