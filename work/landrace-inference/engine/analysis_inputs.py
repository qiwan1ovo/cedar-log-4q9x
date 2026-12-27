import sys
sys.dont_write_bytecode = True

import ast
import hashlib
import math
import operator
import re
import sqlite3
from contextlib import closing
from pathlib import Path


SQL_FUNCTIONS = set(("abs avg cast ceil ceiling coalesce count date datetime dense_rank exp first_value floor "
                     "group_concat ifnull iif instr julianday lag last_value lead length log log10 lower ltrim "
                     "max min mod nullif pow power printf rank replace round row_number rtrim sign sqrt strftime "
                     "substr substring sum time total trim typeof unicode unixepoch upper").split())


def checked_receipt(work, public, delivery):
    """Recover audit details excluded by a closed publication contract only after a digest match."""
    checkpoint = delivery.safe_root(work / "delivery_record.json")
    if not checkpoint.is_file():
        return public
    sealed = delivery.read_object(checkpoint)
    if hashlib.sha256(delivery.packed_json(public)).hexdigest() != sealed.get("digest"):
        raise ValueError("Result fields changed since the last reviewed publication")
    return sealed["native"]


def select_rows(path, sql):
    """One bounded query over ordinary tables in a closed local snapshot."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Choose a regular SQLite source file")
    if not isinstance(sql, str) or len(sql) > 16384:
        raise ValueError("Use one short read-only query")
    metadata = re.fullmatch(
        r'''\s*PRAGMA\s+(?:(?:main)\.)?(?:(table_info|table_xinfo|foreign_key_list|index_list)'''
        r'''\s*\(\s*("[^"]+"|'[^']+'|[\w]+)\s*\)|(database_list|table_list|query_only))\s*;?\s*''',
        sql, re.I)
    if not metadata and not re.match(r"^\s*(select|with)\b", sql, re.I):
        raise ValueError("SQL must be SELECT, WITH or an approved metadata PRAGMA")
    for suffix in ("-wal", "-journal"):
        side = path.with_name(path.name + suffix)
        if side.is_symlink() or side.exists() and (suffix == "-wal" or side.stat().st_size):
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
            views = {name for name, ddl in db.execute("SELECT name, sql FROM sqlite_master WHERE type='view'")
                     if not name.lower().startswith("sqlite_") and ddl
                     and not re.search(r"\bsqlite_(?:master|schema|temp_master|temp_schema)\b", ddl, re.I)}
            readable = tables | views

            def access(action, first, second, database, origin):
                if action == sqlite3.SQLITE_PRAGMA and metadata:
                    op = (metadata[1] or metadata[3]).lower()
                    if ((first or "").lower() == op and database in ("main", None) and
                            (second is None if metadata[3] else second in readable)):
                        return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_SELECT:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_READ and database in ("main", None) and first in readable:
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


def for_projection(expressions, dependencies, header):
    """Retain applicable derivations in declaration order for one source projection."""
    fields = set(header)
    if isinstance(expressions, list):
        return [step for step in expressions if dependencies[step["column"]] <= fields]
    return {key: value for key, value in (expressions or {}).items() if dependencies[key] <= fields}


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
    absent.update(("", "nd", "na", "n/a", "#n/a", "null", "<lod", ">uloq", "-999", "nan", "?", "missing", "."))
    absent.discard("0")
    result = []
    for index, values in records:
        row = dict(values) if isinstance(values, dict) else dict(zip(header, values))

        def read(name):
            literal = str(row[name]).strip().replace("−", "-")
            if literal.casefold() in absent:
                raise ValueError("Missing operand")
            numeric = float(literal)
            if not math.isfinite(numeric) or numeric == -999:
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


WHERE_OPS = {
    "==": "==", "eq": "==", "=": "==",
    "!=": "!=", "ne": "!=",
    ">": ">", "gt": ">",
    ">=": ">=", "ge": ">=",
    "<": "<", "lt": "<",
    "<=": "<=", "le": "<=",
    "in": "in", "not_in": "not_in",
}


def parse_where(where):
    """Normalize declarative per-question row filters without executing arbitrary code."""
    if where is None or where == {} or where == []:
        return []
    rules = []
    if isinstance(where, dict):
        for column, value in where.items():
            if not isinstance(column, str) or not column.strip():
                raise ValueError("Filter column name must be a nonempty string")
            if isinstance(value, (list, tuple)):
                if not value:
                    raise ValueError("Filter list cannot be empty for " + column)
                rules.append({"column": column, "op": "in", "value": list(value)})
            else:
                rules.append({"column": column, "op": "==", "value": value})
        return rules
    if not isinstance(where, list):
        raise ValueError("Use a mapping or list of {column, op, value} objects for where")
    for entry in where:
        if not isinstance(entry, dict) or not {"column", "op", "value"} <= entry.keys():
            raise ValueError("Each where filter requires column, op and value")
        column = entry["column"]
        if not isinstance(column, str) or not column.strip():
            raise ValueError("Filter column name must be a nonempty string")
        op = WHERE_OPS.get(str(entry["op"]).strip().lower())
        if not op:
            raise ValueError("Unsupported where operator: " + str(entry["op"]))
        value = entry["value"]
        if op in ("in", "not_in"):
            if not isinstance(value, (list, tuple)) or not value:
                raise ValueError(f"Operator {op} requires a nonempty list for {column}")
            value = list(value)
        rules.append({"column": column, "op": op, "value": value})
    return rules


def describe_where(rules):
    parts = []
    for rule in rules or ():
        val = rule["value"]
        rendered = "[" + ", ".join(map(str, val)) + "]" if isinstance(val, list) else str(val)
        parts.append(f"{rule['column']} {rule['op']} {rendered}")
    return " AND ".join(parts)


def apply_where(rows, rules, roles):
    """Apply validated declarative filters to cleaned [(index, row_dict), ...] records."""
    if not rules:
        return rows, 0
    compiled = []
    for rule in rules:
        col, op, val = rule["column"], rule["op"], rule["value"]
        if col not in roles:
            raise ValueError("Unknown where filter column: " + col)
        is_num = roles[col] == "numeric"
        if is_num:
            def to_num(item):
                if isinstance(item, bool):
                    raise ValueError("Numeric where filter cannot use boolean values for " + col)
                try:
                    num = float(item)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Non-numeric where filter value for {col}: {item}") from exc
                if not math.isfinite(num):
                    raise ValueError("Nonfinite where filter value for " + col)
                return num
            target = [to_num(v) for v in val] if isinstance(val, list) else to_num(val)
        else:
            if op in (">", ">=", "<", "<="):
                raise ValueError(f"Ordering operator {op} requires a numeric column: {col}")
            target = [str(v).strip() for v in val] if isinstance(val, list) else str(val).strip()
        compiled.append((col, op, target, is_num))

    def matches(row):
        for col, op, target, is_num in compiled:
            actual = row.get(col)
            if actual is None:
                return False
            if is_num:
                if op == "==":
                    if not math.isclose(actual, target, rel_tol=1e-12, abs_tol=1e-12):
                        return False
                elif op == "!=":
                    if math.isclose(actual, target, rel_tol=1e-12, abs_tol=1e-12):
                        return False
                elif op == ">":
                    if not (actual > target):
                        return False
                elif op == ">=":
                    if not (actual >= target):
                        return False
                elif op == "<":
                    if not (actual < target):
                        return False
                elif op == "<=":
                    if not (actual <= target):
                        return False
                elif op == "in":
                    if not any(math.isclose(actual, item, rel_tol=1e-12, abs_tol=1e-12) for item in target):
                        return False
                elif op == "not_in":
                    if any(math.isclose(actual, item, rel_tol=1e-12, abs_tol=1e-12) for item in target):
                        return False
            else:
                text = str(actual).strip()
                if op == "==" and text != target:
                    return False
                elif op == "!=" and text == target:
                    return False
                elif op == "in" and text not in target:
                    return False
                elif op == "not_in" and text in target:
                    return False
        return True

    kept = [(i, row) for i, row in rows if matches(row)]
    return kept, len(rows) - len(kept)
