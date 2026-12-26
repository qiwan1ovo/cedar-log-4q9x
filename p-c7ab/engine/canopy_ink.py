import sys
sys.dont_write_bytecode = True

import argparse
import base64
from collections import Counter
import importlib.util
import contextlib
import io
import math
import shutil
import struct
import subprocess
import csv
import hashlib
import json
import posixpath
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "panel-lock.schema.json"
SWATCHES = {"fill": "#87b69a", "stroke": "#234139", "text": "#172621",
            "family": "sans-serif", "size": 14}
QUEUE = "image_model_re" + "quests.json"

# CSS named colors in sRGB, including all gray/grey spellings and both cyan and aqua.
_CSS_PAIRS = """
aliceblue f0f8ff antiquewhite faebd7 aqua 00ffff aquamarine 7fffd4 azure f0ffff
beige f5f5dc bisque ffe4c4 black 000000 blanchedalmond ffebcd blue 0000ff
blueviolet 8a2be2 brown a52a2a burlywood deb887 cadetblue 5f9ea0 chartreuse 7fff00
chocolate d2691e coral ff7f50 cornflowerblue 6495ed cornsilk fff8dc crimson dc143c cyan 00ffff
darkblue 00008b darkcyan 008b8b darkgoldenrod b8860b darkgray a9a9a9 darkgreen 006400
darkgrey a9a9a9 darkkhaki bdb76b darkmagenta 8b008b darkolivegreen 556b2f darkorange ff8c00
darkorchid 9932cc darkred 8b0000 darksalmon e9967a darkseagreen 8fbc8f darkslateblue 483d8b
darkslategray 2f4f4f darkslategrey 2f4f4f darkturquoise 00ced1 darkviolet 9400d3 deeppink ff1493
deepskyblue 00bfff dimgray 696969 dimgrey 696969 dodgerblue 1e90ff firebrick b22222
floralwhite fffaf0 forestgreen 228b22 fuchsia ff00ff gainsboro dcdcdc ghostwhite f8f8ff
gold ffd700 goldenrod daa520 gray 808080 green 008000 greenyellow adff2f grey 808080
honeydew f0fff0 hotpink ff69b4 indianred cd5c5c indigo 4b0082 ivory fffff0 khaki f0e68c
lavender e6e6fa lavenderblush fff0f5 lawngreen 7cfc00 lemonchiffon fffacd lightblue add8e6
lightcoral f08080 lightcyan e0ffff lightgoldenrodyellow fafad2 lightgray d3d3d3 lightgreen 90ee90
lightgrey d3d3d3 lightpink ffb6c1 lightsalmon ffa07a lightseagreen 20b2aa lightskyblue 87cefa
lightslategray 778899 lightslategrey 778899 lightsteelblue b0c4de lightyellow ffffe0 lime 00ff00
limegreen 32cd32 linen faf0e6 magenta ff00ff maroon 800000 mediumaquamarine 66cdaa
mediumblue 0000cd mediumorchid ba55d3 mediumpurple 9370db mediumseagreen 3cb371
mediumslateblue 7b68ee mediumspringgreen 00fa9a mediumturquoise 48d1cc mediumvioletred c71585
midnightblue 191970 mintcream f5fffa mistyrose ffe4e1 moccasin ffe4b5 navajowhite ffdead
navy 000080 oldlace fdf5e6 olive 808000 olivedrab 6b8e23 orange ffa500 orangered ff4500
orchid da70d6 palegoldenrod eee8aa palegreen 98fb98 paleturquoise afeeee palevioletred db7093
papayawhip ffefd5 peachpuff ffdab9 peru cd853f pink ffc0cb plum dda0dd powderblue b0e0e6
purple 800080 rebeccapurple 663399 red ff0000 rosybrown bc8f8f royalblue 4169e1
saddlebrown 8b4513 salmon fa8072 sandybrown f4a460 seagreen 2e8b57 seashell fff5ee
sienna a0522d silver c0c0c0 skyblue 87ceeb slateblue 6a5acd slategray 708090 slategrey 708090
snow fffafa springgreen 00ff7f steelblue 4682b4 tan d2b48c teal 008080 thistle d8bfd8
tomato ff6347 turquoise 40e0d0 violet ee82ee wheat f5deb3 white ffffff whitesmoke f5f5f5
yellow ffff00 yellowgreen 9acd32
""".split()
CSS_COLORS = dict(zip(_CSS_PAIRS[::2], _CSS_PAIRS[1::2]))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def load(path):
    return json.loads(delivery.read_text(path))


def save(path, data):
    delivery.atomic_write(path, data if isinstance(data, bytes) else encode(data))


def local(base, name):
    require(isinstance(name, str) and name and not re.search(r"[:\\\x00-\x1f]", name)
            and all(p not in ("", ".", "..") and not p.endswith((" ", "."))
                    for p in name.split("/")), "Expected a relative path: " + str(name))
    p = base
    for part in name.split("/"):
        p = p / part
        require(not p.is_symlink() and p.resolve().is_relative_to(base), "Path escapes its root")
    return p


def inventory(base):
    files = {}
    for p in sorted(base.rglob("*")):
        require(not p.is_symlink(), "Linked input is not supported")
        if p.is_file():
            name = p.relative_to(base).as_posix()
            files[name] = digest(local(base, name).read_bytes())
    return files


def contract(case):
    rules = case.get("output_contract", {})
    fields, _ = delivery.requirements(rules)
    _, files = delivery.requirements(rules, case.get("required_figures"), mandatory_only=True)
    keys, paths = delivery.requirements({k: case[k] for k in ("required_files", "required_fields") if k in case})
    return fields | keys, files | paths


def validate(spec):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    validator = Draft202012Validator(load(SCHEMA))
    issue = next(validator.iter_errors(spec), None)
    if issue:
        raise ValueError(f"{issue.json_path} {issue.message}")


def normalize_plan(plan):
    """Accept short panel references and the same style vocabulary as style.json."""
    require(isinstance(plan, dict), "Expected a panel plan object")
    plan = dict(plan)
    for key, aliases in {
        "sheets": ("panels", "figures", "files", "feed", "file", "source", "data"),
        "ink": ("style", "palette"), "library": ("assets", "icons"),
        "lexicon": ("terms", "replacements"), "answers": ("contract_values",),
    }.items():
        for alias in aliases:
            if key not in plan and alias in plan:
                plan[key] = plan[alias]

    def drawing(item):
        if isinstance(item, dict):
            item = next((item[k] for k in ("feed", "file", "source", "data", "path", "svg", "name")
                         if isinstance(item.get(k), str)), None)
        require(isinstance(item, str), "Expected an SVG path or a panel with a file reference")
        return item.removeprefix("/input/").removeprefix("./")

    if "sheets" in plan:
        sheets = plan["sheets"]
        plan["sheets"] = [drawing(item) for item in (sheets if isinstance(sheets, list) else [sheets])]
    if isinstance(plan.get("library"), dict):
        plan["library"] = {key: drawing(item) for key, item in plan["library"].items()}
    if isinstance(plan.get("ink"), dict):
        ink = plan["ink"] = dict(plan["ink"])
        for alias, key in {"font_size": "size", "font_family": "family", "font-size": "size",
                           "font-family": "family", "stroke-width": "stroke_width", "line_width": "stroke_width",
                           "node_fill": "fill", "node_stroke": "stroke", "text_color": "text",
                           "background_color": "background", "corner_radius": "radius"}.items():
            if alias in ink:
                ink.setdefault(key, ink[alias])
        for role in ("fill", "stroke", "text", "background"):
            if isinstance(ink.get(role), str):
                color = PortableCanvas.paint(ink[role])
                require(color and color[1] == 1, "Expected an opaque " + role + " color")
                ink[role] = color[0]
        for role in ("size", "stroke_width", "rx", "ry", "radius", "title_size", "label_size", "note_size"):
            if isinstance(ink.get(role), str):
                ink[role] = float(ink[role].strip().removesuffix("px"))
    return plan


def merge(mapping, key, value):
    require(key and value and mapping.get(key, value) == value, f"Conflicting entry {key!r}")
    mapping[key] = value


def discover(base, files):
    drawings, library, terms, ink = [], {}, {}, {}
    counts, aliases = {}, {}

    def count_rule(key, value):
        if isinstance(value, dict):
            require(isinstance(counts.setdefault(key, {}), dict), "Mixed count formats")
            for token, number in value.items():
                require(type(number) is int and number >= 0, "Invalid required_counts")
                require(counts[key].setdefault(token, number) == number, "Conflicting count")
        else:
            require(type(value) is int and value >= 0, "Invalid required_counts")
            require(counts.setdefault(key, value) == value, "Conflicting count")

    def read_counts(value):
        require(isinstance(value, dict), "required_counts must be an object")
        for key, count in value.items():
            count_rule(key, count)

    def register(item, folder, hint=""):
        if isinstance(item, list):
            for entry in item:
                register(entry, folder)
        elif isinstance(item, dict):
            label = next((item[k] for k in ("key", "id", "name", "label", "object")
                          if isinstance(item.get(k), str)), hint)
            if label and any(isinstance(item.get(k), str) for k in ("file", "path", "svg", "src", "asset")):
                for alt in ("label", "name", "term"):
                    if isinstance(item.get(alt), str) and item[alt] != label:
                        merge(aliases, item[alt], label)
                for alias in item.get("aliases", []):
                    merge(aliases, alias, label)
                if "required_count" in item:
                    count_rule(label, item["required_count"])
            for k, v in item.items():
                if k == "required_counts":
                    if label and any(k in item for k in ("file", "path", "svg", "src", "asset")):
                        count_rule(label, v)
                    else:
                        read_counts(v)
                    continue
                if k in {"labels", "aliases"}:
                    if isinstance(v, dict):
                        for token, key in v.items():
                            merge(aliases, token, key)
                    continue
                if isinstance(v, str) and v.lower().endswith(".svg"):
                    register(v, folder, label if k in ("file", "path", "svg", "src", "asset") else k)
                elif isinstance(v, (dict, list)):
                    register(v, folder, k)
        elif isinstance(item, str) and item.lower().endswith(".svg"):
            ref = posixpath.normpath((folder / item).as_posix())
            name = ref if ref in files else item
            require(name in files, f"Missing symbol source {name}")
            merge(library, hint or PurePosixPath(name).stem, name)

    for name in files:
        path = base / name
        if path.suffix.lower() == ".svg":
            drawings.append(name)
        if path.name == "assets_map.json":
            register(load(path), PurePosixPath(name).parent)
        elif path.name == "style.json":
            data = load(path)
            for layer in (data, data.get("ink", {}), data.get("palette", {}), data.get("font", {}),
                          data.get("colors", {}), data.get("typography", {}), data.get("shape", {})):
                if isinstance(layer, dict):
                    for k, v in layer.items():
                        role = {"font_family": "family", "font_size": "size",
                                "font-family": "family", "font-size": "size"}.get(k, k)
                        if role in ("stroke-width", "line_width", "line-width"):
                            role = "stroke_width"
                        role = {"background_color": "background", "bg": "background",
                                "corner_radius": "radius", "border_radius": "radius",
                                "node_fill": "fill", "node_stroke": "stroke", "text_color": "text",
                                "title_font_size": "title_size", "label_font_size": "label_size",
                                "note_font_size": "note_size", "body_size": "size"}.get(role, role)
                        if role in SWATCHES or role in {"stroke_width", "background", "radius", "rx", "ry",
                                                       "title_size", "label_size", "note_size"}:
                            if role in {"rx", "ry", "radius"} and v == 0:
                                require(ink.setdefault(role, v) == v, "Conflicting corner radius")
                            else:
                                merge(ink, role, v)
        elif path.name == "terms.csv":
            with io.StringIO(delivery.read_text(path), newline="") as stream:
                rows = csv.reader(stream)
                head = next(rows, [])
                require(len(head) >= 2, "terms.csv needs two columns")
                for row in rows:
                    if row:
                        require(len(row) >= 2, "Short terminology row")
                        merge(terms, row[0], row[1])
    # Only explicit asset conventions are excluded. A small unlabeled chart is still a chart.
    for name in drawings:
        path = PurePosixPath(name)
        if name in library.values():
            continue
        if (any(k.lower() in {"icons", "assets", "symbols"} for k in path.parts[:-1]) or
                re.search(r"(?:^|[_-])(?:icon|symbol|asset)(?:[_-]|$)|图标", path.stem, re.I)):
            merge(library, path.stem, name)
    for term, target in terms.items():
        if term in library and target not in library:
            aliases.setdefault(target, term)
        if target in library and term not in library:
            aliases.setdefault(term, target)
    panels = sorted(set(drawings) - set(library.values()))
    return {"ink": ink, "sheets": panels, "lexicon": terms, "library": library,
            "supplies": {}, "answers": {}, "required_counts": counts, "labels": aliases,
            "generated_svg": {}, "generated_image": {}}


def svg_source(base, name, styles):
    raw = delivery.read_text(local(base, name))
    require(not re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I), "DTD in " + name)
    root = ET.fromstring(raw)
    require(root.tag == "{h\x74tp://www.w3.org/2000/svg}svg", "Expected SVG in " + name)
    css = []
    folder = PurePosixPath(name).parent
    for tag in re.findall(r"<\?xml-stylesheet\b([^?]*)\?>", raw):
        match = re.search(r"""\bhref\s*=\s*['"]([^'"]+)['"]""", tag)
        require(match, "Missing CSS link target")
        sheet = posixpath.normpath((folder / match[1]).as_posix())
        require(sheet in styles, "Missing stylesheet " + sheet)
        css.append(sheet)
    if not css:
        css = [p for p in styles if PurePosixPath(p).parent == folder
               and PurePosixPath(p).stem in ("style", PurePosixPath(name).stem)]
    source = "\n".join(styles[p] for p in css)
    require(not re.search(r"@import\b|@keyframes\b|@font-face\b|"
                          r"""url\(\s*['"]?(?!#|['"]#)[^'"\s)]""", raw + "\n" + source, re.I),
            "Use only local fragments and static CSS in " + name)
    return {"xml": raw, "css": source}


class PortableCanvas:
    """Static vector editing for hosts without a browser DOM."""

    ns = "{h\x74tp://www.w3.org/2000/svg}"
    hidden = set("defs symbol marker mask pattern clipPath linearGradient radialGradient filter metadata".split())
    shapes = set("path rect circle ellipse line polygon polyline".split())
    labels = {"text", "tspan", "textPath"}
    fragment = re.compile(r"""url\(\s*['"]?#([^'"\s)]+)['"]?\s*\)""", re.I)
    initial = {"fill": "black", "stroke": "none", "font-size": "16px", "font-family": "sans-serif",
               "color": "black", "visibility": "visible"}
    inheritable = set(("fill stroke fill-opacity stroke-opacity stroke-linecap stroke-linejoin stroke-width "
                       "stroke-dasharray fill-rule stop-color stop-opacity color font-family font-size font-weight "
                       "font-style text-anchor letter-spacing visibility marker-start marker-mid marker-end "
                       "direction writing-mode").split())

    @staticmethod
    def kind(node):
        return node.tag.split("}")[-1]

    @staticmethod
    def paint(value):
        import colorsys
        value = value.strip().lower()
        if value == "none" or value.startswith("url("):
            return None
        if value == "transparent":
            return "#000000", 0
        if re.fullmatch(r"#[\da-f]{3,4}", value):
            value = "#" + "".join(c * 2 for c in value[1:])
        if re.fullmatch(r"#[\da-f]{6}(?:[\da-f]{2})?", value):
            return value[:7], int(value[7:] or "ff", 16) / 255
        parts = re.fullmatch(r"(rgb|hsl)a?\((.*)\)", value)
        if parts:
            values = re.split(r"[\s,/]+", parts[2].strip())
            require(len(values) in (3, 4), "Malformed SVG color")
            def ratio(v):
                return float(v[:-1])/100 if v.endswith("%") else float(v)
            alpha = ratio(values[3]) if len(values) == 4 else 1
            if parts[1] == "hsl":
                rgb = colorsys.hls_to_rgb(float(values[0].removesuffix("deg")) % 360/360,
                                          ratio(values[2]), ratio(values[1]))
            else:
                rgb = [ratio(v) if v.endswith("%") else float(v)/255 for v in values[:3]]
            return "#" + "".join(f"{min(255, max(0, int(v*255+.5))):02x}" for v in rgb), min(1, max(0, alpha))
        if value in CSS_COLORS:
            return "#" + CSS_COLORS[value], 1
        return None

    def matches(self, node, selector):
        tokens = selector.replace(">", " > ").split()
        def atom(element, term):
            if element is None:
                return False
            for mark, label in re.findall(r"([.#]?)([\w*-]+)", term):
                if mark == "." and label not in element.get("class", "").split():
                    return False
                if mark == "#" and element.get("id") != label:
                    return False
                if not mark and label not in ("*", self.kind(element)):
                    return False
            return True
        if not tokens or not atom(node, tokens.pop()):
            return False
        while tokens:
            direct = tokens[-1] == ">"
            if direct:
                tokens.pop()
            if not tokens:
                return False
            token = tokens.pop()
            node = self.parents.get(node)
            while node is not None and not atom(node, token):
                if direct:
                    return False
                node = self.parents.get(node)
            if node is None:
                return False
        return True

    def mount(self, drawing):
        ET.register_namespace("", self.ns[1:-1])
        ET.register_namespace("xlink", "h\x74tp://www.w3.org/1999/xlink")
        raw = drawing["xml"]
        require(not re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I), "Unexpected DTD")
        root = ET.fromstring(raw)
        require(root.tag == self.ns + "svg", "Expected SVG")
        if drawing.get("css"):
            extra = ET.Element(self.ns + "style")
            extra.text = drawing["css"]
            root.insert(0, extra)
        self.parents = {c: p for p in root.iter() for c in p}
        self.styles, self.ids, self.visible, self.errors = {}, {}, [], []
        rules, hidden, metadata = [], set(), set()
        for node in root.iter():
            name = self.kind(node)
            if self.parents.get(node) in metadata or node.tag == self.ns + "metadata":
                metadata.add(node)
            require(node.tag.startswith(self.ns) or node in metadata, "Foreign SVG content")
            require(not re.fullmatch("script|foreignobject|image|feimage|animate.*|set|discard|handler|"
                                     "iframe|link|audio|video", name, re.I), "Active or non-vector SVG element")
            if self.parents.get(node) in hidden or name in self.hidden:
                hidden.add(node)
            elif node is not root:
                self.visible.append(node)
            if node.get("id"):
                require(node.get("id") not in self.ids, "Repeated SVG ID")
                self.ids[node.get("id")] = node
            style = (node.text or "") if name == "style" else ""
            for key, value in node.attrib.items():
                key = key.split("}")[-1].lower()
                require(not key.startswith("on") and key != "base", "Active SVG attribute")
                require(key != "href" or value.startswith("#"), "Non-local fragment")
                if key in self.inheritable or key in {"style", "filter", "clip-path", "mask", "cursor",
                                                      "marker"} or "url" in value.lower():
                    style += "\n" + value
            stripped = self.fragment.sub("", re.sub(r"/\*.*?\*/", "", style, flags=re.S))
            require(not re.search(r"@import|@keyframes|@font-face|url\s*\(|\\|(?:^|[;{])\s*animation",
                                  stripped, re.I), "Only static local SVG styles are allowed")
            if name == "style":
                sheet = re.sub(r"/\*.*?\*/", "", node.text or "", flags=re.S)
                for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", sheet):
                    for term in selector.strip().split(","):
                        if not re.fullmatch(r"[\w.*# >\s-]+", term):
                            self.errors.append("Review complex selector " + term)
                            continue
                        weight = (term.count("#"), term.count("."),
                                  len(re.findall(r"(?:^|[\s>])[\w-]+", term)))
                        rules.append((term, body, weight))
        for node in root.iter():
            inherited = self.styles.get(self.parents.get(node), self.initial)
            values = {k: v for k, v in inherited.items() if k in self.inheritable or k.startswith("--")}
            values.update(node.attrib)
            weights = {}
            for term, declarations, specificity in rules + [("", node.get("style", ""), (10**6, 0, 0))]:
                if term and not self.matches(node, term):
                    continue
                for item in declarations.split(";"):
                    key, colon, value = item.partition(":")
                    if not colon:
                        continue
                    key = key.strip()
                    important = bool(re.search(r"!\s*important\s*$", value, re.I))
                    rank = (important, specificity)
                    if key in weights and weights[key] > rank:
                        continue
                    weights[key] = rank
                    values[key] = re.sub(r"!\s*important\s*$", "", value, flags=re.I).strip()
            for key, value in list(values.items()):
                if key not in self.inheritable:
                    continue
                for _ in range(8):
                    if "var(" not in value:
                        break
                    require(len(value) < 8192 and value.count("var(") <= 16, "Excessive CSS variable expansion")
                    value = re.sub(r"var\(\s*(--[\w-]+)\s*(?:,([^)]*))?\)",
                                   lambda m: values.get(m[1], m[2] or m[0]), value)
                if value == "inherit":
                    value = inherited.get(key, self.initial.get(key, value))
                values[key] = values.get("color", "black") if value.lower() == "currentcolor" else value
            self.styles[node] = values
        return root

    def probe(self, drawing, defaults, manual):
        ink = dict(defaults)
        if drawing:
            self.mount(drawing)
            for role in ("fill", "stroke", "text"):
                for el in self.visible:
                    if self.kind(el) not in ({"text"} if role == "text" else self.shapes):
                        continue
                    props = self.styles[el]
                    if role == "text":
                        ink["family"] = props["font-family"]
                        if re.fullmatch(r"[\d.]+(?:px)?", props["font-size"]):
                            ink["size"] = float(props["font-size"].removesuffix("px"))
                    color = self.paint(props["fill" if role == "text" else role])
                    if color and color[1]:
                        ink[role] = color[0]
                        break
        for role, value in manual.items():
            if role in {"fill", "text", "stroke"}:
                color = self.paint(value)
                require(color and color[1] == 1, "Expected an opaque role color")
                ink[role] = color[0]
            else:
                ink[role] = float(str(value).removesuffix("px")) if role == "size" else value
        return ink

    @staticmethod
    def lock(node, attrs):
        if attrs:
            old = node.get("style", "").rstrip("; ")
            rules = [old] if old else []
            for key, value in attrs.items():
                rules.append(f"{key}:{value} !important")
                if key == "transform":
                    value = re.sub(r"(?<=\d)px\b", "", value)
                node.set(key, value)
            node.set("style", ";".join(rules))

    def motif(self, drawing, prefix):
        root = self.mount(drawing)
        if not hasattr(self, "asset_errors"):
            self.asset_errors = {}
        self.asset_errors[prefix] = list(self.errors)
        ids = {key: f"{prefix}-{i}" for i, key in enumerate(self.ids)}
        bounds = root.get("viewBox")
        if not bounds and root.get("width") and root.get("height"):
            bounds = "0 0 " + " ".join(root.get(k).removesuffix("px") for k in ("width", "height"))
        lone = list(root.iter(self.ns + "symbol")) if not any(
            self.kind(e) in self.shapes | self.labels | {"use"} for e in self.visible) else []
        if lone:
            require(len(lone) == 1 and lone[0].get("id"), "Choose one named symbol per asset")
            bounds = lone[0].get("viewBox", bounds)
        require(bounds and len(re.split(r"[\s,]+", bounds.strip())) == 4 and
                min(map(float, re.split(r"[\s,]+", bounds.strip())[2:])) > 0, "Invalid asset viewport")
        symbol = ET.Element(self.ns + "symbol", id=prefix, viewBox=bounds)
        if root.get("preserveAspectRatio"):
            symbol.set("preserveAspectRatio", root.get("preserveAspectRatio"))
        for node in list(root.iter()):
            if self.kind(node) == "style":
                self.parents[node].remove(node)
                continue
            if node.get("id"):
                node.set("id", ids[node.get("id")])
            frozen = self.inheritable | {"display", "clip-path", "mask", "filter", "transform", "opacity"}
            self.lock(node, {k: v for k, v in sorted(self.styles[node].items()) if k in frozen})
            for key, value in node.items():
                if key.split("}")[-1] == "href":
                    require(value[1:] in ids, "Broken asset reference")
                    node.set(key, "#" + ids[value[1:]])
                else:
                    node.set(key, self.fragment.sub(lambda m: "url(#" + ids[m[1]] + ")", value))
        root.tag = self.ns + "g"
        for k in ("width", "height", "x", "y", "viewBox", "version", "preserveAspectRatio"):
            root.attrib.pop(k, None)
        if lone:
            ET.SubElement(root, self.ns + "use", href="#" + lone[0].get("id"))
        symbol.append(root)
        return ET.tostring(symbol, encoding="unicode")

    def substitute(self, node, terms):
        if not terms:
            return
        parts = []
        def collect(el):
            if self.kind(el) in {"title", "desc", "metadata"}:
                return
            if el.text:
                parts.append((el, "text", el.text))
            for child in el:
                collect(child)
                if child.tail:
                    parts.append((child, "tail", child.tail))
        collect(node)
        text = "".join(v for _, _, v in parts)
        # A short nutrient key must not alter a cultivar, formula or a longer word.
        word = r"[A-Za-z0-9_Α-Ωα-ω₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹]"
        def boundary(term):
            left = "(?<!" + word + ")" if re.match(word, term[0]) else ""
            right = "(?!" + word + ")" if re.match(word, term[-1]) else ""
            return left + re.escape(term) + right
        pattern = re.compile("|".join(boundary(k) for k in sorted(terms, key=len, reverse=True)))
        matches = list(pattern.finditer(text))
        offset = 0
        for el, field, value in parts:
            end = offset + len(value)
            for m in reversed(matches):
                if m.start() < end and m.end() > offset:
                    replacement = terms[m[0]] if m.start() >= offset else ""
                    value = value[:max(0, m.start()-offset)] + replacement + value[m.end()-offset:]
            setattr(el, field, value)
            offset = end

    def bounds(self, node):
        kind, props = self.kind(node), self.styles[node]
        def length(name, default="0"):
            value = props.get(name, default).strip().removesuffix("px")
            try:
                return float(value)
            except ValueError:
                self.errors.append("Review relative SVG length " + value)
                return 0
        x, y = length("x"), length("y")
        if kind in ("rect", "use", "svg"):
            return x, y, length("width"), length("height")
        if kind in ("circle", "ellipse"):
            r = length("r")
            a, b = (r, r) if kind == "circle" else (length("rx"), length("ry"))
            return length("cx")-a, length("cy")-b, 2*a, 2*b
        if kind == "text":
            size = length("font-size", "16")
            string = "".join(node.itertext())
            width = sum(1 if ord(c) >= 0x3000 else .32 if c in " .ilI" else .62 for c in string) * size
            offset = {"middle": .5, "end": 1}.get(props.get("text-anchor"), 0)
            return x-offset*width, y-size*.86, width, size*1.1
        if kind == "line":
            x, y, a, b = (length(k) for k in ("x1", "y1", "x2", "y2"))
            return min(x, a), min(y, b), abs(a-x), abs(b-y)
        if kind == "g":
            boxes = [self.bounds(c) for c in node if self.kind(c) in self.shapes | {"g", "use"}]
            if boxes and all(boxes) and not any(c.get("transform") for c in node):
                x, y = min(b[0] for b in boxes), min(b[1] for b in boxes)
                return x, y, max(b[0]+b[2] for b in boxes)-x, max(b[1]+b[3] for b in boxes)-y
        return None

    def move(self, node, box):
        x, y, w, h = box
        while node is not None:
            transform = self.styles[node].get("transform", "")
            if transform and transform != "none":
                if not re.fullmatch(r"\s*translate\([-\d+.,\spx]+\)\s*", transform):
                    self.errors.append("Review transformed bounds on " + self.kind(node))
                else:
                    dx, dy = (re.split(r"[\s,]+", transform.split("(")[1].split(")")[0].strip()) + ["0"])[:2]
                    x += float(dx.removesuffix("px"))
                    y += float(dy.removesuffix("px"))
            node = self.parents.get(node)
        return x, y, x+w, y+h

    def geometry(self, root):
        def outside(a, b):
            return a[0] < b[0]-.5 or a[1] < b[1]-.5 or a[2] > b[2]+.5 or a[3] > b[3]+.5
        def overlaps(a, b):
            return min(a[2], b[2])-max(a[0], b[0]) > .5 and min(a[3], b[3])-max(a[1], b[1]) > .5
        if root.get("viewBox"):
            x, y, w, h = map(float, re.split(r"[\s,]+", root.get("viewBox").strip()))
        else:
            x, y, w, h = self.bounds(root)
            if not w or not h:
                self.errors.append("Review unspecified SVG viewport")
                w, h = 300, 150
        require(w > 0 and h > 0, "Invalid SVG viewport")
        frame, labels, icons = (x, y, x+w, y+h), [], []
        for node, style in self.styles.items():
            for key, value in style.items():
                if key.split("}")[-1] == "href" and value[1:] not in self.ids:
                    self.errors.append("Broken " + value)
                for ref in self.fragment.finditer(value):
                    if ref[1] not in self.ids:
                        self.errors.append("Broken #" + ref[1])
        suppressed = set()
        for node in self.visible:
            kind = self.kind(node)
            if (self.parents.get(node) in suppressed or self.styles[node].get("display") == "none" or
                    self.styles[node].get("opacity") == "0"):
                suppressed.add(node)
                continue
            if self.styles[node].get("visibility") == "hidden":
                continue
            icon = kind == "use" or "data-icon" in node.attrib or node.get("role") == "img" or (
                "icon" in node.get("class", "").split())
            if kind not in self.shapes | {"text"} and not icon:
                continue
            box = self.bounds(node)
            if box is None:
                if icon:
                    self.errors.append("Review icon bounds")
                continue
            name = node.get("id") or node.get("data-asset") or node.text or kind
            rect = self.move(node, box)
            if outside(rect, frame):
                self.errors.append("Clipping: " + name)
            ancestor = node
            while ancestor is not None:
                match = self.fragment.search(self.styles[ancestor].get("clip-path", ""))
                clip = self.ids.get(match[1]) if match else None
                if clip is not None and len(clip) == 1 and self.kind(clip[0]) == "rect":
                    if clip.get("clipPathUnits") == "objectBoundingBox" or clip.get("transform"):
                        self.errors.append("Review transformed clip at " + name)
                    elif outside(rect, self.move(ancestor, self.bounds(clip[0]))):
                        self.errors.append("Rectangular clip: " + name)
                ancestor = self.parents.get(ancestor)
            if kind == "text":
                labels.append((name, rect))
            if icon:
                icons.append((name, rect))
        for i, (name, rect) in enumerate(labels):
            for other, area in labels[i+1:] + icons:
                if overlaps(rect, area):
                    self.errors.append("Overlap: " + name + " / " + other)
        return len(labels), len(icons)

    def press(self, drawing, spec, symbols):
        root = self.mount(drawing)
        ink, assets = spec["ink"], spec["library"]
        used, replaced, defs, total = [], set(), ET.Element(self.ns + "defs"), 0
        for node in self.visible:
            kind = self.kind(node)
            if kind not in self.shapes | self.labels | {"g", "use"} or node in replaced:
                continue
            total += 1
            if kind in self.shapes | {"g", "use"}:
                key = node.get("data-asset")
                if key is not None:
                    require(key in assets, "Unregistered asset " + key)
                elif kind == "g" and node.find(".//" + self.ns + "text") is not None:
                    key = None
                else:
                    title = node.findtext(self.ns + "title", "").strip()
                    key = next((v for v in [node.get("id"), node.get("aria-label"), title] if v in assets), None)
                if key:
                    require(not any((el is not node and (self.kind(el) == "text" or "data-asset" in el.attrib))
                                    or any(self.styles[el].get("marker-" + m, "none") != "none"
                                           for m in ("start", "mid", "end")) for el in node.iter()),
                            "Asset binding would discard labels, arrows or nested assets")
                    box = self.bounds(node)
                    if not box or min(box[2:]) <= 0:
                        self.errors.append("Cannot resolve asset viewport " + key)
                        continue
                    name = assets[key]
                    if name not in used:
                        self.errors.extend(getattr(self, "asset_errors", {}).get(symbols[name]["id"], []))
                        defs.append(ET.fromstring(symbols[name]["xml"]))
                        used.append(name)
                    replaced.update(node.iter())
                    for child in list(node):
                        if self.kind(child) not in ("title", "desc"):
                            node.remove(child)
                    for attr in list(node.attrib):
                        if attr.split("}")[-1] in ("d", "points", "cx", "cy", "r", "rx", "ry", "href"):
                            del node.attrib[attr]
                    node.tag = self.ns + "use"
                    node.attrib.update(zip(("x", "y", "width", "height"), (f"{v:g}" for v in box)))
                    node.set("data-asset", key)
                    node.set("href", "#" + symbols[name]["id"])
                    continue
            if kind in {"g", "use"}:
                continue
            if kind == "text":
                self.substitute(node, spec["lexicon"])
            attrs, label = {}, kind in self.labels
            for key in ("fill", "stroke"):
                raw = self.styles[node][key]
                value = self.paint(raw)
                if value and value[1]:
                    role = "text" if key == "fill" and label else key
                    attrs[key] = ink[role]
                    if value[1] != 1:
                        channels = [int(ink[role][i:i+2], 16) for i in (1, 3, 5)]
                        attrs[key] = "rgba(" + ",".join(map(str, channels + [value[1]])) + ")"
                elif not value and raw != "none" and not raw.startswith("url("):
                    self.errors.append("Review unsupported paint " + raw)
            if label:
                attrs.update({"font-family": ink["family"], "font-size": str(ink["size"]) + "px"})
            self.lock(node, attrs)
        if used:
            root.append(defs)
        content = ET.tostring(root, encoding="unicode")
        prior = self.errors
        check = self.mount({"xml": content})
        labels, icons = self.geometry(check)
        return {"xml": content, "errors": list(dict.fromkeys(prior + self.errors)), "used": used,
                "labels": labels, "icons": icons, "nodes": total}

    def evaluate(self, action, payload):
        return {"probe": self.probe, "press": self.press, "motif": self.motif}[action](**payload)


def svg_view(data):
    """Resolve the image viewport before asking a native library to allocate it."""
    root = ET.fromstring(data)
    view = [float(x) for x in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if x]
    if view and (len(view) != 4 or min(view[2:]) <= 0 or not all(map(math.isfinite, view))):
        raise ValueError("Invalid SVG viewBox")
    units = {"": 1, "px": 1, "pt": 96/72, "pc": 16, "in": 96, "cm": 96/2.54, "mm": 96/25.4}

    def dimension(key, default):
        value = root.get(key, "").strip()
        if not value or value == "auto":
            return default
        size = re.fullmatch(r"([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*(px|pt|pc|cm|mm|in|%)?", value)
        if not size:
            raise ValueError("Unresolved SVG dimension " + key)
        return float(size[1]) * (default / 100 if size[2] == "%" else units[size[2] or ""])

    w = dimension("width", view[2] if view else 300)
    h = dimension("height", view[3] if view else 150)
    if view and ("width" in root.attrib) != ("height" in root.attrib):
        if "width" in root.attrib:
            h = w * view[3] / view[2]
        else:
            w = h * view[2] / view[3]
    w, h = math.ceil(w), math.ceil(h)
    if min(w, h) <= 0 or w*h > 40000000:
        raise ValueError("Invalid or oversized SVG viewport")
    return w, h


def renderer_copy(data, size):
    # Freeze the outer size and dual-write fragment links for older SVG 1.1 readers.
    # Resolve the static cascade on a disposable copy. Some native SVG readers ignore
    # !important, CSS transforms and class rules inside a referenced symbol.
    canvas = PortableCanvas()
    root = canvas.mount({"xml": data.decode("utf-8-sig")})
    fields = canvas.inheritable | {"opacity", "display", "clip-path", "mask", "filter", "transform",
                                   "stroke-miterlimit", "vector-effect", "dominant-baseline", "clip-rule",
                                   "stop-color", "stop-opacity", "flood-color", "flood-opacity", "overflow"}
    if not canvas.errors:
        for node, style in canvas.styles.items():
            if canvas.kind(node) == "style":
                canvas.parents[node].remove(node)
                continue
            for prop in sorted(fields.intersection(style)):
                value = style[prop]
                if prop == "transform":
                    if value == "none":
                        node.attrib.pop("transform", None)
                        continue
                    value = re.sub(r"(?<=\d)px\b", "", value)
                if prop in {"stroke", "fill", "color", "stop-color"} and value.startswith("hsl"):
                    parsed = canvas.paint(value)
                    if parsed and parsed[1] == 1:
                        value = parsed[0]
                node.set(prop, value)
            # Retain geometry properties and other declarations that are not presentation attributes.
            rest = [decl for decl in node.get("style", "").split(";") if ":" in decl
                    and decl.split(":", 1)[0].strip() not in fields]
            if rest:
                node.set("style", ";".join(rest))
            else:
                node.attrib.pop("style", None)
    root.set("width", str(size[0]))
    root.set("height", str(size[1]))
    for node in root.iter():
        href = node.get("href")
        if href:
            node.set("{h\x74tp://www.w3.org/1999/xlink}href", href)
    ET.register_namespace("", "h\x74tp://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "h\x74tp://www.w3.org/1999/xlink")
    return ET.tostring(root, encoding="utf-8")


def mupdf_png(data, size):
    with contextlib.redirect_stdout(sys.stderr):
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
        except ImportError as exc:
            raise ImportError("PyMuPDF unavailable") from exc
        with fitz.open(stream=data, filetype="svg") as document:
            page = document[0]
            if abs(page.rect.width - size[0]) > .01 or abs(page.rect.height - size[1]) > .01:
                raise ValueError("SVG viewport mismatch")
            png = page.get_pixmap(alpha=True).tobytes("png")
    # MuPDF may silently omit arrowheads or draw hidden/translucent objects as opaque.
    if re.search(rb"<(?:\w+:)?marker\b|\brgba\(|\bdisplay\s*(?:=|:)\s*['\x22]?none\b", data, re.I):
        raise ValueError("Requires SVG marker, visibility or alpha support")
    return png


def cairo_png(data, size):
    try:
        import cairosvg
    except ImportError as exc:
        raise ImportError("CairoSVG unavailable") from exc
    return cairosvg.svg2png(bytestring=data, output_width=size[0], output_height=size[1])


def resvg_png(data, size):
    try:
        import resvg_py
    except ImportError as exc:
        raise ImportError("resvg_py unavailable") from exc
    return resvg_py.svg_to_bytes(svg_string=data.decode("utf-8"), width=size[0], height=size[1])


def librsvg_png(data, size):
    binary = shutil.which("rsvg-convert")
    if not binary:
        raise FileNotFoundError("rsvg-convert")
    proc = subprocess.run([binary, "--format=png", "--width", str(size[0]), "--height", str(size[1])],
                          input=data, capture_output=True, check=True, timeout=20)
    return proc.stdout


def valid_preview(png, size):
    if (not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
            or b"IDAT" not in png or struct.unpack(">II", png[16:24]) != size):
        raise ValueError("Renderer returned an invalid or incorrectly sized PNG")
    try:
        from PIL import Image
    except ImportError:
        return png
    with Image.open(io.BytesIO(png)) as frame:
        frame.load()
    return png


def svg_proofs(drawings, browser):
    """Use one renderer for an entire comparison, including all hidden-label controls."""
    sizes = [svg_view(data) for data in drawings]
    if len(set(sizes)) != 1:
        raise ValueError("SVG viewport changed during editing")
    size = sizes[0]
    prepared = [renderer_copy(data, size) for data in drawings]
    engines = (("pymupdf/fitz", mupdf_png), ("cairosvg", cairo_png), ("resvg_py", resvg_png),
               ("rsvg-convert", librsvg_png), ("playwright", None))
    for name, convert in engines:
        try:
            if convert is None:
                images = browser(drawings, size)
            else:
                images = [convert(data, size) for data in prepared]
            if len(images) == len(drawings):
                return name, [valid_preview(png, size) for png in images]
        except ImportError:
            continue
        except Exception:
            # Missing shared libraries, browser binaries, unsupported SVGs and invalid PNGs
            # all invalidate this attempt. Never mix results from different renderers.
            continue
    return None, []


@contextmanager
def browser_page():
    # Keep startup failures separate from validation errors raised by the caller.
    with contextlib.ExitStack() as stack:
        try:
            from playwright.sync_api import sync_playwright
            driver = stack.enter_context(sync_playwright())
            browser = driver.chromium.launch()
            stack.callback(browser.close)
            page = browser.new_page(viewport={"width": 1280, "height": 720},
                                    reduced_motion="reduce", service_workers="block")
            page.route("**/*", lambda route: route.abort())
            page.set_content('<meta h\x74tp-equiv="Content-Security-Policy" '
                             'content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">'
                             '<body style="margin:0">')
            page.evaluate(DOM)
        except ImportError:
            page = None
        except Exception:
            # Playwright can be installed while the browser executable or OS libraries are absent.
            page = None
        yield page


def browser_proofs(drawings, size, active):
    context = contextlib.nullcontext(active) if active is not None else browser_page()
    with context as page:
        if page is None:
            raise RuntimeError("Chromium unavailable")
        result = []
        for data in drawings:
            page.evaluate("""({xml, w, h}) => {
                const root = new DOMParser().parseFromString(xml, "image/svg+xml").documentElement;
                root.setAttribute("width", w);
                root.setAttribute("height", h);
                document.body.replaceChildren(root);
            }""", {"xml": data.decode("utf-8-sig"), "w": size[0], "h": size[1]})
            result.append(page.locator("body > svg").screenshot(omit_background=True, timeout=15000))
        return result


@contextmanager
def canvas(base, inputs, styles):
    # Complex selectors, paths and transformed artwork benefit from live DOM geometry.
    # Simple panels do not start a browser unless all native rasterizers fail.
    complex_layout = styles or any(
        re.search(rb"<(?:\w+:)?(?:style|path|textPath|clipPath|mask|symbol|use)\b|\btransform\s*=",
                  delivery.read_text(local(base, name)).encode("utf-8"), re.I)
        for name in inputs if name.lower().endswith(".svg"))
    with (browser_page() if complex_layout else contextlib.nullcontext(None)) as page:
        yield page if page is not None else PortableCanvas()


# Use the same SVG DOM for the CSS cascade, text metrics and the exported proof.
DOM = r"""() => {
const ns = "h\x74tp://www.w3.org/2000/svg";
const create = tag => document.createElementNS(ns, tag);
const all = (root, selector) => Array.from(root.querySelectorAll(selector));
const hidden = "defs,symbol,marker,mask,pattern,clipPath,linearGradient,radialGradient,filter";
const shapes = "path,rect,circle,ellipse,line,polygon,polyline";
const artwork = shapes + ",text,tspan,textPath,use";
const visible = (root, sel) => all(root, sel).filter(e => !e.closest(hidden));
const insist = (ok, why) => { if (!ok) throw Error(why) };
const serial = e => new XMLSerializer().serializeToString(e);
const urlRef = /url\(\s*['"]?#([^'"\s)]+)['"]?\s*\)/g;
const markers = ["marker-start", "marker-mid", "marker-end"];
function mount({xml,css}) {
    const doc = new DOMParser().parseFromString(xml,"image/svg+xml");
    const root = doc.documentElement;
    insist(root.localName === "svg" && !doc.querySelector("parsererror"), "Invalid SVG");
    const ids = new Set();
    for (const el of [root,...all(root,"*")]) {
        insist(!/^(script|foreignObject|image|feImage|animate.*|set|discard|handler|iframe|link|audio|video)$/i.test(el.localName),
               "Active or non-vector element " + el.localName);
        insist(el.namespaceURI === ns || el.closest("metadata"), "Foreign SVG content");
        if (el.id) {
            insist(!ids.has(el.id), "Duplicate ID " + el.id);
            ids.add(el.id);
        }
        for (const a of el.attributes) {
            insist(!/^on/i.test(a.localName) && a.name !== "xml:base", "Active attribute");
            if (a.localName === "href") insist(a.value.startsWith("#"), "Non-local link");
        }
    }
    if (css) {
        const sheet = create("style");
        sheet.textContent = css;
        root.prepend(sheet);
    }
    document.body.replaceChildren(root);
    insist(!document.getAnimations().length, "Animated SVG");
    return root;
}
const swatch = document.createElement("canvas");
swatch.width = swatch.height = 1;
const pen = swatch.getContext("2d",{willReadFrequently:true});
function color(value) {
    insist(CSS.supports("color",value), "Invalid color " + value);
    // Extract sRGB channels before compositing. Pixel reads lose precision at low alpha.
    const rgb = /^rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)$/.exec(value);
    if (rgb) return {hex:"#"+rgb.slice(1,4).map(x=>Number(x).toString(16).padStart(2,"0")).join(""),
                     a:rgb[4]===undefined?1:Number(rgb[4])};
    pen.clearRect(0,0,1,1);
    pen.fillStyle = value;
    pen.fillRect(0,0,1,1);
    const [r,g,b,a] = pen.getImageData(0,0,1,1).data;
    return {hex:"#"+[r,g,b].map(n=>n.toString(16).padStart(2,"0")).join(""),a:a/255};
}
function solid(paint) {
    return paint !== "none" && !paint.startsWith("url(") && CSS.supports("color",paint);
}
window.probe = ({drawing, defaults, manual}) => {
    const root = drawing && mount(drawing);
    const ink = {...defaults};
    if (root) {
        for (const role of ["stroke","fill","text"]) {
            const key = role === "text" ? "fill" : role;
            for (const el of visible(root,role === "text" ? "text" : shapes)) {
                const s = getComputedStyle(el);
                if (role === "text") {
                    ink.family = s.fontFamily;
                    ink.size = parseFloat(s.fontSize);
                }
                if (solid(s[key]) && color(s[key]).a) {
                    ink[role] = color(s[key]).hex;
                    break;
                }
            }
        }
    }
    for (const role of ["stroke","fill","text"]) {
        if (role in manual) {
            const v = color(manual[role]);
            insist(v.a === 1, "Choose an opaque role color");
            ink[role] = v.hex;
        }
    }
    if ("family" in manual) ink.family = manual.family;
    if ("size" in manual) ink.size = Number(String(manual.size).replace(/px$/,""));
    return ink;
};

// Freeze the asset in its own cascade before giving its descendants fresh IDs.
window.motif = ({drawing, prefix}) => {
    const root = mount(drawing);
    const symbol = create("symbol");
    symbol.id = prefix;
    let vb = root.getAttribute("viewBox");
    if (!vb && root.hasAttribute("width") && root.hasAttribute("height"))
        vb = "0 0 " + root.width.baseVal.value + " " + root.height.baseVal.value;
    const lone = !visible(root,artwork).length && root.querySelector("symbol");
    if (lone) vb = lone.getAttribute("viewBox") || vb;
    insist(vb && vb.trim().split(/[\s,]+/).slice(2).every(v=>Number(v)>0), "Asset needs a viewBox or size");
    symbol.setAttribute("viewBox",vb);
    if (root.hasAttribute("preserveAspectRatio"))
        symbol.setAttribute("preserveAspectRatio",root.getAttribute("preserveAspectRatio"));
    const attrs = ("fill stroke fill-opacity stroke-opacity opacity fill-rule stroke-width " +
        "stroke-linejoin stroke-linecap stroke-dasharray stroke-dashoffset stroke-miterlimit " +
        "stop-color stop-opacity color font-family font-weight font-size font-style text-anchor " +
        "clip-path clip-rule mask filter marker-start marker-mid marker-end visibility " +
        "paint-order vector-effect display transform transform-origin transform-box " +
        "letter-spacing word-spacing dominant-baseline baseline-shift text-decoration " +
        "direction writing-mode shape-rendering mix-blend-mode isolation overflow " +
        "x y width height cx cy r rx ry d").split(" ");
    const keys = new Map();
    const nodes = [root,...all(root,"*")];
    const frozen = nodes.map(el => {
        if (el.id) keys.set(el.id,prefix+"-"+keys.size);
        const s = getComputedStyle(el);
        return attrs.map(k=>s.getPropertyValue(k));
    });
    const remap = old => {
        insist(keys.has(old), "Broken symbol reference " + old);
        return keys.get(old);
    };
    nodes.forEach((el,i)=>{
        if (el.id) el.id = keys.get(el.id);
        if (el.localName === "style") { el.remove(); return }
        attrs.forEach((k,j)=>{
            if (frozen[i][j]) el.style.setProperty(k,frozen[i][j],"important");
        });
        for (const a of el.attributes) {
            if (a.localName === "href") a.value = "#"+remap(a.value.slice(1));
            else a.value = a.value.replace(urlRef,(_,key)=>"url(#"+remap(key)+")");
        }
    });
    const group = create("g");
    for (const a of root.attributes)
        if (!["width","height","viewBox","x","y","version","preserveAspectRatio"].includes(a.name)
            && !a.name.startsWith("xmlns")) group.setAttributeNS(a.namespaceURI,a.name,a.value);
    group.append(...Array.from(root.childNodes));
    if (lone) {
        insist(lone.id && all(group,"symbol").length === 1, "Choose one named symbol per asset");
        const ref = create("use");
        ref.setAttribute("href","#"+lone.id);
        group.append(ref);
    }
    symbol.append(group);
    return serial(symbol);
};

function substitute(el, lexicon) {
    const keys = Object.keys(lexicon).sort((a,b)=>b.length-a.length);
    if (!keys.length) return;
    const walker = document.createTreeWalker(el,NodeFilter.SHOW_TEXT);
    const parts = [];
    let str = "";
    while (walker.nextNode()) {
        const node = walker.currentNode;
        if (node.parentElement.closest("title,desc,metadata")) continue;
        parts.push([node,str.length]);
        str += node.data;
    }
    const edits = [];
    for (let i=0;i<str.length;) {
        const word = c => !!c && /[A-Za-z0-9_Α-Ωα-ω₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹]/.test(c);
        const key = keys.find(k=>str.startsWith(k,i)
            && !(word(k[0]) && word(str[i-1]))
            && !(word(k[k.length-1]) && word(str[i+k.length])));
        if (!key) { i++; continue }
        edits.push([i,i+key.length,lexicon[key]]);
        i += key.length;
    }
    for (const [node,start] of parts) {
        const end = start+node.length;
        for (const [a,b,value] of edits.slice().reverse()) {
            if (a < end && b > start)
                node.replaceData(Math.max(0,a-start),Math.min(end,b)-Math.max(start,a),a>=start?value:"");
        }
    }
}
function slot(el, library) {
    const explicit = el.getAttribute("data-asset");
    if (explicit !== null) {
        insist(Object.hasOwn(library,explicit),"Unregistered asset " + explicit);
        return explicit;
    }
    if (el.matches("g") && el.querySelector("text")) return null;
    const title = el.querySelector(":scope > title");
    return [el.id, el.getAttribute("aria-label"), title && title.textContent.trim()]
        .find(k=>k && Object.hasOwn(library,k));
}
function plant(root, library, symbols) {
    const used = new Set();
    const box = create("defs");
    for (const el of visible(root,shapes+",g,use")) {
        if (!root.contains(el)) continue;
        const key = slot(el, library);
        if (!key) continue;
        const file = library[key];
        const {id,xml} = symbols[file];
        insist(!el.querySelector("text,[data-asset]") &&
            ![el,...all(el,shapes)].some(e=>markers.some(m=>getComputedStyle(e).getPropertyValue(m)!=="none")),
            "Binding would discard labels, nested slots or edge markers: "+key);
        if (!used.has(file)) {
            const def = new DOMParser().parseFromString(xml,"image/svg+xml").documentElement;
            box.append(def);
            used.add(file);
        }
        const frame = el.getBBox();
        insist(frame.width>0 && frame.height>0, "Empty slot " + key);
        const ref = create("use");
        for (const a of el.attributes)
            if (!["x","y","width","height","d","points","r","cx","cy","rx","ry","href"].includes(a.localName))
                ref.setAttributeNS(a.namespaceURI,a.name,a.value);
        for (const k of ["x","y","width","height"]) ref.setAttribute(k,frame[k]);
        ref.setAttribute("href","#"+id);
        ref.setAttribute("data-asset",key);
        for (const child of all(el,":scope > title,:scope > desc")) ref.append(child.cloneNode(true));
        el.replaceWith(ref);
    }
    if (used.size) root.append(box);
    return Array.from(used);
}
function signature(root,library,installed=false) {
    const strip = [];
    const occupied = new Set();
    for (const el of visible(root,artwork+",g")) {
        if (Array.from(occupied).some(g=>g.contains(el))) continue;
        const bound = el.matches(shapes+",g,use") && slot(el,library);
        if (bound && el.matches("g")) occupied.add(el);
        const s = getComputedStyle(el);
        const m = el.getScreenCTM();
        const record = [el.id,bound || el.localName, s.direction, s.writingMode,
            ...markers.map(k=>s.getPropertyValue(k)),m && [m.a,m.b,m.c,m.d,m.e,m.f]];
        if (bound && installed) {
            // The icon may have internal margins. Compare the viewport to the original slot.
            record.push(["x","y","width","height"].map(k=>el[k].baseVal.value));
        } else if (el.matches(shapes+",use") || bound) {
            const b = el.getBBox();
            record.push([b.x,b.y,b.width,b.height]);
        }
        strip.push(record);
    }
    return JSON.stringify(strip);
}
function geometry(root, errors) {
    const frame = root.getBoundingClientRect();
    const labels = [], icons = [];
    const names = new Set([root,...all(root,"[id]")].map(el=>el.id).filter(Boolean));
    for (const el of [root,...all(root,"*")]) {
        for (const a of el.attributes) {
            if (a.localName === "href" && !names.has(a.value.slice(1))) errors.push("Broken "+a.value);
            for (const m of a.value.matchAll(urlRef)) if (!names.has(m[1])) errors.push("Broken #"+m[1]);
        }
        const s = getComputedStyle(el);
        for (const key of [...markers,"fill","stroke","clip-path","mask-image","filter"])
            for (const m of s.getPropertyValue(key).matchAll(urlRef))
                if (!names.has(m[1])) errors.push("Broken "+key+" #"+m[1]);
    }
    const outside = (b,f) => b.left<f.left-.5 || b.top<f.top-.5 ||
                              b.right>f.right+.5 || b.bottom>f.bottom+.5;
    for (const el of visible(root,artwork+",g[data-icon],g.icon,g[role=img]")) {
        const s = getComputedStyle(el), b = el.getBoundingClientRect();
        if (s.display==="none" || s.visibility==="hidden" || s.opacity==="0") continue;
        if (!b.width && !b.height) continue;
        const name = el.id || el.getAttribute("data-asset") || el.textContent.trim() || el.localName;
        if (outside(b,frame)) errors.push("Clipping: "+name);
        for (let ancestor=el; ancestor && ancestor!==document.body; ancestor=ancestor.parentElement) {
            if (ancestor.matches("svg") && ancestor!==root &&
                getComputedStyle(ancestor).overflow!=="visible" && outside(b,ancestor.getBoundingClientRect()))
                errors.push("Nested viewport clipping: "+name);
            const ref = Array.from(getComputedStyle(ancestor).clipPath.matchAll(urlRef))[0];
            const clip = ref && document.getElementById(ref[1]);
            if (!clip || clip.children.length!==1 || !clip.firstElementChild.matches("rect")) continue;
            const rect = clip.firstElementChild;
            if (clip.hasAttribute("transform") || rect.hasAttribute("transform")) continue;
            let matrix = ancestor.getScreenCTM();
            if (clip.getAttribute("clipPathUnits")==="objectBoundingBox") {
                const box = ancestor.getBBox();
                matrix = matrix.translate(box.x,box.y).scale(box.width,box.height);
            }
            const [x,y,w,h] = ["x","y","width","height"].map(k=>rect[k].baseVal.value);
            const corners = [[x,y],[x+w,y],[x,y+h],[x+w,y+h]].map(([a,c])=>
                new DOMPoint(a,c).matrixTransform(matrix));
            const xs = corners.map(p=>p.x), ys = corners.map(p=>p.y);
            if (outside(b,{left:Math.min(...xs),right:Math.max(...xs),
                           top:Math.min(...ys),bottom:Math.max(...ys)}))
                errors.push("Rectangular clip: "+name);
        }
        if (el.matches("text")) labels.push([b,name]);
        if (el.matches("use,[data-icon],[role=img],.icon")) icons.push([b,name]);
    }
    const hit = (a,b) => Math.min(a.right,b.right)-Math.max(a.left,b.left)>.5 &&
                          Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>.5;
    for (const [a,label] of labels) {
        for (const [b,icon] of icons) if (hit(a,b)) errors.push("Overlap: "+label+" / "+icon);
    }
    for (let i=0;i<labels.length;i++) for (const [b,name] of labels.slice(i+1))
        if (hit(labels[i][0],b)) errors.push("Overlap: "+labels[i][1]+" / "+name);
    return {labels:labels.length, icons:icons.length};
}
window.press = ({drawing, spec, symbols}) => {
    let root = mount(drawing);
    const {ink,library,lexicon} = spec;
    insist(CSS.supports("font-family",ink.family),"Bad family");
    const errors = [];
    const before = signature(root,library);
    const used = plant(root,library,symbols);
    for (const el of visible(root,"text")) substitute(el,lexicon);
    const checks = [];
    for (const el of visible(root,artwork)) {
        if (el.matches("use")) continue;
        const label = el.matches("text,tspan,textPath");
        const s = getComputedStyle(el);
        const check = {};
        for (const k of ["fill","stroke"]) {
            const v = s.getPropertyValue(k);
            if (!solid(v)) continue;
            const alpha = color(v).a;
            if (!alpha) continue;
            const hex = ink[label && k==="fill" ? "text" : k];
            const channels = hex.slice(1).match(/../g).map(v=>parseInt(v,16));
            el.style.setProperty(k,"rgba("+channels.join(",")+","+alpha+")","important");
            check[k] = [hex.toLowerCase(),alpha];
        }
        if (label) {
            el.style.setProperty("font-family",ink.family,"important");
            el.style.setProperty("font-size",ink.size+"px","important");
        }
        checks.push(check);
    }
    const xml = serial(root);
    root = mount({xml});
    if (before !== signature(root,library,true)) errors.push("Node, layout, direction or marker drift");
    const fonts = new Set();
    visible(root,artwork).filter(e=>!e.matches("use")).forEach((el,i)=>{
        const s = getComputedStyle(el);
        for (const [k,[v,alpha]] of Object.entries(checks[i])) {
            const observed = color(s.getPropertyValue(k));
            if (observed.hex !== v || observed.a !== alpha) errors.push("Paint mismatch: "+k);
        }
        if (el.matches("text,tspan,textPath")) {
            fonts.add(s.fontFamily);
            if (Math.abs(parseFloat(s.fontSize)-ink.size)>.01) errors.push("Font size mismatch");
        }
    });
    if (fonts.size>1) errors.push("Inconsistent family");
    const counts = geometry(root,errors);
    const b = root.getBoundingClientRect();
    insist(b.width>0 && b.height>0 && b.width*b.height<=40000000,"Invalid or oversized viewport");
    return {xml,errors,used,...counts,nodes:JSON.parse(before).length};
};
}"""


def needs(task, files, inputs):
    requested = set(files)
    for line in task.splitlines():
        if re.search(r"\b(required?|requires|must|deliver|create|add|generate)\b|必须|新增|交付|生成|必交|补绘|补充|新图|补画|绘制", line, re.I):
            for name in re.findall(r"[\w./-]+\.(?:svg|png)(?![A-Za-z0-9_])", line, re.I):
                name = name.removeprefix("/input/").removeprefix("/app/output/").removeprefix("./")
                if name not in inputs:
                    requested.add(name)
    return sorted(requested)


def sheet_names(path):
    return path, str(PurePosixPath(path).with_suffix(".png"))


def publication_names(case, spec, wanted):
    """Bind result keys to genuine series products before queuing any new artwork."""
    rules = case.get("output_contract", {})
    required, _ = delivery.requirements(rules, mandatory_only=True)
    required.update(delivery.requirements({"required_fields": case.get("required_fields", [])},
                                          mandatory_only=True)[0])
    descriptors = delivery.descriptors(rules)
    allowed = delivery.permitted(case) or set()
    new_panels = set()
    for scope in (case, *delivery.result_schemas(rules)):
        new_panels.update(delivery.requirements({}, scope.get("required_figures"))[1])
    panels = spec["sheets"]
    primary = spec.get("primary_sheet", panels[0] if panels else None)
    require(not primary or primary in panels, "primary_sheet must name one of the input panels")
    roles = {"caption": "caption.md", "caption_md": "caption.md", "report": "report.md",
             "report_md": "report.md", "summary_json": "figure_details.json", "results": "figure_details.json",
             "results_json": "figure_details.json", "figure_details": "figure_details.json",
             "style_json": "style.json", "assets_map": "assets_map.json", "reproduce_py": "reproduce.py"}
    if primary:
        roles.update(figure=primary, figure_svg=primary, figure_png=sheet_names(primary)[1],
                     figure_pdf=str(PurePosixPath(primary).with_suffix(".pdf")))
    aliases, copies = {}, {}
    destinations = {name for name in wanted if PurePosixPath(name).name in
                    {"figure.svg", "figure.png", "figure.pdf", "caption.md"}}
    supplied = {str(PurePosixPath(name).with_suffix(suffix))
                for k in ("supplies", "generated_svg", "generated_image") for name in spec.get(k, {})
                for suffix in (".svg", ".png")}
    existing = {name for panel in panels for name in sheet_names(panel)}
    overlay = {**spec.get("answers", {}), **(delivery._CONTEXT or {}).get("values", {})}
    for key in sorted(required.intersection(roles)):
        rule = descriptors.get(key, {})
        if rule.get("type") in ("array", "object"):
            continue
        source = roles[key]
        requested = next((rule[k] for k in ("value", "const", "path", "filename", "file", "default")
                          if isinstance(rule.get(k), str)), None)
        if not requested and isinstance(rule.get("enum"), list) and len(rule["enum"]) == 1:
            requested = rule["enum"][0]
        if key in overlay:
            require(not requested or overlay[key] == requested, "File binding changed for " + key)
            requested = overlay[key]
        if key == "figure":
            suffix = PurePosixPath(delivery.contract_name(requested)).suffix.lower() if requested else ""
            if not suffix and rule.get("type") in ("png", "svg", "pdf"):
                suffix = "." + rule["type"]
            if not suffix:
                candidates = [n for n in (wanted or allowed)
                              if n not in new_panels and n.lower().endswith((".png", ".svg", ".pdf"))]
                if len(candidates) == 1:
                    suffix = PurePosixPath(candidates[0]).suffix.lower()
            require(suffix in ("", ".svg", ".png", ".pdf"), "Unsupported figure extension")
            source = roles["figure_" + suffix[1:]] if suffix else primary
        suffix = PurePosixPath(source).suffix.lower()
        if not requested:
            for collection in (wanted, allowed):
                choices = [n for n in collection if n not in new_panels and n.lower().endswith(suffix)
                           and n != "result.json"]
                if source in choices:
                    break
                if len(choices) == 1 and (suffix != ".md" or
                        ("caption" in choices[0].lower()) == key.startswith("caption")):
                    requested = choices[0]
                    break
        target = delivery.contract_name(requested or source)
        require(PurePosixPath(target).suffix.lower() == suffix and target != "result.json",
                "Wrong output format for " + key)
        aliases[key] = requested or source
        if target in existing or target in supplied or target in new_panels:
            source = target
        merge(copies, target, source)
    for target in sorted(destinations - copies.keys() - supplied - existing - new_panels):
        role = "caption" if target.endswith(".md") else "figure_" + PurePosixPath(target).suffix[1:]
        if role in roles:
            copies[target] = roles[role]
    return aliases, copies


def caption_text(spec, output):
    if spec.get("caption"):
        return (spec["caption"].strip() + "\n").encode("utf-8")
    lines = ["# Figure captions"]
    for name in spec["sheets"]:
        canvas = PortableCanvas()
        canvas.mount({"xml": delivery.decode(output[name])})
        labels = [" ".join("".join(node.itertext()).split()) for node in canvas.visible if canvas.kind(node) == "text"]
        lines.extend(["", "## " + name, "", " · ".join(filter(None, labels)) or "No visible text labels."])
    return ("\n".join(lines) + "\n").encode("utf-8")


def proof_pdf(png):
    """Print the checked PNG at its SVG viewport scale. Omit variable IDs and timestamps."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            with fitz.open() as document:
                width, height = struct.unpack(">II", png[16:24])
                page = document.new_page(width=width * .75, height=height * .75)
                page.insert_image(page.rect, stream=png)
                return document.tobytes(no_new_id=True, deflate=True, garbage=4)
    except (ImportError, OSError, AttributeError, RuntimeError, ValueError, TypeError):
        from PIL import Image
        with Image.open(io.BytesIO(png)) as frame:
            rgba = frame.convert("RGBA")
            paper = Image.new("RGB", frame.size, "white")
            paper.paste(rgba, mask=rgba.getchannel("A"))
            buffer = io.BytesIO()
            paper.save(buffer, format="PDF", resolution=96, quality=100, creationDate=False, modDate=False)
            return buffer.getvalue()


def bind_publication(output, spec, copies):
    originals = dict(output)
    for target, source in copies.items():
        if source == "caption.md":
            originals[source] = caption_text(spec, output)
        elif source.endswith(".pdf") and source not in originals:
            png = sheet_names(source)[1]
            if png in originals:
                originals[source] = proof_pdf(originals[png])
        if source in originals:
            require(target not in output or output[target] == originals[source],
                    "Conflicting output names for " + target)
            output[target] = originals[source]


def panel_requests(wanted, copies):
    # Keep every unbound filename as a real drawing request. Aliases only rename
    # existing deliverables and must never stand in for additional treatments.
    return [name for name in wanted if copies.get(name, name) == name]


def prepare(page, base, src, styles):
    spec = discover(base, src)
    drawn = None
    for name in spec["sheets"] + sorted(set(spec["library"].values())):
        drawing = svg_source(base, name, styles)
        hints = page.evaluate("probe", {"drawing": drawing, "defaults": SWATCHES, "manual": {}})
        if drawn is None and name in spec["sheets"]:
            drawn = hints
    options = {k: spec["ink"].pop(k) for k in list(spec["ink"]) if k not in SWATCHES}
    spec["ink"] = page.evaluate("probe", {"drawing": None, "defaults": drawn or SWATCHES,
                                        "manual": spec["ink"]})
    for role, value in options.items():
        if role == "background":
            color = PortableCanvas.paint(value)
            require(color and color[1] == 1, "Choose an opaque background")
            spec["ink"][role] = color[0]
        else:
            spec["ink"][role] = float(str(value).strip().removesuffix("px"))
    validate(spec)
    return spec


def fraction(value):
    text = value.strip()
    opacity = float(text[:-1])/100 if text.endswith("%") else float(text)
    require(math.isfinite(opacity), "Non-finite opacity")
    return max(0., min(1., opacity))


def layered_alpha(canvas, element, channel):
    # A group's opacity is composited once. Fill/stroke opacity is inherited, not multiplied twice.
    style = canvas.styles[element]
    color = canvas.paint(style.get(channel, "none"))
    if not color:
        return None
    alpha = color[1] * fraction(style.get(channel + "-opacity", "1"))
    current = element
    while current is not None:
        alpha *= fraction(canvas.styles[current].get("opacity", "1"))
        current = canvas.parents.get(current)
    return alpha


def bind_slots(drawing, spec):
    """Bind a named label to one unambiguous drawing in its nearest group."""
    canvas = PortableCanvas()
    root = canvas.mount(drawing)
    labels = {**{key: key for key in spec["library"]}, **spec.get("labels", {})}
    require(set(labels.values()) <= spec["library"].keys(), "Unknown asset in labels")
    role_sizes = spec["ink"]
    visible = set(canvas.visible)

    def label_key(el):
        options = [el.get("data-asset"), el.get("id"), el.get("aria-label"),
                   el.findtext(canvas.ns + "title", "").strip(), *el.get("class", "").split()]
        return next((labels[v] for v in options if v in labels), None)

    def graphic(el):
        return el in visible and canvas.kind(el) in canvas.shapes | {"use", "g"}

    def fixed(el):
        return any(widget.get("data-asset") or canvas.kind(widget) == "text" or
                   any(canvas.styles[widget].get(prop, "none") != "none"
                       for prop in ("marker", "marker-start", "marker-mid", "marker-end"))
                   for widget in el.iter())

    for node in canvas.visible:
        if graphic(node) and "data-asset" not in node and label_key(node) and not fixed(node):
            node.set("data-asset", label_key(node))
    text_nodes = [node for node in canvas.visible if canvas.kind(node) == "text"]
    sizes = {}
    for node in text_nodes:
        value = canvas.styles[node]["font-size"].strip().removesuffix("px")
        if re.fullmatch(r"\d+(?:\.\d+)?", value):
            sizes[node] = float(value)
        key = labels.get(" ".join("".join(node.itertext()).split()))
        if not key:
            continue
        group = canvas.parents.get(node)
        while group is not None and canvas.kind(group) == "g":
            if any(e.get("data-asset") for e in group.iter()):
                break
            candidates = [c for c in group if graphic(c) and not fixed(c)]
            if candidates:
                if len(candidates) == 1 and sum(canvas.kind(c) == "text" for c in group.iter()) == 1:
                    candidates[0].set("data-asset", key)
                break
            group = canvas.parents.get(group)
    # Record semantic sizes before the common paint pass overwrites the old font scale.
    for i, node in enumerate(text_nodes):
        attrs = " ".join(node.get(k, "") for k in ("data-role", "class", "id", "role")).lower()
        if re.search(r"note|foot|caption|注释|图注", attrs):
            role = "note"
        elif re.search(r"title|heading|标题", attrs):
            role = "title"
        elif not attrs.strip() and i == 0 and len(sizes) > 1 and (
                sizes.get(node, 0) > min(sizes.values()) and sizes[node] == max(sizes.values())):
            role = "title"
        elif not attrs.strip() and i == len(text_nodes)-1 and len(set(sizes.values())) > 2 and (
                sizes.get(node) == min(sizes.values())):
            role = "note"
        else:
            role = "label"
        if role + "_size" in role_sizes:
            for item in node.iter():
                if canvas.kind(item) in canvas.labels:
                    item.set("data-type-role", role)
    return dict(drawing, xml=ET.tostring(root, encoding="unicode"))


def freeze_style(canvas, root, ink):
    """Write the static cascade into attributes before discarding every source sheet."""
    fields = canvas.inheritable | set((
        "opacity display transform transform-origin transform-box clip-path mask filter marker "
        "stroke-miterlimit stroke-dashoffset vector-effect dominant-baseline clip-rule overflow "
        "flood-color flood-opacity paint-order baseline-shift word-spacing text-decoration "
        "shape-rendering mix-blend-mode isolation x y width height cx cy r rx ry").split())
    for node, style in canvas.styles.items():
        kind = canvas.kind(node)
        if kind == "style":
            canvas.parents[node].remove(node)
            continue
        for prop in sorted(fields.intersection(style)):
            value = style[prop]
            if prop in {"x", "y", "width", "height", "cx", "cy", "r", "rx", "ry"}:
                if node.get(prop) == value.removesuffix("px"):
                    value = node.get(prop)
                elif value in {"auto", "none"} and prop not in node.attrib:
                    continue
            if prop == "transform":
                value = re.sub(r"(?<=\d)px\b", "", value)
            if prop in {"fill", "stroke", "color", "stop-color"}:
                parsed = canvas.paint(value)
                if parsed and parsed[1] == 1 and value.startswith(("rgb", "hsl")):
                    value = parsed[0]
            node.set(prop, value)
        extra = [s for s in node.get("style", "").split(";") if ":" in s
                 and s.split(":", 1)[0].strip() not in fields]
        if extra:
            node.set("style", ";".join(extra))
        else:
            node.attrib.pop("style", None)
        role = node.get("data-type-role")
        if kind in canvas.labels and role and role + "_size" in ink:
            node.set("font-size", f"{ink[role + '_size']:g}px")

    view = root.get("viewBox")
    frame = list(map(float, re.split(r"[\s,]+", view.strip()))) if view else [
        0., 0., *svg_view(ET.tostring(root, encoding="utf-8"))]
    require(len(frame) == 4 and min(frame[2:]) > 0, "Invalid figure viewport")
    background = None
    for rect in canvas.visible:
        if canvas.kind(rect) != "rect":
            continue
        box = [rect.get(k, "0").removesuffix("px") for k in ("x", "y", "width", "height")]
        full = all((i >= 2 and v == "100%") or
                   (re.fullmatch(r"-?[\d.]+", v) and math.isclose(float(v), frame[i]))
                   for i, v in enumerate(box))
        if background is None and canvas.parents.get(rect) is root and (full or
                rect.get("data-role") == "background" or rect.get("id") in {"background", "bg"}):
            background = rect
            continue
        for prop, other in (("rx", "ry"), ("ry", "rx")):
            radius = ink.get(prop, ink.get("radius", ink.get(other)))
            if radius is not None:
                rect.set(prop, f"{radius:g}")
            elif other in rect.attrib and prop not in rect.attrib:
                rect.set(prop, rect.get(other))
    if "background" in ink:
        if background is None:
            background = ET.Element(canvas.ns + "rect")
            root.insert(0, background)
            for field, value in zip(("x", "y", "width", "height"), frame):
                background.set(field, f"{value:g}")
        background.set("data-role", "background")
        background.set("fill", ink["background"])
        for field in ("rx", "ry", "opacity", "fill-opacity"):
            background.attrib.pop(field, None)
    return ET.tostring(root, encoding="unicode")


def count_assets(xml, library):
    canvas = PortableCanvas()
    root = canvas.mount({"xml": xml})
    symbols = {key: "ci-" + digest(path.encode("utf-8"))[:16] for key, path in library.items()}
    totals = Counter()
    visited = 0

    def visit(node, chain, instance=False):
        nonlocal visited
        visited += 1
        require(visited <= 1000000 and len(chain) < 128, "Excessive SVG reference expansion")
        kind = canvas.kind(node)
        if kind in canvas.hidden and not (instance and kind == "symbol"):
            return
        style = canvas.styles[node]
        if style.get("display") == "none" or not fraction(style.get("opacity", "1")):
            return
        if kind == "use":
            if style.get("visibility") in ("hidden", "collapse"):
                return
            href = node.get("href") or node.get("{h\x74tp://www.w3.org/1999/xlink}href", "")
            target = href.removeprefix("#")
            require(target not in chain, "Cyclic SVG use reference " + target)
            if target not in canvas.ids:
                return
            linked = canvas.ids[target]
            target_style = canvas.styles[linked]
            if (target_style.get("display") == "none" or target_style.get("visibility") == "hidden"
                    or not fraction(target_style.get("opacity", "1"))):
                return
            key = node.get("data-asset")
            if key in symbols and target == symbols[key] and canvas.kind(linked) == "symbol":
                totals[key] += 1
                return
            visit(linked, chain + (target,), True)
            return
        for child in node:
            visit(child, chain)

    visit(root, ())
    return dict(totals)


def count_issues(rules, pieces, library):
    totals = Counter()
    for piece in pieces.values():
        totals.update(piece["asset_counts"])
    problems = []

    def compare(panel, key, expected):
        require(key in library, "Unknown required asset " + key)
        current = pieces.get(panel, {}).get("asset_counts", {}) if panel else totals
        actual = current.get(key, 0)
        if actual != expected or (panel and panel not in pieces):
            problems.append(f"{panel or 'series'} / {key}: required_counts={expected}, observed={actual}")

    for key, value in rules.items():
        if isinstance(value, dict):
            for other, expected in value.items():
                if key in library:
                    compare(other, key, expected)
                else:
                    compare(key, other, expected)
        else:
            compare(None, key, value)
    return problems


def series_style(xml, ink, audit_only=False):
    """Finish only active connectors and visible outlines. Leave symbol internals untouched."""
    canvas = PortableCanvas()
    root = canvas.mount({"xml": xml})
    refs = set()
    width = ink.get("stroke_width")
    changed = False
    for item in canvas.visible:
        if canvas.kind(item) not in canvas.shapes:
            continue
        style = canvas.styles[item]
        for prop in ("marker", "marker-start", "marker-mid", "marker-end"):
            refs.update(match[1] for match in canvas.fragment.finditer(style.get(prop, "")))
        if width is not None and layered_alpha(canvas, item, "stroke"):
            old = style.get("stroke-width", "1").strip()
            if not re.fullmatch(r"0+(?:\.0+)?(?:px)?", old):
                canvas.lock(item, {"stroke-width": f"{width:g}"})
                changed = True
    decorated = []
    for key in sorted(refs):
        marker = canvas.ids.get(key)
        if marker is None or canvas.kind(marker) != "marker":
            continue
        parent = canvas.parents.get(marker)
        while parent is not None and canvas.kind(parent) != "symbol":
            parent = canvas.parents.get(parent)
        if parent is not None:
            continue
        decorated.append(key)
        if audit_only:
            continue
        for shape in marker.iter():
            if canvas.kind(shape) not in canvas.shapes:
                continue
            parent = canvas.parents[shape]
            while parent is not marker and canvas.kind(parent) not in canvas.hidden:
                parent = canvas.parents[parent]
            if parent is not marker:
                continue
            attrs = {}
            for prop in ("fill", "stroke"):
                color = canvas.paint(canvas.styles[shape].get(prop, "none"))
                if not color or not color[1]:
                    continue
                pigment = ink["stroke"]
                if color[1] < 1:
                    rgb = ",".join(str(int(pigment[i:i+2], 16)) for i in (1, 3, 5))
                    pigment = f"rgba({rgb},{color[1]})"
                attrs[prop] = pigment
            if attrs:
                canvas.lock(shape, attrs)
                changed = True
    if not audit_only:
        if changed:
            root = canvas.mount({"xml": ET.tostring(root, encoding="unicode")})
        xml = freeze_style(canvas, root, ink)
        canvas.mount({"xml": xml})

    colors, widths, fonts, sizes, alpha = set(), set(), set(), set(), []
    for item in canvas.visible:
        style = canvas.styles[item]
        if canvas.kind(item) not in canvas.shapes | canvas.labels:
            continue
        if canvas.kind(item) in canvas.labels:
            fonts.add(style["font-family"].strip("\"'"))
            sizes.add(style["font-size"].removesuffix("px"))
        for prop in ("fill", "stroke"):
            opacity = layered_alpha(canvas, item, prop)
            if not opacity:
                continue
            alpha.append(opacity)
            colors.add(canvas.paint(style[prop])[0])
            if prop == "stroke":
                widths.add(style.get("stroke-width", "1").strip().removesuffix("px"))
    return xml, {"arrow_markers": decorated, "stroke_widths": sorted(widths), "colors": sorted(colors),
                 "families": sorted(fonts), "font_sizes": sorted(sizes),
                 "alpha_range": [min(alpha), max(alpha)] if alpha else None}


def restore_if_worse(drawing, original, proof, edited):
    """Compare introduced geometric defects against the unedited, self-contained source."""
    kinds = ("clipping:", "rectangular clip:", "overlap:", "node, layout")
    defects = [e for e in proof["errors"] if e.lower().startswith(kinds)]
    if not defects or drawing.get("css") or proof["used"]:
        return edited
    prior = PortableCanvas()
    root = prior.mount(drawing)
    prior.geometry(root)
    prior_defects = [e for e in prior.errors if e.lower().startswith(kinds)]
    if len(defects) <= len(prior_defects):
        return edited
    proof["rollback"] = "Original SVG restored after a new collision, clipped label or geometry change."
    proof["errors"].append(proof["rollback"])
    _, proof["style_audit"] = series_style(drawing["xml"], {}, audit_only=True)
    return original


def approved_image(work, filename):
    data = local(work, filename).read_bytes()
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("Pillow is required to validate approved bitmap input")
    with Image.open(io.BytesIO(data)) as image:
        require(image.format in {"PNG", "JPEG"} and image.width * image.height <= 40000000,
                "Unsupported or oversized bitmap")
        image.load()
        require(getattr(image, "n_frames", 1) == 1, "Expected one still image")
        result = io.BytesIO()
        image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(
            result, format="PNG")
        return valid_preview(result.getvalue(), image.size)


def pending_figures(panels, wanted):
    known = {f for p in panels for f in sheet_names(p)}
    missing = {}
    for name in wanted:
        extension = PurePosixPath(name).suffix.lower()
        if name not in known and extension in {".png", ".svg"}:
            key = name if extension == ".svg" else str(PurePosixPath(name).with_suffix(".svg"))
            missing.setdefault(key, []).append(name)
    return missing


def submissions(spec, missing):
    vectors, images = {}, {}
    for field, target in (("supplies", vectors), ("generated_svg", vectors), ("generated_image", images)):
        for name, path in spec.get(field, {}).items():
            require(PurePosixPath(name).suffix.lower() in {".png", ".svg"}, "Invalid new figure name")
            destination = str(PurePosixPath(name).with_suffix(".svg"))
            require(destination in missing, "Unexpected supplied figure " + name)
            merge(target, destination, path)
    require(not vectors.keys() & images.keys(), "Choose one source per new figure")
    return vectors, images


def drawing_tasks(spec, task, missing, vectors, images):
    return [{"destination": key, "deliver": names, "brief": task, "ink": spec["ink"],
             "models": spec["sheets"], "motifs": spec["library"], "terms": spec["lexicon"],
             "required_counts": spec.get("required_counts", {}),
             "format": "editable SVG" if key in names else "approved PNG, JPEG or SVG"}
            for key, names in missing.items() if key not in vectors and (key not in images or key in names)]


def compose(page, raw, work, src, styles, spec, wanted, task):
    panels = spec["sheets"]
    require(sorted(panels + list(set(spec["library"].values()))) ==
            sorted(n for n in src if n.lower().endswith(".svg")),
            "The lock must account for each SVG exactly once as panel or asset")
    missing = pending_figures(panels, wanted)
    vectors, images = submissions(spec, missing)
    queue = drawing_tasks(spec, task, missing, vectors, images)
    issues = ["Drawing needed: " + item["destination"] for item in queue]
    pieces, output, symbols = {}, {QUEUE: encode(queue), "drawing_tasks.json": encode(queue)}, {}
    warnings = []
    for destination, filename in images.items():
        png = sheet_names(destination)[1]
        require(png in missing[destination], "An approved bitmap cannot replace a required editable SVG")
        output[png] = approved_image(work, filename)
        pieces[png] = {"preview": png, "vector_sha256": None, "raster_sha256": digest(output[png]),
                       "renderer": "approved_image", "style_audit": {"stroke_widths": []},
                       "used": [], "asset_counts": {}, "labels": None, "icons": None}
        warnings.append(png + " is an approved bitmap. Vector style and label checks do not apply.")
    unrendered = []
    active = None if isinstance(page, PortableCanvas) else page
    for name in sorted(set(spec["library"].values())):
        code = "ci-" + digest(name.encode("utf-8"))[:16]
        xml = page.evaluate("motif", {"drawing": svg_source(raw, name, styles), "prefix": code})
        symbols[name] = {"id": code, "xml": xml}

    for name in panels + sorted(vectors):
        if name in panels:
            drawing = svg_source(raw, name, styles)
        else:
            drawing = svg_source(work, vectors[name], {})
        drawing = bind_slots(drawing, spec)
        proof = page.evaluate("press", {"drawing": drawing, "spec": spec, "symbols": symbols})
        svg, png = sheet_names(name)
        require(svg not in output and png not in output, "Ambiguous export " + name)
        xml, proof["style_audit"] = series_style(proof.pop("xml"), spec["ink"])
        output[svg] = (xml + "\n").encode("utf-8")
        backend, previews = svg_proofs([output[svg]], lambda docs, size: browser_proofs(docs, size, active))
        if proof["errors"] and name in panels:
            previous = local(raw, name).read_bytes()
            output[svg] = restore_if_worse(drawing, previous, proof, output[svg])
            if "rollback" in proof:
                restored = re.sub(r"^\s*<\?xml\s+[^?]*\?>", "", drawing["xml"], count=1, flags=re.I)
                backend, previews = svg_proofs([restored.encode("utf-8")],
                                               lambda docs, size: browser_proofs(docs, size, active))
        if previews:
            output[png] = previews[0]
        else:
            unrendered.append(name)
        cues = {"Review transformed bounds", "Review transformed clip", "Review icon bounds",
                "Review unspecified SVG viewport", "Review relative SVG length"}
        for message in proof.pop("errors"):
            (warnings if message.startswith(tuple(cues)) else issues).append(name + " / " + message)
        if not proof["nodes"]:
            issues.append(name + " / No visible artwork")
        proof["asset_counts"] = count_assets(delivery.decode(output[svg]), spec["library"])
        pieces[name] = dict(proof, preview=png if previews else None, vector_sha256=digest(output[svg]),
                            raster_sha256=digest(output[png]) if previews else None, renderer=backend)
    if not pieces and not queue:
        issues.append("No panels")
    issues.extend(count_issues(spec.get("required_counts", {}), pieces, spec["library"]))
    return output, pieces, issues, unrendered, warnings


def replay_script(work, spec, source):
    drafts = {}
    for field in ("supplies", "generated_svg", "generated_image"):
        for name in spec.get(field, {}).values():
            drafts[name] = base64.b64encode(local(work, name).read_bytes()).decode("ascii")
    bundle = base64.b64encode(encode({"spec": spec, "source": source, "drafts": drafts})).decode("ascii")
    return ('''import sys
sys.dont_write_bytecode = True

import argparse
import base64
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description="Rebuild the checked figure series in fresh directories.")
mounted = Path("/skills/weekly-skill")
parser.add_argument("--kit", type=Path, default=mounted if (mounted / "engine").is_dir() else Path.cwd())
parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/replay-work"))
parser.add_argument("--publish", "--output", type=Path, default=Path("/app/replay-output"))
args = parser.parse_args()
bundle = json.loads(base64.b64decode("''' + bundle + '''"))
for folder in (args.scratch, args.publish):
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit("Choose empty replay directories")

def run(verb):
    subprocess.run([sys.executable, "-B", args.kit / "engine" / "canopy_ink.py", verb,
                    "--source", args.source, "--scratch", args.scratch, "--publish", args.publish], check=True)

run("init")
if json.loads((args.scratch / "intake.json").read_bytes())["sha256"] != bundle["source"]:
    raise SystemExit("Source content differs from the published edition")
for name, data in bundle["drafts"].items():
    target = (args.scratch / name).resolve()
    if not target.is_relative_to(args.scratch.resolve()):
        raise SystemExit("Invalid approved drawing path")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(base64.b64decode(data))
(args.scratch / "spec.json").write_bytes(json.dumps(bundle["spec"], ensure_ascii=False).encode("utf-8"))
run("build")
run("verify")
''').encode("utf-8")


def evidence(work, spec, src, pieces, notes, issues):
    def cell(text):
        return str(text).replace("|", "\\|").replace("\n", " ")

    rows = ["# Field-trial figure review", "", f"Reviewed {len(pieces)} panels for typography and asset placement.",
            "Confirm units, treatment order and arrowheads against the original trial. Check inference against the study records.", "",
            "| Panel | Labels | Visible asset counts | Line widths | Preview |",
            "|---|---:|---|---|---|"]
    for name, piece in sorted(pieces.items()):
        counts = "、".join(f"{k} × {v}" for k, v in sorted(piece["asset_counts"].items()))
        widths = "、".join(piece["style_audit"]["stroke_widths"])
        label_count = piece["labels"] if piece["labels"] is not None else "unavailable for bitmap"
        rows.append("| " + " | ".join(map(cell, (name, label_count, counts or "none", widths or "none",
                                                 piece["renderer"] or "unavailable"))) + " |")
    rows += ["", "## Agronomy terms", "", "| Source term | Approved term |", "|---|---|"]
    rows.extend(f"| {cell(k)} | {cell(v)} |" for k, v in sorted(spec["lexicon"].items()))
    if not spec["lexicon"]:
        rows.append("| No substitutions | Preserved original |")
    for title, items in (("Advisories", notes), ("Outstanding evidence", issues)):
        rows.extend(["", "## " + title, ""] + ["- " + cell(m) for m in (items or ["none"])])
    return {"report.md": ("\n".join(rows)+"\n").encode("utf-8"),
            "figure_details.json": encode(pieces), "spec.json": encode(spec),
            "style.json": encode(spec["ink"]),
            "assets_map.json": encode({"assets": spec["library"], "labels": spec.get("labels", {}),
                                        "required_counts": spec.get("required_counts", {})}),
            "reproduce.py": replay_script(work, spec, src)}


def complete_series(plan, raw, src, styles):
    """Resolve omitted settings in memory. Keep each explicit answer, style and asset choice."""
    plan = normalize_plan(plan)
    validate(plan)
    defaults = discover(raw, src)
    if set(SWATCHES) - set(plan.get("ink", {})):
        defaults = prepare(PortableCanvas(), raw, src, styles)
    resolved = {**defaults, **plan}
    if set(SWATCHES) - set(plan.get("ink", {})):
        resolved["ink"] = {**defaults["ink"], **plan.get("ink", {})}
    if "sheets" not in plan:
        resolved["sheets"] = sorted(set(defaults["sheets"]) - set(resolved["library"].values()))
    validate(resolved)
    return resolved


def series_plan(raw, work, src, styles, explicit=None, inspecting=False):
    """Prefer the operator's complete plan to input defaults and automatic style inference."""
    candidate = local(work, "spec.json")
    intake = local(work, "intake.json")
    if explicit is not None:
        path = delivery.safe_root(explicit)
        require(path.is_file(), "Missing explicit series spec")
    elif candidate.is_file() and (inspecting or not intake.is_file() or
                                  load(intake).get("sha256") == src):
        path = candidate
    elif "spec.json" in src:
        path = local(raw, "spec.json")
    else:
        path = None
    if path is not None:
        return complete_series(load(path), raw, src, styles), "approved plan"
    if inspecting:
        return prepare(PortableCanvas(), raw, src, styles), "source inventory"
    with canvas(raw, src, styles) as page:
        return prepare(page, raw, src, styles), "source inventory"


def inspect_series(argv):
    parser = argparse.ArgumentParser(description="Read the plot series and prepare a local review plan")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--spec", "--plan", type=Path)
    opts = parser.parse_args(argv)
    raw, work, out = map(delivery.safe_root, (opts.source, opts.scratch, opts.publish))
    for a, b in ((raw, work), (work, out), (out, raw)):
        require(not (a.is_relative_to(b) or b.is_relative_to(a)), "Use three disjoint directories")
    src = inventory(raw)
    styles = {name: delivery.read_text(local(raw, name)) for name in src if name.lower().endswith(".css")}
    draft, origin = series_plan(raw, work, src, styles, opts.spec, inspecting=True)
    case = load(local(raw, "case.json")) if "case.json" in src else {}
    task = delivery.read_text(local(raw, "task.md")) if "task.md" in src else ""
    fields, files = contract(case)
    wanted = needs(task, files, src)
    _, copies = publication_names(case, draft, wanted)
    wanted = sorted(set(wanted) | copies.keys())
    missing = pending_figures(draft["sheets"], panel_requests(wanted, copies))
    summary = ["# Crop diagram series inventory", "", "Style source — " + origin,
               "Panel count — " + str(len(draft["sheets"])),
               "Registered artwork — " + str(len(draft["library"])),
               "Glossary entries — " + str(len(draft["lexicon"])), "",
               "| Source | Role | SHA-256 |", "|---|---|---|"]
    for name, checksum in src.items():
        role = ("panel" if name in draft["sheets"] else
                "asset" if name in draft["library"].values() else "reference")
        summary.append(f"| {name} | {role} | {checksum} |")
    summary.extend(["", "## Publication checks", "", "Required fields — " + ", ".join(sorted(fields)),
                    "Required outputs — " + ", ".join(sorted(wanted)),
                    "New artwork needed — " + ", ".join(sorted(missing)), ""])
    for key, value in draft.get("required_counts", {}).items():
        if isinstance(value, dict):
            summary.extend(f"- {key} / {token} requires {count} visible uses." for token, count in value.items())
        else:
            summary.append(f"- {key} requires {value} visible uses across the series.")
    targets = [local(work, n) for n in ("series_digest.md", "starter.json", "series.starter.json")]
    if opts.spec:
        require(delivery.safe_root(opts.spec) not in targets, "Choose a separate approved spec filename")
    require(src == inventory(raw), "Inputs changed during inspection")
    save(targets[0], ("\n".join(summary) + "\n").encode("utf-8"))
    for path in targets[1:]:
        save(path, draft)
    return 0


def execute(args):
    raw, work, out = (p.resolve() for p in (args.source, args.scratch, args.publish))
    for a, b in ((raw, work), (raw, out), (work, out)):
        require(not (a.is_relative_to(b) or b.is_relative_to(a)), "Choose three disjoint roots")
    case = load(local(raw, "case.json"))
    fields, files = contract(case)
    result = {key: None for key in fields}
    result.update(case_id=case["case_id"], status="partial", problems=[], pieces={}, warnings=[])
    allowed = delivery.permitted(case)
    receipt = local(out if allowed is None or "result.json" in allowed else work, "result.json")
    checking = args.step == "verify"
    release = delivery.Receipt(receipt, result, files, save, case.get("output_contract"))
    release.output_root = out
    if not checking:
        release.save()
    try:
        task = delivery.read_text(local(raw, "task.md"))
        src = inventory(raw)
        release.sources = src
        wanted = needs(task, files, src)
        for name in set(wanted) | (allowed or set()):
            local(out, name)
        require(allowed is None or set(wanted) <= allowed, "A required output is outside allowed_files")
        styles = {k: delivery.read_text(raw/k) for k in src if k.lower().endswith(".css")}
        index = local(work, "intake.json")
        lock = local(work, "spec.json")
        if args.step == "init":
            preserve = lock.is_file() and (not index.is_file() or load(index).get("sha256") == src)
            spec, _ = series_plan(raw, work, src, styles)
            _, copies = publication_names(case, spec, wanted)
            wanted = sorted(set(wanted) | copies.keys())
            save(index, {"sha256": src, "requested": wanted, "stylesheets": list(styles),
                         "automatic": bool((delivery._CONTEXT or {}).get("automatic"))})
            if not preserve:
                save(lock, spec)
            pending = pending_figures(spec["sheets"], panel_requests(wanted, copies))
            save(local(work, "drawing_tasks.json"), drawing_tasks(spec, task, pending, {}, {}))
            release.save()
            return 0
        require(load(index)["sha256"] == src, "Input changed since init")
        spec = complete_series(load(lock), raw, src, styles)
        original = discover(raw, src)
        for key, rule in original["required_counts"].items():
            require(spec.get("required_counts", {}).get(key) == rule, "Cannot weaken required_counts")
        require(set(original["library"].values()) <= set(spec["library"].values()),
                "A registered asset cannot be reclassified as a series panel")
        require(set(spec["answers"]) <= set(fields) - delivery.SYSTEM_FIELDS,
                "Only additional contract fields can be answered")
        delivery.protect(spec["answers"])
        result.update(spec["answers"])
        aliases, copies = publication_names(case, spec, wanted)
        result.update(aliases)
        wanted = sorted(set(wanted) | copies.keys())
        release.required.update(copies)
        with canvas(raw, src, styles) as page:
            output, pieces, issues, unrendered, warnings = compose(
                page, raw, work, src, styles, spec, panel_requests(wanted, copies), task)
        result["pieces"] = pieces
        for key, rule in delivery.descriptors(case.get("output_contract")).items():
            if key in {"results", "figure_details", "figures"} and result.get(key) is None:
                if rule.get("type") == "object":
                    result[key] = pieces
                elif rule.get("type") == "array":
                    result[key] = list(pieces)
        result["warnings"] = warnings
        widths = sorted({w for piece in pieces.values() for w in piece["style_audit"]["stroke_widths"]})
        if len(widths) > 1:
            result.setdefault("warnings", []).append(
                "Review mixed stroke widths (" + ", ".join(widths) + "). Preserve quantitative encodings.")
        result["problems"] = issues
        if unrendered:
            note = ("No usable SVG rasterizer for " + ", ".join(unrendered) +
                    ". Edited SVG retained. PNG preview and raster verification unavailable.")
            warnings.append(note)
        issues.extend("Unanswered: " + k for k in fields if k not in release.optional and result[k] is None)
        if not checking:
            save(local(work, "drawing_tasks.json"), output["drawing_tasks.json"])
        output.update(evidence(work, spec, src, pieces, warnings, issues))
        bind_publication(output, spec, copies)
        if allowed is not None:
            output = {k: v for k, v in output.items() if k in allowed}
            existing = inventory(out) if out.exists() else {}
            if set(existing) - allowed:
                issues.append("Unexpected files outside allowed_files: " + ", ".join(sorted(set(existing) - allowed)))
        if not any(k.lower().endswith((".svg", ".png", ".pdf")) for k in output):
            issues.append("No figure could be delivered")
        issues.extend("Missing deliverable: " + file for file in wanted
                      if file not in output and file != "result.json")
        require(src == inventory(raw), "Inputs changed during rendering")
        stamp = local(work, "edition.json")
        edition = {"lock": digest(encode(spec)), "artifacts": {k: digest(v) for k,v in output.items()}}
        release.expected.update(output)
        release.unavailable.update(set(wanted) - output.keys() - {"result.json"})
        if checking:
            release.refresh()
            previous = delivery.original(load(receipt))
            require(previous.get("status") in ("completed", "partial"), "Invalid result status")
            previous["status"] = "partial"
            if previous != result:
                issues.append("Result differs from the locked series")
            if load(stamp) != edition:
                issues.append("Specification or edition changed since build")
            for name, data in output.items():
                path = local(out, name)
                if not path.is_file() or path.read_bytes() != data:
                    issues.append("Missing or altered export: " + name)
            if not issues:
                result["status"] = "completed"
        else:
            for name, data in output.items():
                save(local(out, name), data)
            # Retire only an unchanged preview created by our own prior edition.
            if unrendered and stamp.is_file():
                previous = load(stamp).get("artifacts", {})
                for name in unrendered:
                    png = sheet_names(name)[1]
                    old = local(out, png)
                    if old.is_file() and digest(old.read_bytes()) == previous.get(png):
                        old.unlink()
            save(stamp, edition)
        absent_on_disk = release.save(final=True)
        return absent_on_disk or int(bool(issues))
    except Exception as exc:
        result["problems"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Unify editable scientific SVG panels and prove their layout.")
    commands = parser.add_subparsers(dest="step", required=True)
    for name, description in (("init", "Catalogue inputs and write the five style roles"),
                              ("build", "Produce vector panels and PNG proofs"),
                              ("verify", "Reconstruct and compare every published file")):
        cmd = commands.add_parser(name, help=description, description=description)
        cmd.add_argument("--source", "--input", type=Path, default=Path("/input"))
        cmd.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        cmd.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return execute(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.step == "verify" else 2


def main():
    if sys.argv[1:2] == ["inspect"]:
        try:
            return inspect_series(sys.argv[2:])
        except (ValueError, OSError, TypeError, KeyError, ET.ParseError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    return delivery.dispatch("canopy_ink", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
