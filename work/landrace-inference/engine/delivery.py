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
        if file_descriptor(key, rule) and rule.get("value") and key in fields and rule.get("required", True):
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
            pending = _CONTEXT.get("automatic") and _CONTEXT["verb"] == "build"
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
import importlib.util
import json

_CONTEXT = None
SYSTEM_FIELDS = {"status", "case_id", "contract_valid", "output_contract_check", "warnings", "issues",
                 "problems", "missing_files", "all_present", "sources", "artifacts", "change_record",
                 "provenance", "exports", "proofs", "analyses", "accounting", "pieces", "plots",
                 "visual_verified", "checkpoint_sha256", "estimates", "raw_audit", "raw_quality_counts",
                 "derived_quality_counts", "primary_question", "exploratory_family_size"}
TOOLS = {"landrace_inference": ("stat_spec.json", "trial", "Cultivar roles, estimands and contrasts")}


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
            fields.update({k: v for k, v in obj.items() if isinstance(v, dict)})
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, dict) and ("key" in item or "name" in item):
                    fields[item.get("key", item.get("name"))] = item
    for name, rule in rules.items():
        if isinstance(rule, str) and name in TRIAL_FILES and PurePosixPath(rule).suffix:
            fields[name] = {"type": "path", "value": rule}
        if (name not in {"result", "result.json", "result_json", "result_schema", "required_files",
                         "allowed_files", "properties", "fields", "required_fields", "files"}
                and isinstance(rule, dict) and any(k in rule for k in ("type", "required", "value", "enum", "path", "filename"))):
            fields[name] = rule
    return fields


TRIAL_FILES = {
    **dict.fromkeys(("estimates", "estimates_json", "results", "results_json", "summary_json",
                     "estimate_file", "analysis_results"), "estimates.json"),
    **dict.fromkeys(("report", "report_md", "report_file", "interpretation"), "interpretation.md"),
    **dict.fromkeys(("caption", "caption_md"), "caption.md"),
    "figure": "figures/trial_01.svg", "figure_svg": "figures/trial_01.svg",
    "figure_png": "figures/trial_01.png", "figure_pdf": "figures/trial_01.pdf",
    "cleaned_file": "cleaned.csv", "cleaned_csv": "cleaned.csv", "cleaned_data": "cleaned.csv",
    "descriptives": "descriptives.csv", "descriptives_csv": "descriptives.csv",
    "assumptions_json": "assumptions.json", "evidence_json": "analysis_evidence.json",
    "analysis_json": "analysis_evidence.json", "posthoc_csv": "posthoc.csv",
    "results_csv": "estimates.csv", "estimates_csv": "estimates.csv",
}


def requested_path(rule):
    for name in ("value", "const", "path", "filename", "file", "default"):
        if isinstance(rule.get(name), str) and rule[name]:
            return rule[name]
    options = rule.get("enum")
    if isinstance(options, list) and len(options) == 1 and isinstance(options[0], str):
        return options[0]


def render_trial(svg, suffix):
    from contextlib import redirect_stdout
    with redirect_stdout(sys.stderr):
        try:
            import pymupdf as pdf
        except ImportError:
            try:
                import fitz as pdf
            except ImportError as exc:
                raise ValueError("Matplotlib or PyMuPDF is required for the requested " + suffix + " export") from exc
    with pdf.open(stream=svg, filetype="svg") as doc:
        if suffix == ".pdf":
            return doc.convert_to_pdf()
        return doc[0].get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False).tobytes("png")


def compact_analysis(fit, nested=False):
    """Strip per-row bulk arrays from receipt copies while keeping all statistical metrics verifiable."""
    if not isinstance(fit, dict):
        return fit
    out = {}
    for key, value in fit.items():
        if key in ("members", "records"):
            continue
        if key == "excluded_records":
            out["excluded_count"] = len(value)
            continue
        if key == "pairs":
            out["pair_count"] = len(value)
            continue
        if key == "cooks_d":
            out["max_cooks_d"] = max(value) if value else None
            cutoff = fit.get("influence_cutoff")
            if cutoff is not None:
                ids = fit.get("records") or list(range(1, len(value) + 1))
                flagged = [rec for rec, val in zip(ids, value) if val > cutoff]
                out["flagged_influence_count"] = len(flagged)
                out["flagged_influence_records"] = flagged[:20]
            continue
        if key == "refit" and isinstance(value, dict):
            compact_refit = {}
            for rk, rv in value.items():
                if rk == "excluded_records":
                    compact_refit["excluded_count"] = len(rv)
                    compact_refit["excluded_records"] = rv[:20]
                else:
                    compact_refit[rk] = rv
            out[key] = compact_refit
            continue
        if key in ("outlier_sensitivity", "duplicate_sensitivity") and isinstance(value, dict):
            sub = compact_analysis(value, nested=True)
            if "removed_records" in value:
                sub["removed_count"] = len(value["removed_records"])
                sub["removed_records"] = value["removed_records"][:20]
            if "flagged_values" in value:
                sub["flagged_values"] = value["flagged_values"][:10]
            out[key] = sub
            continue
        out[key] = value
    if not nested:
        out["evidence_file"] = "analysis_evidence.json"
    return out


def compact_analyses(answers):
    return {name: compact_analysis(fit) for name, fit in answers.items()}


def estimate_fields(fit):
    """One scalar estimand per row. Full multivariable fits remain in estimates_json."""
    method = fit.get("method", fit.get("primary"))
    test = fit.get(method, {})
    test = test if isinstance(test, dict) else {}
    term = (fit.get("predictors") or [k for k in fit.get("coefficients", {}) if k != "intercept"] or [None])[0]

    def scalar(key, fallback=None):
        value = fit.get(key, test.get(key, fallback))
        return value.get(term) if isinstance(value, dict) else value

    estimate = next((fit[k] for k in ("difference", "mean_difference", "r", "rd", "mean")
                     if fit.get(k) is not None), scalar("coefficients"))
    effect = next((k for k in ("hedges_g", "cliffs_delta", "rank_biserial_r", "hedges_gz",
                               "cohens_dz", "eta_squared", "epsilon_squared", "cramers_v",
                               "odds_ratio", "r_squared", "r") if fit.get(k) is not None), None)
    if estimate is None and effect:
        estimate = fit[effect]
    interval = scalar("ci95", fit.get("difference_ci95", fit.get("rd_ci95"))) or [None, None]
    return dict(estimate=estimate, ci_low=interval[0], ci_high=interval[1],
                effect_size=fit.get(effect), effect_name=effect,
                statistic=scalar("statistic"), df=scalar("df", fit.get("residual_df")),
                p=scalar("p"), holm_p=fit.get("exploratory_holm", fit.get("holm")),
                unit=fit.get("unit") or "unit unspecified", term=term)


def bind_products(case, products, answers, dataset, report, primary_question=None,
                  compact_answers=None, file_bindings=None, figure_renderer=None):
    """Materialize contract aliases before allowlist filtering, sealing and independent replay."""
    rules = case.get("output_contract", {})
    required, files = requirements(rules, mandatory_only=True)
    extra = {k: case[k] for k in ("required_fields", "required_files") if k in case}
    keys, paths = requirements(extra, mandatory_only=True)
    required.update(keys)
    files.update(paths)
    descriptors_by_key = {**descriptors(extra), **descriptors(rules)}
    allowed = permitted(case)
    targets = files | (allowed or set())
    bindings = {}
    receipt_answers = compact_answers if compact_answers is not None else answers
    estimates = packed_json(receipt_answers)
    if primary_question is None:
        primary_question = next((name for name, fit in answers.items() if fit.get("status") != "unavailable"),
                                next(iter(answers), None))
    if primary_question is not None and primary_question not in answers:
        raise ValueError("Unknown primary_question")
    index = list(answers).index(primary_question) + 1 if answers else 1
    figure_base = f"figures/trial_{index:02d}"

    def publish(path, content):
        if path == "result.json" or path in products and products[path] != content:
            raise ValueError("Conflicting delivery for " + path)
        if allowed is not None and path not in allowed:
            raise ValueError("Requested file is outside allowed_files: " + path)
        products[path] = content

    def caption_bytes():
        question, fit = primary_question, answers[primary_question]
        method = fit.get("method", fit.get("primary"))
        detail = fit.get("reason") or fit.get("direction") or "See the report for exclusions and uncertainty."
        return f"{question} — {method}, N = {fit['n']}. {detail}\n".encode("utf-8")

    def render_chart(suffix):
        if figure_renderer is not None:
            rendered = figure_renderer(suffix)
            if rendered is not None:
                return rendered
        svg = products.get(figure_base + ".svg")
        if not svg:
            return None
        return svg if suffix == ".svg" else render_trial(svg, suffix)

    def estimates_table():
        import csv
        import io
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\n")
        columns = ["estimate", "ci_low", "ci_high", "effect_size", "statistic", "df", "p",
                   "holm_p", "unit", "effect_name", "term"]
        writer.writerow(["question", "method", "n", *columns, "estimates_json"])
        for question, fit in answers.items():
            fields = estimate_fields(fit)
            if isinstance(fields["df"], list):
                fields["df"] = ", ".join(map(str, fields["df"]))
            writer.writerow([question, fit.get("method", fit.get("primary")), fit["n"],
                             *(fields[key] for key in columns),
                             json.dumps(fit, ensure_ascii=False, allow_nan=False, sort_keys=True)])
        return stream.getvalue().encode("utf8")

    if file_bindings:
        if not isinstance(file_bindings, dict):
            raise ValueError("file_bindings must be an object mapping target path to standard artifact")
        for target_raw, source_raw in file_bindings.items():
            target = contract_name(target_raw)
            source_name = str(source_raw).strip()
            suffix = PurePosixPath(target).suffix.lower()
            if source_name in products:
                publish(target, products[source_name])
            elif source_name in ("estimates.json", dataset):
                publish(target, estimates)
            elif source_name == "estimates.csv":
                publish(target, estimates_table())
            elif source_name == "caption.md":
                publish(target, caption_bytes())
            elif source_name in ("figure", "primary_figure") and suffix in (".svg", ".png", ".pdf"):
                content = render_chart(suffix)
                if not content:
                    raise ValueError("Requested figure is unavailable: " + target)
                publish(target, content)
            else:
                raise ValueError("Unknown file_bindings source: " + source_name)

    for key in sorted(required & TRIAL_FILES.keys()):
        rule = descriptors_by_key.get(key, {})
        kind, requested = rule.get("type"), requested_path(rule)
        source = TRIAL_FILES[key]
        if source == "estimates.json" and (kind in ("object", "array") or
                kind == "json" and not requested and key != "summary_json"):
            bindings[key] = ([dict(fit, name=name) for name, fit in receipt_answers.items()]
                             if kind == "array" else receipt_answers)
            continue
        if source == "estimates.json":
            source = dataset
        elif source == "interpretation.md":
            source = report
        if key == "figure" and kind in ("png", "svg", "pdf"):
            source = figure_base + "." + kind
        elif source.startswith("figures/"):
            source = figure_base + PurePosixPath(source).suffix
        if key in ("estimates", "results") and kind == "csv":
            source = "estimates.csv"
        if not requested and source not in targets:
            candidates = {name for name in targets if name != "result.json" and
                          PurePosixPath(name).suffix.lower() == PurePosixPath(source).suffix.lower()
                          and (name not in products or products.get(source) == products[name])}
            if len(candidates) == 1:
                requested = candidates.pop()
        name = contract_name(requested or source)
        suffix = PurePosixPath(name).suffix.lower()
        if source.startswith("figures/"):
            if suffix not in (".svg", ".png", ".pdf"):
                raise ValueError("Requested figure is unavailable: " + name)
            if key != "figure" and suffix != PurePosixPath(source).suffix:
                raise ValueError("Figure extension disagrees with " + key)
            content = render_chart(suffix)
            if not content:
                raise ValueError("Requested figure is unavailable: " + name)
        elif source in (dataset, "estimates.csv") and suffix in (".json", ".csv"):
            content = estimates if suffix == ".json" else estimates_table()
        elif source == "caption.md" and suffix in (".md", ".txt"):
            content = caption_bytes()
        elif source in products and suffix == PurePosixPath(source).suffix.lower():
            content = products[source]
        else:
            raise ValueError("Cannot produce " + name + " from " + source)
        publish(name, content)
        bindings[key] = requested or name

    # A file-only contract can request standard products under custom names or subdirectories.
    for path in sorted(files - products.keys() - {"result.json"}):
        target = contract_name(path)
        if allowed is not None and target not in allowed:
            continue
        p = PurePosixPath(target)
        stem, suffix = p.stem.lower(), p.suffix.lower()
        content = None
        if suffix in (".md", ".txt") and any(w in stem for w in ("caption", "legend")):
            content = caption_bytes()
        elif suffix == ".md" and any(w in stem for w in ("report", "summary", "interpretation", "analysis", "finding", "result", "narrative")):
            content = products.get(report)
        elif suffix == ".json":
            if any(w in stem for w in ("evidence", "audit", "quality")) and "analysis_evidence.json" in products:
                content = products["analysis_evidence.json"]
            elif any(w in stem for w in ("assumption", "diagnostic")) and "assumptions.json" in products:
                content = products["assumptions.json"]
            elif any(w in stem for w in ("estimate", "result", "summary", "stat", "finding")):
                content = estimates
        elif suffix == ".csv":
            if any(w in stem for w in ("clean", "processed")) and "cleaned.csv" in products:
                content = products["cleaned.csv"]
            elif any(w in stem for w in ("raw", "snapshot")) and "raw_snapshot.csv" in products:
                content = products["raw_snapshot.csv"]
            elif any(w in stem for w in ("quality", "issue", "flag", "audit")) and "row_quality.csv" in products:
                content = products["row_quality.csv"]
            elif any(w in stem for w in ("desc", "profile")) and "descriptives.csv" in products:
                content = products["descriptives.csv"]
            elif any(w in stem for w in ("posthoc", "pairwise")) and "posthoc.csv" in products:
                content = products["posthoc.csv"]
            elif any(w in stem for w in ("estimate", "result", "summary", "stat", "table")):
                content = estimates_table()
        elif suffix == ".py" and any(w in stem for w in ("reproduce", "replay", "analysis", "run", "script")):
            content = products.get("reproduce.py")
        elif suffix in (".svg", ".png", ".pdf"):
            content = render_chart(suffix)
        if content is not None:
            publish(target, content)
    return bindings


def file_descriptor(key, rule):
    kind = str(rule.get("type", "")).lower()
    if key in TRIAL_FILES and kind not in {"object", "array", "number", "integer", "boolean"}:
        return True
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
    if kind in ("file", "path", "filename", "image", "artifact", "file_path", "text", "png", "svg", "pptx", "pdf", "csv", "md", "markdown"):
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
        if "value" in rule and data.get(key) is None and key not in SYSTEM_FIELDS | TRIAL_FILES.keys():
            data[key] = rule["value"]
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
    data["uncertainty"] = data.get("uncertainty") or "Checks cover only the supplied input materials and recorded transformations."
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
    expected_set = set(expected or ())
    external = {k: v for k, v in data.get("artifacts", {}).items() if k not in expected_set}
    shadow = {"native": native, "legacy_plan": (context["work"] / TOOLS[context["entry"]][0]).is_file(),
              "digest": hashlib.sha256(packed_json(public)).hexdigest(),
              "sources": context["sources"], "values": context["values"],
              "external_artifacts": external}
    if context.get("trial_plan"):
        shadow["trial_plan"] = context["trial_plan"]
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
    if _CONTEXT.get("verb") == "verify":
        for name, expected_hash in (signed.get("external_artifacts") or {}).items():
            target = _CONTEXT["publish"] / contract_name(name)
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected_hash:
                raise ValueError("External contract artifact changed: " + name)
    return signed["native"]


def emit_cli_summary(verb, data, receipt_path, plan_path=None):
    """Print a concise 8-22 line operational summary so callers never face silent exits."""
    size = receipt_path.stat().st_size if receipt_path.is_file() else 0
    lines = [
        f"[landrace-inference] verb={verb} case_id={data.get('case_id')} status={data.get('status')} "
        f"contract_valid={data.get('contract_valid')} receipt_bytes={size}",
    ]
    analyses = data.get("analyses") or {}
    if isinstance(analyses, dict) and analyses:
        lines.append("Questions:")
        for idx, (qname, fit) in enumerate(analyses.items()):
            if idx >= 12:
                lines.append(f"  ... ({len(analyses) - 12} more questions; see analysis_evidence.json)")
                break
            fields = estimate_fields(fit) if isinstance(fit, dict) else {}
            est = fields.get("estimate")
            pval = fields.get("p")
            est_s = f"{est:.6g}" if isinstance(est, (int, float)) else "—"
            p_s = f"{pval:.6g}" if isinstance(pval, (int, float)) else "—"
            lines.append(f"  - {qname} | {fit.get('method', fit.get('primary', '?'))} | n={fit.get('n', 0)} | "
                         f"est={est_s} | p={p_s} | {fit.get('status', 'completed')}")
    check = data.get("output_contract_check") or {}
    if not data.get("contract_valid"):
        missing_fields = check.get("missing_fields") or []
        invalid_fields = check.get("invalid_fields") or []
        missing_files = check.get("missing_files") or []
        needs_map = check.get("needs_agent_mapping") or []
        lines.append("Contract incomplete:")
        if missing_fields:
            lines.append("  missing_fields: " + ", ".join(missing_fields))
        if invalid_fields:
            lines.append("  invalid_fields: " + ", ".join(invalid_fields))
        if missing_files:
            lines.append("  missing_files: " + ", ".join(missing_files))
        if needs_map:
            lines.append("  needs_agent_mapping: " + ", ".join(needs_map))
        plan_hint = f" --plan {plan_path}" if plan_path else ""
        lines.append(f"Next step: supply missing files or JSON values and run: finalize{plan_hint} --finalize-values /app/work/contract_values.json")
        print(
            f"Contract incomplete: missing_fields={missing_fields} invalid_fields={invalid_fields} missing_files={missing_files}",
            file=sys.stderr,
        )
    else:
        lines.append(f"Artifacts published ({len(data.get('artifacts') or {})}): " +
                     ", ".join(sorted((data.get("artifacts") or {}).keys())[:10]))
    print("\n".join(lines))


def run_legacy(fn, args):
    before = sys.argv
    try:
        sys.argv = [before[0], *args]
        return fn()
    finally:
        sys.argv = before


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


def dispatch(entry, legacy):
    global _CONTEXT
    argv = sys.argv[1:]
    if argv and argv[0].split("=")[0] == "--finalize-values":
        argv.insert(0, "finalize")
    parser = argparse.ArgumentParser(description="Inspect trial data, build and check a reviewed analysis.",
                                     allow_abbrev=False)
    parser.add_argument("verb", choices=("inspect", "init", "build", "run", "verify", "finalize",
                                        "analyze", "screen", "audit-only"))
    parser.add_argument("--source", "--input", default="/input")
    parser.add_argument("--scratch", "--work", default="/app/work")
    parser.add_argument("--publish", "--output", default="/app/output")
    parser.add_argument("--finalize-values", type=Path)
    plans = parser.add_mutually_exclusive_group()
    plans.add_argument("--plan", type=Path, help="Reviewed trial plan")
    plans.add_argument("--spec", type=Path, help="Detailed estimand specification or trial plan")
    options = parser.parse_args(argv)
    verb = options.verb
    try:
        raw, work, out = map(safe_root, (options.source, options.scratch, options.publish))
        if any(a.is_relative_to(b) for a in (raw, work, out) for b in (raw, work, out) if a != b) or len({raw, work, out}) != 3:
            raise ValueError("Choose disjoint source, scratch and publish roots")
        for root in (work, out):
            if root.exists():
                for item in root.rglob("*"):
                    if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
                        raise ValueError("Linked work or output file")
        args = ["--source", str(raw), "--scratch", str(work), "--publish", str(out)]
        if verb == "inspect" or verb == "init" and not (raw / "case.json").is_file():
            return invoke_specialist("trial_tools", ["inspect", *args])
        plan = work / "stat_spec.json"
        seal = work / "delivery_record.json"
        saved = read_object(seal) if seal.is_file() else {}
        trial = options.plan or work / "trial.plan.json"
        if not options.plan and not options.spec and verb in ("verify", "finalize", "audit-only") and saved.get("trial_plan"):
            trial = work / contract_name(saved["trial_plan"])
            if not trial.is_file():
                raise ValueError("Missing reviewed trial plan")
        explicit = read_object(safe_root(options.spec)) if options.spec else None
        if options.spec and (any(k in explicit for k in ("method", "column_roles", "analyses", "tests", "analysis"))
                             or any("method" in q for q in explicit.get("questions", []))):
            trial, explicit = options.spec, None
        use_trial = verb in ("screen", "analyze", "audit-only") or (
            verb in ("build", "run", "verify", "finalize") and explicit is None and
            (options.plan or trial.is_file() or not plan.is_file() and
             (verb in ("build", "run") or (work / "trial_seal.json").is_file())))
        trial_args = [*args]
        if options.plan or trial.is_file() and use_trial:
            trial_args.extend(["--plan", str(safe_root(trial))])
        if verb == "audit-only":
            return invoke_specialist("trial_tools", [verb, *trial_args])
        case = read_object(safe_root(raw / "case.json"))
        if "case_id" not in case:
            raise ValueError("case.json needs case_id")
        allowed = permitted(case)
        _, required_files = requirements(case.get("output_contract", {}), mandatory_only=True)
        for name in required_files:
            contract_name(name)
        values = {}
        sources = file_map(raw)
        if saved.get("sources") == sources:
            values.update(saved.get("values", {}))
        if options.finalize_values:
            overlay = safe_root(options.finalize_values)
            if overlay.exists():
                values.update(read_object(overlay))
        if (SYSTEM_FIELDS | TRIAL_FILES.keys()).intersection(values):
            raise ValueError("Computed status, provenance and scientific evidence are protected")
        receipt = (out if allowed is None or "result.json" in allowed else work) / "result.json"
        context = {"source": raw, "case": case, "publish": out, "work": work, "allowed": allowed,
                   "seal": seal, "values": values, "sources": sources, "verb": verb, "entry": entry}
        _CONTEXT = context
        if use_trial:
            if trial.is_file() and trial.resolve().is_relative_to(work):
                context["trial_plan"] = trial.resolve().relative_to(work).as_posix()
            if verb in ("run", "build", "screen", "analyze") and not options.plan and not trial.exists() and not (work / "trial.starter.json").exists():
                status = invoke_specialist("trial_tools", ["inspect", *args])
                if status:
                    return status
            action = "build" if verb == "run" else verb
            status = invoke_specialist("trial_tools", [action, *trial_args])
            if status or not receipt.is_file():
                return status or 1
            native = read_object(receipt)
            if action in ("verify", "finalize"):
                native = original(native)
            data = write_receipt(receipt, native, native["exports"])
            missing = data["output_contract_check"]["needs_agent_mapping"]
            if missing and options.finalize_values and not overlay.exists():
                print("Missing overlay. Supply values for " + ", ".join(missing), file=sys.stderr)
            if action == "build" and data["contract_valid"]:
                status = invoke_specialist("trial_tools", ["verify", *trial_args])
                if status:
                    native.update(status="partial", issues=["Independent trial verification failed"])
                    data = write_receipt(receipt, native, native["exports"])
            emit_cli_summary(verb, data, receipt, trial if trial.is_file() else None)
            return status or int(not data["contract_valid"])
        if verb == "finalize" and not plan.is_file():
            if seal.is_file() and read_object(seal).get("legacy_plan"):
                raise ValueError("Missing approved scientific plan. Restore the locked edition.")
            return standalone(context, receipt)
        if verb in ("verify", "finalize"):
            if explicit is not None and read_object(plan) != explicit:
                raise ValueError("Verification requires the same approved plan")
            return run_legacy(legacy, ["verify", *args])
        inventory = work / "raw-columns.json"
        automatic = verb != "init" and (verb == "run" or explicit is not None or not inventory.is_file()
                                        or read_object(inventory).get("automatic", False))
        context["automatic"] = automatic
        if verb == "init" or automatic:
            if automatic and inventory.is_file() and read_object(inventory)["files"] != sources:
                raise ValueError("Inputs changed since profiling. Inspect the new observations separately.")
            # Preserve the submitted bytes, including the order of derived columns, through profiling.
            supplied = options.spec or plan
            proposal = supplied.read_bytes() if supplied.is_file() and (verb != "init" or explicit is not None) else None
            status = run_legacy(legacy, ["init", *args])
            if proposal is not None:
                atomic_write(plan, proposal)
            if status or verb == "init":
                return status
        context["verb"] = "build"
        status = run_legacy(legacy, ["build", *args])
        if not status and automatic:
            context["verb"] = "verify"
            status = run_legacy(legacy, ["verify", *args])
        return status
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1 if verb in ("verify", "finalize") else 2
    finally:
        _CONTEXT = None
