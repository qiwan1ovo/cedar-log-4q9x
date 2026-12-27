"""Native table geometry, chart typography and style-independent chart evidence."""
import hashlib
import json
import re

from lxml import etree as ET

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
POINT = 12700
_TABLE_FLAGS = ("firstRow", "lastRow", "firstCol", "lastCol", "bandRow", "bandCol")
_FILLS = {A + t for t in ("solidFill", "gradFill", "pattFill", "blipFill", "noFill", "grpFill")}
_TABLE_STYLES = {A + "tableStyleId", A + "tableStyle"}
_AXES = {C + tag for tag in ("catAx", "dateAx", "valAx", "serAx")}
_TEXT_HOSTS = _AXES | {C + tag for tag in (
    "chartSpace", "title", "legend", "dLbl", "dLbls", "dTable", "dispUnitsLbl", "trendlineLbl")}
_BAR = {C + "barChart", C + "bar3DChart"}


def bind(fit, tone, proportional, ink, ratio, Hold, overflow):
    """Share the engine's font, palette and measurement rules without importing the CLI."""
    global _fit, _tone, _proportional, _ink, _ratio, _Hold, _overflow
    _fit, _tone, _proportional = fit, tone, proportional
    _ink, _ratio, _Hold, _overflow = ink, ratio, Hold, overflow


def _child(parent, tag, before=()):
    found = parent.find(tag)
    if found is None:
        found = ET.Element(tag)
        index = next((i for i, element in enumerate(parent) if element.tag in before), len(parent))
        parent.insert(index, found)
    return found


def _fill(prop, color):
    """Preserve schema order for shape styles, line styles and text properties."""
    for item in list(prop):
        if item.tag in _FILLS:
            prop.remove(item)
    if color is None:
        fill = ET.Element(A + "noFill")
    else:
        fill = ET.Element(A + "solidFill")
        ET.SubElement(fill, A + "srgbClr", val=color)
    prior = {A + "xfrm", A + "prstGeom", A + "custGeom"}
    if prop.tag in (A + "rPr", A + "defRPr", A + "endParaRPr"):
        prior = {A + "ln"}
    elif prop.tag == A + "tcPr":
        prior = {A + tag for tag in ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr", "cell3D")}
    prop.insert(sum(item.tag in prior for item in prop), fill)


def clear_style(table):
    props = _child(table, A + "tblPr", (A + "tblGrid", A + "tr"))
    for child in list(props):
        if child.tag in _TABLE_STYLES or child.tag in _FILLS:
            props.remove(child)
    for flag in _TABLE_FLAGS:
        props.set(flag, "0")


def check_style(table):
    props = table.find(A + "tblPr")
    if (props is None or any(props.get(flag) != "0" for flag in _TABLE_FLAGS)
            or any(e.tag in _TABLE_STYLES | _FILLS for e in props)):
        raise _Hold("Table style changed: inherited table fills or banding are active")


def _cells(table):
    rows = table.findall(A + "tr")
    count = len(table.findall("./" + A + "tblGrid/" + A + "gridCol"))
    for j, row in enumerate(rows):
        cells = row.findall(A + "tc")
        if len(cells) != count:
            raise _Hold("Table grid does not match its cells")
        for i, cell in enumerate(cells):
            if any(cell.get(attr) in ("1", "true") for attr in ("hMerge", "vMerge")):
                continue
            w, h = int(cell.get("gridSpan", 1)), int(cell.get("rowSpan", 1))
            if not (1 <= w <= count - i and 1 <= h <= len(rows) - j):
                raise _Hold("Invalid merged table cell")
            yield j, i, h, w, cell


def cell_boxes(table, area):
    """Return the visible grid rectangles, including each merged cell exactly once."""
    widths = [int(c.get("w")) / POINT for c in table.findall("./" + A + "tblGrid/" + A + "gridCol")]
    heights = [int(r.get("h")) / POINT for r in table.findall(A + "tr")]
    xs, ys = [area[0]], [area[1]]
    for width in widths:
        xs.append(xs[-1] + width)
    for height in heights:
        ys.append(ys[-1] + height)
    return [{"row": j, "col": i, "bounds_pt": [xs[i], ys[j], xs[i + w] - xs[i], ys[j + h] - ys[j]]}
            for j, i, h, w, _ in _cells(table)]


def _cell_surface(prop, row, options, colors, bg):
    key = "header_fill" if row == 0 else "stripe_fill" if row % 2 == 0 else "body_fill"
    explicit = options.get(key, options.get("body_fill"))
    if explicit is not None:
        surface = None if explicit == "transparent" else colors.get(explicit, explicit.lstrip("#")).upper()
        if surface is not None and not re.fullmatch(r"[A-F0-9]{6}", surface):
            raise _Hold("Invalid table fill " + str(explicit))
    else:
        if any(prop.find(A + tag) is not None for tag in ("gradFill", "pattFill", "blipFill")):
            raise _Hold("Unsupported cell fill")
        solid = prop.find(A + "solidFill")
        surface = _tone(solid, colors, bg) if solid is not None else None
    _fill(prop, surface)
    return surface or bg


def table_style(table, area, bg, colors, audit, spec, label):
    """Fit natural rows, then return the actual frame rectangle in slide points."""
    rows = table.findall(A + "tr")
    widths = _proportional(table.findall("./" + A + "tblGrid/" + A + "gridCol"), "w", area[2])
    if not rows or area[3] <= 0:
        raise _Hold("Empty table area")
    pt = spec["body_pt"]
    base = max(34, min(48, pt * 1.3 + max(7, 20 - 1.5 * len(rows))))
    heights = [base] * len(rows)
    merged = []
    visible = list(_cells(table))
    for j, i, h, w, cell in visible:
        body = cell.find(A + "txBody")
        if body is None:
            continue
        # A 7.2 pt viewport cancels the standard vertical insets in overflow().
        needed = _overflow(body, (0, 0, sum(widths[i:i + w]), 7.2), pt) + 7.2
        if h == 1:
            heights[j] = max(heights[j], needed)
        else:
            merged.append((j, h, needed))
    for j, span, needed in merged:
        extra = max(0, needed - sum(heights[j:j + span])) / span
        for k in range(j, j + span):
            heights[k] += extra
    height = min(sum(heights), area[3])
    if sum(heights) > height:
        floor = min(height / len(rows), 7.2 + 1.23 * spec["min_pt"])
        free = height - floor * len(rows)
        stretch = sum(heights) - floor * len(rows)
        heights = [floor + (h - floor) * free / stretch for h in heights]
    units = [round(h * POINT) for h in heights]
    units[-1] += round(height * POINT) - sum(units)
    heights = [h / POINT for h in units]
    for row, extent in zip(rows, units):
        row.set("h", str(extent))
        for cell in row.findall(A + "tc"):
            prop = _child(cell, A + "tcPr", (A + "extLst",))
            prop.set("anchor", "ctr")
            for side, margin in (("L", 7.2), ("R", 7.2), ("T", 3.6), ("B", 3.6)):
                prop.set("mar" + side, str(round(margin * POINT)))
    options = spec.get("table_style", {})
    for j, i, h, w, cell in visible:
        prop = cell.find(A + "tcPr")
        surface = _cell_surface(prop, j, options, colors, bg)
        body = cell.find(A + "txBody")
        if body is None or next(body.iter(A + "r", A + "fld"), None) is None:
            continue
        _child(body, A + "bodyPr", (A + "lstStyle", A + "p")).set("wrap", "square")
        region = (0, 0, sum(widths[i:i + w]), sum(heights[j:j + h]))
        _fit(body, region, pt, spec, surface, audit, f"{label}[{j+1},{i+1}]")
        if j == 0:
            for prop in body.iter(A + "rPr", A + "defRPr", A + "endParaRPr"):
                prop.set("b", "1")
        audit["contrast"].append({"surface": surface, "ink": _ink(surface),
                                  "ratio": round(_ratio(_ink(surface), surface), 3)})
    return area[0], area[1] + (area[3] - height) / 2, area[2], height


# Visual-only chart properties are deliberately excluded. Everything else, including
# typed caches, point indexes, formulas, series order and axis scales, stays bound.
_VISUAL = {C + t for t in ("spPr", "txPr", "invertIfNegative", "tickLblPos", "layout", "style", "overlay")}
_VISUAL.update(A + t for t in ("bodyPr", "lstStyle", "pPr", "rPr", "endParaRPr"))


def _semantic(element):
    attrs = sorted((k, v) for k, v in element.attrib.items() if not k.startswith(R))
    value = element.text or ""
    if not value.strip() and element.tag not in (A + "t", C + "v", C + "f"):
        value = ""
    return [element.tag, attrs, value, [_semantic(c) for c in element
                                       if isinstance(c.tag, str) and c.tag not in _VISUAL]]


def chart_binding(shape):
    chart = shape.chart
    root = chart._element
    series = [[n.text or "" for n in item.iter(C + "v", A + "t")] for item in root.iter(C + "ser")]
    linked = root.find(C + "externalData")
    workbook = None
    if linked is not None:
        relation = chart.part.rels[linked.get(R + "id")]
        if relation.is_external:
            raise _Hold("External chart workbooks are unsupported")
        workbook = hashlib.sha256(relation.target_part.blob).hexdigest()
    data = json.dumps(_semantic(root), separators=(",", ":"), ensure_ascii=False)
    titles = ["".join(n.text or "" for n in item.iter(A + "t", C + "v")) for item in root.iter(C + "title")]
    return {"series": series, "workbook_sha256": workbook, "titles": titles,
            "data_sha256": hashlib.sha256(data.encode("utf-8")).hexdigest()}


def _font(prop, fg, family, colors):
    _fill(prop, fg)
    after = (A + "cs", A + "sym", A + "hlinkClick", A + "hlinkMouseOver", A + "rtl", A + "extLst")
    _child(prop, A + "latin", (A + "ea",) + after).set("typeface", colors.get(family) or "Arial")
    _child(prop, A + "ea", after).set("typeface", colors.get(family + "EA") or
                                      ("+mj-ea" if family == "majorFont" else "+mn-ea"))


def _text_style(body, fg, family, colors):
    bp = _child(body, A + "bodyPr", (A + "lstStyle", A + "p"))
    for prop in list(bp):
        if prop.tag in (A + "normAutofit", A + "normAutoFit", A + "spAutoFit", A + "noAutofit"):
            bp.remove(prop)
    bp.insert(int(bp.find(A + "prstTxWarp") is not None), ET.Element(A + "noAutofit"))
    _child(body, A + "lstStyle", (A + "p",))
    if body.find(A + "p") is None:
        ET.SubElement(body, A + "p")
    for paragraph in body.findall(A + "p"):
        ppr = _child(paragraph, A + "pPr", (A + "r", A + "br", A + "fld", A + "endParaRPr"))
        _child(ppr, A + "defRPr", (A + "extLst",))
        for run in paragraph.iter(A + "r", A + "fld", A + "br"):
            _child(run, A + "rPr", (A + "pPr", A + "t"))
    for prop in body.iter(A + "rPr", A + "defRPr", A + "endParaRPr"):
        _font(prop, fg, family, colors)


def _shape_style(host):
    if host.tag == C + "ser":
        # CT_BarSer and CT_LineSer share the idx, order, tx, spPr prefix.
        pos = next((i for i, c in enumerate(host) if c.tag not in (C + "idx", C + "order", C + "tx")),
                   len(host))
        style = host.find(C + "spPr")
        if style is None:
            style = ET.Element(C + "spPr")
            host.insert(pos, style)
        return style
    return _child(host, C + "spPr", tuple(C + t for t in (
        "txPr", "crossAx", "externalData", "printSettings", "userShapes", "dLblPos", "showLegendKey",
        "showVal", "showCatName", "showSerName", "showPercent", "showBubbleSize", "separator",
        "showLeaderLines", "leaderLines", "extLst")))


def _stroke(style, color):
    line = _child(style, A + "ln", (A + "effectLst", A + "effectDag", A + "scene3d", A + "sp3d", A + "extLst"))
    if color and int(line.get("w", "0")) == 0:
        line.set("w", "12700")
    _fill(line, color)


def _series_style(root, bg, fg, colors):
    accents = [colors.get("accent" + str(i)) for i in range(1, 7)]
    usable = [color for color in accents if color and _ratio(color, bg) >= 3] or [fg]
    for index, series in enumerate(root.iter(C + "ser")):
        parent = series.getparent().tag
        if parent in _BAR:
            before = tuple(C + t for t in ("pictureOptions", "dPt", "dLbls", "trendline", "errBars", "cat",
                                            "val", "shape", "extLst"))
            _child(series, C + "invertIfNegative", before).set("val", "0")
        color = usable[index % len(usable)]
        style = _shape_style(series)
        if parent in (C + "lineChart", C + "line3DChart", C + "scatterChart", C + "radarChart"):
            # Plotting a new line between independent scatter observations changes the claim.
            scatter = series.getparent().find(C + "scatterStyle")
            hidden = style.find("./" + A + "ln/" + A + "noFill") is not None
            if not hidden and (scatter is None or scatter.get("val") not in ("none", "marker")):
                _stroke(style, color)
        else:
            _fill(style, color)
            _stroke(style, None)
        for point in series.findall(C + "dPt"):
            point_style = point.find(C + "spPr")
            if point_style is not None:
                idx = point.find(C + "idx")
                varied = parent in (C + "pieChart", C + "pie3DChart", C + "doughnutChart", C + "ofPieChart")
                fill = usable[int(idx.get("val")) % len(usable)] if varied and idx is not None else color
                _fill(point_style, fill)
        for marker in series.iter(C + "marker"):
            style = _child(marker, C + "spPr", (C + "extLst",))
            _fill(style, color)
            _stroke(style, color)


def style_chart(root, bg, colors):
    """Set explicit, theme-aware surfaces and glyph styles without rewriting the data."""
    fg = _ink(bg)
    for owner in (root, *root.iter(C + "plotArea")):
        style = _shape_style(owner)
        _fill(style, bg)
        _stroke(style, None)
    before_text = tuple(C + t for t in (
        "crossAx", "externalData", "printSettings", "userShapes", "dLblPos", "showLegendKey", "showVal",
        "showCatName", "showSerName", "showPercent", "showBubbleSize", "separator", "showLeaderLines",
        "leaderLines", "extLst"))
    for host in list(root.iter()):
        if host.tag not in _TEXT_HOSTS:
            continue
        if host.tag in _AXES:
            _stroke(_shape_style(host), fg)
            if host.tag in (C + "catAx", C + "dateAx"):
                _child(host, C + "tickLblPos", (C + "spPr", C + "txPr", C + "crossAx")).set("val", "low")
        elif host.tag != C + "chartSpace":
            # Explicit old white title panels can otherwise conceal the new light text.
            style = host.find(C + "spPr")
            if style is not None or host.tag in (C + "dLbl", C + "dLbls"):
                _fill(_shape_style(host), bg)
        _child(host, C + "txPr", before_text)
    for body in root.iter(C + "txPr", C + "rich"):
        family = "majorFont" if any(p.tag == C + "title" for p in body.iterancestors()) else "minorFont"
        _text_style(body, fg, family, colors)
    _series_style(root, bg, fg, colors)


def style_frame(frame, bg, colors):
    """Handle generic copied chart parts before a python-pptx package is reopened."""
    ref = frame._element.find(".//" + C + "chart")
    part = frame.part.related_part(ref.get(R + "id"))
    if hasattr(part, "chart"):
        style_chart(part.chart._element, bg, colors)
    else:
        tree = ET.fromstring(part.blob)
        style_chart(tree, bg, colors)
        part.blob = ET.tostring(tree, encoding="UTF-8", xml_declaration=True)


def chart_contrast(root, colors):
    """Independently read explicit chart surfaces, fonts and axis strokes from saved XML."""
    def read(host, path, fallback):
        fill = host.find(path)
        if fill is None or not len(fill):
            raise _Hold("Missing explicit chart color")
        return _tone(fill, colors, fallback)

    sheet = read(root, "./" + C + "spPr/" + A + "solidFill", "FFFFFF")
    plot = read(root, "./" + C + "chart/" + C + "plotArea/" + C + "spPr/" + A + "solidFill", sheet)
    if sheet != plot:
        raise _Hold("Chart surfaces diverged")
    results = []
    for host in root.iter():
        if host.tag not in _TEXT_HOSTS:
            continue
        if host.find("./" + C + "txPr/" + A + "p/" + A + "pPr/" + A + "defRPr") is None:
            raise _Hold("Missing explicit chart typography")
        if host.tag in _AXES:
            stroke = read(host, "./" + C + "spPr/" + A + "ln/" + A + "solidFill", sheet)
            results.append(_ratio(stroke, sheet))
    for body in root.iter(C + "txPr", C + "rich"):
        owner = next((p for p in body.iterancestors() if p.tag in _TEXT_HOSTS), root)
        panel = owner.find("./" + C + "spPr/" + A + "solidFill")
        surface = _tone(panel, colors, sheet)
        for prop in body.iter(A + "rPr", A + "defRPr", A + "endParaRPr"):
            results.append(_ratio(read(prop, A + "solidFill", surface), surface))
    if not results:
        raise _Hold("Chart text was not audited")
    return min(results)

