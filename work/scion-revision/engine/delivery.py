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
        if file_descriptor(key, rule) and rule.get("value") and rule.get("required", True) and (
                not rule.get("_schema_optional") or rule.get("required") is True):
            files.add(contract_name(rule["value"]))
    return fields, files


def protect(responses):
    reserved = set(SYSTEM_FIELDS)
    if _CONTEXT:
        reserved.update(artifact_names(_CONTEXT["entry"], None))
    if reserved.intersection(responses):
        raise ValueError("Presence and source records are calculated from disk")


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
        self.rules = rules
        self.required = set(required)
        self.optional = requirements(rules)[0] - requirements(rules, mandatory_only=True)[0]
        if _CONTEXT is not None:
            # The publication adapter validates both plan responses and reviewed overlays.
            self.optional.update(requirements(rules)[0])
            self.optional.update(requirements({"required_fields": _CONTEXT["case"].get("required_fields")})[0])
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
            if ctx["allowed"] is None or ctx["allowed"].intersection(data["preview_sha256"]) or ctx.get("pdf_requested"):
                review = read_object(work / "render_review.json")
                for key, checksum in data["preview_sha256"].items():
                    name = contract_name(key)
                    if ctx["allowed"] is not None and name not in ctx["allowed"] and not (
                            name == "slides.pdf" and ctx.get("pdf_requested")):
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
        missing = sorted(name for name in names if name in self.unavailable or not present(self.path.parent, name))
        data.update(all_present=bool(names) and not missing, missing_files=missing,
                    provenance={"source_sha256": self.sources})
        issues = data[self.problem_key]
        if self.problem_key == "problems" and "issues" in data:
            data["issues"] = issues
        warnings = data.get("warnings") or []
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
SYSTEM_FIELDS = {"wcag", "status", "case_id", "contract_valid", "output_contract_check", "warnings",
                 "issues", "problems", "missing_files", "all_present", "sources", "artifacts", "change_record",
                 "provenance", "page_count", "unchanged_slides", "rendered", "preview_sha256", "render_review_sha256",
                 "compliance_checks", "exceptions", "file_integrity_passed", "factual_status",
                 "claims", "unverified_claims", "review_required", "stale_readings", "checklist_results",
                 "bounds_check", "time_budget"}
TOOLS = {
    "scion_revision": ("patch_spec.json", "revision", "Academic presentation inventory, source materials and work orders"),
    "trellis_layout": ("adapt_spec.json", "layout", "Draft and template slides, placeholder geometry and master artwork"),
}
DECK_KEYS = ("deck", "pptx", "output_pptx", "revised_deck", "slide_deck", "adapted_deck", "presentation",
             "presentation_pptx", "revised_pptx", "adapted_pptx", "deck_pptx", "pptx_file", "pptx_path",
             "editable_source")
PDF_KEYS = ("deck_pdf", "pdf", "slides_pdf", "presentation_pdf", "preview_pdf", "output_pdf",
            "export_artifact")


def artifact_names(entry, deck):
    """Only bind artifacts the selected engine can actually generate and authenticate."""
    revision = entry == "scion_revision"
    report = "change_log.md" if revision else "transfer_report.md"
    audit = "content_map.json" if revision else "transfer_audit.json"
    table = {**dict.fromkeys(DECK_KEYS, deck), **dict.fromkeys(PDF_KEYS, "slides.pdf"),
             **dict.fromkeys(("report", "report_md", "audit_md"), report),
             **dict.fromkeys(("summary_json", "results", "results_json", "audit", "audit_json"), audit),
             "evidence_map": "evidence_map.json", "evidence_map_json": "evidence_map.json",
             "claim_source_map": "evidence_map.json", "claim_source": "evidence_map.json",
             "reproduce": "reproduce.py", "reproduce_py": "reproduce.py"}
    if revision:
        table.update(change_log=report, change_log_md=report, changelog=report,
                     revision_log=report, content_map=audit, content_map_json=audit,
                     reproduce_sh="reproduce.sh",
                     speaker_notes="speaker_notes.md", speaker_notes_md="speaker_notes.md",
                     notes_md="speaker_notes.md", notes="speaker_notes.md",
                     slide_plan="deck_plan.json", deck_plan="deck_plan.json",
                     plan="deck_plan.json", plan_json="deck_plan.json")
    else:
        table.update(speaker_notes="speaker_notes.md", speaker_notes_md="speaker_notes.md",
                     notes_md="speaker_notes.md", transfer_audit=audit, transfer_audit_json=audit)
    return table


def use_aliases(obj, aliases):
    """Canonical fields win. Keep the supplied plan on disk intact."""
    if isinstance(obj, dict):
        for key, names in aliases.items():
            if key not in obj:
                for alias in names:
                    if alias in obj:
                        obj[key] = obj[alias]
                        break


def normalize_paths(plan):
    use_aliases(plan, {"draft": ("source_pptx", "input_pptx", "source", "file", "data"),
                       "template": ("template_pptx", "master", "theme"),
                       "deliver": ("output_pptx", "revised_deck", "slide_deck", "output", "pptx")})
    for key in ("draft", "template"):
        if isinstance(plan.get(key), str):
            plan[key] = plan[key].removeprefix("/input/")
    if isinstance(plan.get("deliver"), str):
        plan["deliver"] = contract_name(plan["deliver"])


def automatic():
    return bool(_CONTEXT and _CONTEXT.get("automatic"))


def prepare():
    return automatic() and _CONTEXT["verb"] == "build" and _CONTEXT["first_build"]


def generated(name):
    """Allow a new companion to be copied once. Subsequent readbacks only compare bytes."""
    if _CONTEXT is not None:
        _CONTEXT.setdefault("generated", set()).add(name)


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
            for key, rule in obj.items():
                if isinstance(rule, dict):
                    fields[key] = (dict(rule, _schema_optional=True) if name == "properties"
                                   and key not in rules.get("required", []) else rule)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict) and ("key" in item or "name" in item):
                    fields[item.get("key", item.get("name"))] = item
    for name, rule in rules.items():
        if (name not in {"result", "result.json", "result_json", "result_schema", "required_files",
                         "allowed_files", "properties", "fields", "required_fields", "files"}
                and isinstance(rule, dict) and any(k in rule for k in ("type", "required", "value", "enum"))):
            fields[name] = rule
        elif (name not in {"$id", "$schema", "title", "description", "required_files", "allowed_files",
                           "files", "required", "required_fields", "result_schema"}
              and isinstance(rule, str) and re.search(r"\.[a-zA-Z0-9]{1,10}$", rule)):
            fields[name] = {"type": "path", "value": rule}
    for key, rule in fields.items():
        if "value" not in rule:
            for attr in ("path", "filename", "file", "const", "default"):
                value = rule.get(attr)
                if isinstance(value, str) and re.search(r"\.[a-zA-Z0-9]{1,10}$", value):
                    fields[key] = dict(rule, value=value)
                    break
    return fields


def file_descriptor(key, rule):
    kind = str(rule.get("type", "")).lower()
    return kind in {"path", "file", "filename", "image", "artifact", "file_path", "png", "svg", "pptx", "pdf", "csv"} or (
        kind == "json" and isinstance(rule.get("value"), str) and rule["value"].endswith(".json")) or (
        key in (artifact_names("scion_revision", None).keys() | artifact_names("trellis_layout", None).keys())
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
    if kind in ("file", "path", "filename", "image", "artifact", "file_path", "text", "png", "svg", "pptx", "pdf", "csv", "md", "markdown"):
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


def deck_contract(case, entry):
    """Native audits own canonical files. Projection owns requested copies of those files."""
    rules = case.get("output_contract", {})
    fields, paths = requirements(rules)
    more, extra = requirements({k: case[k] for k in ("required_fields", "required_files") if k in case})
    paths.update(extra)
    fields.update(more)
    definitions = descriptors(rules)
    targets = []
    for key, default in artifact_names(entry, None).items():
        rule = definitions.get(key, {})
        if key in fields and rule.get("value"):
            requested = contract_name(rule["value"])
            paths.discard(requested)
            if default is None and requested.lower().endswith(".pptx") and rule.get("required") is not False:
                targets.append(requested)
    if targets:
        # Additional aliases are byte-for-byte copies of this primary deck.
        paths.add(targets[0])
    if not any(p.lower().endswith(".pptx") for p in paths):
        allowed = [p for p in permitted(case) or () if p.lower().endswith(".pptx")]
        if len(allowed) == 1:
            paths.update(allowed)
    return fields, paths


def bind_deliverables(data, context, expected, required, fields, files):
    entry, deck = context.get("entry"), data.get("deck")
    if entry not in TOOLS or not deck or expected is None:
        return set()
    out, allow = context["publish"], context["allowed"]
    origins = artifact_names(entry, deck)
    reserved = {"result.json", *origins.values()}
    claimed, missing = {}, set()
    for key in sorted(origins.keys() & (required | fields.keys())):
        rule, origin = fields.get(key, {}), origins[key]
        if rule.get("type") == "object":
            if origin in expected and origin.endswith(".json") and present(out, origin):
                data[key] = read_object(out / origin)
            continue
        target = contract_name(rule.get("value") or origin)
        if (Path(target).suffix.lower() != Path(origin).suffix.lower() or
                target != origin and target in reserved or claimed.setdefault(target, origin) != origin):
            raise ValueError("Conflicting artifact path for " + key)
        if key not in required and (origin not in expected or allow is not None and target not in allow):
            data.pop(key, None)
            continue
        if key in required:
            files.add(target)
        if origin not in expected or not present(out, origin):
            data.pop(key, None)
            missing.add(target)
            continue
        if target != origin:
            # Scion creates its change log and replay evidence on the first verified readback.
            if context["verb"] == "build" or origin in context.get("generated", ()):
                atomic_write(out / target, (out / origin).read_bytes())
            if not present(out, target) or (out / target).read_bytes() != (out / origin).read_bytes():
                missing.add(target)
                continue
            expected.add(target)
        data[key] = target
    # Also fulfill bare required PDF filenames when a real Stage-3 PDF exists.
    if entry == "scion_revision" and "slides.pdf" in expected and present(out, "slides.pdf"):
        for req_file in sorted(files):
            if req_file.lower().endswith(".pdf") and req_file != "slides.pdf" and req_file not in expected:
                if context["verb"] == "build":
                    atomic_write(out / req_file, (out / "slides.pdf").read_bytes())
                if present(out, req_file) and (out / req_file).read_bytes() == (out / "slides.pdf").read_bytes():
                    expected.add(req_file)
    return missing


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
    if expected is not None:
        expected = set(expected)
    missing_aliases = bind_deliverables(data, context, expected, required, fields, files)
    for key, value in context["values"].items():
        if key in SYSTEM_FIELDS:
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
    missing = set(data.get("missing_files") or []) | missing_aliases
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


def plan_file():
    return _CONTEXT.get("plan_file") if _CONTEXT else None


def write_receipt(path, native, expected):
    context = _CONTEXT
    if context is None:
        return None
    data = apply_contract(native, context, expected)
    public = receipt_view(data, context["case"].get("output_contract"))
    active_name = context.get("plan_file") or TOOLS[context["entry"]][0]
    shadow = {"native": native, "legacy_plan": (context["work"] / active_name).is_file(),
              "plan_file": active_name,
              "digest": hashlib.sha256(packed_json(public)).hexdigest(),
              "sources": context["sources"], "values": context["values"],
              "staged": context.get("staged", False)}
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
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def run_legacy(fn, args):
    before = sys.argv
    try:
        sys.argv = [before[0], *args]
        return fn()
    finally:
        sys.argv = before


def inspect_field(entry, raw, work, inspector):
    import csv
    _, base, purpose = TOOLS[entry]
    files = file_map(raw)
    case = read_object(raw / "case.json") if "case.json" in files else {}
    lines = ["# " + purpose, "", "| Relative source | Size in bytes | SHA-256 |", "|---|---:|---|"]
    draft = {}
    tables = {}
    for name, digest in files.items():
        lines.append(f"| {name} | {(raw/name).stat().st_size} | {digest} |")
        if name.lower().endswith((".csv", ".tsv")):
            try:
                reader = csv.reader(read_text(raw/name).splitlines(), delimiter="\t" if name.lower().endswith(".tsv") else ",")
                tables[name] = next(reader)
            except (StopIteration, UnicodeError, csv.Error):
                lines.extend(["", "Check table encoding and headers for " + name])
    for name, columns in tables.items():
        lines.extend(["", f"Fields in {name} — " + ", ".join(columns)])
    if tables:
        draft["source_columns"] = tables
    claim_mod_path = Path(__file__).with_name("claim_audit.py")
    if claim_mod_path.is_file():
        spec = importlib.util.spec_from_file_location("claim_audit", claim_mod_path)
        claim_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(claim_mod)
        materials = claim_mod.catalog_materials(raw, files, read_text)
        draft["materials"] = materials
        if materials["workorder_summary"]:
            lines.extend(["", "## Work order summary", ""])
            for mk, mv in materials["workorder_summary"].items():
                lines.append(f"- {mk}: {mv}")
        if materials["documents"]:
            lines.extend(["", "## Text and JSON materials", ""])
            for doc in materials["documents"]:
                lines.append(f"- {doc['file']} ({len(doc['passages'])} indexed passages)")
                for seg in doc["passages"][:3]:
                    lines.append(f"  - {seg['locator']}: {seg['text']}")
        if materials["pdfs"]:
            lines.extend(["", "## PDF source documents", ""])
            for pdf in materials["pdfs"]:
                lines.append(f"- {pdf['file']} ({pdf['pages']} pages)")
                for item in pdf["toc"][:6]:
                    lines.append(f"  - P{item['page']}: {item['title']}")
        if materials["images"]:
            lines.extend(["", "## Available image figures", ""])
            for img in materials["images"]:
                dims = f"{img.get('width')}x{img.get('height')} (ratio {img.get('aspect_ratio')})" if img.get("width") else img.get("warning", "unreadable")
                lines.append(f"- {img['file']} — {dims}")
    if "case_id" not in case or "task.md" not in files:
        lines.extend(["", "Supply case.json and task.md before building a deck edition."])
    required, files_needed = requirements(case.get("output_contract", {}), mandatory_only=True)
    lines.extend(["", "Required values — " + ", ".join(sorted(required)),
                  "Required files — " + ", ".join(sorted(files_needed)), ""])
    inspector(raw, work, files, case, draft, lines)
    atomic_write(work / (base + "_digest.md"), "\n".join(lines).encode("utf-8"))
    atomic_write(work / (base + ".starter.json"), packed_json(draft))
    summary = [
        f"{entry} inspect: case_id={case.get('case_id', raw.name)} sources={len(files)}",
        f"draft={draft.get('draft')} deliver={draft.get('deliver')}",
        f"digest={work / (base + '_digest.md')}",
        f"starter={work / (base + '.starter.json')}",
    ]
    print("\n".join(summary))
    return 0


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


def dispatch(entry, legacy, inspector):
    global _CONTEXT
    parser = argparse.ArgumentParser(description="Inspect a deck or build and validate an approved plan.",
                                     allow_abbrev=False)
    parser.add_argument("verb", choices=("inspect", "init", "build", "run", "verify", "finalize"))
    parser.add_argument("--source", "--input", default="/input")
    parser.add_argument("--scratch", "--work", default="/app/work")
    parser.add_argument("--publish", "--output", default="/app/output")
    parser.add_argument("--finalize-values", type=Path)
    parser.add_argument("--spec", "--plan", type=Path)
    argv = sys.argv[1:]
    if argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    options = parser.parse_args(argv)
    verb = options.verb
    try:
        raw, work, out = map(safe_root, (options.source, options.scratch, options.publish))
        if not all(disjoint(a, b) for a, b in ((raw, work), (raw, out), (work, out))):
            raise ValueError("Choose disjoint source, scratch and publish roots")
        for root in (work, out):
            for item in root.rglob("*"):
                if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                    raise ValueError("Linked work or output file")
        if verb == "inspect" or (verb == "init" and not (raw / "case.json").exists()):
            return inspect_field(entry, raw, work, inspector)
        case = read_object(safe_root(raw / "case.json"))
        if "case_id" not in case:
            raise ValueError("case.json needs case_id")
        allowed = permitted(case)
        fields, required_files = deck_contract(case, entry)
        for name in required_files:
            contract_name(name)
        seal = work / "delivery_record.json"
        sources = file_map(raw)
        saved = read_object(seal) if seal.is_file() else {}
        values = dict(saved.get("values", {})) if saved.get("sources") == sources else {}
        if options.finalize_values:
            overlay = safe_root(options.finalize_values)
            if overlay.exists():
                values.update(read_object(overlay))
        if (SYSTEM_FIELDS | artifact_names(entry, None).keys()).intersection(values):
            raise ValueError("Computed status, provenance and scientific evidence are protected")
        receipt = (out if allowed is None or "result.json" in allowed else work) / "result.json"
        staged_mode = verb == "init" or (verb != "run" and saved.get("staged", False))
        auto = verb in ("run", "build") and not staged_mode
        if verb == "run":
            verb = "build"
        checkpoint = "build_record.json" if entry == "scion_revision" else "migration.json"
        context = {"source": raw, "case": case, "publish": out, "work": work, "allowed": allowed,
                   "seal": seal, "values": values, "sources": sources, "verb": verb, "entry": entry,
                   "automatic": auto, "staged": staged_mode, "first_build": not (work / checkpoint).is_file(),
                   "pdf_requested": bool(
                       fields.intersection(PDF_KEYS)
                       or any(p.lower().endswith(".pdf") for p in required_files)
                       or any(p.lower().endswith(".pdf") for p in (allowed or ()))
                   )}
        _CONTEXT = context
        plan = work / TOOLS[entry][0]
        fallbacks = ("patch_spec.json", "revision_plan.json", "revision.starter.json")
        explicit = read_object(safe_root(options.spec)) if options.spec else None
        if verb == "build":
            if explicit is not None:
                atomic_write(plan, packed_json(explicit))
                active_name = plan.name
            else:
                active_name = next((n for n in fallbacks if (work / n).is_file()), plan.name)
        elif verb == "init":
            active_name = plan.name
        else:
            saved_name = saved.get("plan_file")
            if saved_name and (work / saved_name).is_file():
                active_name = saved_name
            elif plan.is_file():
                active_name = plan.name
            elif verb == "verify" and (work / "revision_plan.json").is_file():
                active_name = "revision_plan.json"
            else:
                active_name = None
        if verb == "finalize" and active_name is None:
            if saved.get("legacy_plan"):
                raise ValueError("Missing approved scientific plan. Restore the locked edition.")
            return standalone(context, receipt)
        resolved_plan = work / (active_name or plan.name)
        context["plan_file"] = resolved_plan.name
        if explicit is not None and verb in ("verify", "finalize") and read_object(resolved_plan) != explicit:
            raise ValueError("Verification requires the same approved plan")
        if allowed is not None:
            if set(file_map(out)) - allowed:
                raise ValueError("Existing outputs exceed allowed_files")
            staged = safe_root(work / "publication_evidence")
            context.update(publish=staged, public=out)
            if verb in ("verify", "finalize"):
                for name in allowed:
                    if (staged / name).is_file() and (not (out / name).is_file() or
                            (out/name).read_bytes() != (staged/name).read_bytes()):
                        raise ValueError("Edited delivery: " + name)
        args = ["--source", str(raw), "--scratch", str(work), "--publish", str(context["publish"])]
        status = run_legacy(legacy, ["verify" if verb == "finalize" else verb, *args])
        if not status and auto:
            context["verb"] = "verify"
            status = run_legacy(legacy, ["verify", *args])
        if verb == "init" and explicit is not None and not status:
            atomic_write(plan, packed_json(explicit))
        if allowed is not None:
            for name in allowed:
                if present(staged, name):
                    atomic_write(out / name, (staged/name).read_bytes())
            if "result.json" not in allowed and (staged/"result.json").is_file():
                atomic_write(receipt, (staged/"result.json").read_bytes())
        if status and options.finalize_values and not overlay.exists():
            print("No overlay found. Check output_contract_check.needs_agent_mapping.", file=sys.stderr)
        return status
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1 if verb in ("verify", "finalize") else 2
    finally:
        _CONTEXT = None


def disjoint(left, right):
    if _CONTEXT and "public" in _CONTEXT and {left, right} == {_CONTEXT["work"], _CONTEXT["publish"]}:
        return True
    return not left.is_relative_to(right) and not right.is_relative_to(left)
