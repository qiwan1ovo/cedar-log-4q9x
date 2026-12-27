import sys
sys.dont_write_bytecode = True

import codecs
import csv
import hashlib
import io
import json
import math
import re
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace


_GB_PAIR = re.compile(rb"[\xa1-\xfe][\xa1-\xfe]")
_WESTERN_BYTE = re.compile(rb"(?<![\x80-\xff])(?:\xb0[CFK]|\xb5(?:mol|[gLmMWsS])|\xb1(?:\s|\d)|\xd7\s*10|[\x91-\x97\x85])")
_ISOLATED_HIGH = re.compile(rb"(?<![\x80-\xff])[\x80-\xff](?![\x80-\xff])")


def legacy_codec_order(data):
    """Distinguish single-byte Windows-1252 scientific text from multi-byte GB18030."""
    gb_pairs = len(_GB_PAIR.findall(data))
    western = len(_WESTERN_BYTE.findall(data))
    isolated = len(_ISOLATED_HIGH.findall(data))
    if (gb_pairs == 0 and (western or isolated)) or (western + isolated > gb_pairs):
        return ("cp1252", "latin-1", "gb18030")
    return ("gb18030", "cp1252", "latin-1")


def decode(data):
    """Read BOM-tagged Unicode first. Never silently replace unrecognized bytes."""
    for prefix, encoding in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                             (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
                             (codecs.BOM_UTF8, "utf-8-sig")):
        if data.startswith(prefix):
            return data.decode(encoding)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        for codec in legacy_codec_order(data):
            try:
                return data.decode(codec)
            except UnicodeDecodeError:
                continue
        raise


def read_text(path):
    return decode(path.read_bytes())


def atomic_write(path, data):
    """Replace a fully written file on the same volume. Remove the staging file on failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            part = Path(stream.name)
            stream.write(data)
        part.replace(path)
    finally:
        if part is not None:
            part.unlink(missing_ok=True)


FILE_GROUPS = {"required_files", "expected_files", "files", "artifacts", "required_artifacts",
               "required_figures", "deliverables", "required_outputs", "output_files"}
RESULT_GROUPS = ("result", "result.json", "result_json", "result_schema")
PATH_TYPES = {"path", "file", "filename", "artifact", "file_path", "csv", "md", "markdown", "tsv",
              "image", "png", "svg", "pptx", "pdf"}
PRODUCTS = {key: product for product, names in {
    "cleaned.csv": "cleaned_csv clean_csv cleaned_table cleaned data_csv cleaned_file",
    "summary.csv": "summary_csv",
    "report.md": "report report_md",
    "summary.json": "summary summary_json",
    "row_lineage.csv": "row_lineage row_lineage_csv",
    "cell_audit.csv": "cell_audit cell_audit_csv ledger_csv",
    "cell_lineage.csv": "cell_lineage cell_lineage_csv",
    "duplicates.csv": "duplicates duplicates_csv",
    "duplicates.json": "duplicates_json",
    "conflicts.csv": "conflicts conflicts_csv",
    "missing.csv": "missing missing_csv",
    "invalid_numeric.csv": "invalid_numeric invalid_numeric_csv",
    "outliers.csv": "outliers outliers_csv",
    "skipped_rows.csv": "skipped_rows skipped_rows_csv",
    "quarantine.json": "quarantine quarantine_json",
}.items() for key in names.split()}


def requirements(rules, figures=None, mandatory_only=False):
    """Resolve field lists, JSON schema blocks, path descriptors and named file maps."""
    fields, files = set(), set()
    field_keys = {"fields", "required", "properties", "required_fields", "required_keys", "result_fields",
                  "result_keys", "required_result_keys", "required_result_fields", "top_level_keys",
                  "required_top_level_fields"}

    def add_files(value):
        if isinstance(value, str):
            name = value.removeprefix("/app/output/")
            files.add(name)
        elif isinstance(value, list):
            for part in value:
                add_files(part)
        elif isinstance(value, dict):
            if isinstance(value.get("required"), (list, dict)):
                add_files(value["required"])
                for key, item in value.items():
                    if key not in ("required", "optional"):
                        add_files({key: item})
                return
            if value.get("required") is False or value.get("optional") is True:
                return
            for key in ("path", "filename", "file", "value", "name"):
                if isinstance(value.get(key), str):
                    add_files(value[key])
                    return
            for key, entry in value.items():
                if isinstance(entry, dict) and (entry.get("required") is False or entry.get("optional") is True):
                    continue
                if isinstance(entry, dict) and any(k in entry for k in ("path", "filename", "file", "name", "value")):
                    add_files(entry)
                elif isinstance(entry, str) and "." not in key and re.search(r"\.\w{1,10}$", entry):
                    add_files(entry)
                elif entry is not False:
                    add_files(key)
        elif value is not None:
            raise ValueError("Malformed required file declaration")

    def add_fields(value):
        if isinstance(value, str):
            fields.add(value)
        elif isinstance(value, list):
            for entry in value:
                if isinstance(entry, dict):
                    if mandatory_only and entry.get("required") is False:
                        continue
                    entry = entry.get("key", entry.get("name", entry))
                add_fields(entry)
        elif isinstance(value, dict):
            fields.update(k for k, v in value.items()
                          if not (mandatory_only and isinstance(v, dict) and v.get("required") is False))
        elif value is not None:
            raise ValueError("Malformed result field declaration")

    def visit(obj):
        if not isinstance(obj, dict):
            add_fields(obj)
            return
        for key, value in obj.items():
            if key in ("allowed_files", "$defs", "definitions", "$id", "examples", "additionalProperties", "minProperties", "maxProperties", "patternProperties", "dependentRequired", "allOf", "oneOf", "anyOf", "not"):
                continue
            if ("properties" in obj or obj.get("type") == "object") and key in {
                    "if", "then", "else", "dependentSchemas", "propertyNames", "unevaluatedProperties",
                    "$ref", "$comment", "default", "readOnly", "writeOnly", "deprecated"}:
                continue
            if key in FILE_GROUPS:
                add_files(value)
            elif key in field_keys:
                if key == "properties" and mandatory_only:
                    continue
                add_fields(value)
            elif key in RESULT_GROUPS:
                visit(value)
            elif key not in {"$schema", "type", "title", "description", "additionalProperties"} or (
                    "properties" not in obj and obj.get("type") != "object"):
                if not (mandatory_only and isinstance(value, dict) and value.get("required") is False):
                    fields.add(key)
    visit(rules)
    add_files(figures)
    declared = descriptors(rules)
    fields.update(key for key, rule in declared.items() if rule.get("required") is True)
    paths = {k: binding_path(v) for k, v in declared.items() if file_descriptor(k, v) and binding_path(v)}
    if paths:
        mandatory = fields if mandatory_only else requirements(rules, mandatory_only=True)[0]
        files.update(contract_name(name) for key, name in paths.items() if key in mandatory)
    return fields, files


def protect(responses):
    if SYSTEM_FIELDS.intersection(responses):
        raise ValueError("Status, provenance and scientific evidence are calculated by the engine")


def present(root, name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or any(c in name for c in "\\:\0"):
        return False
    try:
        target = root
        for part in path.parts:
            target = target / part
            if target.is_symlink():
                return False
        return target.resolve().is_relative_to(root.resolve()) and target.is_file() and target.stat().st_size > 0
    except (OSError, ValueError, RuntimeError):
        return False


class Receipt:
    """Keep file presence separate from scientific verification and completion."""
    def __init__(self, path, result, required, writer, rules=None):
        self.path, self.result, self.writer = path, result, writer
        self.publish_root = path.parent
        self.rules = rules
        self.required = set(required)
        self.optional = requirements(rules)[0] - requirements(rules, mandatory_only=True)[0]
        if _CONTEXT is not None:
            self.optional.update(requirements(rules)[0])
        self.unavailable = set()
        self.problem_key = "problems" if isinstance(result.get("problems"), list) else "issues"
        if "warnings" in result and result["warnings"] is None:
            result["warnings"] = []
        if self.problem_key == "problems" and "issues" in result:
            result["issues"] = result["problems"]
        self.sources = {}
        self.expected = set()
        self.note = "Source inspection and verification pending."
        self.custom_note = ""
        self.refresh()

    def refresh(self):
        data = self.result
        names = self.required | self.expected | self.unavailable
        missing = sorted(name for name in names if name in self.unavailable or not present(self.publish_root, name))
        data.update(all_present=bool(names) and not missing, missing_files=missing,
                    provenance={"source_sha256": self.sources})
        issues = data[self.problem_key]
        if self.problem_key == "problems" and "issues" in data:
            data["issues"] = issues
        notes = list(issues)
        prior = data.get("uncertainty")
        if prior and prior != self.note:
            self.custom_note = str(prior).removeprefix(self.note + " ")
        if self.custom_note:
            notes.insert(0, self.custom_note)
        self.note = " ".join(dict.fromkeys(map(str, notes))) or (
            "Only the specified checks are covered. Source claims were not independently established."
            if self.expected else "Source inspection and verification pending.")
        data["uncertainty"] = self.note

    def save(self, final=False):
        self.refresh()
        if final and not self.result["all_present"]:
            self.result["status"] = "partial"
            issues = self.result[self.problem_key]
            if not issues:
                issues.append("Missing or empty output: " + ", ".join(self.result["missing_files"]))
                self.refresh()
        if _CONTEXT is not None:
            public = write_receipt(self.path, self.result, self.expected | self.required)
            if "result.json" in self.result["missing_files"] and self.path.is_file():
                self.refresh()
                public = write_receipt(self.path, self.result, self.expected | self.required)
            return int(final and (not public["contract_valid"] or not self.result["all_present"]))
        self.writer(self.path, self.result)
        if "result.json" in self.result["missing_files"] and self.path.is_file():
            self.refresh()
            self.writer(self.path, self.result)
        return int(final and not self.result["all_present"])


class LocalValidator:
    """Validate the vocabulary used in the bundled schemas when jsonschema is absent."""
    def __init__(self, schema):
        self.schema = schema

    def iter_errors(self, value):
        try:
            self.check(value, self.schema, "$")
        except ValueError as exc:
            yield SimpleNamespace(json_path="$", message=str(exc))

    def check(self, value, rule, path):
        def need(ok, message):
            if not ok:
                raise ValueError(path + " " + message)

        def matches(branch):
            try:
                self.check(value, branch, path)
                return True
            except ValueError:
                return False

        if isinstance(rule, bool):
            need(rule, "is not allowed")
            return
        if "$ref" in rule:
            target = self.schema
            for part in rule["$ref"].split("/")[1:]:
                target = target[part]
            self.check(value, target, path)
        numeric = type(value) in (int, float)
        kinds = {"null": value is None, "array": isinstance(value, list), "object": isinstance(value, dict),
                 "boolean": type(value) is bool, "string": isinstance(value, str), "number": numeric,
                 "integer": numeric and (type(value) is int or value.is_integer())}
        if "type" in rule:
            types = rule["type"]
            need(any(kinds[k] for k in ([types] if isinstance(types, str) else types)), "expected " + str(types))
        for key in ("const", "enum"):
            if key in rule:
                options = [rule[key]] if key == "const" else rule[key]
                need(any(value == v and (type(value) is bool) == (type(v) is bool) for v in options),
                     "unexpected value")
        if numeric:
            need(type(value) is int or math.isfinite(value), "non-finite number")
            need(rule.get("minimum", value) <= value <= rule.get("maximum", value), "outside bounds")
            need("exclusiveMinimum" not in rule or value > rule["exclusiveMinimum"], "below exclusive bound")
        if isinstance(value, str):
            need(rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", len(value)), "invalid length")
            need("pattern" not in rule or re.search(rule["pattern"], value), "invalid string format")
        if isinstance(value, list):
            need(rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", len(value)), "invalid item count")
            for i, item in enumerate(value):
                if rule.get("uniqueItems"):
                    need(item not in value[:i], "duplicate item")
                self.check(item, rule.get("items", True), f"{path}[{i}]")
        if isinstance(value, dict):
            need(len(value) >= rule.get("minProperties", 0), "too few fields")
            required = set(rule.get("required", []))
            for key, others in rule.get("dependentRequired", {}).items():
                if key in value:
                    required.update(others)
            need(required <= value.keys(), "missing " + ", ".join(sorted(required - value.keys())))
            for key, item in value.items():
                self.check(key, rule.get("propertyNames", True), path)
                sub = rule.get("properties", {}).get(key, rule.get("additionalProperties", True))
                self.check(item, sub, path + "." + key)
        for branch in rule.get("allOf", []):
            self.check(value, branch, path)
        if "anyOf" in rule:
            need(any(map(matches, rule["anyOf"])), "no allowed variant")
        if "oneOf" in rule:
            need(sum(map(matches, rule["oneOf"])) == 1, "expected one variant")
        if "if" in rule:
            self.check(value, rule.get("then" if matches(rule["if"]) else "else", True), path)


def allowed_files(case):
    contract = case.get("output_contract") or {}
    allowed = contract.get("allowed_files", case.get("allowed_files")) if isinstance(contract, dict) else case.get("allowed_files")
    if allowed is None or allowed == []:
        return None
    if not isinstance(allowed, list) or not all(isinstance(x, str) and x.strip() for x in allowed):
        raise ValueError("allowed_files must be a list of relative filenames")
    return requirements({"files": allowed})[1]


def replay(entry, spec_name, spec_bytes, inputs, review=None, extra_artifacts=None):
    # Package the exact approved bytes, not paths to the operator's working directory.
    import base64
    settings = {spec_name: base64.b64encode(spec_bytes).decode("ascii")}
    settings.update({k: base64.b64encode(value).decode("ascii") for k, value in (review or {}).items()})
    extras = {k: base64.b64encode(value).decode("ascii") for k, value in sorted((extra_artifacts or {}).items())}
    source = '''import sys
sys.dont_write_bytecode = True

import argparse
import base64
import hashlib
import subprocess
from pathlib import Path

p = argparse.ArgumentParser(description="Rebuild in fresh work and publish directories")
p.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill") if Path("/skills/weekly-skill/engine").is_dir() else Path("."))
p.add_argument("--source", "--input", type=Path, default=Path("/input"))
p.add_argument("--scratch", "--work", type=Path, required=True)
p.add_argument("--publish", "--output", type=Path, required=True)
a = p.parse_args()
for directory in (a.scratch, a.publish):
    if directory.exists() and any(directory.iterdir()):
        p.error("Use empty destination directories")
expected = INPUT_MAP
actual = {f.relative_to(a.source).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
          for f in a.source.rglob("*") if f.is_file()}
if actual != expected:
    p.error("Input files changed")
extra_args = []
for name, data in EXTRA_BYTES.items():
    target = a.scratch / "_registered" / name
    if not target.resolve().is_relative_to(a.scratch.resolve()):
        p.error("Unsafe extra artifact path")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(base64.b64decode(data))
    extra_args.extend(["--register-artifacts", f"{name}={target}"])
for phase in ("init", "build", "verify"):
    if phase == "build":
        for name, data in SAVED_BYTES.items():
            path = a.scratch / name
            if not path.resolve().is_relative_to(a.scratch.resolve()):
                p.error("Unsafe replay path")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(data))
    cmd = [sys.executable, "-B", a.kit_home / "engine" / ENTRY_NAME, phase,
           "--source", a.source, "--scratch", a.scratch, "--publish", a.publish]
    if phase in ("build", "verify") and extra_args:
        cmd.extend(extra_args)
    subprocess.run(cmd, check=True)
'''
    return (source.replace("ENTRY_NAME", repr(entry)).replace("SAVED_BYTES", repr(settings))
            .replace("EXTRA_BYTES", repr(extras))
            .replace("INPUT_MAP", repr(dict(sorted(inputs.items()))))).encode("utf-8")

_CONTEXT = None
SYSTEM_FIELDS = {"status", "case_id", "contract_valid", "output_contract_check", "warnings", "issues",
                 "problems", "missing_files", "all_present", "sources", "artifacts", "change_record",
                 "provenance", "exports", "proofs", "analyses", "accounting", "pieces", "plots",
                 "visual_verified", "checkpoint_sha256", "estimates", "raw_audit"}
TOOLS = {
    "furrow_cells": ("clean_spec.json", "ledger", "Field sample identifiers, units, censored values and batch keys"),
}


def packed_json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf8")


def read_object(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON key in " + path.name)
        return obj
    obj = json.loads(read_text(path), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object in " + path.name)
    packed_json(obj)
    return obj


def safe_root(path):
    path = Path(path)
    if ".." in path.parts:
        raise ValueError("Parent traversal is not allowed")
    path = path.absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("Linked paths are not permitted: " + str(part))
    return path.resolve()


def contract_name(name):
    if not isinstance(name, str):
        raise ValueError("A delivery path must be a string")
    name = name.removeprefix("/app/output/")
    if (not name or any(c in name for c in "\\:\0") or
            any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in name.split("/"))):
        raise ValueError("Unsafe delivery path: " + name)
    return name


def file_map(root, skip=()):
    entries = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Linked material in " + str(root))
        key = path.relative_to(root).as_posix()
        if path.is_file() and key not in skip:
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024*1024), b""):
                    digest.update(chunk)
            entries[key] = digest.hexdigest()
    return entries


def permitted(case):
    rules = case.get("output_contract")
    options = [obj["allowed_files"] for obj in (case, rules) if isinstance(obj, dict)
               and obj.get("allowed_files") is not None and obj.get("allowed_files") != []]
    if not options:
        return None
    if not all(isinstance(items, list) for items in options):
        raise ValueError("allowed_files must be a list")
    return set.intersection(*({contract_name(n) for n in items} for items in options))


def binding_path(rule):
    """Prefer an exact schema constraint over a suggested filename."""
    for name in ("const", "value", "path", "filename", "file", "default"):
        value = rule.get(name)
        if isinstance(value, str) and value.strip():
            return value
    choices = rule.get("enum")
    if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], str):
        return choices[0]
    return None


def descriptors(rules):
    fields = {}

    def collect(key, value):
        if isinstance(value, dict):
            fields[key] = value
        elif key in PRODUCTS and isinstance(value, str) and value in PATH_TYPES | {"string", "json"}:
            fields[key] = {"type": value}
        elif isinstance(value, str) and (key in PRODUCTS or re.search(r"\.(?:csv|tsv|json|md|txt)$", value, re.I)):
            fields[key] = {"type": "path", "value": value}

    for obj in result_schemas(rules):
        for name in ("fields", "required_fields", "properties"):
            group = obj.get(name)
            if isinstance(group, dict):
                for key, value in group.items():
                    collect(key, value)
            elif isinstance(group, list):
                for item in group:
                    if isinstance(item, dict) and ("key" in item or "name" in item):
                        collect(item.get("key", item.get("name")), item)
        for name, rule in obj.items():
            if name in RESULT_GROUPS or name in FILE_GROUPS or name in {
                    "allowed_files", "properties", "fields", "required_fields", "$defs", "definitions",
                    "$schema", "$id", "type", "title", "description", "required", "additionalProperties"}:
                continue
            if name in PRODUCTS or isinstance(rule, str) or isinstance(rule, dict) and any(
                    k in rule for k in ("type", "required", "value", "enum", "path", "filename", "const")):
                collect(name, rule)
    return fields


def file_descriptor(key, rule):
    kind = rule.get("type")
    if kind in ("object", "array", "integer", "number", "boolean"):
        return False
    if key in PRODUCTS or isinstance(kind, str) and kind in PATH_TYPES:
        return True
    name = binding_path(rule)
    return bool(name and (kind == "json" or key.endswith(("_file", "_path")) or
                           re.search(r"\.(csv|tsv|md|json|txt)$", name, re.I)))


def named_files(node):
    """Walk file maps separately. Their aliases need not be result fields."""
    if isinstance(node, list):
        for item in node:
            yield from named_files(item)
    elif isinstance(node, dict) and node.get("required") is not False and node.get("optional") is not True:
        role = node.get("key", node.get("name"))
        if isinstance(role, str) and role in PRODUCTS and binding_path(node):
            yield role, binding_path(node)
        for key, item in node.items():
            if key == "required":
                yield from named_files(item)
            if key not in PRODUCTS:
                continue
            if isinstance(item, str):
                yield key, item
            elif isinstance(item, dict) and item.get("required") is not False and not item.get("optional"):
                name = binding_path(item) or item.get("name")
                if name:
                    yield key, name


def product_for_path(path):
    """Recognize conventional filenames even inside a requested subdirectory."""
    name = PurePosixPath(path)
    suffix = name.suffix.lower()
    stem = name.stem.lower()
    if suffix not in (".csv", ".tsv", ".md", ".txt", ".json"):
        return None
    return PRODUCTS.get(stem + "_" + suffix[1:]) or PRODUCTS.get(stem)


def requested_names(fields, rules, targets, named):
    """Infer an unlabeled filename only if its format has just one unresolved role and path."""
    unresolved = {}
    requested = {contract_name(value): PRODUCTS[key] for key, value in named.items()}
    for key in sorted(fields.intersection(PRODUCTS)):
        rule = rules.get(key, {})
        if not file_descriptor(key, rule):
            continue
        name = binding_path(rule)
        product = PRODUCTS[key]
        if name:
            requested[contract_name(name)] = product
        else:
            unresolved.setdefault(PurePosixPath(product).suffix, set()).add(product)
    for path in sorted(targets - requested.keys()):
        product = product_for_path(path)
        if product:
            requested[path] = product
    for suffix, products in unresolved.items():
        candidates = products - set(requested.values())
        unused = {path for path in targets - requested.keys() if path.lower().endswith(suffix)}
        if len(candidates) == len(unused) == 1:
            requested[unused.pop()] = candidates.pop()
    return requested


def bind_products(case, spec, products, stats):
    """Bind only evidence produced in this build. Existing files cannot fill a missing role."""
    contract = case.get("output_contract", {})
    extra = {k: case[k] for k in ("required_files", "required_fields") if k in case}
    rules = {**descriptors(extra), **descriptors(contract)}
    fields, paths, required = set(), set(), set()
    named = {}
    for block in (extra, contract):
        keys, files = requirements(block)
        fields.update(keys)
        paths.update(files)
        required.update(requirements(block, mandatory_only=True)[0])
        for obj in result_schemas(block):
            for group in sorted(FILE_GROUPS.intersection(obj)):
                for key, name in named_files(obj[group]):
                    named[key] = name
    allowed = permitted(case)
    defaults = {"cleaned.csv": spec.get("table_name", "cleaned.csv"),
                "cell_lineage.csv": spec.get("lineage_name", "cell_lineage.csv")}
    targets = (paths | (allowed or set())) - {"result.json"}
    requests = requested_names(fields, rules, targets, named)
    occupied = {name.casefold(): name for name in products}
    occupied["result.json"] = "result.json"
    origins = {}
    bound = {}

    def provide(product, target):
        name = contract_name(target)
        if origins.setdefault(name, product) != product:
            raise ValueError("Different deliverables requested at " + name)
        source = defaults.get(product, product)
        if product == "summary.json" and name.lower().endswith(".csv"):
            source = "summary.csv"
        if source == "summary.csv" and source not in products:
            buf = io.StringIO(newline="")
            columns = ("input_rows", "retained", "duplicates", "quarantined", "source_cells")
            writer = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
            writer.writeheader()
            writer.writerow(stats)
            products[source] = buf.getvalue().encode("utf8")
            occupied[source] = source
        source = {"duplicates.json": "duplicates.csv", "quarantine.json": "conflicts.csv"}.get(source, source)
        content = products[source]
        suffix = PurePosixPath(name).suffix.lower()
        if source.endswith(".csv") and suffix in (".json", ".tsv"):
            stream = io.StringIO(content.decode("utf8"), newline="")
            if suffix == ".json":
                content = packed_json(list(csv.DictReader(stream)))
            else:
                buf = io.StringIO(newline="")
                csv.writer(buf, delimiter="\t", lineterminator="\n").writerows(csv.reader(stream))
                content = buf.getvalue().encode("utf8")
        elif suffix and suffix != PurePosixPath(source).suffix.lower() and not (
                source.endswith(".md") and suffix == ".txt"):
            raise ValueError("Incompatible delivery format for " + name)
        prior = occupied.get(name.casefold())
        if prior is not None and (prior != name or products.get(name) != content):
            raise ValueError("Delivery path collision: " + name)
        products[name] = content
        occupied[name.casefold()] = name

    for key, name in named.items():
        provide(PRODUCTS[key], name)
    for key in sorted(fields.intersection(PRODUCTS)):
        product = PRODUCTS[key]
        rule = rules.get(key, {})
        if not file_descriptor(key, rule):
            if product == "summary.json" and rule.get("type") == "object":
                bound[key] = stats
            elif rule.get("type") == "array":
                source = {"duplicates.json": "duplicates.csv", "quarantine.json": "conflicts.csv"}.get(product, product)
                content = products.get(defaults.get(source, source))
                if content is not None and source.endswith(".csv"):
                    bound[key] = list(csv.DictReader(io.StringIO(content.decode("utf8"), newline="")))
            elif key == "duplicates" and rule.get("type") in ("integer", "number"):
                bound[key] = stats["duplicates"]
            continue
        name = binding_path(rule) or named.get(key)
        if not name:
            default = defaults.get(product, product)
            choices = sorted(path for path, role in requests.items() if role == product)
            name = choices[0] if len(choices) == 1 and default not in targets else default
        if allowed is not None and contract_name(name) not in allowed and key not in required:
            continue
        provide(product, name)
        bound[key] = name
    for path in sorted(paths - products.keys() - {"result.json"}):
        product = requests.get(path)
        if product:
            provide(product, path)
    return bound


def local_references(node):
    if isinstance(node, list):
        return all(map(local_references, node))
    if not isinstance(node, dict):
        return True
    return all((not key.endswith("Ref") and key != "$ref" or isinstance(v, str) and v.startswith("#/"))
               and local_references(v) for key, v in node.items())


def matches_rule(value, rule):
    if value is None or isinstance(value, str) and not value.strip():
        return False
    kind = rule.get("type")
    if isinstance(kind, str) and (kind in PATH_TYPES or kind == "text"):
        kind = "string"
    if kind == "json":
        kind = "string" if isinstance(value, str) and value.endswith(".json") else "object"
    if kind is not None and not isinstance(kind, (str, list)):
        return False
    if isinstance(kind, str) and kind not in {"string", "integer", "number", "array", "object", "boolean", "null"}:
        return False
    spec = dict(rule)
    if kind:
        spec["type"] = kind
    if isinstance(spec.get("required"), bool):
        spec.pop("required")
    if not local_references(spec):
        return False
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        try:
            LocalValidator(spec).check(value, spec, "$")
            return not any(k in spec for k in ("oneOf", "allOf", "anyOf", "not", "if"))
        except (KeyError, ValueError, TypeError):
            return False
    try:
        return Draft202012Validator(spec).is_valid(value)
    except Exception:
        return False


def result_schemas(rules):
    """Walk only receipt wrappers, never schemas for nested answer objects."""
    if isinstance(rules, dict):
        yield rules
        for name in RESULT_GROUPS:
            yield from result_schemas(rules.get(name))


def receipt_view(data, rules):
    """A closed public schema does not discard the private scientific audit."""
    view = data
    for schema in result_schemas(rules):
        if schema.get("additionalProperties") is not False:
            continue
        names = set(schema.get("properties", {}))
        patterns = [re.compile(pattern) for pattern in schema.get("patternProperties", {})]
        if "properties" not in schema and "type" not in schema and not patterns:
            # Descriptor-style contracts can close their declared field list too.
            names.update(requirements(schema)[0])
        view = {k: v for k, v in view.items() if v is not None and
                (k in names or any(pattern.search(k) for pattern in patterns))}
    return view


def apply_contract(native, context, expected=None):
    case, out = context["case"], context["publish"]
    rules = case.get("output_contract", {})
    data = dict(native)
    required, files = requirements(rules, mandatory_only=True)
    extra = {key: case[key] for key in ("required_files", "required_fields") if key in case}
    extra_keys, extra_paths = requirements(extra, mandatory_only=True)
    required.update(extra_keys)
    files.update(contract_name(name) for name in extra_paths)
    fields = {**descriptors(extra), **descriptors(rules)}
    allow = context["allowed"]
    for key in required.intersection(PRODUCTS):
        fields.setdefault(key, {})
    for key, rule in fields.items():
        if key in SYSTEM_FIELDS or data.get(key) is not None:
            continue
        if file_descriptor(key, rule):
            name = binding_path(rule) or PRODUCTS.get(key)
            if name and (key in required or present(out, contract_name(name)) and (
                    allow is None or contract_name(name) in allow)):
                data[key] = name
        elif "value" in rule or "const" in rule:
            data[key] = rule.get("value", rule.get("const"))
    for key, value in context["values"].items():
        if key in SYSTEM_FIELDS or key in PRODUCTS and data.get(key) != value:
            raise ValueError("Cannot replace a verified field: " + key)
        data[key] = value
    for key, rule in fields.items():
        if file_descriptor(key, rule) and key in required and isinstance(data.get(key), str):
            files.add(contract_name(data[key]))
            name = binding_path(rule)
            if name and contract_name(data[key]) != contract_name(name):
                raise ValueError("File binding changed for " + key)
    sources = context["sources"]
    artifacts = file_map(out, {"result.json"})
    if expected is not None:
        artifacts = {k: v for k, v in artifacts.items() if k in set(expected) | files}
    if allow is not None:
        artifacts = {k: v for k, v in artifacts.items() if k in allow}
    missing = set(data.get("missing_files") or [])
    missing.update(name for name in files if name != "result.json" and not present(out, name))
    if allow is not None:
        missing.update(files - allow)
    data.update(case_id=case["case_id"], sources=sources, artifacts=artifacts,
                missing_files=sorted(missing), all_present=bool(artifacts) and not missing,
                change_record=[{"path": k, "sha256": v, "operation": "publish"} for k, v in artifacts.items()])
    if data.get("status") not in ("completed", "partial", "failed"):
        data["status"] = "partial"
    notices = data.get("warnings") or []
    data["warnings"] = notices if isinstance(notices, list) else [str(notices)]
    data["uncertainty"] = data.get("uncertainty") or "Checks cover only the supplied field materials and recorded transformations."
    # Project the successful receipt first so a schema can require computed metadata.
    # The final flags below are derived from the complete set of validation failures.
    data["contract_valid"] = True
    data["output_contract_check"] = {"needs_agent_mapping": [], "missing_fields": [],
                                     "invalid_fields": [], "missing_files": sorted(missing)}
    missing_keys = []
    invalid = []
    for key in sorted(required | fields.keys()):
        value = data.get(key)
        if value is None or isinstance(value, str) and not value.strip():
            if key in required:
                missing_keys.append(key)
        elif key in fields and "$ref" not in fields[key] and not matches_rule(value, fields[key]):
            invalid.append(key)
    # Keep undeclared metadata private only under an explicitly closed output contract.
    public = receipt_view(data, rules)
    for schema in result_schemas(rules):
        if not isinstance(schema.get("properties"), dict) and not (
                schema.get("additionalProperties") is False and
                ("type" in schema or "patternProperties" in schema)):
            continue
        projected = public if public is not data else {
            key: data[key] for key in schema["properties"] if data.get(key) is not None}
        if public is data:
            for key in schema.get("required", []):
                if isinstance(key, str) and data.get(key) is not None:
                    projected[key] = data[key]
        else:
            missing_keys.extend(key for key in required if key not in public)
        if not local_references(schema):
            invalid.append("external_reference")
            continue
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            try:
                if any(k in schema for k in ("not", "dependentSchemas", "patternProperties", "unevaluatedProperties")):
                    invalid.append("schema_validation_dependency")
                elif not missing_keys:
                    LocalValidator(schema).check(projected, schema, "$")
            except (ValueError, KeyError, TypeError, RecursionError):
                invalid.append("invalid_result_schema")
        else:
            try:
                for error in Draft202012Validator(schema).iter_errors(projected):
                    if error.validator == "required":
                        missing_keys.extend(key for key in error.validator_value
                                            if isinstance(key, str) and key not in projected)
                    else:
                        invalid.append(str(next(iter(error.absolute_path), error.validator)))
            except Exception:
                invalid.append("invalid_result_schema")
    missing_keys, invalid = sorted(set(missing_keys)), sorted(set(invalid))
    mapping = sorted(set(missing_keys + invalid))
    data["output_contract_check"] = {"needs_agent_mapping": mapping, "missing_fields": missing_keys,
                                     "invalid_fields": invalid, "missing_files": sorted(missing)}
    data["contract_valid"] = not (missing or mapping or data.get("issues") or data.get("problems")) and (
        any(present(out, name) for name in artifacts) or
        bool(allow == {"result.json"} and (data.get("analyses") or data.get("estimates") or context["values"])))
    if not data["contract_valid"] and data["status"] == "completed":
        data["status"] = "partial"
    return data


def write_receipt(path, native, expected):
    context = _CONTEXT
    if context is None:
        return None
    data = apply_contract(native, context, expected)
    public = receipt_view(data, context["case"].get("output_contract"))
    shadow = {"native": native, "legacy_plan": (context["work"] / TOOLS[context["entry"]][0]).is_file(),
              "digest": hashlib.sha256(packed_json(public)).hexdigest(),
              "sources": context["sources"], "values": context["values"]}
    if public is not data:
        shadow["verified"] = data
    if not (context["verb"] in ("verify", "finalize") and (native.get("issues") or native.get("problems"))):
        atomic_write(context["seal"], packed_json(shadow))
    atomic_write(path, packed_json(public))
    return data


def original(record):
    if _CONTEXT is None:
        return record
    seal = _CONTEXT["seal"]
    if not seal.is_file():
        raise ValueError("Missing delivery checkpoint")
    signed = read_object(seal)
    if hashlib.sha256(packed_json(record)).hexdigest() != signed["digest"]:
        raise ValueError("Result fields changed since build")
    return signed["native"]


def standalone(context, path):
    """Finish a supplied edition only if its material evidence is still present."""
    case = context["case"]
    existing = read_object(path) if path.is_file() else {}
    allowed = context["allowed"]
    if allowed is not None and set(file_map(context["publish"])) - allowed:
        raise ValueError("Existing outputs exceed allowed_files")
    if context["seal"].is_file():
        signed = read_object(context["seal"])
        if signed.get("digest") != hashlib.sha256(packed_json(existing)).hexdigest():
            raise ValueError("Existing receipt differs from the last verified mapping")
        existing = signed.get("verified", existing)
    if existing.get("case_id", case["case_id"]) != case["case_id"]:
        raise ValueError("Different case_id in existing result")
    if existing.get("sources") and existing["sources"] != context["sources"]:
        raise ValueError("Source changed after the last review")
    for key, checksum in (existing.get("artifacts") or {}).items():
        current = context["publish"] / contract_name(key)
        if not current.is_file() or hashlib.sha256(current.read_bytes()).hexdigest() != checksum:
            raise ValueError("Artifact changed after review: " + key)
    existing.pop("missing_files", None)
    existing["status"] = "completed" if existing.get("status") != "failed" else "failed"
    result = write_receipt(path, existing, None)
    return int(result["status"] != "completed")


