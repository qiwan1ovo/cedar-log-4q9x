"""Compose editable academic slides on a native or inherited canvas."""
from io import BytesIO
from math import ceil, isfinite
from unicodedata import east_asian_width
from zipfile import ZipFile, ZIP_DEFLATED

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import (XL_CHART_TYPE as CT, XL_LABEL_POSITION as LP,
                             XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION)
from pptx.enum.shapes import PP_PLACEHOLDER as PH, MSO_CONNECTOR
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

from claim_audit import is_schematic, notes_text
from delivery import safe
from proof_gate import contrast

INK, TEAL, PAPER, RUST, MUTED = "193746", "087566", "F8FAF9", "AD4A2E", "446370"
LOCKS = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/notesMasters/")
rgb = RGBColor.from_string


def _repack(source, destination, overrides):
    with ZipFile(source) as old, ZipFile(destination, "w", ZIP_DEFLATED) as out:
        for name in dict.fromkeys([*old.namelist(), *overrides]):
            out.writestr(name, overrides[name] if name in overrides else old.read(name))


def _open(path):
    if not path:
        deck = Presentation()
        deck.slide_width, deck.slide_height = Pt(960), Pt(540)
        return deck, {}
    with ZipFile(path) as src:
        locked = {k: src.read(k) for k in src.namelist() if k.startswith(LOCKS)}
        types = src.read("[Content_Types].xml")
    if b"presentationml.template.main" in types:
        buffer = BytesIO()
        _repack(path, buffer, {"[Content_Types].xml": types.replace(
            b"presentationml.template.main", b"presentationml.presentation.main")})
        path = buffer
    return Presentation(path), locked


def _layout(deck, cover):
    def score(layout):
        items = [p.placeholder_format.type for p in layout.placeholders]
        if cover:
            return 5*(PH.CENTER_TITLE in items) + 3*(PH.SUBTITLE in items) + (PH.TITLE in items)
        bodies = items.count(PH.OBJECT) + items.count(PH.BODY)
        return 4*(PH.TITLE in items) + 3*(bodies == 1) + (PH.OBJECT in items)
    return max((l for m in deck.slide_masters for l in m.slide_layouts), key=score)


def _safe_box(layout, width, height):
    """Keep the largest clear rectangle as master and layout artwork is added."""
    x, y, r, b = .047*width, .046*height, .953*width, .954*height
    for owner in (layout.slide_master, layout):
        for shape in owner.shapes:
            if shape.is_placeholder and shape.placeholder_format.type not in (
                    PH.FOOTER, PH.DATE, PH.SLIDE_NUMBER, PH.HEADER):
                continue
            if any(v is None for v in (shape.left, shape.top, shape.width, shape.height)):
                continue
            left, top, w, h = (v.pt for v in (shape.left, shape.top, shape.width, shape.height))
            if w*h >= .8*width*height:
                continue  # full-canvas background
            x0, y0, x1, y1 = left-6, top-6, left+w+6, top+h+6
            if x1 <= x or y1 <= y or x0 >= r or y0 >= b:
                continue
            options = [(x, y1, r, b), (x, y, r, y0), (x1, y, r, b), (x, y, x0, b)]
            x, y, r, b = max(options, key=lambda a: (a[2]-a[0])*(a[3]-a[1]))
    if r-x < width*.35 or b-y < height*.35:
        raise ValueError("Template leaves no readable content area")
    return x, y, r-x, b-y


def _color(slide, warnings):
    layout = slide.slide_layout
    for owner in (slide, layout, layout.slide_master):
        bg = owner._element.xpath("./p:cSld/p:bg")
        if bg:
            colors = bg[0].xpath("./p:bgPr/a:solidFill/a:srgbClr")
            if colors:
                return colors[0].get("val")
            break
    warning = "template_color_review: check inherited background and theme in presentation mode"
    if warning not in warnings:
        warnings.append(warning)
    return "FFFFFF"


def _fill(fill, color):
    fill.solid()
    fill.fore_color.rgb = rgb(color)


def _font(font, size, color, bold=False):
    font.name, font.size, font.bold, font.color.rgb = "Calibri", Pt(size), bold, rgb(color)
    if not font._element.xpath("./a:ea"):
        ea = OxmlElement("a:ea")
        ea.set("typeface", "Microsoft YaHei")
        font._element.append(ea)


def _width(text):
    return sum(1.02 if east_asian_width(ch) in "WF" else .54 for ch in text)


def _typeset(frame, text, w, h, size, floor, color, bold, align, warn):
    text = str(text)
    spans = [_width(line) for line in text.split("\n")]
    font_size = size
    while font_size > floor:
        lines = sum(max(1, ceil(span*font_size/max(w, 1))) for span in spans)
        if lines*font_size*1.24 <= h:
            break
        font_size = max(floor, font_size-.5)
    if font_size < size:
        warn(f"{size} to {font_size:g} pt")
    frame.word_wrap, frame.auto_size = True, MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor, frame.text = MSO_ANCHOR.MIDDLE, text
    for p in frame.paragraphs:
        p.alignment, p.space_after, p.space_before, p.line_spacing = align, 0, 0, 1.05
        for run in p.runs:
            _font(run.font, font_size, color, bold)


class Canvas:
    def __init__(self, slide, number, bg, warnings):
        self.shapes, self.bg = slide.shapes, bg
        self.number, self.warnings = number, warnings

    def shrink(self, name, detail):
        self.warnings.append(f"font_fit: slide {self.number} {name}, {detail}")

    def ink(self, color):
        if contrast(color, self.bg) >= 4.5:
            return color
        return "FFFFFF" if contrast("FFFFFF", self.bg) >= 4.5 else "000000"

    def text(self, name, text, box, size=17, color=INK, bold=False, floor=14, align=PP_ALIGN.LEFT):
        shape = self.shapes.add_textbox(*map(Pt, box))
        shape.name = name
        _typeset(shape.text_frame, text, *box[2:], size, floor, self.ink(color),
                 bold, align, lambda msg: self.shrink(name, msg))

    def rule(self, x, y, w, h=0, color=TEAL, weight=1):
        line = self.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, *map(Pt, (x, y, x+w, y+h)))
        line.name = "Rule"
        line.line.color.rgb, line.line.width = rgb(self.ink(color)), Pt(weight)

    def table(self, spec, box):
        x, y, w, h = box
        if spec.get("unit"):
            self.text("Measure", spec["unit"], (x, y, w, 23), 14, MUTED, True, 12)
            y, h = y+24, h-24
        data = [spec["headers"], *spec["rows"]]
        nr, nc = len(data), len(data[0])
        if nr < 2 or not nc or any(len(row) != nc for row in data):
            raise ValueError("Table needs rectangular headers and data")
        height = min(h, nr*56)
        shape = self.shapes.add_table(nr, nc, *map(Pt, (x, y+(h-height)/2, w, height)))
        shape.name, table = "Table", shape.table
        table.first_row = table.horz_banding = False
        weights = [min(22, max(7, max(_width(str(v)) for v in col))) for col in zip(*data)]
        for col, weight in zip(table.columns, weights):
            col.width = Pt(w*weight/sum(weights))
        for i, row in enumerate(data):
            for j, value in enumerate(row):
                cell = table.cell(i, j)
                cell.margin_top = cell.margin_bottom = 0
                cell.margin_left = cell.margin_right = Pt(5)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                props = cell._tc.get_or_add_tcPr()
                for side in "LRTB":
                    draw = (side == "T" and not i) or (side == "B" and i in (0, nr-1))
                    line = OxmlElement("a:ln"+side)
                    line.set("w", str(Pt(.85 if not i and side == "B" else 1.6) if draw else 0))
                    paint = OxmlElement("a:solidFill" if draw else "a:noFill")
                    if draw:
                        c = OxmlElement("a:srgbClr")
                        c.set("val", INK)
                        paint.append(c)
                    line.append(paint)
                    props.append(line)
                _fill(cell.fill, PAPER if not i else "FFFFFF")
                _typeset(cell.text_frame, value, table.columns[j].width.pt-10, height/nr-2,
                         15, 12, INK, not i, PP_ALIGN.CENTER if j else PP_ALIGN.LEFT,
                         lambda msg: self.shrink(f"cell {i+1},{j+1}", msg))

    def chart(self, spec, box):
        x, y, w, h = box
        kind = spec.get("type", "column")
        types = {"bar": CT.BAR_CLUSTERED, "column": CT.COLUMN_CLUSTERED, "line": CT.LINE_MARKERS}
        data = CategoryChartData()
        cats = list(map(str, spec["categories"]))
        series = spec.get("series") or [spec]
        if not cats or not 1 <= len(series) <= 4:
            raise ValueError("Chart needs categories and 1–4 series")
        units = {item.get("unit", spec.get("unit", "")) for item in series}
        if len(units) != 1 or spec.get("unit") and spec["unit"] not in units:
            raise ValueError("Series on one axis must use a common unit")
        data.categories = cats
        numbers = []
        decimals = {len(v.partition(".")[2]) if "." in v and "e" not in v.lower() else 0
                    for item in series for v in map(str, item["values"])}
        precision = decimals.pop() if len(decimals) == 1 else 0
        fmt = "0."+"0"*precision if 0 < precision <= 15 else "General"
        for item in series:
            values = [float(str(v).replace("−", "-")) for v in item["values"]]
            name = item.get("name", "Value")
            if any(t.lstrip().startswith("=") for t in [name, *cats]):
                raise ValueError("Spreadsheet formulas are not category or series names")
            if len(values) != len(cats) or not all(map(isfinite, values)):
                raise ValueError("Invalid chart values")
            data.add_series(name, values, number_format=fmt)
            numbers.extend(values)
        label = series[0].get("name", "") if len(series) == 1 else ""
        caption = "  ·  ".join(filter(None, [label, units.pop()]))
        if caption:
            self.text("Measure", caption, (x, y, w, 23), 14, MUTED, True, 12)
            y, h = y+24, h-24
        frame = self.shapes.add_chart(types[kind], *map(Pt, (x, y, w, h)), data)
        frame.name, chart = "Chart", frame.chart
        chart.has_title, chart.has_legend = False, len(series) > 1
        _font(chart.font, 12, INK)
        if chart.has_legend:
            chart.legend.position = XL_LEGEND_POSITION.BOTTOM
            chart.legend.include_in_layout = False
            _font(chart.legend.font, 12, INK)
        lo, hi = min(0, *numbers), max(0, *numbers)
        padding = (hi-lo or 1)*.18
        axis = chart.value_axis
        axis.minimum_scale = lo-padding if lo < 0 else 0
        axis.maximum_scale = hi+padding if hi >= 0 else 0
        chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
        for axis in (chart.value_axis, chart.category_axis):
            _font(axis.tick_labels.font, 12, INK)
        for node in chart._element.xpath(".//c:catAx/c:lblOffset"):
            node.set("val", "165")
        plot = chart.plots[0]
        plot.has_data_labels = True
        labels = plot.data_labels
        labels.position = LP.ABOVE if kind == "line" else LP.OUTSIDE_END
        labels.show_value, labels.number_format = True, fmt
        _font(labels.font, 12, INK, True)
        markers = (XL_MARKER_STYLE.CIRCLE, XL_MARKER_STYLE.SQUARE,
                   XL_MARKER_STYLE.DIAMOND, XL_MARKER_STYLE.TRIANGLE)
        for ser, color, marker in zip(chart.series, (TEAL, RUST, INK, "68528C"), markers):
            if kind == "line":
                ser.format.line.color.rgb, ser.format.line.width = rgb(color), Pt(2.25)
                ser.marker.style, ser.marker.size = marker, 6
                ser.marker.format.line.color.rgb = rgb(color)
                _fill(ser.marker.format.fill, color)
            else:
                ser.invert_if_negative = False
                _fill(ser.format.fill, color)
                for point in ser.points:
                    _fill(point.format.fill, color)
                for node in ser._element.xpath("./c:dPt"):
                    flag = OxmlElement("c:invertIfNegative")
                    flag.set("val", "0")
                    node.insert(1, flag)

        # Keep labels legible on a dark host theme.
        panel = OxmlElement("c:spPr")
        white = OxmlElement("a:solidFill")
        swatch = OxmlElement("a:srgbClr")
        swatch.set("val", "FFFFFF")
        white.append(swatch)
        panel.append(white)
        chart._element.xpath("./c:txPr")[0].addprevious(panel)

    def bullets(self, items, box, ordered=False):
        x, y, w, h = box
        height = min(h/len(items), 85 if ordered else 70)
        y += (h-height*len(items))/2
        for i, text in enumerate(items):
            self.text("Index", f"{i+1:02}" if ordered else "•",
                      (x, y, 26, height), 17, TEAL, True)
            self.text("Step" if ordered else "Point", text, (x+28, y, w-28, height))
            y += height

    def steps(self, items, box):
        x, y, w, h = box
        stride = w/len(items)
        if stride < 130 or len(items) > 5:
            self.bullets(items, box, True)
            return
        mid = y+h*.4
        for i, text in enumerate(items):
            cx = x+(i+.5)*stride
            self.text("Stage", f"{i+1:02}", (cx-25, mid-20, 50, 40), 23, TEAL,
                      True, 16, PP_ALIGN.CENTER)
            if i+1 < len(items):
                self.rule(cx+27, mid, stride-54, weight=1.3)
            self.text("Step", text, (cx-stride/2+4, mid+20, stride-8, min(86, h*.46)),
                      17, align=PP_ALIGN.CENTER)

    def findings(self, slide, box):
        x, y, w, h = box
        metrics = slide.get("kpis", [])
        columns = slide.get("columns", [])
        points = slide.get("bullets", [])
        if len(points) == 1 and not (columns or metrics):
            band = min(h, max(70, 25*ceil(_width(points[0])*18/(.8*w))))
            start = y + (h-band)/2
            self.rule(x+.065*w, start, 0, band, RUST if slide.get("role") == "limitation" else TEAL, 2)
            self.text("Point", points[0], (x+.094*w, start, .83*w, band), 18, INK, True)
            return
        if metrics:
            stride = w/len(metrics)
            band = min(h*(.32 if columns else .44), 106)
            if not (columns or points):
                y += (h-band)/2
            for j, item in enumerate(metrics):
                left = x+j*stride
                value = f"{item['value']} {item.get('unit', '')}".strip()
                self.rule(left, y, stride*.86)
                self.text("Value", value, (left, y, stride-10, band*.59), 26, TEAL, True)
                self.text("Metric", item["label"], (left, y+band*.55, stride-10, band*.43), 15)
            y, h = y+band+10, h-band-10
        if columns:
            cell = w/len(columns)
            ch = h*(.60 if points else 1)
            for j, col in enumerate(columns):
                left = x+j*cell
                self.text("Column", col["title"], (left, y, cell-16, 36), 18, TEAL, True)
                self.bullets(col["bullets"], (left, y+37, cell-16, ch-37))
            y, h = y+ch, h-ch
        if points:
            self.bullets(points, (x, y, w, h))
        elif not (columns or metrics):
            self.text("Excerpt", slide["quote"], (x+.055*w, y, .89*w, h), 18)

    def body(self, slide, box, image):
        x, y, w, h = box
        kind, points = slide["kind"], slide.get("bullets", [])
        split = slide.get("layout_mode") == "split" and kind != "findings"
        summary = slide.get("summary")
        title_h = min(h*.26, 77 if _width(slide["title"])*29 > w else 44)
        self.text("Title", slide["title"], (x, y, w, title_h), 29, INK, True, 20)
        y, h = y+title_h, h-title_h
        if summary and (points or not split):
            sub_h = min(h*.2, 47 if _width(summary)*17 > w else 29)
            self.text("Summary", summary, (x, y, w, sub_h), 17, MUTED)
            y, h = y+sub_h, h-sub_h
        self.rule(x, y+6, w)
        attr = slide.get("attribution", "")
        if isinstance(attr, list):
            attr = ", ".join(attr)
        source = "   ·   ".join(filter(None, [slide.get("source"), f"p. {slide['page']}",
                                             slide.get("locator"), attr]))
        if is_schematic(slide):
            source = "[Schematic]   ·   " + source
        foot = 34 if _width(source)*11.5 > w-46 else 20
        self.text("Source", source, (x, y+h-foot, w-46, foot), 11.5, MUTED, floor=11)
        self.text("Page", str(self.number), (x+w-40, y+h-foot, 40, foot),
                  12, TEAL, True, 11, PP_ALIGN.RIGHT)
        y, h = y+17, h-foot-25
        if kind == "findings":
            self.findings(slide, (x, y, w, h))
            return
        if split:
            self.rule(x+w*.34, y+4, 0, h-8, MUTED, .6)
            if points:
                self.bullets(points, (x, y, w*.32, h))
            else:
                self.text("Summary" if summary else "Excerpt", summary or slide["quote"],
                          (x, y, w*.32, h), 17)
            x, w = x+w*.365, w*.635
        elif points:
            cols = min(3, len(points))
            band = min(h*.34, 52*ceil(len(points)/cols))
            row = band/ceil(len(points)/cols)
            for j, point in enumerate(points):
                self.text("Point", "•  "+point, (x+j%cols*w/cols, y+j//cols*row,
                                                w/cols-10, row), 16)
            y, h = y+band, h-band
        area = (x, y, w, h)
        if kind == "chart":
            self.chart(slide["chart"], area)
        elif kind == "table":
            self.table(slide["table"], area)
        elif kind == "schematic":
            self.steps(slide["steps"], area)
        elif kind == "figure":
            with Image.open(image) as picture:
                iw, ih = picture.size
            scale = min(w/iw, h/ih)
            fw, fh = iw*scale, ih*scale
            pos = (x+(w-fw)/2, y+(h-fh)/2, fw, fh)
            self.shapes.add_picture(str(image), *map(Pt, pos)).name = "Figure"
        else:
            raise ValueError(f"Unknown slide kind: {kind}")

    def cover(self, plan, box):
        x, y, w, h = box
        title_h = min(.54*h, max(55, 44*ceil(_width(plan["title"])*32/(.96*w))))
        sub_h = min(.2*h, 58) if plan.get("subtitle") else 0
        top = y + (h-title_h-sub_h)*.46
        self.rule(x, top-18, w*.145, weight=2)
        self.text("Title", plan["title"], (x, top, w*.96, title_h), 32, INK, True, 22)
        if sub_h:
            self.text("Subtitle", plan["subtitle"], (x, top+title_h+6, w*.94, sub_h), 18, MUTED)


def links(node):
    return {v for e in node.iter() for key, v in e.items()
            if key.startswith("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}")}


def forge(plan, root, images, target, warnings):
    """Reuse seed slide IDs and layouts. Discard template samples before composition."""
    template, seed = plan.get("template"), plan.get("seed_deck")
    if seed and template:
        raise ValueError("Choose either template or seed_deck")
    deck, locked = _open(safe(root, template or seed) if template or seed else None)
    pages, changes = [plan, *plan["slides"]], []
    keep = min(len(deck.slides), len(pages)) if seed else 0
    ids = deck.slides._sldIdLst
    for i in reversed(range(keep, len(deck.slides))):
        if seed:
            changes.append({"slide": i+1, "action": "removed"})
        deck.part.drop_rel(ids[i].rId)
        del ids[i]
    for i, page in enumerate(pages):
        slide = deck.slides[i] if i < keep else deck.slides.add_slide(_layout(deck, i == 0))
        if seed:
            changes.append({"slide": i+1, "action": "rewritten" if i < keep else "added",
                            "title": page["title"], "layout": slide.slide_layout.name})
        removed = set()
        for shape in list(slide.shapes):
            removed.update(links(shape._element))
            slide.shapes._spTree.remove(shape._element)
        if i < keep:
            # A picture, video or hyperlink may also be used by the seed background.
            for rid in removed - links(slide._element):
                if rid in slide.part.rels:
                    slide.part.drop_rel(rid)
        slide.notes_slide.notes_text_frame.text = notes_text(page["notes"] if i else plan["cover_notes"])
        if seed or template:
            bg = _color(slide, warnings)
        else:
            bg = PAPER
            _fill(slide.background.fill, bg)
        box = _safe_box(slide.slide_layout, deck.slide_width.pt, deck.slide_height.pt)
        canvas = Canvas(slide, i+1, bg, warnings)
        if i:
            canvas.body(page, box, images.get(i+1))
        else:
            canvas.cover(plan, box)
    if locked:
        stream = BytesIO()
        deck.save(stream)
        _repack(stream, target, locked)
    else:
        deck.save(target)
    return sorted(changes, key=lambda item: item["slide"])

