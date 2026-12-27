"""Read-only discovery of a figure, language policy, approved wording and tool hints."""

import csv
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from PIL import Image


SECTIONS = {"confirmed_translations", "translations", "mapping", "glossary_map",
            "terms", "entries", "glossary", "labels", "edits", "corrections", "replacements"}
PROTECT = ("keep_as_english", "preserve_english", "do_not_translate", "protected_terms")
SOURCE = ("source_text", "original", "source", "from", "old", "original_text", "before", "term", "src",
          "english_term", "source_term", "source_label", "old_text", "label", "原文")
TARGET = ("expected_text", "expected", "target_text", "target", "new", "to", "replacement",
          "translation", "approved_translation", "corrected", "after", "dst", "target_term",
          "corrected_text", "replacement_text", "target_label", "translated_text", "new_text", "approved_text", "译文")
EN = ("en", "english", "source_en", "en_text", "英文")
ZH = ("zh", "chinese", "zh_cn", "zh-CN", "zh-cn", "target_zh", "zh_text", "approved_zh", "中文")


def first(data, keys, default=""):
    return next((data[k] for k in keys if k in data and data[k] is not None), default)


def flag(value):
    return value is True or str(value).lower() in ("true", "1", "yes")


def _scope_blocks(scope):
    if not isinstance(scope, dict):
        return []
    return [b for b in (scope, scope.get("capability_scope"), scope.get("editing_policy"), scope.get("constraints"))
            if isinstance(b, dict)]


def compositing_allowed(scope):
    for block in _scope_blocks(scope):
        for key in ("allow_compositing", "allow_patch_compositing", "allow_localized_compositing"):
            if key in block and block[key] is not None and not flag(block[key]):
                return False
        for key in ("forbid_compositing", "forbid_patch_compositing", "disallow_compositing", "full_canvas_only"):
            if flag(block.get(key)):
                return False
        route = str(block.get("editing_route", block.get("route", ""))).lower().replace("-", "_")
        if route in ("full_canvas_only", "direct_only"):
            return False
    return True


def typesetting_allowed(scope):
    for block in _scope_blocks(scope):
        for key in ("allow_local_typesetting", "allow_typesetting", "allow_clean_erase"):
            if key in block and block[key] is not None and not flag(block[key]):
                return False
        for key in ("forbid_local_typesetting", "forbid_typesetting", "full_canvas_only"):
            if flag(block.get(key)):
                return False
        route = str(block.get("editing_route", block.get("route", ""))).lower().replace("-", "_")
        if route in ("full_canvas_only", "direct_only"):
            return False
    return True


def languages(value):
    """Accept regional tags, language names, ordered lists or a combined edition."""
    text = str(value).lower()
    found = re.findall(r"(?<![a-z])(?:zh|cn|chinese|hans|en|eng|english)(?![a-z])|中文|汉语|简体|英文|英语|中英|英中", text)
    order = []
    for token in found:
        if token in ("中英", "英中"):
            order.extend(["zh", "en"] if token == "中英" else ["en", "zh"])
        else:
            order.append("en" if token in ("en", "eng", "english", "英文", "英语") else "zh")
    if re.search(r"bilingual|双语|dual.language", text) and len(set(order)) < 2:
        order.extend(["zh", "en"])
    return list(dict.fromkeys(order))


def language_policy(scope, case, task, terms):
    # A list of permitted languages is a constraint, not a request for two editions.
    fields = ("requested_language_mode", "language_mode", "output_language", "target_language", "edition")
    orders = ("bilingual_order", "language_order")
    records = [block for doc in (scope, case)
               for block in (doc, doc.get("language_policy"), doc.get("language_constraints"), doc.get("capability_scope"))
               if isinstance(block, dict)]
    choices = [languages(d.get(k)) for d in records for k in fields]
    ordered = [languages(d.get(k)) for d in records for k in orders]
    allowed = [languages(d.get("allowed_languages")) for d in records]
    request = next(filter(None, choices), [])
    order = next(filter(None, ordered), [])
    single = next((a for a in allowed if len(a) == 1), [])
    chosen = request or single or order
    locked = bool(chosen)
    if not chosen:
        if re.search(r"英中|中英|双语|\bbilingual\b", task, re.I):
            chosen = ["en", "zh"] if "英中" in task else ["zh", "en"]
        elif re.search(r"(?:保留|保持)英文(?!缩写)|仅英文|不要翻译|英文版|keep (?:in )?english|english only", task, re.I):
            chosen = ["en"]
        elif re.search(r"译[为成作至]?中文|翻译[为成到]?(?:简体)?中文|中文版|translate (?:into|to) chinese", task, re.I):
            chosen = ["zh"]
        else:
            chosen = ["zh"] if any(first(row, ZH) or re.search("[一-鿿]", str(first(row, TARGET)))
                                    for row in terms) else ["en"]
    if len(chosen) == 2:
        return "bilingual", order if len(order) == 2 else chosen, locked
    return chosen[0], chosen, locked


def normalize_label(row, mode, order, index):
    """Resolve aliases and language lines without normalizing scientific characters."""
    data = dict(row)
    source = str(first(row, SOURCE, first(row, EN, row.get("text", ""))))
    requested = first(row, TARGET, None)
    if requested is None and "text" in row and first(row, SOURCE) and not first(row, EN + ZH):
        requested = row["text"]
    values = row.get("translations", {})
    if isinstance(requested, dict):
        values, requested = requested, None
    variants = {**(values if isinstance(values, dict) else {}), **row}
    line_order = languages(first(row, ("bilingual_order", "language_order"), order))
    if mode == "bilingual" and len(line_order) != 2:
        line_order = ["zh", "en"]
    action = str(row.get("action", "")).lower()
    absent = flag(row.get("not_in_figure")) or action == "absent_skip"
    deleted = action in ("delete", "remove", "erase") or flag(row.get("delete")) or row.get("erase") is True
    if absent:
        action = "absent_skip"
    elif action != "retain":
        action = "delete" if deleted else "edit"
    if isinstance(requested, list):
        requested = "\n".join(map(str, requested))
    if requested is None or (mode == "bilingual" and "\n" not in str(requested)):
        en = first(variants, EN, source)
        zh = first(variants, ZH, requested or "")
        words = {"en": en, "zh": zh}
        requested = "\n".join(str(words[k]) for k in line_order if words[k]) if mode == "bilingual" else words[mode]
    data.update(label_id=str(first(row, ("label_id", "id", "anchor", "node_id"), f"L{index:02d}")),
                source_text=source, action=action, delete=action == "delete", not_in_figure=absent,
                expected_text="" if action == "delete" else source if action == "retain" else str(requested))
    if "erase_box" in row and "erase" not in row:
        data["erase"] = row["erase_box"]
    if "box" not in data and first(row, ("bounds", "bbox")):
        data["box"] = first(row, ("bounds", "bbox"))
    if isinstance(data.get("erase"), bool):
        del data["erase"]
    return data


def scoped_edit(row, explicit):
    anchored = any(row.get(k) for k in ("box", "anchor", "node_id", "location", "erase", "mask"))
    return (row["action"] in ("edit", "delete") and row["expected_text"] != row["source_text"]
            and (flag(row.get("override_protected")) or (explicit and anchored)))


def protected_changes(row, terms):
    """Return protected tokens lost by this occurrence, including embedded acronyms."""
    for term in terms:
        pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
        if ((row["source_text"] == term and row["expected_text"] != term) or
                (re.search(pattern, row["source_text"]) and not re.search(pattern, row["expected_text"]))):
            yield term


def collect_terms(tree, protected, plain=False):
    """Walk named sections even inside metadata wrappers. Retain section order."""
    def keep(value):
        if isinstance(value, list):
            for item in value:
                keep(item)
        elif isinstance(value, dict):
            term = first(value, SOURCE + EN + ("text", "name", "acronym", "literal", "token", "value"))
            if term:
                keep(term)
            else:
                for key, item in value.items():
                    if isinstance(item, list):
                        keep(item)
                    elif item is not False:
                        keep(key)
        elif isinstance(value, str) and value.strip():
            protected.append(value.strip())

    def walk(value, mapping=False, key=""):
        if isinstance(value, list):
            for item in value:
                if mapping and isinstance(item, list) and len(item) == 2 and all(isinstance(s, str) for s in item):
                    yield {"source_text": item[0], "expected_text": item[1]}
                else:
                    yield from walk(item, mapping)
        elif isinstance(value, dict):
            for field in value:
                if field in PROTECT:
                    keep(value[field])
            sections = SECTIONS.intersection(value)
            is_row = mapping and not (sections - {"translations"}) and (
                                  any(k in value for k in SOURCE + EN + ZH + TARGET) or
                                  any(k in value for k in ("id", "label_id", "anchor")) and
                                  any(k in value for k in ("delete", "action", "translations")))
            if is_row:
                row = dict(value)
                if key and not first(row, SOURCE + EN):
                    row["source_text"] = key
                elif key and not first(row, ("id", "anchor", "label_id")):
                    row["label_id"] = key
                if any(flag(row.get(p)) for p in PROTECT):
                    keep(first(row, SOURCE + EN))
                yield row
                return
            for field, item in value.items():
                if field in PROTECT or field in ("output_contract", "properties", "font_rules", "not_in_figure"):
                    continue
                if field in SECTIONS:
                    for row in walk(item, True):
                        if field in ("edits", "corrections", "replacements") or (field == "labels" and not plain):
                            row["_edit_section"] = field
                        yield row
                elif isinstance(item, (list, dict)):
                    yield from walk(item, mapping and not sections and field != "metadata", field)
                elif mapping and not sections and isinstance(item, str) and field not in (
                        "version", "notes", "description", "language", "case_id", "metadata"):
                    yield {"source_text": field, "expected_text": item}
    yield from walk(tree, plain)


def scenario(case, task, labels, mode):
    explicit = str(case.get("scenario", "")).lower()
    if explicit in ("targeted_typo", "glossary_translate", "formula_fix", "long_title_and_delete"):
        return explicit
    text = " ".join(str(case.get(k, "")) for k in ("scenario", "task_type", "title", "task", "description", "instructions"))
    text = (text + " " + task + " " + " ".join(r["label_id"] for r in labels)).lower()
    if ((re.search(r"title|标题|题名|技术路线|roadmap|threshold|阈值", text) and
         (re.search(r"delet|remov|eras|两行|双行|删|去掉|移除|two[- ]lines?|2[- ]lines?", text)
          or any(r["delete"] for r in labels))) or
            any(r["delete"] for r in labels) and any(len(r["expected_text"]) > 45 for r in labels)):
        return "long_title_and_delete"
    if mode != "en" and re.search(r"glossary|terminolo|flowchart|翻译|术语|流程图", text):
        return "glossary_translate"
    fixes = " ".join(r["expected_text"] for r in labels)
    if re.search(r"formula|subscript|superscript|公式|上下标|上标|下标|[₀-₉⁰-⁹⁻⁺¹²³]", text + " " + fixes):
        return "formula_fix"
    return "glossary_translate" if mode != "en" and labels else "targeted_typo"


def resources(path):
    """Expose routing hints without interpolating environment references."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    private = re.compile(r"api[_-]?key|access[_-]?key|secret|token|password|credential|authorization|bearer|private[_-]?key|^key$|^auth$", re.I)
    pointer = re.compile(r"(?:Bearer +)?(?:\$\{[A-Za-z_]\w*\}|\$?[A-Z_][A-Z0-9_]*)$")

    def clean(value, key="", sensitive=False):
        ref = key.lower().endswith(("_env", "_var", "_name")) or key.lower() in (
            "name", "model", "tool", "type", "endpoint", "url", "base_url", "capabilities")
        sensitive = (sensitive or bool(private.search(key))) and not ref
        if isinstance(value, dict):
            return {str(k): clean(v, str(k), sensitive) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v, key, sensitive) for v in value]
        text = str(value)
        if sensitive and not pointer.fullmatch(text) and len(text) >= 8:
            return "[redacted]"
        text = re.sub(r"(?i)([?&](?:api[_-]?key|token|secret|password|signature|key)=)(?!\$\{)[^&\s]+", r"\1[redacted]", text)
        return re.sub(r"(?i)(https?://)[^/\s@]+:[^/\s@]+@", r"\1[redacted]@", text)
    try:
        import yaml
        return json.dumps(clean(yaml.safe_load(raw)), indent=2, ensure_ascii=False)
    except Exception:
        # The optional parser can also encounter a partially written manifest.
        pass
    # With no parser, display only routing fields and pointers, never raw blocks.
    field = re.compile(r"""["']?([\w.-]+)["']?[ \t]*:[ \t]*"""
                       r"""("[^"]*"|'[^']*'|\$\{\w+\}|\[[^\[\]{}:]*\]|[^,\[\]{}#]*)""")
    routing = re.compile(r"name|url|endpoint|model|provider|tool|capabilit|type|^id$|vision|edit|_env$|_var$", re.I)
    hints = []
    for line in raw.splitlines():
        for key, raw_value in field.findall(line.split("#", 1)[0]):
            value = raw_value.strip().strip("\"'")
            if routing.search(key) or pointer.fullmatch(value) or private.search(key):
                hints.append(f"{key}: {clean(value, key)}")
        if re.fullmatch(r"\s*-\s*(?:VISION|EDIT)\s*", line):
            hints.append(line.strip())
    return "\n".join(hints)


def image_size(path):
    if path.suffix.lower() == ".svg":
        root = ET.parse(path).getroot()
        view = root.get("viewBox", "").replace(",", " ").split()
        if len(view) == 4:
            return [round(float(n)) for n in view[2:]]
        return [round(float(re.match(r"[\d.]+", root.get(k, "")).group())) for k in ("width", "height")]
    with Image.open(path) as image:
        return list(image.size)


def declared_files(case, key, defaults=()):
    value = case.get(key)
    if isinstance(value, str) and value.strip():
        name = value.strip().removeprefix("/input/").lstrip("/")
        if name and ".." not in Path(name).parts and not Path(name).anchor:
            return list(dict.fromkeys((name, *defaults)))
    return list(defaults)


def discover(source, original=None):
    source = Path(source).resolve()
    warnings = []

    def read(name, fallback):
        path = source / name
        if not path.is_file():
            return fallback
        try:
            if name.endswith(".csv"):
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    reader.fieldnames = [k.strip().lower() for k in reader.fieldnames or []]
                    return list(reader)
            text = path.read_text(encoding="utf-8-sig")
            return json.loads(text) if name.endswith(".json") else text
        except (OSError, ValueError, csv.Error) as exc:
            warnings.append(f"Cannot read {name} ({type(exc).__name__})")
            return fallback

    case = read("case.json", {})
    case = case if isinstance(case, dict) else {}

    scope = case.get("capability_scope", {})
    scope = scope if isinstance(scope, dict) else {}
    for name in declared_files(case, "capability_scope_file", ("capability_scope.json",)):
        if (source / name).is_file():
            loaded = read(name, {})
            if isinstance(loaded, dict):
                scope = loaded
                break
    rules = {}
    for name in declared_files(case, "font_rules_file", ("font_rules.json",)):
        if (source / name).is_file():
            loaded = read(name, {})
            if isinstance(loaded, dict):
                rules = loaded
                break
    task = ""
    for name in declared_files(case, "task_file", ("task.md", "task.txt", "instructions.md")):
        if (source / name).is_file():
            task = read(name, "")
            break
    if "output_contract" not in case and (source / "output_contract.json").is_file():
        case["output_contract"] = read("output_contract.json", {})
    protected, rows, absent = [], [], []
    glossary_sources = [(case, False), (scope, False)]
    seen_glossary = set()
    defaults = ("terms.json", "terms.csv", "glossary.json", "glossary.csv")
    for name in declared_files(case, "glossary_file") + declared_files(case, "terms_file", defaults):
        if name not in seen_glossary and (source / name).is_file():
            seen_glossary.add(name)
            glossary_sources.append((read(name, [] if name.endswith(".csv") else {}), True))
    for tree, plain in glossary_sources:
        if isinstance(tree, dict):
            missing = tree.get("not_in_figure", [])
            if isinstance(missing, str):
                missing = [missing]
            if isinstance(missing, list):
                absent.extend(term for term in missing if isinstance(term, str))
        rows.extend(collect_terms(tree, protected, plain))
    protected = list(dict.fromkeys(protected))
    mode, order, locked = language_policy(scope, case, task, rows)
    labels, seen = [], set()
    targeted = scenario(case, task, [], mode) == "targeted_typo" and (
        mode == "en" or case.get("scenario") == "targeted_typo")
    for row in rows:
        section = row.pop("_edit_section", None)
        explicit = section in ("edits", "corrections", "replacements") or (
            targeted and (section == "labels" or row.get("action") == "edit"))
        label = normalize_label(row, mode, order, len(labels) + 1)
        if scoped_edit(label, explicit) and any(protected_changes(label, protected)):
            label["override_protected"] = True
        elif label["source_text"] in protected and label["action"] in ("edit", "delete"):
            if label.get("box") or label.get("anchor"):
                label.update(action="retain", delete=False, expected_text=label["source_text"])
            else:
                continue
        key = (str(first(row, ("label_id", "id", "anchor", "node_id"))), label["source_text"],
               label["expected_text"], str(label.get("box")), label["action"])
        if key not in seen:
            seen.add(key)
            labels.append(label)

    name = original or first(case, ("source_figure", "original", "source_image", "input_image",
                                    "source_file", "input_figure", "image", "figure"))
    if isinstance(name, dict):
        name = first(name, ("path", "value", "file"))
    if str(name).startswith("/input/"):
        name = str(name)[len("/input/"):]
    if not original and name and not (source / str(name)).is_file():
        warnings.append("Declared source missing. Check the discovered figure.")
        name = ""
    if not name:
        paths = [p for p in source.rglob("*") if p.is_file() and p.suffix.lower() in
                 (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp", ".svg")]
        paths.sort(key=lambda p: (p.name.lower() != "original.png", p.stem.lower() != "original",
                                  len(p.parts), str(p)))
        name = paths[0] if paths else ""
    size = [0, 0]
    if name:
        path = (source / str(name)).resolve()
        name = str(path.relative_to(source).as_posix())
        try:
            size = image_size(path)
        except (OSError, ValueError, OverflowError, AttributeError, ET.ParseError):
            warnings.append(f"Cannot determine figure size for {name}")
    else:
        warnings.append("No figure found. Supply a raster or editable SVG before rendering.")
    starter = dict(case_id=case.get("case_id", case.get("id", source.name)), original=name,
                   scenario=scenario(case, task, labels, mode), size=size,
                   wide_banner=bool(size[1] and size[0] / size[1] >= 1.8),
                   target_language=mode, language_locked=locked, bilingual_order=order,
                   language_order=order, protected_terms=protected, labels=labels,
                   not_in_figure=list(dict.fromkeys(absent)),
                   font_rules=rules if rules and isinstance(rules, dict) else case.get("font_rules", {}),
                   capability_scope=scope,
                   warnings=warnings)
    def dumps(obj):
        return json.dumps(obj, ensure_ascii=False, indent=2)
    context = {k: case[k] for k in ("title", "description", "task", "instructions", "output_contract") if k in case}
    brief = ["# Figure brief", dumps({k: v for k, v in starter.items() if k != "labels"}),
             "## Task", task, dumps(context), "## Approved wording", dumps(labels)]
    if starter["scenario"] == "glossary_translate":
        brief.append("Enumerate every visible occurrence of each repeated glossary term with its own "
                     "label_id and box. Mark protected English occurrences as retain and absent terms as not_in_figure.")
    brief.append("## Tools and capabilities")
    manifests = [source / "environment/resources.yaml"]
    if source == Path("/input"):
        manifests.insert(0, Path("/app/environment/resources.yaml"))
    for path in manifests:
        if path.is_file():
            brief.extend([path.as_posix(), resources(path)])
    return case, starter, "\n\n".join(brief) + "\n"
