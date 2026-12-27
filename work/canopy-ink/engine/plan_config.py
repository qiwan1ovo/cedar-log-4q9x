"""Resolve agronomy panels, style instructions and transferable motif libraries."""
import csv
import io
import math
import posixpath
import re
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from ink_common import SCHEMA, SWATCHES, contract, delivery, digest, load, local, require, svg_source
from svg_pipeline import PortableCanvas


def validate(spec):
    """The bundled schema uses the offline validator's supported vocabulary."""
    issue = next(delivery.LocalValidator(load(SCHEMA)).iter_errors(spec), None)
    if issue:
        raise ValueError(issue.message)


def merge(mapping, key, value):
    require(key and value and mapping.get(key, value) == value, f"Conflicting entry {key!r}")
    mapping[key] = value


_STYLE_ALIASES = {
    "font_family": "family", "font_size": "size", "font-family": "family", "font-size": "size",
    "stroke-width": "stroke_width", "line_width": "stroke_width", "line-width": "stroke_width",
    "background_color": "background", "bg": "background", "border_radius": "radius",
    "corner_radius": "radius", "node_fill": "fill", "node_stroke": "stroke", "text_color": "text",
    "title_font_size": "title_size", "label_font_size": "label_size", "note_font_size": "note_size",
    "body_size": "size", "color_map": "color_remapping",
}
_LENGTHS = {"size", "stroke_width", "connector_width", "radius", "rx", "ry",
            "title_size", "label_size", "note_size"}
_COLOR_MAPS = {"color_remapping", "identity_colors", "role_colors", "class_colors", "semantic_colors"}
_STYLE_KEYS = set(SWATCHES) | _LENGTHS | _COLOR_MAPS | {
    "background", "connector_color", "font_sizes", "palette", "auto_stroke",
}
_PANEL_KEYS = ("feed", "file", "source", "data", "path", "svg", "name")
_ASSET_KEYS = ("source", "file", "path", "svg", "src", "asset", "feed", "data")
_PLAN_ALIASES = {
    "sheets": ("panels", "figures", "files", "feed", "file", "source", "data"),
    "library": ("assets", "icons"), "lexicon": ("terms", "replacements"),
    "answers": ("contract_values",), "contact_sheet": ("preview_grid",),
}


def _length(value):
    if isinstance(value, str):
        value = float(value.strip().removesuffix("px"))
    require(type(value) in (float, int) and math.isfinite(value), "Expected a finite SVG length")
    return value


def _color(value):
    parsed = PortableCanvas.paint(value) if isinstance(value, str) else None
    require(parsed and parsed[1] == 1, "Expected an opaque style color: " + str(value))
    return value if re.fullmatch(r"#[a-fA-F0-9]{6}", value) else parsed[0]


def _colors(key, entries):
    require(isinstance(entries, dict), key + " must be an object")
    result = {}
    for token, value in entries.items():
        if key == "color_remapping":
            old = PortableCanvas.paint(token)
            require(old, "Unknown color key: " + token)
            token = old[0]
        if isinstance(value, dict) and key in {"identity_colors", "class_colors", "role_colors"}:
            require(value and set(value) <= {"fill", "stroke"}, "Expected fill or stroke colors")
            value = {channel: _color(color) for channel, color in value.items()}
        else:
            value = _color(value)
        merge(result, token, value)
    return result


def _style(data):
    """Map both the original ink vocabulary and modern style.json fields to one representation."""
    ink = {}
    for layer in (data, *(data.get(k, {}) for k in ("font", "colors", "typography", "shape", "style", "ink"))):
        if not isinstance(layer, dict):
            continue
        for key, value in layer.items():
            role = _STYLE_ALIASES.get(key, key)
            if role in _STYLE_KEYS:
                ink[role] = value
    if "palette" in ink:
        palette = ink["palette"]
        if isinstance(palette, dict):
            ink["palette"] = _colors("palette", palette)
            for name, color in palette.items():
                role = _STYLE_ALIASES.get(name, name)
                if role in {"fill", "stroke", "text", "background", "connector_color"}:
                    ink.setdefault(role, color)
        else:
            require(isinstance(palette, list) and palette, "Expected a nonempty color palette")
            ink["palette"] = [_color(v) for v in palette]
    for key in _COLOR_MAPS.intersection(ink):
        ink[key] = _colors(key, ink[key])
    for key in {"fill", "stroke", "text", "background", "connector_color"}.intersection(ink):
        ink[key] = _color(ink[key])
    if "font_sizes" in ink:
        require(isinstance(ink["font_sizes"], dict), "font_sizes must be an object")
        ink["font_sizes"] = {k: _length(v) for k, v in ink["font_sizes"].items()}
        for role in ("title", "label", "note"):
            if role in ink["font_sizes"]:
                ink.setdefault(role + "_size", ink["font_sizes"][role])
    for key in _LENGTHS.intersection(ink):
        ink[key] = _length(ink[key])
    if "connector_color" in ink:
        ink.setdefault("stroke", ink["connector_color"])
    return ink


def _source(item, keys=_PANEL_KEYS):
    if isinstance(item, dict):
        item = next((item[k] for k in keys if isinstance(item.get(k), str)), None)
    require(isinstance(item, str) and item.lower().endswith(".svg"), "Expected an SVG source path")
    return item.removeprefix("/input/").removeprefix("./")


def _records(value):
    return value if isinstance(value, list) else [value]


def _normalize_sheets(plan):
    targets = {}
    if "sheets" in plan:
        records = _records(plan["sheets"])
        plan["sheets"] = [_source(entry) for entry in records]
        for entry in records:
            if isinstance(entry, dict) and "output" in entry:
                merge(targets, _source(entry), delivery.contract_name(entry["output"]))
    if "sheet_targets" in plan:
        items = plan["sheet_targets"]
        if isinstance(items, dict) and not set(_PANEL_KEYS).intersection(items):
            items = [{"source": src, "output": dst} for src, dst in items.items()]
        for entry in _records(items):
            src = _source(entry)
            dst = entry.get("output", src) if isinstance(entry, dict) else src
            if isinstance(entry, str) and "sheets" in plan and src not in plan["sheets"]:
                src = resolve_panel(PurePosixPath(src).name, {p: p for p in plan["sheets"]}) or src
            merge(targets, src, delivery.contract_name(dst))
    if targets or "sheet_targets" in plan:
        plan["sheet_targets"] = targets
        if targets:
            plan.setdefault("sheets", list(targets))


def normalize_plan(plan):
    require(isinstance(plan, dict), "Expected a panel plan object")
    plan = dict(plan)
    for key, aliases in _PLAN_ALIASES.items():
        for alias in aliases:
            if key not in plan and alias in plan:
                plan[key] = plan[alias]
    for key in ("ink", "style"):
        require(isinstance(plan.get(key, {}), dict), f"{key} must be an object")
    ink = _style(plan)
    for key in _STYLE_KEYS | _STYLE_ALIASES.keys() | {"style"}:
        plan.pop(key, None)
    if ink or "ink" in plan:
        plan["ink"] = ink
    _normalize_sheets(plan)
    return plan


def resolve_panel(token, targets):
    """Return a source path. A basename or stem may abbreviate only one current panel."""
    exact = [src for src, dst in targets.items() if token in (src, dst)]
    matches = exact or [src for src, dst in targets.items()
                        if any(token in (p.name, p.stem, str(p.with_suffix("")))
                               for p in (PurePosixPath(src), PurePosixPath(dst)))]
    require(len(matches) < 2, "Ambiguous panel name: " + token)
    return matches[0] if matches else None


def _routes(plan, drawings, assets, wanted):
    """Select source panels independently of their final paths and any unselected reference artwork."""
    available = sorted(set(drawings) - set(assets))
    declared = plan.get("sheet_targets", {})
    refs = plan.get("references", plan.get("reference", []))
    refs = {r for r in _records(refs) if isinstance(r, str)}
    defaults = [s for s in available if s not in refs and not re.search(
        r"(?:^|[/_-])(?:reference|references|ref|sample_style|参考图|样图)(?:[/_.-]|$)", s, re.I)]
    selected = plan.get("sheets", defaults)
    targets = {}
    for name in selected:
        src, dst = name, declared.get(name)
        if name not in drawings and (dst == name or name in wanted):
            # A target-only string may identify an unambiguous same-named input.
            path = PurePosixPath(name)
            src = resolve_panel(path.name, {p: p for p in available})
            dst = name
        require(src in drawings, "Missing panel source " + name)
        require(src not in assets, "A panel cannot also be a library asset: " + src)
        require(src not in targets, "Repeated panel source " + src)
        targets[src] = dst or src
    require(set(declared) <= set(selected), "sheet_targets contains a panel outside sheets")
    for dst in sorted(wanted):
        if not dst.lower().endswith(".svg") or dst in targets.values():
            continue
        candidates = [s for s in targets if declared.get(s, s) == s
                      and PurePosixPath(s).name == PurePosixPath(dst).name]
        require(len(candidates) < 2, "Ambiguous panel source for " + dst)
        if candidates:
            src = candidates[0]
            require(targets[src] == src and src not in wanted, "Ambiguous delivery paths for " + src)
            targets[src] = delivery.contract_name(dst)
    require(len({dst.casefold() for dst in targets.values()}) == len(targets), "Duplicate SVG delivery path")
    return targets


def _read_terms(path, terms):
    with io.StringIO(delivery.read_text(path), newline="") as stream:
        rows = csv.reader(stream)
        header = [column.strip().casefold() for column in next(rows, [])]
        require(len(header) >= 2, "terms.csv needs two columns")
        pairs = (("source", "target"), ("variant", "preferred"), ("old", "new"), ("before", "after"),
                 ("alias", "standard"), ("原词", "定稿"), ("旧名", "新名"), ("别名", "标准名"))
        left, right = next(((header.index(a), header.index(b)) for a, b in pairs
                            if a in header and b in header), (0, 1))
        for row in rows:
            if row and any(cell.strip() for cell in row):
                require(len(row) > max(left, right), "Short terminology row")
                merge(terms, row[left].strip(), row[right].strip())


def _add_rules(dest, rules):
    require(isinstance(rules, dict), "required_counts must be an object")
    for key, value in rules.items():
        if isinstance(value, dict):
            group = dest.setdefault(key, {})
            require(isinstance(group, dict), "Mixed count formats for " + key)
            for token, count in value.items():
                require(type(count) is int and count >= 0, "Invalid required_counts")
                require(group.setdefault(token, count) == count, "Conflicting count for " + token)
        else:
            require(type(value) is int and value >= 0, "Invalid required_counts")
            require(dest.setdefault(key, value) == value, "Conflicting count for " + key)


def _scoped_counts(rules, library, targets, previous, inherit):
    """Only inherited per-panel requirements may belong to an earlier batch."""
    if not (inherit or previous):
        return rules

    def current(name):
        if resolve_panel(name, targets):
            return name
        # Preserve an old panel's lock when only its destination changed. A rule absent
        # from the old manifest is new and must still be checked against this batch.
        old = resolve_panel(name, previous)
        if old is not None:
            return resolve_panel(old, targets)
        return name if previous else None

    scoped = {}
    for key, value in rules.items():
        if not isinstance(value, dict):
            scoped[key] = value
        elif key in library:
            for panel, count in value.items():
                actual = current(panel)
                if actual is not None:
                    _add_rules(scoped, {key: {actual: count}})
        else:
            actual = current(key)
            if actual is not None:
                _add_rules(scoped, {actual: value})
    return scoped


class _Catalog:
    """Read legacy flat maps, file records and portable asset handoffs."""
    def __init__(self, base, files):
        self.base, self.files = base, files
        self.library, self.snapshots, self.labels = {}, {}, {}
        self.rules = []

    def register(self, item, folder, rules, hint=""):
        if isinstance(item, list):
            for entry in item:
                self.register(entry, folder, rules)
            return
        if isinstance(item, str):
            item = {"source": item}
        require(isinstance(item, dict), "Expected a library entry")
        source = next((item[k] for k in _ASSET_KEYS if isinstance(item.get(k), str)), None)
        if source is None and "inline_svg" not in item:
            require(not hint or item and not {"sha256", "viewBox"}.intersection(item),
                    f"Missing symbol source or inline_svg for {hint}")
            for key, entry in item.items():
                self.register(entry, folder, rules, key)
            return
        key = next((item[n] for n in ("key", "id") if isinstance(item.get(n), str)), hint)
        key = key or item.get("name") or item.get("label") or item.get("object")
        if source:
            source = _source(source)
            ref = posixpath.normpath((folder / source).as_posix())
            source = ref if ref in self.files or source not in self.files else source
            key = key or PurePosixPath(source).stem
        else:
            require(isinstance(key, str) and key, "Expected a name for the inline SVG")
            source = "inline/" + digest(key.encode("utf-8"))[:24] + ".svg"
        local(self.base, source)
        merge(self.library, key, source)
        if "inline_svg" in item and source not in self.files:
            self.snapshots[key] = {k: item[k] for k in ("inline_svg", "sha256", "viewBox") if k in item}
            self.snapshots[key]["source"] = source
        aliases = item.get("aliases", [])
        if isinstance(aliases, dict):
            for token, target in aliases.items():
                merge(self.labels, token, target)
            aliases = []
        for label in [item.get(k) for k in ("label", "name", "term")] + _records(aliases):
            if isinstance(label, str) and label and label != key:
                merge(self.labels, label, key)
        for name in ("required_count", "required_counts"):
            if name in item:
                _add_rules(rules, {key: item[name]})

    def read_map(self, data, folder):
        rules = {}
        if isinstance(data, list):
            self.register(data, folder, rules)
            self.rules.append((rules, {}))
            return
        require(isinstance(data, dict), "Expected an assets_map.json object or list")
        for key in ("labels", "aliases"):
            require(isinstance(data.get(key, {}), dict), "Expected an asset label map")
            for token, target in data.get(key, {}).items():
                merge(self.labels, token, target)
        _add_rules(rules, data.get("required_counts", {}))
        manifest = {k: data[k] for k in ("sheets", "sheet_targets") if k in data}
        _normalize_sheets(manifest)
        previous = {s: manifest.get("sheet_targets", {}).get(s, s) for s in manifest.get("sheets", [])}
        containers = [data[k] for k in ("assets", "library", "icons") if k in data]
        if not containers:
            reserved = {"labels", "aliases", "required_counts", "sheets", "sheet_targets", "inherit"}
            containers = [{k: v for k, v in data.items() if k not in reserved and
                           (isinstance(v, (list, dict)) or isinstance(v, str) and v.lower().endswith(".svg"))}]
        for container in containers:
            self.register(container, folder, rules)
        self.rules.append((rules, previous))


def asset_source(raw, spec, key, styles):
    """Resolve a local vector first, otherwise authenticate the UTF-8 bytes of the inline SVG."""
    source = spec["library"][key]
    if local(raw, source).is_file():
        return svg_source(raw, source, styles)
    snapshot = spec.get("snapshots", {}).get(key, {})
    xml = snapshot.get("inline_svg")
    require(snapshot.get("source") == source and isinstance(xml, str) and xml.strip(),
            f"Missing symbol source {source} for {key} and no inline_svg snapshot")
    require(digest(xml.encode("utf-8")) == str(snapshot.get("sha256", "")).lower(),
            "Invalid inline_svg SHA-256 for " + key)
    require(not re.search(r"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet", xml, re.I),
            "Unexpected external source in snapshot for " + key)
    root = ET.fromstring(xml)
    require(root.tag == PortableCanvas.ns + "svg", "Expected SVG snapshot for " + key)
    if "viewBox" in snapshot:
        box = snapshot["viewBox"]
        require(isinstance(box, (str, list)), "Invalid snapshot viewBox for " + key)
        box = box if isinstance(box, list) else re.split(r"[\s,]+", box.strip())
        actual = re.split(r"[\s,]+", root.get("viewBox", "").strip())
        require(len(box) == 4 and list(map(float, box)) == list(map(float, actual)),
                "Snapshot viewBox mismatch for " + key)
    return {"xml": xml, "css": ""}


def _resolve(plan, raw, src, styles, page=None):
    plan = normalize_plan(plan)
    case = delivery.read_object(local(raw, "case.json")) if "case.json" in src else {}
    options = {"sheets", "panels", "sheet_targets", "inherit", "references", "reference",
               "library", "assets", "labels", "lexicon", "primary_sheet", "contact_sheet", "preview_grid",
               "style", "ink"} | _STYLE_KEYS | _STYLE_ALIASES.keys()
    settings = normalize_plan({k: v for k, v in case.items() if k in options})
    if "sheets" in plan:
        retained = {name: target for name, target in settings.get("sheet_targets", {}).items()
                    if name in plan["sheets"]}
        plan["sheet_targets"] = {**retained, **plan.get("sheet_targets", {})}
    spec = {"supplies": {}, "answers": {}, "generated_svg": {}, "generated_image": {}, **settings, **plan}
    catalog, drawings, terms, ink = _Catalog(raw, src), [], {}, {}
    for name in sorted(src):
        file = PurePosixPath(name)
        if file.suffix.lower() == ".svg":
            drawings.append(name)
        elif file.name == "style.json":
            data = delivery.read_object(local(raw, name))
            ink.update(_style(data))
            for flag in ("contact_sheet", "preview_grid"):
                if flag in data:
                    spec.setdefault("contact_sheet", data[flag])
        elif file.name == "terms.csv":
            _read_terms(local(raw, name), terms)
        elif file.name == "assets_map.json":
            catalog.read_map(load(local(raw, name)), file.parent)
    inline_rules = {}
    for source in (settings, plan):
        for key in ("lexicon", "labels", "snapshots"):
            require(isinstance(source.get(key, {}), dict), f"Expected a {key} object")
        overrides = source.get("ink", {})
        if "stroke" in overrides:
            ink.pop("auto_stroke", None)
        if "palette" in overrides and overrides["palette"] != ink.get("palette"):
            # Inferred assignments belong to the palette that generated them.
            ink.pop("semantic_colors", None)
        ink.update(overrides)
        terms.update(source.get("lexicon", {}))
        catalog.register(source.get("library", {}), PurePosixPath(), inline_rules)
        catalog.labels.update(source.get("labels", {}))
        catalog.snapshots.update(source.get("snapshots", {}))
    for name in drawings:
        path = PurePosixPath(name)
        if name in catalog.library.values() or name in spec.get("sheets", []):
            continue
        if (any(k.lower() in {"icons", "assets", "symbols"} for k in path.parts[:-1]) or
                re.search(r"(?:^|[_-])(?:icon|symbol|asset)(?:[_-]|$)|图标", path.stem, re.I)):
            merge(catalog.library, path.stem, name)
    for term, target in terms.items():
        if term in catalog.library and target not in catalog.library:
            catalog.labels.setdefault(target, term)
        if target in catalog.library and term not in catalog.library:
            catalog.labels.setdefault(term, target)

    # Named SVG fields can route one particular treatment. A separately named
    # PNG proof must not change the default format of the primary figure.
    wanted = contract(case)[1]
    rules = case.get("output_contract", {})
    needed, _ = delivery.requirements(rules, mandatory_only=True)
    descriptors = delivery.descriptors(rules)
    for field in needed & {"figure", "figure_svg"}:
        route = delivery.requested_path(descriptors.get(field, {}))
        if route and route.lower().endswith(".svg"):
            wanted.add(delivery.contract_name(route))
    targets = _routes(spec, drawings, set(catalog.library.values()), wanted)
    counts = {}
    for rules, previous in catalog.rules:
        _add_rules(counts, _scoped_counts(rules, catalog.library, targets, previous, spec.get("inherit")))
    # Case and plan declarations always apply to the current batch, even when inheriting.
    _add_rules(counts, inline_rules)
    _add_rules(counts, case.get("required_counts", {}))
    if "required_counts" in plan:
        explicit = plan["required_counts"]
        require(isinstance(explicit, dict), "required_counts must be an object")
        for key, rule in counts.items():
            actual = explicit.get(key)
            if isinstance(rule, dict):
                require(isinstance(actual, dict) and rule.items() <= actual.items(), "Cannot weaken required_counts")
            else:
                require(actual == rule, "Cannot weaken required_counts")
        _add_rules(counts, explicit)
    spec.update(sheets=list(targets), sheet_targets=targets, library=catalog.library,
                labels=catalog.labels, lexicon=terms, required_counts=counts)
    if catalog.snapshots:
        spec["snapshots"] = catalog.snapshots
    if page is not None:
        defaults = None
        for name in targets:
            hints = page.probe(svg_source(raw, name, styles), SWATCHES, {})
            if defaults is None:
                defaults = hints
        for key in catalog.library:
            page.probe(asset_source(raw, spec, key, styles), SWATCHES, {})
        if "stroke" not in ink:
            ink["auto_stroke"] = True
        ink = {**(defaults or SWATCHES), **ink}
    spec["ink"] = ink
    validate(spec)
    return spec


def protect_plan(spec, raw, src):
    """Reject missing inputs and reclassification after the selected plan has been resolved."""
    panels = set(spec["sheets"])
    require(panels <= src.keys(), "The series includes a missing input panel")
    require(panels.isdisjoint(spec["library"].values()), "A panel cannot also be a library asset")
    for key, source in spec["library"].items():
        require(source in src or key in spec.get("snapshots", {}), "Missing symbol source " + source)
        local(raw, source)


def discover(base, files):
    return _resolve({}, base, files, {})


def prepare(page, base, src, styles):
    return _resolve({}, base, src, styles, page)


def complete_series(plan, raw, src, styles):
    return _resolve(plan, raw, src, styles, PortableCanvas())


def series_plan(raw, work, src, styles, explicit=None, inspecting=False):
    """Resolve an approved plan in memory without rewriting the operator's file."""
    candidate, intake = local(work, "spec.json"), local(work, "intake.json")
    if explicit is not None:
        path = delivery.safe_root(explicit)
        require(path.is_file(), "Missing explicit series spec")
    elif candidate.is_file() and (inspecting or not intake.is_file() or load(intake).get("sha256") == src):
        path = candidate
    elif "spec.json" in src:
        path = local(raw, "spec.json")
    else:
        path = None
    if path is not None:
        return complete_series(delivery.read_object(path), raw, src, styles), "approved plan"
    return prepare(PortableCanvas(), raw, src, styles), "source inventory"
