import sys
sys.dont_write_bytecode = True

import codecs
import math
import re
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace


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
        return data.decode("gb18030")


def read_text(path):
    return decode(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n")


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


def requirements(rules, figures=None, mandatory_only=False):
    """Resolve field lists, JSON schema blocks, path descriptors and named file maps."""
    fields, files = set(), set()
    file_keys = {"required_files", "expected_files", "files", "artifacts", "required_artifacts",
                 "required_figures", "deliverables", "required_outputs", "output_files"}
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
                if isinstance(entry, dict) and any(k in entry for k in ("path", "filename", "file", "name")):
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
            if key in file_keys:
                add_files(value)
            elif key in field_keys:
                if key == "properties" and mandatory_only:
                    continue
                add_fields(value)
            elif key in {"result", "result_json", "result.json", "result_schema"}:
                visit(value)
            elif key not in {"$schema", "type", "title", "description", "additionalProperties"} or (
                    "properties" not in obj and obj.get("type") != "object"):
                if not (mandatory_only and isinstance(value, dict) and value.get("required") is False):
                    fields.add(key)
    visit(rules)
    add_files(figures)
    for key, rule in descriptors(rules).items():
        if rule.get("required") is True:
            fields.add(key)
        if file_descriptor(key, rule) and rule.get("value") and rule.get("required", True):
            files.add(contract_name(rule["value"]))
    return fields, files


def protect(responses):
    reserved = {"all_present", "missing_files", "provenance", "reconciliation_checks", "metrics_reconciled"}
    if reserved.intersection(responses):
        raise ValueError("Presence and source records are calculated from disk")


def present(root, name):
    try:
        if contract_name(name) != name:
            return False
        path = PurePosixPath(name)
        target = root
        for part in path.parts:
            target = target / part
            if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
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
        if _CONTEXT is not None and data.get("preview_sha256"):
            ctx = _CONTEXT
            work, publication = ctx["work"], ctx["publish"]
            if ctx["allowed"] is None or ctx["allowed"].intersection(data["preview_sha256"]):
                review = read_object(work / "render_review.json")
                for key, checksum in data["preview_sha256"].items():
                    name = contract_name(key)
                    if ctx["allowed"] is not None and name not in ctx["allowed"]:
                        continue
                    self.expected.add(name)
                    if ctx["verb"] == "build":
                        preview = work / "versions" / review["deck_sha256"] / name
                        if hashlib.sha256(preview.read_bytes()).hexdigest() != checksum:
                            raise ValueError("Changed working preview: " + name)
                        atomic_write(publication / name, preview.read_bytes())
                    elif ctx["verb"] in ("verify", "finalize"):
                        candidate = publication / name
                        if not candidate.is_file() or hashlib.sha256(candidate.read_bytes()).hexdigest() != checksum:
                            self.unavailable.add(name)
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
        data["contract_valid"] = data["all_present"] and not issues and data.get("metrics_reconciled") is not False
        if data.get("metrics_reconciled") is False:
            data["status"] = "partial"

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
        return int(final and not self.result["contract_valid"])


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

# Shared contract adapter. Each package carries this code beside its scientific entry point.
import argparse
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
from contextlib import contextmanager

_CONTEXT = None
SYSTEM_FIELDS = {"status", "case_id", "contract_valid", "output_contract_check", "warnings", "issues",
                 "problems", "missing_files", "all_present", "sources", "artifacts", "change_record",
                 "provenance", "exports", "proofs", "analyses", "accounting", "pieces", "plots",
                 "visual_verified", "checkpoint_sha256", "estimates", "raw_audit",
                 "metrics_reconciled", "reconciliation_checks"}
TOOLS = {
    "furrow_cells": ("clean_spec.json", "ledger", "Field sample identifiers, units, censored values and batch keys"),
    "landrace_inference": ("stat_spec.json", "trial", "Cultivar roles, estimands, replicates and contrasts"),
    "plotgrain": ("viz_spec.json", "plot", "Plotted outcomes, measurement units, uncertainty and print captions"),
    "harvest_trace": ("study_spec.json", "harvest", "Study sources, identifiers, quality flags and analysis populations"),
    "canopy_ink": ("spec.json", "series", "Crop diagram series, registered icons, label bindings and style"),
    "lamina_type": ("spec.json", "labels", "Label language, scientific qualifiers and full-frame artwork"),
    "panicle_talk": ("deck_spec.json", "talk", "Paper evidence, trial figures, speaker notes and duration"),
    "scion_revision": ("patch_spec.json", "revision", "Draft slides, plot labels, workbooks and protected slides"),
    "trellis_layout": ("adapt_spec.json", "layout", "Draft and template slides, placeholder geometry and master artwork"),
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


def safe_root(path, *, directory=False):
    path = Path(path)
    if ".." in path.parts and not directory:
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
    if (not name or re.search(r'[\\:<>"|?*\x00-\x1f]', name) or
            any(p in ("", ".", "..") or p.endswith((" ", ".")) or
                re.fullmatch(r"(?:CON|NUL|PRN|AUX|COM[1-9]|LPT[1-9])(?:\..*)?", p, re.I)
                for p in name.split("/"))):
        raise ValueError("Unsafe delivery path: " + name)
    return name


# Scientific roles are the only source of file content. A second name for a
# role points to identical bytes and gets its own entry in the release seal.
DEFAULTS = {
    "cleaned": "cleaned_data.csv", "analyzed": "analyzed.csv", "exclusions": "exclusions.csv",
    "reconciliation": "reconciliation.json", "contrasts": "contrasts.json",
    "values": "values.json", "svg": "response.svg", "png": "response.png",
    "diagnostics_svg": "diagnostics.svg", "diagnostics_png": "diagnostics.png",
    "findings": "findings.md", "members": "members.json", "exclusion_details": "exclusions.json",
    "reproduce": "reproduce.py", "spec": "study_spec.json",
}


def output_role(key):
    return key.split(":", 2)[1] if key.startswith("alias:") else key


def infer_role(name):
    """Infer a scientific role only for supported file types and JSON payloads."""
    path = PurePosixPath(name.casefold())
    suffix, stem = path.suffix, path.stem
    if suffix == ".md":
        return "findings"
    if suffix in {".png", ".svg"}:
        diag = re.search(r"diagnos|residu|quantile|qqplot|qq[-_]?plot|诊断|残差", str(path))
        return ("diagnostics_" if diag else "") + suffix[1:]
    removed = re.search(r"exclu|reject|omission|dropped|剔除|排除", stem)
    if suffix == ".csv":
        return "exclusions" if removed else "analyzed" if re.search(r"analyz|member|tested", stem) else "cleaned"
    if suffix == ".py" and re.fullmatch(r"reproduce|replay|rebuild", stem):
        return "reproduce"
    if suffix == ".json":
        if removed:
            return "exclusion_details"
        for pattern, role in (
            (r"reconcil|alignment|对账", "reconciliation"),
            (r"member|population|样本清单", "members"),
            (r"(?:study[-_])?(?:spec|plan)$", "spec"),
            (r"metric|summar|values?|estimate|指标|汇总", "values"),
            (r"contrast|tests?|stats?|statistics|analysis|比较|检验|统计", "contrasts"),
        ):
            if re.search(pattern, stem):
                return role
    return None


def publication_map(outputs, required, questions=()):
    """Keep explicit names, then bind additional contract paths deterministically."""
    names = {role: outputs.get(role, default) for role, default in DEFAULTS.items()}
    if len(questions) > 1:
        for question in questions:
            for ext in ("svg", "png"):
                names[f"figure:{question}:{ext}"] = f"figures/{question}.{ext}"
    for index, name in enumerate(sorted(required)):
        name = contract_name(name)
        if name in names.values() or name == "result.json":
            continue
        role = infer_role(name)
        if role:
            names[f"alias:{role}:{index}"] = name
    occupied = {"result.json"}
    for role, path in names.items():
        if contract_name(path) != path:
            raise ValueError("Use output paths relative to the publication directory")
        if PurePosixPath(path).suffix.lower() != PurePosixPath(DEFAULTS.get(output_role(role), path)).suffix:
            raise ValueError("Wrong output extension for " + output_role(role))
        key = path.casefold()
        if key in occupied or any(prefix.as_posix() in occupied for prefix in PurePosixPath(key).parents) or any(
                item.startswith(key + "/") for item in occupied):
            raise ValueError("Publication name collision: " + path)
        occupied.add(key)
    return names


def bind_copies(names, complete):
    for key in names:
        role = output_role(key)
        if key != role and role in complete:
            complete[key] = complete[role]


def verify_copies(raw, work, out, names, questions=()):
    """Check every requested alias even for a standalone independent audit."""
    case = read_object(raw / "case.json")
    required = requirements(case.get("output_contract", {}))[1]
    required.update(requirements({"required_files": case.get("required_files")})[1])
    mapping = publication_map(names, required, questions)
    seal = work / "study-edition.json"
    edition = read_object(seal) if seal.is_file() else {}
    hashes = edition.get("artifacts", {})
    unavailable = set(edition.get("unavailable", []))
    for key, name in mapping.items():
        role = output_role(key)
        if role == key or (name in unavailable and name not in hashes):
            continue
        if not present(out, name):
            raise ValueError("Missing publication alias: " + name)
        copy = (out / name).read_bytes()
        canonical = mapping[role]
        if hashes and hashlib.sha256(copy).hexdigest() != hashes.get(name):
            raise ValueError("Publication alias differs from the release seal: " + name)
        if present(out, canonical):
            if (out / canonical).read_bytes() != copy:
                raise ValueError("Publication alias differs from " + canonical + ": " + name)
        elif canonical in hashes:
            raise ValueError("Missing publication original: " + canonical)
        else:
            # A whitelist may publish only a copy of the computed evidence.
            names[role] = name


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


def permitted(case, plan=None, questions=()):
    """Expand only per-question image patterns, then intersect the three independent policies."""
    rules = case.get("output_contract")
    options = [obj["allowed_files"] for obj in (case, rules, plan) if isinstance(obj, dict)
               and obj.get("allowed_files") not in (None, [])]
    if not options:
        return None
    paths = {f"figures/{q}.{ext}" for q in questions for ext in ("svg", "png")}

    def expand(items):
        if not isinstance(items, list) or any(not isinstance(n, str) for n in items):
            raise ValueError("allowed_files must list output paths")
        for name in items:
            name = name.removeprefix("/app/output/")
            if re.fullmatch(r"figures/(?:\*\.(?:svg|png)|[a-z][a-z0-9_]{0,47}\.\*)", name):
                before, after = name.split("*")
                yield from (p for p in paths if p.startswith(before) and p.endswith(after))
            else:
                yield contract_name(name)

    return set.intersection(*(set(expand(items)) for items in options))


def descriptors(rules):
    if not isinstance(rules, dict):
        return {}
    fields = {}
    for name in ("result", "result.json", "result_json", "result_schema"):
        if name in rules:
            fields.update(descriptors(rules[name]))
    for name in ("fields", "required_fields", "properties"):
        obj = rules.get(name)
        if isinstance(obj, dict):
            fields.update({k: v for k, v in obj.items() if isinstance(v, dict)})
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict) and ("key" in item or "name" in item):
                    fields[item.get("key", item.get("name"))] = item
    for name, rule in rules.items():
        if (name not in {"result", "result.json", "result_json", "result_schema", "required_files",
                         "allowed_files", "properties", "fields", "required_fields", "files"}
                and isinstance(rule, dict) and any(k in rule for k in ("type", "required", "value", "enum"))):
            fields[name] = rule
    return fields


def file_descriptor(key, rule):
    kind = str(rule.get("type", "")).lower()
    return kind in {"path", "file", "filename", "image", "artifact", "file_path", "png", "svg", "pptx", "pdf", "csv"} or (
        kind == "json" and isinstance(rule.get("value"), str) and rule["value"].endswith(".json")) or (
        key in {"figure", "labels_check", "deck", "report", "presentation", "cleaned_file"}
        and isinstance(rule.get("value"), str) and "." in rule["value"])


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
    if kind in ("file", "path", "filename", "image", "artifact", "file_path", "text", "png", "svg", "pptx", "pdf", "csv"):
        kind = "string"
    if kind == "json":
        kind = "string" if isinstance(rule.get("value"), str) and rule["value"].endswith(".json") else "object"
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
        for name in ("result", "result_json", "result.json", "result_schema"):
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
    case, raw, out = context["case"], context["source"], context["publish"]
    rules = case.get("output_contract", {})
    data = dict(native)
    required, files = requirements(rules, mandatory_only=True)
    extra = {key: case[key] for key in ("required_files", "required_fields") if key in case}
    extra_keys, extra_paths = requirements(extra, mandatory_only=True)
    required.update(extra_keys)
    files.update(contract_name(name) for name in extra_paths)
    fields = {**descriptors(extra), **descriptors(rules)}
    allow = context["allowed"]
    for key, rule in fields.items():
        if rule.get("required") is True:
            required.add(key)
        if "value" in rule and data.get(key) is None and key not in SYSTEM_FIELDS:
            data[key] = rule["value"]
    for key, value in context["values"].items():
        if key in SYSTEM_FIELDS or key == "N" and native.get("N") is not None and value != native["N"]:
            raise ValueError("Cannot replace a verified field: " + key)
        data[key] = value
    for key, rule in fields.items():
        if file_descriptor(key, rule) and key in required and isinstance(data.get(key), str):
            files.add(contract_name(data[key]))
            if rule.get("value") and contract_name(data[key]) != contract_name(rule["value"]):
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
    data["contract_valid"] = data.get("metrics_reconciled") is not False and not (
        missing or mapping or data.get("issues") or data.get("problems")) and (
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
    shadow = {"native": native, "legacy_plan": (context["work"] / TOOLS[context["entry"]][0]).is_file(), "digest": hashlib.sha256(packed_json(public)).hexdigest(),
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


@contextmanager
def crop_workspace():
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def run_legacy(fn, args):
    before = sys.argv
    try:
        sys.argv = [before[0], *args]
        return fn()
    finally:
        sys.argv = before


def _cell(value):
    """Keep tabular evidence on a single Markdown line, including quoted headers."""
    return (str(value).replace("\\", "\\\\").replace("|", "\\|")
            .replace("\r", " ").replace("\n", " ").replace("<", "&lt;").replace(">", "&gt;"))


def audit_report(spec, intake, excluded, display):
    """Append only derived evidence, never evaluate source text as narrative tokens."""
    def label(value):
        if isinstance(value, dict):
            return " / ".join(str(value[k]) for k in ("file", "table") if value.get(k)) or "unspecified"
        return str(value)

    def records(values):
        return ", ".join(map(str, values)) or "none"

    def rendered(value):
        if isinstance(value, (list, dict)):
            return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
        return display(value)

    lines = ["", "## Field provenance", "",
             "Observation source — " + _cell(label(spec["observations"])) + "."]
    if spec.get("roster"):
        lines.append("Roster — " + _cell(label(spec["roster"])) + ".")
    identity = spec.get("identity")
    lines.append("Experimental unit — " + (_cell(identity) if identity else "source row (row:1 through row:N)") + ".")
    roles = [f"{role} = {_cell(spec[role])}" for role in ("reading", "arm", "quality", "unit") if spec.get(role)]
    if roles:
        lines.append("Source fields and units — " + ", ".join(roles) + ".")
    query = spec.get("sql", spec["observations"].get("sql"))
    if query:
        lines.append("Observation query — " + _cell(query) + ".")
    if spec.get("derive"):
        lines.append("Derived columns — " + _cell(json.dumps(spec["derive"], ensure_ascii=False)) + ".")

    ledger = intake.get("cleaning_ledger") or []
    funnels = intake.get("funnels") or {}
    if ledger or funnels:
        lines.extend(["", "## Record flow", ""])
    for step in ledger:
        name = _cell(step["name"])
        lines.extend([
            f"### Step {step['step']} · {name}", "",
            f"{step['before_n']} → {step['after_n']} records. "
            f"Removed records — {records(step.get('removed_records', []))}. "
            f"Modified records — {records(step.get('modified_records', []))}.",
            "Rule — " + _cell(rendered(step["rule"])) + ".", "",
        ])
        if "imputed_n" in step:
            lines.extend([f"Imputed {step['imputed_cells']} cells in {step['imputed_n']} records.", ""])
        for column, shift in sorted(step.get("distributions", {}).items()):
            before, after = shift["before"], shift["after"]
            stats = [key + " " + display(before.get(key)) + " → " + display(after.get(key))
                     for key in ("n", "mean", "variance")]
            lines.append("- " + _cell(column) + " — " + ", ".join(stats) + ".")
        lines.append("")
    for question, steps in sorted(funnels.items()):
        if not steps:
            continue
        counts = [steps[0]["before_n"]] + [step["after_n"] for step in steps]
        lines.extend(["### " + _cell(question) + " · " + " → ".join(map(str, counts)), ""])
        for step in steps:
            lines.append(f"- {_cell(step['name'])} · {step['before_n']} → {step['after_n']}. "
                         "Removed records — " + records(step.get("removed_records", [])) + ".")
        lines.append("")
    if excluded:
        groups = {}
        for row in excluded:
            if row.get("test") == "sensitivity":
                continue
            key = (row.get("test", "all"), row["side"], row["reason"])
            groups.setdefault(key, []).append(row["record"])
        if groups:
            lines.extend(["", "### Exclusions by reason", ""])
            for key, rows in sorted(groups.items()):
                lines.append("- " + " / ".join(map(_cell, key)) + " — records " + records(rows) + ".")
    passed = intake.get("metrics_reconciled", True)
    checks = intake.get("reconciliation_checks", [])
    lines.extend(["", "## Cross-source reconciliation", "",
                  "metrics_reconciled = " + json.dumps(passed) + ".", ""])
    if not checks:
        lines.append("reconciliation_checks = []. No cross-source checks were declared or detected.")
    else:
        lines.extend(["### reconciliation_checks", "",
                      "| Check | Source | Required | Group | Metric | SQL value | Pipeline value | Difference | Status |",
                      "|---|---|---|---|---|---:|---:|---:|---|"])
        for item in checks:
            row = [item["name"], label(item.get("source", "")), json.dumps(item.get("required", True)),
                   item.get("group") if item.get("group") is not None else "—", rendered(item.get("metric", "—")),
                   rendered(item.get("sql_value")), rendered(item.get("pipeline_value")),
                   rendered(item.get("difference")), item["status"]]
            lines.append("| " + " | ".join(map(_cell, row)) + " |")
        for item in checks:
            if item["status"] != "matched":
                impact = "Required check failed" if item.get("required", True) else "Optional warning"
                lines.extend(["", "**" + impact + " · " + _cell(item["name"]) + "**",
                              _cell(item.get("message", item["status"]))])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _unit(field, units):
    if units.get(field):
        return str(units[field]) + " (declared)"
    annotated = re.search(r"[(（\[]([^()\[\]（）]+)[)）\]]\s*$", field)
    if annotated:
        return annotated.group(1) + " (header, confirm)"
    if field.casefold() == "spad":
        return "SPAD"
    suffix = re.search(r"(?:_| |^)(kg|mg|g|mm|cm|m|ha|days?|ppm|ppb|mg/kg|kg/ha|t/ha|°C|%)$", field, re.I)
    if suffix:
        return suffix.group(1) + " (inferred)"
    return "confirm"


def _field_profile(fields, rows, units, numeric, missing):
    unique = len({tuple(row[field] for field in fields) for _, row in rows})
    lines = [
        f"{len(rows)} records. Duplicate rows beyond the first = {len(rows) - unique}. "
        "Confirm experimental units before removing any identical measurements.",
        "", "| Column | Inferred type | Missing | Unique observed | Leading zeros | Unit | Confirm |",
        "|---|---|---:|---:|---|---|---|",
    ]
    for field in fields:
        cells = [row[field].strip() for _, row in rows if not missing(row[field])]
        numbers = [numeric(value) for value in cells]
        padded = any(re.fullmatch(r"[+-]?0[0-9]+", value) for value in cells)
        if not cells:
            kind, review = "unknown", "No observed values"
        elif padded:
            kind, review = "text", "Preserve code width and verify key semantics"
        elif all(v is not None for v in numbers):
            kind = "integer" if all(float(v).is_integer() for v in numbers) else "number"
            review = "Check units, range and sentinel codes"
        elif all(re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", v) for v in cells):
            kind, review = "date-like", "Check calendar and visit order"
        elif any(v is not None for v in numbers):
            kind, review = "mixed", "Check text in numeric records and detection limits"
        else:
            kind, review = "text", "Check treatment spelling and reference level"
        if len(set(cells)) == len(rows) and len(rows) > 1:
            review += ". Verify whether unique values identify plots"
        summary = [field, kind, len(rows) - len(cells), len(set(cells)),
                   "yes, keep as text" if padded else "no", _unit(field, units), review]
        lines.append("| " + " | ".join(map(_cell, summary)) + " |")
    return lines


def inspect_field(entry, legacy, raw, work, inspector=None):
    """Inventory each real table independently. A failed table never supplies guessed fields."""
    import csv
    import sqlite3
    _, base, purpose = TOOLS[entry]
    if inspector is None:
        inspector = tuple(legacy.__globals__[name] for name in ("catalog", "survey", "propose", "numeric", "missing"))
    catalog, survey, propose, numeric, missing = inspector
    files = file_map(raw)
    case = read_object(raw / "case.json") if "case.json" in files else {}
    units = case.get("units") or {}
    lines = ["# " + purpose, "", "Read-only inspection of the original study records.",
             "", "| Relative source | Size in bytes | SHA-256 |", "|---|---:|---|"]
    for f, digest in files.items():
        lines.append(f"| {_cell(f)} | {(raw / f).stat().st_size} | {digest} |")
    tables = {}
    for f in files:
        if PurePosixPath(f).suffix.lower() not in {".csv", ".tsv", ".db", ".db3", ".sqlite", ".sqlite3"}:
            continue
        try:
            tables.update(catalog(raw, [f]))
        except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
            lines.extend(["", "Unable to inspect " + _cell(f) + ". " + _cell(exc)])
    for (filename, table), (fields, rows) in tables.items():
        label = filename + (" / " + table if table is not None else "")
        lines.extend(["", "## " + _cell(label), ""])
        lines.extend(_field_profile(fields, rows, units, numeric, missing))

    draft = {}
    if tables:
        # The inventory is a starting point, independent of an unverified plan
        # in case.json. Never import example sources or claims from a schema.
        try:
            suggestion = propose(tables, survey(tables), {"units": units}, raw)
            draft = {k: suggestion[k] for k in (
                "observations", "roster", "identity", "reading", "arm", "unit", "quality", "method", "tests"
            ) if k in suggestion}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            lines.extend(["", "Select the measurement and experimental unit manually. " + _cell(exc)])
    else:
        lines.extend(["", "No readable field tables were supplied."])
    if "case_id" not in case or "task.md" not in files:
        lines.extend(["", "Supply case.json and task.md before building a field edition."])
    required, files_needed = requirements(case.get("output_contract", {}), mandatory_only=True)
    extra, paths = requirements({k: case[k] for k in ("required_files", "required_fields") if k in case},
                                mandatory_only=True)
    lines.extend(["", "## Publication requirements", "",
                  "Required values — " + ", ".join(map(_cell, sorted(required | extra))),
                  "Required files — " + ", ".join(map(_cell, sorted(files_needed | paths))), ""])
    if entry == "harvest_trace":
        lines.extend(["## Two-step workflow · 两步快速命令", "", "```sh",
                      'KIT_HOME=/skills/weekly-skill; [ -d "$KIT_HOME/engine" ] || KIT_HOME=.',
                      'python3 -B "$KIT_HOME/engine/harvest_trace.py" inspect',
                      'python3 -B "$KIT_HOME/engine/harvest_trace.py" run --spec /app/work/study_spec.json',
                      "```", "", "Review harvest.starter.json and save the approved plan before run.",
                      "Optional flags: --report-template FILE and --finalize-values FILE.", "",
                      "## Metric tokens · 常用占位符", "",
                      "Use {{primary_n}} and {{<test>_<field>}}, e.g. {{grain_mean}}, {{rank_p}}, {{fit_r_squared}}.",
                      "Markdown templates also accept {{values.fit_r_squared:.4f}},",
                      "{{contrasts.tests.grain.groups_by_arm.A.mean}} and {{reconciliation.metrics_reconciled}}.",
                      "Use only bound numbers in narrative. Put numbered headings in report_template.", ""])
    atomic_write(work / (base + "_digest.md"), "\n".join(lines).encode("utf-8"))
    atomic_write(work / (base + ".starter.json"), packed_json(draft))
    return 0


def specialist(entry, argv, work, out):
    verb = argv[0]
    flags = {a.split("=")[0] for a in argv}
    if entry == "landrace_inference" and (
            verb in ("inspect", "screen", "analyze", "audit-only") or
            verb in ("build", "verify", "finalize") and "--plan" in flags):
        return "trial_tools"
    if entry == "lamina_type" and (
            verb in ("inspect", "grid", "prompt", "erase-render", "crop", "composite", "audit-only", "repair-prompt")
            or verb == "finalize" and (flags & {"--edited", "--candidate", "--text-only", "--plan"} or
                                       (work / "edited.png").is_file())):
        return "label_tools"
    return None


def invoke_specialist(module_name, argv):
    path = Path(__file__).with_name(module_name + ".py")
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main(argv)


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


def dispatch(entry, legacy, inspector=None, workflow=None):
    global _CONTEXT
    argv = sys.argv[1:]
    if argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    if not argv or argv[0] in ("--help", "-h"):
        if argv:
            print("Study tools: inspect, run, init, build, verify, finalize; --spec FILE; --report-template FILE; --finalize-values FILE")
        return legacy()
    verb = argv[0]
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--source", "--input", default="/input")
    parser.add_argument("--scratch", "--work", default="/app/work")
    parser.add_argument("--publish", "--output", default="/app/output")
    parser.add_argument("--finalize-values", type=Path)
    parser.add_argument("--spec", type=Path)
    parser.add_argument("--report-template", type=Path)
    options, rest = parser.parse_known_args(argv[1:])
    if verb == "run" and any(a in ("--help", "-h") for a in rest):
        parser.print_help()
        return 0
    if any(a in ("--help", "-h") for a in rest) and verb in ("init", "build", "verify"):
        return legacy()
    try:
        raw, work, out = (safe_root(p, directory=True) for p in (options.source, options.scratch, options.publish))
        if any(a.resolve().is_relative_to(b.resolve()) for a in (raw, work, out) for b in (raw, work, out) if a != b) or len({raw, work, out}) != 3:
            raise ValueError("Choose disjoint source, scratch and publish roots")
        for root in (work, out):
            if root.exists():
                for item in root.rglob("*"):
                    if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                        raise ValueError("Linked work or output file")
        if options.spec:
            safe_root(options.spec)
        args = ["--source", str(raw), "--scratch", str(work), "--publish", str(out)]
        if verb in ("inspect", "finalize") and any(a in ("--help", "-h") for a in rest):
            parser.print_help()
            return 0
        module_name = specialist(entry, argv, work, out)
        if module_name and options.spec:
            rest.extend(["--spec", str(options.spec)])
        if verb in ("inspect", "init") and not (raw / "case.json").exists() and not (verb == "inspect" and module_name):
            return inspect_field(entry, legacy, raw, work, inspector)
        if verb == "inspect" and not module_name:
            return inspect_field(entry, legacy, raw, work, inspector)
        if module_name and verb in ("inspect", "grid", "prompt", "erase-render", "crop", "composite", "audit-only", "repair-prompt"):
            return invoke_specialist(module_name, [verb, *args, *rest])
        case = read_object(safe_root(raw / "case.json"))
        if "case_id" not in case:
            raise ValueError("case.json needs case_id")
        plan = work / TOOLS[entry][0]
        supplied = read_object(safe_root(options.spec)) if options.spec else None
        approved = supplied if supplied is not None else (
            read_object(plan) if verb != "init" and plan.is_file() else case.get("study", {}))
        allowed = workflow.whitelist(case, approved) if workflow else permitted(case)
        _, required_files = requirements(case.get("output_contract", {}))
        required_files.update(requirements({"required_files": case.get("required_files")})[1])
        for name in required_files:
            contract_name(name)
        values = {}
        seal = work / "delivery_record.json"
        sources = file_map(raw)
        if seal.is_file():
            saved = read_object(seal)
            if saved.get("sources") == sources:
                values.update(saved.get("values", {}))
        if options.finalize_values:
            values.update(read_object(safe_root(options.finalize_values)))
        if SYSTEM_FIELDS.intersection(values):
            raise ValueError("Computed status, provenance and scientific evidence are protected")
        receipt = (out if allowed is None or "result.json" in allowed else work) / "result.json"
        context = {"source": raw, "case": case, "publish": out, "work": work, "allowed": allowed,
                   "seal": seal, "values": values, "sources": sources, "verb": verb, "entry": entry}
        _CONTEXT = context
        if verb == "run" and workflow:
            if rest:
                raise ValueError("Unrecognized arguments: " + " ".join(rest))
            return workflow.run_all(context, options, supplied)
        if module_name:
            status = invoke_specialist(module_name, [verb, *args, *rest])
            if receipt.is_file():
                native = read_object(receipt)
                if status:
                    native["status"] = "partial"
                data = write_receipt(receipt, native, None)
                return status or int(not data["contract_valid"])
            return status or 1
        if rest:
            raise ValueError("Unrecognized arguments: " + " ".join(rest))
        if verb == "finalize" and not plan.is_file():
            if seal.is_file() and read_object(seal).get("legacy_plan"):
                raise ValueError("Missing approved scientific plan. Restore the locked edition.")
            return standalone(context, receipt)
        if verb not in ("init", "build", "verify", "finalize"):
            raise ValueError("Unknown field tool: " + verb)
        explicit = supplied
        if entry == "canopy_ink" and verb == "init" and explicit is None:
            source_plan = next((p for p in (plan, raw / "spec.json") if p.is_file()), None)
            explicit = read_object(safe_root(source_plan)) if source_plan else None
        if explicit is not None and verb in ("verify", "finalize") and read_object(plan) != explicit:
            raise ValueError("Verification requires the same approved plan")
        if options.report_template:
            if not workflow or verb not in ("init", "build", "verify", "finalize"):
                raise ValueError("Use --report-template with a study plan")
            if verb in ("verify", "finalize"):
                if workflow.report_source(work, approved) != workflow.template_text(options.report_template):
                    raise ValueError("Verification requires the locked report_template")
            else:
                explicit = workflow.bind_template(work, approved, options.report_template) if approved else None
        if verb == "build" and explicit is not None:
            atomic_write(plan, (json.dumps(explicit, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf8"))
        limited = allowed is not None and entry in {"plotgrain", "panicle_talk", "scion_revision", "trellis_layout"}
        if limited:
            if set(file_map(out)) - allowed:
                raise ValueError("Existing outputs exceed allowed_files")
            staged = safe_root(work / "publication_evidence")
            args[-1] = str(staged)
            context["publish"] = staged
            context["public"] = out
            if verb in ("verify", "finalize"):
                for name in allowed:
                    if (staged / name).is_file() and (not (out / name).is_file() or
                            (out/name).read_bytes() != (staged/name).read_bytes()):
                        raise ValueError("Edited delivery: " + name)
        status = run_legacy(legacy, ["verify" if verb == "finalize" else verb, *args])
        if verb == "init" and options.report_template and explicit is None and not status:
            explicit = workflow.bind_template(work, read_object(plan), options.report_template)
        if verb == "init" and explicit is not None and (not plan.is_file() or read_object(plan) != explicit):
            atomic_write(plan, (json.dumps(explicit, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf8"))
        if limited:
            for name in allowed:
                if present(staged, name):
                    atomic_write(out / name, (staged/name).read_bytes())
            if "result.json" not in allowed and (staged/"result.json").is_file():
                atomic_write(receipt, (staged/"result.json").read_bytes())
        return status
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if verb == "run" and workflow:
            return workflow.summary({}, {}, error=str(exc))
        print(str(exc), file=sys.stderr)
        return 1 if verb in ("verify", "finalize") else 2
    finally:
        _CONTEXT = None


def disjoint(left, right):
    if _CONTEXT and "public" in _CONTEXT and {left, right} == {_CONTEXT["work"], _CONTEXT["publish"]}:
        return True
    left, right = left.resolve(), right.resolve()
    return not left.resolve().is_relative_to(right.resolve()) and not right.resolve().is_relative_to(left.resolve())
