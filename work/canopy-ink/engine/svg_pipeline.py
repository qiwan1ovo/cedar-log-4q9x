"""Static SVG parsing, scientific fingerprints, and vector editing."""
import math
import re
from collections import Counter
from xml.etree import ElementTree as ET

from ink_common import CSS_COLORS, digest, require


# Static selector grammar. Punctuation inside attribute values never splits a selector.
_ATTR = re.compile(r"""^\[\s*([\w:-]+)\s*(?:(~=|\|=|\^=|\$=|\*=|=)\s*(['"]?)(.*?)\3\s*)?\]$""")
_TOKEN = re.compile(r"""(?:\[(?:[^'"\]]|"[^"]*"|'[^']*')*\]|:root|[.#]?[\w-]+|\*)|[\s>+~]+""")
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_LENGTH = re.compile(rf"({_NUMBER})(px|pt|em|rem|%)?")


def _selector(term):
    """Return alternating compound selectors / combinators plus CSS specificity."""
    parts, compound, pos = [], [], 0
    weight = [0, 0, 0]
    for token in _TOKEN.finditer(term):
        if token.start() != pos:
            return None
        pos, value = token.end(), token[0]
        if value[0].isspace() or value[0] in ">+~":
            relation = value.strip() or " "
            if not compound or len(relation) > 1:
                return None
            parts.extend((compound, relation))
            compound = []
        elif value.startswith("["):
            match = _ATTR.fullmatch(value)
            if not match:
                return None
            compound.append(match.groups())
            weight[1] += 1
        else:
            if value != "*":
                weight[0 if value.startswith("#") else 1 if value[0] in ".:" else 2] += 1
            compound.append(value)
    if pos != len(term) or not compound:
        return None
    return parts + [compound], tuple(weight)


def _attribute(element, test):
    key, op, _, expected = test
    value = element.get(key)
    if value is None:
        return False
    if not op:
        return True
    return {"=": value == expected, "~=": expected in value.split(),
            "|=": value == expected or value.startswith(expected + "-"),
            "^=": value.startswith(expected), "$=": value.endswith(expected),
            "*=": expected in value}[op]


def _expand(value, variables, stack=(), budget=None):
    """Expand balanced var() calls, including nested fallbacks such as rgb()."""
    if budget is None:
        budget = [256]
    budget[0] -= 1
    require(len(stack) < 24 and budget[0] > 0, "Excessive CSS variable nesting")
    for _ in range(64):
        start = value.find("var(")
        if start == -1:
            return value
        require(len(value) < 32768, "Excessive CSS variable expansion")
        depth = 1
        for index in range(start + 4, len(value)):
            depth += (value[index] == "(") - (value[index] == ")")
            if not depth:
                break
        require(not depth, "Unbalanced CSS var()")
        key, comma, fallback = value[start + 4:index].partition(",")
        key = key.strip()
        require(re.fullmatch(r"--[\w-]+", key), "Invalid CSS variable")
        if key in variables and key not in stack:
            replacement = _expand(variables[key], variables, stack + (key,), budget)
        else:
            replacement = ""
        if not replacement and comma:
            replacement = _expand(fallback.strip(), variables, stack, budget)
        if not replacement:
            return ""
        value = value[:start] + replacement + value[index + 1:]
    raise ValueError("Excessive CSS variable expansion")


def _font(value):
    size = re.search(r"(?:^|\s)(\d*\.?\d+(?:px|pt|em|rem|%))(?:\s*/\s*\S+)?\s+(.+)$", value)
    if not size:
        return {}
    prefix = value[:size.start()].split()
    return {"font-size": size[1], "font-family": size[2],
            "font-weight": next((item for item in prefix
                                 if re.fullmatch(r"bold(?:er)?|lighter|[1-9]00", item)), "normal"),
            "font-style": next((item for item in prefix if item in {"italic", "oblique"}), "normal"),
            "font-variant": "small-caps" if "small-caps" in prefix else "normal"}


def _cascade(inherited, node, matched, inheritable, initial):
    values = {k: v for k, v in inherited.items() if k in inheritable or k.startswith("--")}
    values.update(node.attrib)
    if "marker" in node.attrib:
        for edge in ("start", "mid", "end"):
            values["marker-" + edge] = node.get("marker-" + edge, node.get("marker"))
    declarations = []
    for style, specificity in matched:
        for item in style.split(";"):
            key, colon, value = item.partition(":")
            if not colon:
                continue
            key = key.strip()
            important = re.search(r"!\s*important\s*$", value, re.I)
            value = value[:important.start()].strip() if important else value.strip()
            declarations.append(((bool(important), specificity), key, value))
    # Sorting is stable. Later declarations with equal specificity win.
    declarations.sort(key=lambda entry: entry[0])
    variables = {k: v for k, v in values.items() if k.startswith("--")}
    variables.update((k, v) for _, k, v in declarations if k.startswith("--"))
    for key, value in variables.items():
        values[key] = _expand(value, variables, (key,))
    for _, key, value in declarations:
        if key.startswith("--"):
            continue
        key, value = key.lower(), _expand(value, variables)
        if not value:
            continue
        if key == "font":
            values.update(_font(value))
        elif key == "marker":
            for edge in ("start", "mid", "end"):
                values["marker-" + edge] = value
        else:
            values[key] = value
    for key in list(values):
        if key.startswith("--") or key in {"id", "class", "style", "aria-label"} or key.startswith("data-"):
            continue
        value = _expand(values[key], variables) if "var(" in values[key] else values[key]
        if value == "inherit" or (value == "unset" and key in inheritable) or not value:
            value = inherited.get(key, initial.get(key, ""))
        elif value in {"initial", "unset"}:
            value = initial.get(key, "")
        if value.lower() == "currentcolor":
            value = inherited.get("color", "black") if key == "color" else values.get("color", "black")
        if value or key in node.attrib:
            values[key] = value
        else:
            values.pop(key)
    size = _LENGTH.fullmatch(values["font-size"])
    parent = _LENGTH.fullmatch(inherited.get("font-size", "16px"))
    if size and size[2] in {"pt", "em", "rem", "%"}:
        em = float(parent[1]) if parent else 16
        factor = {"pt": 96/72, "em": em, "rem": 16, "%": em/100}[size[2]]
        values["font-size"] = f"{float(size[1])*factor:g}px"
    return values


def _box(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _arc_extrema(p, q, args):
    """SVG endpoint-to-center conversion plus all extrema on the swept arc."""
    rx, ry, rotation, large, sweep = args[:5]
    rx, ry = abs(rx), abs(ry)
    if not rx or not ry or p == q:
        return []
    phi = math.radians(rotation)
    c, s = math.cos(phi), math.sin(phi)
    dx, dy = (p[0]-q[0])/2, (p[1]-q[1])/2
    x, y = c*dx + s*dy, c*dy - s*dx
    norm = math.hypot(x/rx, y/ry)
    if norm > 1:
        rx, ry = rx*norm, ry*norm
    scale = math.sqrt(max(0., 1/(norm*norm) - 1)) * (-1 if large == sweep else 1)
    u, v = scale*rx*y/ry, -scale*ry*x/rx
    cx, cy = (p[0]+q[0])/2 + c*u-s*v, (p[1]+q[1])/2 + s*u+c*v
    start = math.atan2((y-v)/ry, (x-u)/rx)
    end = math.atan2((-y-v)/ry, (-x-u)/rx)
    sign = 1 if sweep else -1
    points = []
    for angle in (math.atan2(-s*ry, c*rx), math.atan2(c*ry, s*rx)):
        for t in (angle, angle+math.pi):
            if (sign*(t-start)) % math.tau <= (sign*(end-start)) % math.tau:
                points.append((cx + c*rx*math.cos(t)-s*ry*math.sin(t),
                               cy + s*rx*math.cos(t)+c*ry*math.sin(t)))
    return points


def _bezier_extrema(a, b, c, d):
    points = []
    for i in (0, 1):
        qa, qb, qc = (-a[i]+3*b[i]-3*c[i]+d[i], 2*(a[i]-2*b[i]+c[i]), b[i]-a[i])
        disc = qb*qb-4*qa*qc
        if abs(qa) < 1e-12:
            roots = [-qc/qb] if qb else []
        elif disc >= 0:
            roots = [(-qb + sign*math.sqrt(disc))/(2*qa) for sign in (-1, 1)]
        else:
            roots = []
        for t in roots:
            if 0 < t < 1:
                points.append(tuple((1-t)**3*a[j]+3*(1-t)**2*t*b[j]+3*(1-t)*t*t*c[j]+t**3*d[j]
                                    for j in (0, 1)))
    return points


def _path_box(data):
    """Local user-space bounds, accounting for relative coordinates and curve extrema."""
    tokens = re.findall(rf"[a-zA-Z]|{_NUMBER}", data)
    arity = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}
    points, command, previous, index = [], "", "", 0
    p = start = control = (0., 0.)
    while index < len(tokens):
        if tokens[index].isalpha():
            command = tokens[index]
            index += 1
        op = command.upper()
        if op not in arity or index + arity[op] > len(tokens):
            return None
        args = list(map(float, tokens[index:index + arity[op]]))
        index += arity[op]
        x, y = p if command.islower() else (0., 0.)

        def pair(i):
            return x + args[i], y + args[i+1]

        if op == "Z":
            q, command = start, ""
        elif op == "H":
            q = (x + args[0], p[1])
        elif op == "V":
            q = (p[0], y + args[0])
        else:
            q = pair(-2)
        if op == "M":
            start = q
            command = "l" if command == "m" else "L"
        elif op in {"C", "S", "Q", "T"}:
            reflected = tuple(2*p[j] - control[j] for j in (0, 1))
            if op in {"Q", "T"}:
                control = pair(0) if op == "Q" else reflected if previous in {"T", "Q"} else p
                b, c = [tuple((anchor[j]+2*control[j])/3 for j in (0, 1)) for anchor in (p, q)]
            else:
                b = pair(0) if op == "C" else reflected if previous in {"C", "S"} else p
                c = control = pair(-4)
            points.extend(_bezier_extrema(p, b, c, q))
        elif op == "A":
            points.extend(_arc_extrema(p, q, args))
        points.append(q)
        p, previous = q, op
    return _box(points) if points else None


def _text_parts(node):
    """The rendered character stream excludes accessibility and metadata subtrees."""
    if PortableCanvas.kind(node) in {"title", "desc", "metadata"}:
        return
    if node.text:
        yield node, "text", node.text
    for child in node:
        yield from _text_parts(child)
        if child.tail:
            yield child, "tail", child.tail


def visible_text(node):
    return "".join(value for _, _, value in _text_parts(node))


def is_connector(canvas, node):
    kind, style = canvas.kind(node), canvas.styles[node]
    if kind not in canvas.shapes:
        return False
    if kind == "line" or any(style.get(key, "none") != "none" for key in
                             ("marker", "marker-start", "marker-mid", "marker-end")):
        return True
    tokens = (node.get("data-role", "") + " " + node.get("class", "")).lower().split()
    if {"connector", "edge", "arrow", "link"}.intersection(tokens):
        return True
    return kind in {"polyline", "path"} and style.get("fill", "black") == "none"


class PortableCanvas:
    """One deterministic SVG cascade and editing pipeline for every host."""

    ns = "{http://www.w3.org/2000/svg}"
    hidden = set("defs symbol marker mask pattern clipPath linearGradient radialGradient filter metadata title desc style".split())
    shapes = set("path rect circle ellipse line polygon polyline".split())
    labels = {"text", "tspan", "textPath"}
    fragment = re.compile(r"""url\(\s*['"]?#([^'"\s)]+)['"]?\s*\)""", re.I)
    initial = {"fill": "black", "stroke": "none", "font-size": "16px", "font-family": "sans-serif",
               "color": "black", "visibility": "visible"}
    inheritable = set(("fill stroke fill-opacity stroke-opacity stroke-linecap stroke-linejoin stroke-width "
                       "stroke-dasharray fill-rule stop-color stop-opacity color font-family font-size font-weight "
                       "font-style text-anchor letter-spacing visibility marker-start marker-mid marker-end "
                       "direction writing-mode font-variant font-stretch word-spacing stroke-dashoffset").split())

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
        if isinstance(selector, str):
            parsed = _selector(selector.strip())
            if not parsed:
                return False
            selector = parsed[0]

        def matches_compound(element, terms):
            for part in terms:
                if isinstance(part, tuple):
                    if not _attribute(element, part):
                        return False
                elif part == ":root":
                    if element in self.parents:
                        return False
                elif part.startswith("."):
                    if part[1:] not in element.get("class", "").split():
                        return False
                elif part.startswith("#"):
                    if element.get("id") != part[1:]:
                        return False
                elif part not in ("*", self.kind(element)):
                    return False
            return True

        def visit(element, index):
            if not matches_compound(element, selector[index]):
                return False
            if index == 0:
                return True
            parent = self.parents.get(element)
            op = selector[index-1]
            if op in {"+", "~"} and parent is not None:
                siblings = list(parent)
                previous = siblings[:siblings.index(element)]
                return any(visit(other, index-2) for other in (previous[-1:] if op == "+" else previous))
            while parent is not None:
                if visit(parent, index-2):
                    return True
                if op == ">":
                    break
                parent = self.parents.get(parent)
            return False

        return visit(node, len(selector)-1)

    def mount(self, drawing):
        ET.register_namespace("", self.ns[1:-1])
        ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
        raw = drawing["xml"]
        require(not re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I), "Unexpected DTD")
        root = ET.fromstring(raw)
        self.root = root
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
                    for term in re.split(r",(?=[^\]]*(?:\[|$))", selector.strip()):
                        parsed = _selector(term.strip())
                        if not parsed:
                            self.errors.append("Review complex selector " + term)
                            continue
                        rules.append((parsed[0], body, parsed[1]))
        for node in root.iter():
            inherited = self.styles.get(self.parents.get(node), self.initial)
            matched = [(body, weight) for selector, body, weight in rules if self.matches(node, selector)]
            inline = re.sub(r"/\*.*?\*/", "", node.get("style", ""), flags=re.S)
            matched.append((inline, (10**6, 0, 0)))
            self.styles[node] = _cascade(inherited, node, matched, self.inheritable, self.initial)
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
        root = self.mount({"xml": normalized_asset(drawing)})
        bounds, lone = _asset_view(self, root)
        symbol = ET.Element(self.ns + "symbol", id=prefix, viewBox=bounds)
        if root.get("preserveAspectRatio"):
            symbol.set("preserveAspectRatio", root.get("preserveAspectRatio"))
        _rewrite_references(root, {key: f"{prefix}-{i}" for i, key in enumerate(self.ids)})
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
        require(all(terms), "Empty term")
        parts = list(_text_parts(node))
        text = "".join(v for _, _, v in parts)
        # A short nutrient key must not alter a cultivar, formula or a longer word.
        word = r"[A-Za-z0-9_\u0370-\u03ff\u1f00-\u1fff₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻₊₋]"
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
            if value.endswith("%") and self.root.get("viewBox") and kind != "svg":
                frame = list(map(float, re.split(r"[\s,]+", self.root.get("viewBox").strip())))
                if len(frame) == 4:
                    return float(value[:-1])/100 * frame[3 if name in {"y", "y1", "y2", "cy", "height", "ry", "dy"} else 2]
            if value.endswith("em") and not value.endswith("rem") and name != "font-size":
                return float(value[:-2]) * length("font-size", "16")
            try:
                return float(value)
            except ValueError:
                self.errors.append("Review relative SVG length " + value)
                return 0
        x, y = length("x"), length("y")
        if kind in ("rect", "use", "svg"):
            w, h = length("width"), length("height")
            if kind == "use" and ("width" not in props or "height" not in props):
                target = self.ids.get(_ref(node))
                if target is not None:
                    view = re.split(r"[\s,]+", target.get("viewBox", "").strip())
                    for i, key in enumerate(("width", "height")):
                        default = view[i+2] if len(view) == 4 else "0"
                        value = target.get(key, default).removesuffix("px")
                        if key not in props and _LENGTH.fullmatch(value) and not _LENGTH.fullmatch(value)[2]:
                            if key == "width":
                                w = float(value)
                            else:
                                h = float(value)
            return x, y, w, h
        if kind in ("circle", "ellipse"):
            r = length("r")
            a, b = (r, r) if kind == "circle" else (length("rx"), length("ry"))
            return length("cx")-a, length("cy")-b, 2*a, 2*b
        if kind in ("polygon", "polyline"):
            values = list(map(float, re.findall(_NUMBER, props.get("points", ""))))
            if len(values) >= 4 and len(values) % 2 == 0:
                return _box(list(zip(values[::2], values[1::2])))
        if kind == "path":
            return _path_box(props.get("d", ""))
        if kind == "text":
            size = length("font-size", "16")
            x, y = x + length("dx"), y + length("dy")
            if not (node.text or "").strip():
                first = next((el for el in node if self.kind(el) == "tspan"), None)
                if first is not None:
                    props = self.styles[first]
                    x = (length("x") if "x" in props else x) + length("dx")
                    y = (length("y") if "y" in props else y) + length("dy")
            string = " ".join(visible_text(node).split())
            width = sum(1 if ord(c) >= 0x3000 else .30 if c in " .ilI,:;|'" else .56 for c in string) * size
            offset = {"middle": .5, "end": 1}.get(props.get("text-anchor"), 0)
            return x-offset*width, y-size*.82, width, size*1.04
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
        from audit_render import check_geometry
        return check_geometry(self, root)

    def press(self, drawing, spec, symbols):
        """Edit one mounted tree. Never execute source code or run a browser DOM."""
        from style_engine import freeze_style, paint_nodes
        root = self.mount(drawing)
        slots = _bind(self, spec)
        boxes = {node: self.bounds(node) for node in slots}
        total = sum(self.kind(el) in self.shapes | self.labels | {"use"} for el in self.visible)
        for el in self.visible:
            if self.kind(el) == "text":
                self.substitute(el, spec.get("lexicon", {}))
        paint_nodes(self, root, spec)
        # Resolve the original selectors before changing the placeholder tag. No
        # panel stylesheet may subsequently match a shape inside a library icon.
        freeze_style(self, root, {})
        used, occupied = {}, set(self.ids)
        defs = ET.Element(self.ns + "defs")
        for node, key in slots.items():
            box = boxes[node]
            require(box and min(box[2:]) > 0 and all(math.isfinite(x) for x in box),
                    "Cannot resolve asset viewport " + key)
            name = spec["library"][key]
            require(name in symbols, "Missing asset " + key + " (" + name + ")")
            if name not in used:
                symbol = ET.fromstring(symbols[name]["xml"])
                used[name] = _namespace(symbol, occupied)
                defs.append(symbol)
            for child in list(node):
                if self.kind(child) not in ("title", "desc", "metadata"):
                    node.remove(child)
            for attr in list(node.attrib):
                if attr.split("}")[-1] in ("d", "points", "cx", "cy", "r", "rx", "ry", "href"):
                    del node.attrib[attr]
            node.tag = self.ns + "use"
            node.attrib.update(zip(("x", "y", "width", "height"), (_number(v) for v in box)))
            node.set("data-asset", key)
            node.set("href", "#" + used[name])
        if used:
            root.append(defs)
        content = ET.tostring(root, encoding="unicode")
        prior = self.errors
        check = self.mount({"xml": content})
        labels, icons = self.geometry(check)
        return {"xml": content, "errors": list(dict.fromkeys(prior + self.errors)), "used": list(used),
                "labels": labels, "icons": icons, "nodes": total}

    def evaluate(self, action, payload):
        return {"probe": self.probe, "press": self.press, "motif": self.motif}[action](**payload)


def _bindings(canvas, spec):
    """Choose a replacement root for each slot without discarding its annotations."""
    library, aliases = spec["library"], spec.get("labels", {})
    require(set(aliases.values()) <= library.keys(), "Unknown asset in labels")
    visible = set(canvas.visible)
    shapes = {"rect", "circle", "ellipse", "polygon", "path", "use"}
    cues = {}
    for el in canvas.visible:
        kind = canvas.kind(el)
        if kind not in shapes | {"g", "text"}:
            continue
        values = [el.get("data-asset"), el.get("id"), el.get("aria-label"), el.get("title"),
                  el.findtext(canvas.ns + "title", "").strip(), *el.get("class", "").split()]
        if kind == "text":
            values.append(" ".join(visible_text(el).split()))
        explicit = next((aliases[v] for v in values if v in aliases), None)
        key = explicit or next((v for v in values if v in library), None)
        if el.get("data-asset") and not explicit:
            require(el.get("data-asset") in library, "Unregistered asset " + el.get("data-asset"))
        if key:
            cues[el] = (key, 3 if explicit else 2 if el.get("data-asset") else 1)

    def protected(el):
        if canvas.kind(el) in {"text", "line", "polyline"}:
            return True
        if not is_connector(canvas, el):
            return False
        # A closed outline can be an explicitly-bound unfilled placeholder.
        return not (canvas.kind(el) == "path" and el.get("d", "").strip().lower().endswith("z")
                    and all(canvas.styles[el].get(p, "none") == "none" for p in
                            ("marker", "marker-start", "marker-mid", "marker-end")))

    def placeholder(group, key):
        candidates = [c for c in group if c in visible and canvas.kind(c) in shapes and not protected(c)]
        if not candidates:
            candidates = [c for c in group.iter() if c in visible and canvas.kind(c) in shapes
                          and not protected(c)]
        if len(candidates) > 1:
            named = [c for c in candidates if cues.get(c, (None,))[0] == key]
            if len(named) == 1:
                return named[0]
            marked = [c for c in candidates if re.search(
                r"\b(?:placeholder|asset|icon|slot)\b", " ".join(c.get(k, "") for k in
                                                                 ("class", "id", "data-role")))]
            if len(marked) == 1:
                return marked[0]
            gray = []
            for c in candidates:
                color = canvas.paint(canvas.styles[c].get("fill", "none"))
                if color and color[1]:
                    r, g, b = (int(color[0][i:i+2], 16) for i in (1, 3, 5))
                    if max(r, g, b) - min(r, g, b) <= 10 and 30 < r < 247:
                        gray.append(c)
            if len(gray) == 1:
                return gray[0]
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            raise ValueError(f"Ambiguous asset slot {key}. Mark one placeholder with data-asset.")
        return None

    selected = {}
    for el, (key, priority) in sorted(cues.items(), key=lambda pair: -pair[1][1]):
        kind = canvas.kind(el)
        if kind == "text":
            group, target = canvas.parents.get(el), None
            while group is not None and canvas.kind(group) == "g":
                if any(c in selected for c in group.iter()):
                    break
                target = placeholder(group, key)
                if target is not None:
                    break
                group = canvas.parents.get(group)
        elif kind == "g":
            descendants = list(el.iter())[1:]
            if any(c in selected for c in descendants):
                continue
            if any(protected(c) or c.get("data-asset") or canvas.styles[c].get("transform")
                   or canvas.kind(c) in canvas.hidden - {"title", "desc", "metadata"} for c in descendants):
                target = placeholder(el, key)
            else:
                target = el
        elif protected(el):
            require(not el.get("data-asset"), "A connector cannot be replaced by an asset: " + key)
            continue
        else:
            target = el
        if target is None:
            require(not el.get("data-asset"), "No replaceable geometry for asset " + key)
            continue
        ancestor = target
        while ancestor is not None and ancestor not in selected:
            ancestor = canvas.parents.get(ancestor)
        if ancestor is None:
            selected[target] = key
    return selected


def _bind(canvas, spec):
    slots = _bindings(canvas, spec)
    for el in canvas.visible:
        if canvas.kind(el) == "g" and el not in slots:
            el.attrib.pop("data-asset", None)
    for el, key in slots.items():
        el.set("data-asset", key)
    role_sizes = spec["ink"]
    text_nodes = [node for node in canvas.visible if canvas.kind(node) == "text"]
    sizes = {}
    for node in text_nodes:
        value = canvas.styles[node]["font-size"].strip().removesuffix("px")
        if re.fullmatch(r"\d+(?:\.\d+)?", value):
            sizes[node] = float(value)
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
        if role + "_size" in role_sizes or role in role_sizes.get("font_sizes", {}):
            for item in node.iter():
                if canvas.kind(item) in canvas.labels:
                    item.set("data-type-role", role)
    return slots


def bind_slots(drawing, spec):
    canvas = PortableCanvas()
    root = canvas.mount(drawing)
    _bind(canvas, spec)
    return {"xml": ET.tostring(root, encoding="unicode")}


def _asset_view(canvas, root):
    bounds = root.get("viewBox")
    if not bounds and root.get("width") and root.get("height"):
        bounds = "0 0 " + " ".join(root.get(k).removesuffix("px") for k in ("width", "height"))
    lone = list(root.iter(canvas.ns + "symbol")) if not any(
        canvas.kind(e) in canvas.shapes | canvas.labels | {"use"} for e in canvas.visible) else []
    if lone:
        require(len(lone) == 1 and lone[0].get("id"), "Choose one named symbol per asset")
        bounds = lone[0].get("viewBox", bounds)
    frame = list(map(float, re.split(r"[\s,]+", bounds.strip()))) if bounds else []
    require(len(frame) == 4 and all(math.isfinite(x) for x in frame) and min(frame[2:]) > 0,
            "Invalid asset viewport")
    return bounds, lone


def normalized_asset(drawing):
    """Freeze scoped CSS into a self-contained reusable SVG without renaming its IDs."""
    from style_engine import freeze_style
    canvas = PortableCanvas()
    root = canvas.mount(drawing)
    require(not canvas.errors, "Cannot freeze asset CSS: " + ", ".join(canvas.errors))
    root.set("viewBox", _asset_view(canvas, root)[0])
    return freeze_style(canvas, root, {})


def _namespace(symbol, occupied):
    """Resolve clashes with any source ID, including motif gradients and nested symbols."""
    prefix = symbol.get("id")
    names = [el.get("id") for el in symbol.iter() if el.get("id")]
    require(prefix and len(names) == len(set(names)), "Invalid symbol ID namespace")
    attempt, mapping = 0, {name: name for name in names}
    while occupied.intersection(mapping.values()):
        attempt += 1
        base = f"{prefix}-{attempt}"
        mapping = {name: base if name == prefix else f"{base}-{index}" for index, name in enumerate(names)}
    if attempt:
        _rewrite_references(symbol, mapping)
    occupied.update(mapping.values())
    return symbol.get("id")


def _rewrite_references(root, mapping):
    def local_id(key):
        require(key in mapping, "Broken asset reference #" + key)
        return mapping[key]
    for node in root.iter():
        if node.get("id"):
            node.set("id", local_id(node.get("id")))
        for key, value in node.items():
            if key.split("}")[-1] == "href":
                node.set(key, "#" + local_id(value[1:]))
            elif key in {"aria-labelledby", "aria-describedby"}:
                node.set(key, " ".join(mapping.get(k, k) for k in value.split()))
            elif "url" in value.lower():
                node.set(key, PortableCanvas.fragment.sub(lambda m: "url(#" + local_id(m[1]) + ")", value))


def _number(v):
    return format(v if v else 0, ".15g")


def _ref(node):
    return (node.get("href") or node.get("{http://www.w3.org/1999/xlink}href", "")).removeprefix("#")


def validate_uses(xml):
    """Require real internal symbol content, including through nested use chains."""
    from style_engine import fraction
    canvas = PortableCanvas()
    root = canvas.mount({"xml": xml})
    resolved = {}

    def draws(node, chain):
        require(len(chain) < 128, "Excessive SVG use nesting")
        style = canvas.styles[node]
        if style.get("display") == "none" or not fraction(style.get("opacity", "1")):
            return False
        kind = canvas.kind(node)
        if kind == "use":
            return follow(node, chain)
        if kind in canvas.shapes:
            if style.get("visibility") in {"hidden", "collapse"}:
                return False
            def painted(channel):
                value = style.get(channel, "none")
                if value == "none" or not fraction(style.get(channel + "-opacity", "1")):
                    return False
                if channel == "stroke" and re.fullmatch(r"(?:0+\.?0*|\.0+)(?:px)?", style.get("stroke-width", "1")):
                    return False
                color = canvas.paint(value)
                return bool(color[1]) if color else True
            if not (painted("stroke") or (kind != "line" and painted("fill"))):
                return False
            if kind == "path":
                box = canvas.bounds(node)
                return bool(box and max(box[2:]) > 0)
            if kind in {"polygon", "polyline"}:
                return len(re.findall(_NUMBER, node.get("points", ""))) >= 4
            box = canvas.bounds(node)
            return bool(box and (max(box[2:]) > 0 if kind == "line" else min(box[2:]) > 0))
        return any(draws(child, chain) for child in node if canvas.kind(child) not in canvas.hidden)

    def follow(node, chain):
        key = _ref(node)
        require(key in canvas.ids, "Broken SVG use #" + key)
        require(key not in chain, "Cyclic SVG use #" + key)
        if key not in resolved:
            resolved[key] = draws(canvas.ids[key], chain + (key,))
        return resolved[key]

    for node in root.iter(canvas.ns + "use"):
        key = _ref(node)
        require(key in canvas.ids, "Broken SVG use #" + key)
        # A motif may itself reuse a local path. Every panel occurrence must
        # resolve to a symbol, whose content must in turn resolve to geometry.
        parent = canvas.parents.get(node)
        while parent is not None and canvas.kind(parent) != "symbol":
            parent = canvas.parents.get(parent)
        if parent is None or node.get("data-asset"):
            require(canvas.kind(canvas.ids[key]) == "symbol", "SVG use must reference a symbol #" + key)
        require(follow(node, ()), "Empty SVG symbol or missing drawing #" + key)


def scientific_fingerprint(drawing, spec=None):
    """Extract ordered scientific content before editing or from a fresh SVG readback.

    Only the reference side knows the approved terms and slot boundaries. Colors,
    font names and corner radii are editorial, so they are deliberately excluded.
    """
    from style_engine import _background, fraction
    canvas = PortableCanvas()
    root = canvas.mount(drawing)
    slots = _bindings(canvas, spec) if spec else {}
    background, frame = _background(canvas, root)
    labels, nodes, edges, marker_shapes = [], [], [], {}
    suppressed = set()

    def props(node, fields):
        values = canvas.styles[node]
        return {k: re.sub(r"(?<=\d)px\b", "", values[k].strip()) for k in fields if k in values}

    def transform(node):
        result = []
        while node is not None:
            value = props(node, ("transform",)).get("transform")
            if value and value != "none":
                result.append(value)
            node = canvas.parents.get(node)
        return list(reversed(result))

    geometry = "x y width height x1 x2 y1 y2 cx cy r points d".split()
    markers = "marker marker-start marker-mid marker-end".split()
    for el in canvas.visible:
        style, kind = canvas.styles[el], canvas.kind(el)
        if (canvas.parents.get(el) in suppressed or style.get("display") == "none"
                or not fraction(style.get("opacity", "1"))):
            suppressed.add(el)
            continue
        if el is background or style.get("visibility") in {"hidden", "collapse"}:
            continue
        if el in slots or (kind == "use" and el.get("data-asset")):
            box = canvas.bounds(el)
            require(box, "Cannot resolve asset viewport")
            nodes.append(["slot", slots.get(el, el.get("data-asset")), [_number(v) for v in box], transform(el)])
            suppressed.add(el)
        elif kind == "text":
            if spec:
                canvas.substitute(el, spec.get("lexicon", {}))
            text = visible_text(el)
            spans = [[canvas.kind(child), props(child, ("x", "y", "dx", "dy", "baseline-shift",
                                                        "writing-mode", "direction", "rotate")),
                      visible_text(child)] for child in el.iter() if canvas.kind(child) in canvas.labels]
            labels.append([text, spans, transform(el)])
        elif kind in canvas.shapes | {"use"}:
            dimensions = geometry + (["rx", "ry"] if kind == "ellipse" else [])
            shape = [kind, el.get("id", ""), props(el, dimensions), transform(el)]
            if kind == "use":
                shape.append(_ref(el))
            if is_connector(canvas, el):
                values = props(el, markers + ["stroke-dasharray", "stroke-dashoffset"])
                edges.append(shape + [values])
                for field in markers:
                    for ref in canvas.fragment.finditer(values.get(field, "")):
                        marker = canvas.ids.get(ref[1])
                        if marker is None or canvas.kind(marker) != "marker":
                            continue
                        marker_shapes[ref[1]] = [
                            props(marker, "orient viewBox refX refY markerWidth markerHeight markerUnits".split()),
                            [[canvas.kind(item), props(item, geometry), transform(item)]
                             for item in marker.iter() if canvas.kind(item) in canvas.shapes]]
            else:
                nodes.append(shape)
    return {"viewport": frame, "orientation": props(root, ("preserveAspectRatio", "direction", "writing-mode")),
            "text": labels, "measurements": [re.findall(r"[+\-−]?\d+(?:[.,]\d+)?(?:\s*[°%µμ\w⁺⁻/·]+)?", text)
                                             for text, _, _ in labels],
            "node_count": len(nodes), "nodes": nodes, "connections": edges, "markers": marker_shapes}


def count_assets(xml, library):
    from style_engine import fraction
    canvas = PortableCanvas()
    root = canvas.mount({"xml": xml})
    names = {key: item if isinstance(item, str) else item.get("source", item.get("file", key))
             for key, item in library.items()}
    symbols = {key: "ci-" + digest(path.encode("utf-8"))[:16] for key, path in names.items()}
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
            href = node.get("href") or node.get("{http://www.w3.org/1999/xlink}href", "")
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
            if (key in symbols and re.fullmatch(re.escape(symbols[key]) + r"(?:-\d+)?", target)
                    and canvas.kind(linked) == "symbol"):
                totals[key] += 1
                return
            visit(linked, chain + (target,), True)
            return
        for child in node:
            visit(child, chain)

    visit(root, ())
    return dict(totals)
