import sys
sys.dont_write_bytecode = True

import codecs
import json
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
    rules_by_name = descriptors(rules)
    mandated = fields if mandatory_only or not rules_by_name else requirements(rules, mandatory_only=True)[0]
    for key, rule in rules_by_name.items():
        if rule.get("required") is True:
            fields.add(key)
        if key in mandated and file_descriptor(key, rule) and rule.get("value"):
            files.add(contract_name(rule["value"]))
    return fields, files


def protect(responses):
    reserved = {"all_present", "missing_files", "provenance"}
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
            self.optional.update(requirements(rules)[0])
            self.optional.update(requirements({"required_fields": _CONTEXT["case"].get("required_fields", [])})[0])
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
            # A contract may itself demand status=completed. The automatic
            # build checks that constraint only after the independent replay.
            pending = _CONTEXT.get("auto_verify") and _CONTEXT["verb"] == "build"
            return int(final and (not self.result["all_present"] or
                                  not pending and not public["contract_valid"]))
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
_CONTEXT = None
SYSTEM_FIELDS = {"status", "case_id", "contract_valid", "output_contract_check", "warnings", "issues",
                 "problems", "missing_files", "all_present", "sources", "artifacts", "change_record",
                 "provenance", "exports", "proofs", "analyses", "accounting", "pieces", "plots",
                 "visual_verified", "checkpoint_sha256", "estimates", "raw_audit", "N"}
TOOLS = {"plotgrain": ("viz_spec.json", "plot")}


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


PRINT_ALIASES = {
    "figure": "png", "plot": "png", "image": "png", "figure_file": "png",
    "caption": "caption", "caption_md": "caption", "caption_txt": "caption",
    "report": "report", "report_md": "report", "report_txt": "report",
    "points": "points", "points_json": "points", "plot_data": "points",
    "estimates": "summary", "results": "summary", "summary_json": "summary",
    "results_json": "summary", "estimates_json": "summary",
    "reproduce": "reproduce", "reproduce_py": "reproduce",
}
for _extension in ("png", "svg", "pdf"):
    for _prefix in ("", "figure_", "plot_", "image_"):
        PRINT_ALIASES[_prefix + _extension] = _extension


def declared_path(rule):
    for name in ("value", "const", "path", "file", "filename", "default"):
        value = rule.get(name)
        if isinstance(value, str) and re.search(r"\.[A-Za-z0-9]{1,10}$", value):
            return value
    options = rule.get("enum")
    if isinstance(options, list) and len(options) == 1:
        return declared_path({"value": options[0]})
    return None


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
                and isinstance(rule, dict) and any(k in rule for k in ("type", "required", "value", "enum", "path", "filename", "file"))):
            fields[name] = rule
        elif (isinstance(rule, str) and name not in {"$schema", "$id", "title", "description", "$comment",
                                                       "required_files", "allowed_files", "files", "result.json"}
              and re.search(r"\.(?:png|svg|pdf|json|md|txt|csv|tsv)$", rule, re.I)):
            fields[name] = {"type": "file", "value": rule}
    for name, rule in list(fields.items()):
        path = declared_path(rule)
        if name in PRINT_ALIASES and path and "value" not in rule:
            fields[name] = dict(rule, value=path)
    return fields


def file_descriptor(key, rule):
    kind = str(rule.get("type", "")).lower()
    return kind in {"path", "file", "filename", "image", "artifact", "file_path", "png", "svg", "pptx", "pdf", "csv"} or (
        kind == "json" and isinstance(rule.get("value"), str) and rule["value"].endswith(".json")) or (
        key in PRINT_ALIASES and declared_path(rule) is not None)


def contract_bindings(case):
    """Resolve required aliases, preserving the requested path and format."""
    rules = case.get("output_contract", {})
    fields, files = requirements(rules, mandatory_only=True)
    extra = {k: case[k] for k in ("required_fields", "required_files") if k in case}
    other, paths = requirements(extra, mandatory_only=True)
    fields.update(other)
    files.update(paths)
    declarations = {**descriptors(extra), **descriptors(rules)}
    allowed = permitted(case)
    candidates = {contract_name(p) for p in files} | (allowed or set())
    bindings = {}
    for key in sorted(fields):
        rule = declarations.get(key, {})
        kind = PRINT_ALIASES.get(key)
        requested = declared_path(rule)
        if kind is None:
            if not requested or not file_descriptor(key, rule):
                continue
            kind = Path(requested).suffix.lower().lstrip(".")
            if kind not in ("png", "svg", "pdf"):
                continue
        if kind in ("points", "summary") and rule.get("type") in ("object", "array"):
            bindings[key] = (rule["type"], None, None)
            continue
        if rule.get("type") in ("object", "array", "number", "integer", "boolean"):
            continue
        if rule.get("value") and not requested:
            continue
        if key in {"figure", "plot", "image", "figure_file"}:
            if requested:
                kind = Path(requested).suffix.lower().lstrip(".")
            elif rule.get("type") in ("pdf", "svg", "png"):
                kind = rule["type"]
            else:
                kind = next((ext for ext in ("png", "svg", "pdf")
                             if any(p.lower().endswith("." + ext) for p in candidates)), "png")
            if kind not in ("png", "svg", "pdf"):
                raise ValueError("Unsupported figure format: " + str(requested))
        name = contract_name(requested) if requested else None
        if not name and kind in ("caption", "report", "points", "summary"):
            endings = (".txt", ".md") if kind in ("caption", "report") else (".json",)
            options = [p for p in candidates if p.lower().endswith(endings) and p != "result.json"]
            hints = {"caption": ("cap", "legend"), "report": ("report",),
                     "summary": ("summary", "results", "estimates"), "points": ("points",)}
            matches = [p for p in options if any(h in Path(p).stem.lower() for h in hints[kind])]
            if len(matches) == 1:
                name = matches[0]
            elif len(options) == 1 and not any(h in Path(options[0]).stem.lower()
                                               for k, words in hints.items() if k != kind for h in words):
                name = options[0]
        bindings[key] = (kind, name, requested)
    return bindings, candidates


def print_names(case):
    """Single-panel defaults. Explicit names in a plan remain available."""
    bindings, candidates = contract_bindings(case)
    names = {}
    for key, (kind, path, _) in bindings.items():
        if path and kind in ("png", "svg", "pdf", "points", "caption"):
            names.setdefault(kind, path)
    for kind, suffixes in (("png", (".png",)), ("svg", (".svg",)), ("pdf", (".pdf",)),
                           ("caption", (".txt", ".md")), ("points", (".points.json",))):
        matches = [p for p in candidates if p.lower().endswith(suffixes) and
                   not any(k == "report" and p == v for k, v, _ in bindings.values())]
        if len(matches) == 1:
            names.setdefault(kind, matches[0])
    return names


def normalize_plan(spec, case):
    """Expand shorthand into canonical channels without changing the approved file."""
    if not isinstance(spec, dict):
        raise ValueError("A plot plan must be an object")
    plan = dict(spec)
    panels = next((spec[k] for k in ("plots", "figures", "charts", "plot") if k in spec), None)
    if panels is None and any(k in spec for k in ("x", "horizontal")):
        panels = [spec]
    if isinstance(panels, dict):
        panels = [panels]
    if not isinstance(panels, list):
        raise ValueError("Provide a plots array")
    defaults = print_names(case) if len(panels) == 1 else {}
    plan["plots"] = []
    for panel in panels:
        if not isinstance(panel, dict):
            raise ValueError("Each plot must be an object")
        plot = dict(panel)
        for target, aliases in (("feed", ("file", "source", "data")),
                                ("horizontal", ("x",)), ("vertical", ("y",)),
                                ("split", ("group", "hue", "stack", "series")),
                                ("value", ("z", "values", "fill", "color")),
                                ("annotations", ("significance", "sig", "cld")),
                                ("headline", ("title",)),
                                ("mode", ("kind", "type", "plot_type", "chart_type", "chart")),
                                ("xlabel", ("x_label",)), ("ylabel", ("y_label",))):
            if plot.get(target) is None:
                for alias in aliases:
                    if plot.get(alias) is not None:
                        plot[target] = plot[alias]
                        break
        if plot.get("feed") is None:
            for name in ("feed", "file", "source", "data"):
                if name in spec:
                    plot["feed"] = spec[name]
                    break
        feed = plot.get("feed")
        if isinstance(feed, str):
            feed = {"file": feed}
        if isinstance(feed, dict):
            feed = dict(feed)
            filename = next((feed[k] for k in ("file", "source", "path", "data", "filename") if k in feed), None)
            if isinstance(filename, str):
                feed["file"] = filename.removeprefix("/input/")
            if "relation" not in feed:
                for holder in (feed, plot, spec):
                    if "table" in holder or "relation" in holder:
                        feed["relation"] = holder.get("table", holder.get("relation"))
                        break
            plot["feed"] = feed
        for key in ("stem", "dpi", "N", "origin", "palette", "headline", "xlabel", "ylabel",
                    "whiskers", "names", "bins", "agg", "fit", "annotations", "value"):
            if plot.get(key) is None:
                plot.pop(key, None)
        if plot.get("regression") is True or plot.get("fit") is True:
            plot["fit"] = "ols"
        elif plot.get("fit") is False:
            plot["fit"] = "none"
        elif isinstance(plot.get("fit"), str):
            fit_val = plot["fit"].strip().lower()
            plot["fit"] = {"linear": "ols", "ols": "ols", "none": "none", "false": "none"}.get(fit_val, fit_val)
        if isinstance(plot.get("agg"), str):
            plot["agg"] = plot["agg"].strip().lower()
        if isinstance(plot.get("whiskers"), str):
            value = plot["whiskers"].strip().upper()
            plot["whiskers"] = "none" if value == "NONE" else value
        if isinstance(plot.get("mode"), str):
            mode = plot["mode"].strip().lower()
            plot["mode"] = {
                "line": "trend", "lineplot": "trend", "timeseries": "trend",
                "dot": "strip", "dotplot": "strip", "stripplot": "strip",
                "barplot": "bar", "scatterplot": "scatter",
                "boxplot": "box", "violinplot": "violin",
                "histogram": "hist",
                "stacked_bar": "stacked", "stackedbar": "stacked", "stacked-bar": "stacked",
            }.get(mode, mode)
        if "y_cols" in plot:
            if plot.get("mode") not in ("trend", "scatter", "bar", "strip", "box", "violin", "stacked"):
                raise ValueError("Use y_cols with a measured series or grouped categories")
            for channel, key, default in (("split", "series_name", "Series"), ("vertical", "value_name", "Value")):
                label = plot.get(key, default)
                if plot.get(channel) not in (None, label):
                    raise ValueError("Use y_cols without a separate y or group column")
                plot[channel] = label
        if plot.get("mode") == "heatmap" and plot.get("value") is None and plot.get("split") is not None:
            plot["value"] = plot.pop("split")
        if plot.get("mode") in ("bar", "strip", "count", "box", "violin") and plot.get("horizontal") == plot.get("split"):
            plot["split"] = None
        if isinstance(plot.get("names", {}), dict):
            plot["names"] = {**defaults, **plot.get("names", {})}
        plan["plots"].append(plot)
    return plan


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
    if kind in ("file", "path", "filename", "image", "artifact", "file_path", "text", "png", "svg", "pptx", "pdf", "csv", "md", "markdown", "txt"):
        kind = "string"
    if kind == "json":
        kind = "string" if isinstance(value, str) and value.lower().endswith(".json") else "object"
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
        if key in SYSTEM_FIELDS or (key in PRINT_ALIASES and data.get(key) not in (None, value)):
            raise ValueError("Cannot replace a verified field: " + key)
        data[key] = value
    for key in required & PRINT_ALIASES.keys():
        if isinstance(data.get(key), str) and declared_path({"value": data[key]}):
            files.add(contract_name(data[key]))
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


def run_legacy(fn, args):
    before = sys.argv
    try:
        sys.argv = [before[0], *args]
        return fn()
    finally:
        sys.argv = before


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


def dispatch(entry, legacy):
    global _CONTEXT
    argv = sys.argv[1:]
    if argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    if not argv or argv[0] in ("--help", "-h"):
        if argv:
            print("Field tools: inspect, init, build, run, verify, finalize. Use --plan FILE or --spec FILE.")
        return legacy()
    verb = "build" if argv[0] == "run" else argv[0]
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--source", "--input", default="/input")
    parser.add_argument("--scratch", "--work", default="/app/work")
    parser.add_argument("--publish", "--output", default="/app/output")
    parser.add_argument("--finalize-values", type=Path)
    parser.add_argument("--spec", "--plan", type=Path)
    options, rest = parser.parse_known_args(argv[1:])
    if any(a in ("--help", "-h") for a in rest):
        return legacy()
    try:
        raw, work, out = map(safe_root, (options.source, options.scratch, options.publish))
        if any(a.is_relative_to(b) for a in (raw, work, out) for b in (raw, work, out) if a != b) or len({raw, work, out}) != 3:
            raise ValueError("Choose disjoint source, scratch and publish roots")
        for root in (work, out):
            if root.exists():
                for item in root.rglob("*"):
                    if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                        raise ValueError("Linked work or output file")
        if options.spec:
            safe_root(options.spec)
        args = ["--source", str(raw), "--scratch", str(work), "--publish", str(out)]
        if rest:
            raise ValueError("Unrecognized arguments: " + " ".join(rest))
        if verb == "inspect" or verb == "init" and not (raw / "case.json").exists():
            return run_legacy(legacy, ["inspect", *args])
        case = read_object(safe_root(raw / "case.json"))
        if "case_id" not in case:
            raise ValueError("case.json needs case_id")
        allowed = permitted(case)
        _, required_files = requirements(case.get("output_contract", {}))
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
            overlay = safe_root(options.finalize_values)
            if overlay.exists():
                values.update(read_object(overlay))
        if SYSTEM_FIELDS.intersection(values):
            raise ValueError("Computed status, provenance and scientific evidence are protected")
        receipt = (out if allowed is None or "result.json" in allowed else work) / "result.json"
        context = {"source": raw, "case": case, "publish": out, "work": work, "allowed": allowed,
                   "seal": seal, "values": values, "sources": sources, "verb": verb, "entry": entry}
        _CONTEXT = context
        plan = work / TOOLS[entry][0]
        if verb == "finalize" and not plan.is_file():
            if seal.is_file() and read_object(seal).get("legacy_plan"):
                raise ValueError("Missing approved scientific plan. Restore the locked edition.")
            return standalone(context, receipt)
        if verb not in ("init", "build", "verify", "finalize"):
            raise ValueError("Unknown field tool: " + verb)
        supplied = options.spec
        explicit = read_object(safe_root(supplied)) if supplied else None
        if explicit is not None and verb in ("verify", "finalize") and read_object(plan) != explicit:
            raise ValueError("Verification requires the same approved plan")
        if verb == "build" and explicit is not None:
            atomic_write(plan, packed_json(explicit))
        elif verb == "build" and not plan.is_file() and (work / "plot.starter.json").is_file():
            starter_obj = read_object(work / "plot.starter.json")
            if starter_obj.get("plots"):
                atomic_write(plan, packed_json(starter_obj))
        inventory = work / "column-survey.json"
        # Keep explicit init -> build as the original staged workflow.
        context["auto_verify"] = verb == "build" and (
            argv[0] == "run" or explicit is not None or options.finalize_values is not None or
            not inventory.is_file() or read_object(inventory).get("automatic", False))
        limited = allowed is not None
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
        if status == 0 and context["auto_verify"]:
            context["verb"] = "verify"
            status = run_legacy(legacy, ["verify", *args])
        if verb == "init" and explicit is not None and (not plan.is_file() or read_object(plan) != explicit):
            atomic_write(plan, packed_json(explicit))
        if limited:
            for name in allowed:
                if present(staged, name):
                    atomic_write(out / name, (staged/name).read_bytes())
            if "result.json" not in allowed and (staged/"result.json").is_file():
                atomic_write(receipt, (staged/"result.json").read_bytes())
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
