"""Resolve agronomic identities once per edition, then paint static SVG channels."""
from collections import Counter, defaultdict
import math
import re
from xml.etree import ElementTree as ET

from ink_common import require


def fraction(value):
    text = str(value).strip()
    opacity = float(text[:-1]) / 100 if text.endswith("%") else float(text)
    require(math.isfinite(opacity), "Non-finite opacity")
    return min(1., max(0., opacity))


def layered_alpha(canvas, element, channel):
    """The resolved channel opacity inherits. Group opacity composites once per group."""
    style = canvas.styles[element]
    color = canvas.paint(style.get(channel, "none"))
    if not color:
        return None
    alpha = color[1] * fraction(style.get(channel + "-opacity", 1))
    while element is not None:
        alpha *= fraction(canvas.styles[element].get("opacity", 1))
        element = canvas.parents.get(element)
    return alpha


def effective_style(ink):
    """Keep compatibility keys and explicit, reusable style.json names together."""
    result = dict(ink)
    for key, alias in (("family", "font_family"), ("size", "font_size"),
                       ("text", "text_color"), ("radius", "corner_radius")):
        if key in ink:
            result[alias] = ink[key]
    sizes = dict(ink.get("font_sizes", {}))
    for role in ("title", "label", "note"):
        if role + "_size" in ink:
            sizes[role] = ink[role + "_size"]
    if sizes:
        result["font_sizes"] = sizes
    return result


def _hex(canvas, value):
    parsed = canvas.paint(value)
    require(parsed and parsed[1] == 1, f"Expected an opaque target color, got {value!r}")
    return value if re.fullmatch(r"#[a-fA-F0-9]{6}", value) else parsed[0]


def _remaps(canvas, ink):
    result = {}
    for source, target in ink.get("color_remapping", ink.get("color_map", {})).items():
        parsed = canvas.paint(source)
        require(parsed, f"Invalid remapped source color {source!r}")
        color = _hex(canvas, target)
        require(result.setdefault(parsed[0], color).lower() == color.lower(),
                f"Conflicting remapping for {parsed[0]}")
    return result


def _ancestry(canvas, node):
    while node is not None and canvas.kind(node) != "svg":
        yield node
        node = canvas.parents.get(node)


def _tokens(node):
    for name in ("id", "data-node", "data-slot", "data-role"):
        if node.get(name):
            yield name, node.get(name)
    for token in node.get("class", "").split():
        yield "class", token


# Common structural classes should not join every treatment in a panel.
_GENERIC = {"node", "shape", "box", "cell", "panel", "block", "group", "rect",
            "label", "connector", "edge", "arrow", "line", "link"}
_RESERVED = {"fill", "stroke", "text", "background", "connector_color", "text_color"}


def _keys(canvas, node, color, edge):
    """Qualify identifiers so an unrelated class and element ID cannot collide."""
    prefix = "edge/" if edge else ""
    for item in _ancestry(canvas, node):
        # A container such as <g id="edges"> may hold both promoting and
        # inhibiting paths. Only the edge itself supplies its automatic identity.
        if edge and item is not node:
            break
        names = [prefix + kind + ":" + value for kind, value in _tokens(item)
                 if kind not in {"class", "data-role"} or value.lower() not in _GENERIC]
        if names:
            return names
    return [prefix + "paint:" + color]


def _chosen(canvas, node, ink, prop, primary, *, named_palette=False):
    """A scalar identity color affects the primary channel, never both channels."""
    palette = ink.get("palette")
    maps = [(ink.get("identity_colors", {}), None), (ink.get("role_colors", {}), "data-role"),
            (ink.get("class_colors", {}), "class")]
    if named_palette:
        if not isinstance(palette, dict):
            return None
        maps = [({k: v for k, v in palette.items() if k not in _RESERVED}, None)]
    else:
        maps.append((ink.get("role_colors", {}), None))
    label = canvas.kind(node) in canvas.labels
    for item in _ancestry(canvas, node):
        if label and canvas.kind(item) not in canvas.labels:
            break
        for table, scope in maps:
            if not table:
                continue
            for kind, value in _tokens(item):
                if scope and scope != kind:
                    continue
                prefix = {"id": "#", "class": "."}.get(kind)
                keys = [kind + ":" + value, value]
                if prefix:
                    keys.insert(0, prefix + value)
                for key in keys:
                    match = table.get(key)
                    if isinstance(match, dict):
                        match = match.get(prop)
                    elif prop != primary:
                        continue
                    if match:
                        return _hex(canvas, match)


def _background(canvas, root):
    """Identify an existing page rectangle before deciding which nodes use the palette."""
    view = root.get("viewBox", "").strip()
    if view:
        frame = list(map(float, re.split(r"[\s,]+", view)))
    else:
        from audit_render import svg_view
        frame = [0., 0., *svg_view(ET.tostring(root, encoding="utf-8"))]
    require(len(frame) == 4 and min(frame[2:]) > 0 and all(map(math.isfinite, frame)),
            "Invalid figure viewport")
    for rect in root:
        if canvas.kind(rect) != "rect" or rect.get("data-asset"):
            continue
        bounds = [canvas.styles[rect].get(k, "0").removesuffix("px")
                  for k in ("x", "y", "width", "height")]
        if (rect.get("data-role") == "background" or rect.get("id") in {"background", "bg"} or
                all((i >= 2 and v == "100%") or
                    (re.fullmatch(r"-?[\d.]+", v) and math.isclose(float(v), frame[i]))
                    for i, v in enumerate(bounds))):
            return rect, frame
    return None, frame


def _artwork(canvas, root):
    from svg_pipeline import is_connector
    background, _ = _background(canvas, root)
    for node in canvas.visible:
        kind = canvas.kind(node)
        if node is background or kind not in canvas.shapes | canvas.labels:
            continue
        if any(item.get("data-asset") for item in _ancestry(canvas, node)):
            continue
        label = kind in canvas.labels
        edge = not label and is_connector(canvas, node)
        fill = canvas.paint(canvas.styles[node].get("fill", "none"))
        primary = "stroke" if edge or not (fill and fill[1]) else "fill"
        yield node, label, edge, primary


def bind_series(ink, drawings):
    """Join aliases across all sheets before choosing a swatch, independent of panel order.

    A repeated id can bridge two slot aliases, or a common class can join differently
    named plants. Keep the resolved table in the handoff so new sheets reuse the colors.
    """
    from svg_pipeline import PortableCanvas
    palette = ink.get("palette", [])
    if isinstance(palette, dict):
        palette = [value for key, value in sorted(palette.items()) if key not in _RESERVED]
    assign_nodes = palette or any(ink.get(k) for k in ("identity_colors", "role_colors", "class_colors",
                                                        "semantic_colors", "color_map", "color_remapping"))
    if not (assign_nodes or ink.get("auto_stroke")):
        return
    canvas = PortableCanvas()
    remaps = _remaps(canvas, ink)
    records, parent = [], {}
    # A class shared by different plots in one panel is structural, even if
    # its name is unfamiliar. Do not let it merge different numbered slots.
    ambiguous, slots_by_alias = set(), defaultdict(set)
    for drawing in drawings:
        root = canvas.mount(drawing)
        local = defaultdict(set)
        for node, label, edge, primary in _artwork(canvas, root):
            if label or (edge and not ink.get("auto_stroke")) or (not edge and not assign_nodes):
                continue
            pigment = canvas.paint(canvas.styles[node][primary])
            if not pigment or not pigment[1]:
                continue
            keys = _keys(canvas, node, pigment[0], edge)
            slot = node.get("data-slot")
            for key in keys:
                if key.startswith(("class:", "data-role:", "edge/class:", "edge/data-role:")):
                    identity = slot or node.get("data-node") or node.get("id")
                    if identity or edge:
                        local[key].add(identity or pigment[0])
                    if slot:
                        slots_by_alias[key].add(slot)
            explicit = _chosen(canvas, node, ink, primary, primary)
            named = _chosen(canvas, node, ink, primary, primary, named_palette=True)
            choices = (explicit, remaps.get(pigment[0]), named)
            records.append((keys, choices, pigment[0], edge))
        ambiguous.update(k for k, names in local.items() if len(names) > 1)
    ambiguous.update(k for k, slots in slots_by_alias.items() if len(slots) > 1)

    def representative(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for keys, _, pigment, edge in records:
        keys[:] = [key for key in keys if key not in ambiguous]
        if not keys:
            keys.append(("edge/" if edge else "") + "paint:" + pigment)
        for key in keys:
            parent.setdefault(key, key)
            parent[representative(key)] = representative(keys[0])
    groups = {}
    for keys, choices, pigment, edge in records:
        aliases, priorities, originals = groups.setdefault(
            representative(keys[0]), (set(), (set(), set(), set()), set()))
        aliases.update(keys)
        for rank, choice in zip(priorities, choices):
            if choice:
                rank.add(choice)
        if edge:
            originals.add(pigment)

    bindings = dict(ink.get("semantic_colors", {}))
    usage = Counter()
    unassigned = []
    for keys, priorities, edge_colors in sorted(groups.values(), key=lambda group: min(group[0])):
        inherited = {bindings[key] for key in keys if key in bindings}
        slots = [int(k[10:]) for k in keys if re.fullmatch(r"data-slot:\d{1,9}", k)]
        preferred = next((rank for rank in (*priorities, inherited, edge_colors) if rank), None)
        if preferred:
            target = min(preferred)
        elif not palette:
            # Explicit remaps can propagate across an identity without a palette.
            # Completely unbound nodes retain the legacy ink fallback.
            continue
        elif slots:
            target = palette[min(slots) % len(palette)]
        else:
            unassigned.append(keys)
            continue
        usage[target.lower()] += 1
        for key in sorted(keys):
            bindings[key] = _hex(canvas, target)
    # Reserve numbered and inherited swatches before allocating the rest.
    for keys in unassigned:
        target = min(palette, key=lambda item: usage[item.lower()])
        usage[target.lower()] += 1
        for key in sorted(keys):
            bindings[key] = _hex(canvas, target)
    if bindings:
        ink["semantic_colors"] = bindings


def _recolor(canvas, node, prop, target, attrs):
    style = canvas.styles[node]
    source = canvas.paint(style.get(prop, "none"))
    if not source or not target:
        return
    attrs[prop] = _hex(canvas, target)
    channel = prop + "-opacity"
    # Never fold element or group opacity into this value. Inherited channel
    # opacity is already resolved by mount and must not be multiplied twice.
    alpha = source[1] * fraction(style.get(channel, 1))
    if channel in style or alpha != 1 or canvas.kind(node) in canvas.labels:
        attrs[channel] = format(alpha, ".15g")


def _font_size(canvas, node, ink):
    sizes = ink.get("font_sizes", {})
    for item in _ancestry(canvas, node):
        for role in (item.get("data-role"), *item.get("class", "").split(), item.get("data-type-role")):
            if role and (role in sizes or role + "_size" in ink):
                return sizes.get(role, ink.get(role + "_size"))
    return sizes.get("label", ink.get("label_size", ink.get("size", ink.get("font_size"))))


def paint_nodes(canvas, root, spec):
    """Apply the locked treatments before geometry checks. Leave marker glyphs for finalization."""
    ink = spec["ink"]
    if ink.get("palette") and not ink.get("semantic_colors"):
        bind_series(ink, [{"xml": ET.tostring(root, encoding="unicode")}])
    remaps = _remaps(canvas, ink)
    bindings = ink.get("semantic_colors", {})
    for node, label, edge, primary in _artwork(canvas, root):
        style = canvas.styles[node]
        attrs = {}
        for prop in ("fill", "stroke"):
            raw = style.get(prop, "none")
            source = canvas.paint(raw)
            if source is None:
                if raw not in {"none", "context-fill", "context-stroke"} and not raw.startswith("url("):
                    canvas.errors.append("Review unsupported paint " + raw)
                continue
            target = _chosen(canvas, node, ink, prop, primary) or remaps.get(source[0])
            if not target and not label and prop == primary:
                target = _chosen(canvas, node, ink, prop, primary, named_palette=True)
                if edge:
                    target = target or ink.get("connector_color")
                if not target:
                    keys = _keys(canvas, node, source[0], edge)
                    keys.append(("edge/" if edge else "") + "paint:" + source[0])
                    target = next((bindings[k] for k in keys if k in bindings), None)
            if not target:
                if label and prop == "fill":
                    target = ink.get("text", ink.get("text_color"))
                elif prop == "stroke":
                    target = ink.get("stroke", ink.get("connector_color"))
                else:
                    target = ink.get("fill")
            _recolor(canvas, node, prop, target, attrs)
        width = ink.get("connector_width") if edge else None
        width = ink.get("stroke_width") if width is None else width
        old = style.get("stroke-width", "1").strip()
        if (width is not None and layered_alpha(canvas, node, "stroke") and
                not re.fullmatch(r"[+\-]?(?:0+\.?0*|\.0+)(?:[a-zA-Z]+|%)?", old)):
            attrs["stroke-width"] = f"{float(width):g}"
        if label:
            family = ink.get("family", ink.get("font_family"))
            size = _font_size(canvas, node, ink)
            if family:
                attrs["font-family"] = family
            if size is not None:
                attrs["font-size"] = f"{float(size):g}px"
        # freeze_style consumes the resolved cascade so there is no second CSS interpretation.
        style.update(attrs)
        node.attrib.update(attrs)


_LENGTHS = {"x", "y", "x1", "x2", "y1", "y2", "width", "height", "cx", "cy", "r", "rx", "ry"}
_PRESENTATION = set("""
    opacity display transform transform-origin transform-box clip-path mask filter marker
    stroke-miterlimit stroke-dashoffset vector-effect dominant-baseline clip-rule overflow
    flood-color flood-opacity paint-order baseline-shift word-spacing text-decoration
    shape-rendering mix-blend-mode isolation stop-color stop-opacity text-rendering
    alignment-baseline unicode-bidi color-interpolation color-interpolation-filters
""".split())


def freeze_style(canvas, root, ink):
    """Materialize the resolved cascade before replacing tags and inserting scoped motifs."""
    fields = canvas.inheritable | _LENGTHS | _PRESENTATION
    for node, style in canvas.styles.items():
        if any(canvas.kind(p) in {"title", "desc", "metadata"} for p in _ancestry(canvas, node)):
            continue
        if canvas.kind(node) == "style":
            canvas.parents[node].remove(node)
            continue
        for prop in sorted(fields.intersection(style)):
            value = style[prop]
            if prop in _LENGTHS:
                if node.get(prop) == value.removesuffix("px"):
                    value = node.get(prop)
                elif value in {"auto", "none"} and prop not in node.attrib:
                    continue
            if prop == "transform":
                value = re.sub(r"(?<=\d)px\b", "", value)
            if prop in {"fill", "stroke", "color", "stop-color"} and value.startswith(("rgb", "hsl")):
                parsed = canvas.paint(value)
                if parsed and parsed[1] == 1:
                    value = parsed[0]
            node.set(prop, value)
        extra = [s for s in node.get("style", "").split(";") if ":" in s
                 and s.split(":", 1)[0].strip().lower() not in fields | {"font"}]
        if extra:
            node.set("style", ";".join(extra))
        else:
            node.attrib.pop("style", None)

    if ink:
        background, frame = _background(canvas, root)
        for rect in canvas.visible:
            if canvas.kind(rect) != "rect" or rect is background:
                continue
            for prop, other in (("rx", "ry"), ("ry", "rx")):
                radius = ink.get(prop, ink.get("radius", ink.get("corner_radius", ink.get(other))))
                if radius is not None:
                    rect.set(prop, f"{float(radius):g}")
                elif other in rect.attrib and prop not in rect.attrib:
                    rect.set(prop, rect.get(other))
        if "background" in ink:
            if background is None:
                background = ET.Element(canvas.ns + "rect")
                root.insert(0, background)
                for field, value in zip(("x", "y", "width", "height"), frame):
                    background.set(field, f"{value:g}")
                background.set("stroke", "none")
            background.set("data-role", "background")
            background.set("fill", _hex(canvas, ink["background"]))
            for field in ("rx", "ry", "opacity", "fill-opacity"):
                background.attrib.pop(field, None)
    return ET.tostring(root, encoding="unicode")


def _active_markers(canvas, audit_only):
    """A shared marker cannot silently encode two different treatment directions."""
    marks = {}
    for node in canvas.visible:
        if canvas.kind(node) not in canvas.shapes:
            continue
        style = canvas.styles[node]
        if style.get("visibility") in {"hidden", "collapse"} or any(
                canvas.styles[p].get("display") == "none" for p in _ancestry(canvas, node)):
            continue
        for prop in ("marker", "marker-start", "marker-mid", "marker-end"):
            for match in canvas.fragment.finditer(style.get(prop, "")):
                key = match[1]
                marker = canvas.ids.get(key)
                if marker is None or canvas.kind(marker) != "marker" or any(
                        canvas.kind(p) == "symbol" for p in _ancestry(canvas, marker)):
                    continue
                colors = marks.setdefault(key, {})
                color = canvas.paint(style.get("stroke", "none"))
                if color and layered_alpha(canvas, node, "stroke"):
                    colors[color[0]] = _hex(canvas, style["stroke"]) if color[1] == 1 else color[0]
    if not audit_only:
        for key, colors in marks.items():
            require(len(colors) < 2, f"Conflicting edge colors for shared marker #{key}: "
                                     + ", ".join(sorted(colors)))
            if not colors:
                continue
            color = next(iter(colors.values()))
            marker = canvas.ids[key]
            for node in marker.iter():
                if canvas.kind(node) not in canvas.shapes:
                    continue
                parent = canvas.parents[node]
                while parent is not marker and canvas.kind(parent) not in canvas.hidden:
                    parent = canvas.parents[parent]
                if parent is not marker:
                    continue
                attrs = {}
                for prop in ("fill", "stroke"):
                    _recolor(canvas, node, prop, color, attrs)
                canvas.styles[node].update(attrs)
    return sorted(marks)


def series_style(xml, ink, audit_only=False, *, painted=False):
    """Finish markers and page treatment, then audit a fresh parse of the serialized SVG."""
    from svg_pipeline import PortableCanvas
    canvas = PortableCanvas()
    root = canvas.mount({"xml": xml})
    if not audit_only and not painted:
        paint_nodes(canvas, root, {"ink": ink})
    decorated = _active_markers(canvas, audit_only)
    if not audit_only:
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
