import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import argparse
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
import math
import posixpath
import xml.etree.ElementTree as ET
import re
import tempfile
import unicodedata
import zipfile
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "talk-outline.schema.json"
EMU = 12700
INK, LEAF, SAND, RUST, MUTED = "193746", "087566", "EFF5F2", "AD4A2E", "446370"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def visual_review(*args):
    spec = importlib.util.spec_from_file_location("deck_proof", Path(__file__).with_name("deck_proof.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check(*args)


class Review(Exception):
    """Insufficient evidence or an unresolved presentation constraint."""


def require(ok, reason, error=ValueError):
    if not ok:
        raise error(reason)


def local(base, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Use a relative file name")
    path = base
    for piece in name.split("/"):
        require(piece not in ("", ".", "..") and not piece.endswith((".", " ")), "Unsafe path")
        path = path / piece
        require(not path.is_symlink() and path.resolve().is_relative_to(base), "Path leaves its root")
    return path


def digest(content):
    return hashlib.sha256(content).hexdigest()


def packed(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def save(path, content):
    delivery.atomic_write(path, content if isinstance(content, bytes) else packed(content))


def read(path):
    def unique(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON property " + key)
            result[key] = value
        return result
    return json.loads(delivery.read_text(path), object_pairs_hook=unique,
                      parse_constant=lambda bad: int(bad))


def snapshot(raw):
    files = {}
    for item in sorted(raw.rglob("*")):
        require(not item.is_symlink(), "Input links are unsupported")
        if item.is_file():
            name = item.relative_to(raw).as_posix()
            files[name] = digest(local(raw, name).read_bytes())
    return files


def demands(case):
    return delivery.requirements(case.get("output_contract", {}))


def complete_plan(plan, case, index, requested):
    """Derive delivery settings from the brief without changing the author's plan on disk."""
    require(isinstance(plan, dict), "Use a JSON object for the presentation plan")
    decks = sorted(p for p in requested if p.casefold().endswith(".pptx"))
    plan.setdefault("deck", decks[0] if len(decks) == 1 else "talk.pptx")
    templates = index["templates"]
    assigned = case.get("template", case.get("template_pptx"))
    plan.setdefault("template", assigned or (next(iter(templates)) if len(templates) == 1 else None))
    plan.setdefault("language", "zh" if case.get("language") == "zh" else "en")
    plan.setdefault("responses", {})
    validate(plan)
    if "duration" not in plan:
        plan["duration"] = sum(page["seconds"] for page in plan["pages"]) or budget(case) or 120
    # Default cues guide delivery without inserting new quantities or inferred results.
    chinese = plan["language"] == "zh"
    for number, page in enumerate(plan["pages"], 1):
        cover = page["kind"] == "cover"
        last = number == len(plan["pages"])
        notes = page.setdefault("notes", {})
        if chinese:
            notes.setdefault("explain", "介绍作物和田间试验的目标。" if cover else "说明本页结果的适用条件。")
            notes.setdefault("guide", "对照引用材料指出作物、处理和试验条件。")
            notes.setdefault("transition", "回顾本试验的适用范围。" if last else "接着查看下一页的田间证据。")
        else:
            notes.setdefault("explain", "Introduce the crop and trial aim." if cover else
                             "Explain which field conditions support this finding.")
            notes.setdefault("guide", "Trace the treatment and crop stage to the cited material.")
            notes.setdefault("transition", "Summarize the trial limits." if last else
                             "Turn to the evidence on the next slide.")
    validate(plan)


def validate(plan):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    trouble = next(Draft202012Validator(read(SCHEMA)).iter_errors(plan), None)
    if trouble is not None:
        raise ValueError(f"{trouble.json_path} {trouble.message}")


def office():
    global Presentation, Pt, RGBColor, MSO_SHAPE, MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN, OxmlElement
    try:
        from pptx import Presentation
        from pptx.util import Pt
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
        from pptx.oxml.xmlchemy import OxmlElement
    except ImportError as exc:
        raise ValueError("Install python-pptx 1.x to read templates or publish a deck") from exc


def manuscript_passages(path):
    """Keep the first source line for each heading and paragraph."""
    lines = delivery.read_text(path).splitlines()
    paragraph, start, fence = [], None, None
    for n, line in enumerate(lines + [""], 1):
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            if marker and re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", stripped):
                fence = None
            continue
        title = re.match(r"^#{1,6}\s+(.+)", stripped)
        bullet = re.match(r"^[-+*]\s+(.+)", stripped)
        if not stripped or marker or title or bullet:
            if paragraph:
                yield f"line {start}", " ".join(paragraph)
                paragraph = []
            if marker:
                fence = marker[1]
            elif title:
                yield f"line {n}", re.sub(r"\s+#+$", "", title[1])
            if not bullet:
                continue
        if not paragraph:
            start = n
        paragraph.append(bullet[1] if bullet else stripped)


def trial_records(path):
    with io.StringIO(delivery.read_text(path), newline="") as fp:
        table = csv.reader(fp, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
        columns = next(table, [])
        require(columns and all(c.strip() for c in columns) and len(set(columns)) == len(columns),
                "Missing or repeated field name")
        for row in table:
            if not row or not any(v.strip() for v in row):
                continue
            require(len(row) == len(columns), f"Wrong column count at line {table.line_num}")
            cells = dict(zip(columns, row))
            yield (f"line {table.line_num}", " | ".join(f"{k} = {v}" for k, v in cells.items()), cells)


def nearby_caption(area, blocks):
    # Compare in unrotated PDF coordinates so two-column captions stay with their figures.
    choices = []
    for box, label in blocks:
        if not re.match(r"^(?:fig(?:ure)?\.?\s*|图\s*)[A-Z]?\d", label, re.I):
            continue
        overlap = min(box.x1, area.x1) - max(box.x0, area.x0)
        if overlap <= 0:
            continue
        for direction, gap in enumerate((box.y0 - area.y1, area.y0 - box.y1)):
            if -3 <= gap <= 72:
                choices.append((abs(gap), direction, -overlap, label))
    return min(choices)[-1] if choices else ""


PDF_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi",
                                "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"})


def pdf_passage(text):
    """Repair PDF line wraps without compatibility-folding subscripts, superscripts or field codes."""
    text = text.translate(PDF_LIGATURES).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\u00ad[ \t]*\n[ \t]*", "", text).replace("\u00ad", "")
    # Keep the hyphen in common compounds, numeric ranges, identifiers and signed values.
    compound = {"low", "high", "mid", "non", "pre", "post", "well", "water", "dry", "heat", "salt",
                "nitrogen", "drought", "field", "plot", "site", "long", "short", "two", "three", "cross"}

    def join(match):
        word = match[1]
        return word + ("-" if word.casefold() in compound else "")

    text = re.sub(r"\b([A-Za-z]{2,})[-\u2010][ \t]*\n[ \t]*(?=[a-z])", join, text)
    text = re.sub(r"(?<=[A-Za-z0-9])[-\u2010][ \t]*\n[ \t]*(?=[A-Za-z0-9])", "-", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*\n\s*(?=[\u3400-\u9fff])", "", text)
    return re.sub(r"\s+", " ", text).strip()


def paper_blocks(page, fitz):
    # MuPDF can place adjacent captions on the same baseline in one text block.
    # Split them before assigning an evidence ID or measuring caption distance.
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    data = page.get_text("dict", flags=flags, sort=True)
    for block in data["blocks"]:
        if block["type"] != 0:
            continue
        region, words = None, []
        for line in block["lines"]:
            value = "".join(span["text"] for span in line["spans"]).translate(PDF_LIGATURES).strip()
            if not value:
                continue
            rect = fitz.Rect(line["bbox"])
            if region is not None and (rect.x0 >= region.x1 or rect.x1 <= region.x0 or
                                       re.match(r"^(?:fig(?:ure)?\.?\s*|图\s*)[A-Z]?\d", value, re.I)):
                yield region, pdf_passage("\n".join(words))
                region, words = None, []
            region = rect if region is None else region | rect
            words.append(value)
        if words:
            yield region, pdf_passage("\n".join(words))


def read_paper(path, name, add_text, add_figure, warnings):
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
    except ImportError as exc:
        raise ValueError("PyMuPDF unavailable") from exc
    with fitz.open(stream=path.read_bytes(), filetype="pdf") as paper:
        require(not paper.needs_pass, "Encrypted PDF")
        for n in range(len(paper)):
            where = f"page {n+1}"
            try:
                page = paper[n]
                rotation = page.rotation
                # Image boxes and text blocks are reported in native page coordinates.
                # Normalize the in-memory page before rasterizing, even for 180° scans.
                if rotation:
                    page.set_rotation(0)
                blocks = []
                for box, passage in paper_blocks(page, fitz):
                    blocks.append((box, passage))
                    add_text(name, f"{where}, block {len(blocks)}", passage)
                images = page.get_image_info()
            except Exception as exc:
                warnings.append(f"{name}, {where}: unreadable page ({type(exc).__name__})")
                continue
            if not blocks:
                warnings.append(f"{name}, {where}: no extractable text. Check the page manually.")
            for i, info in enumerate(images, 1):
                locator = f"{where}, image {i}"
                try:
                    rect = fitz.Rect(info["bbox"])
                    clip = rect & page.rect
                    if clip.is_empty or clip.is_infinite or clip.width * clip.height * (300 / 72)**2 > 50000000:
                        warnings.append(f"{name}, {locator}: empty or oversized crop")
                        continue
                    pix = page.get_pixmap(clip=clip, dpi=300, alpha=False, annots=False, colorspace=fitz.csRGB)
                    bounds = [round((v - b) / span, 9) for v, b, span in (
                        (clip.x0, page.rect.x0, page.rect.width), (clip.y0, page.rect.y0, page.rect.height),
                        (clip.x1, page.rect.x0, page.rect.width), (clip.y1, page.rect.y0, page.rect.height))]
                    add_figure(name, locator, pix.tobytes("png"), pix.width, pix.height,
                               300, nearby_caption(rect, blocks), bounds, rotation)
                except Exception as exc:
                    warnings.append(f"{name}, {locator}: unable to crop ({type(exc).__name__})")


def read_plate(path, name, add_figure):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("Pillow unavailable") from exc
    with Image.open(path) as raster:
        upright = ImageOps.exif_transpose(raster)
        pixels = upright.convert("RGBA" if "A" in upright.getbands() or "transparency" in upright.info else "RGB")
        buf = io.BytesIO()
        pixels.save(buf, format="PNG")
        add_figure(name, "image", buf.getvalue(), pixels.width, pixels.height, None, "")


def extract_sources(raw, work, index):
    evidence, figures, warnings = {}, {}, []

    def add_text(name, locator, passage, cells=None):
        ref = {"file": name, "locator": locator, "text": passage}
        if cells is not None:
            ref["cells"] = cells
        evidence[f"e{len(evidence)+1}"] = ref

    def add_figure(name, locator, png, width, height, dpi, caption, bounds=None, rotation=None):
        key = f"f{len(figures)+1}"
        target = f"crops/{key}.png"
        save(local(work, target), png)
        figures[key] = {"file": name, "locator": locator, "path": target, "sha256": digest(png),
                        "width": width, "height": height, "dpi": dpi, "caption": caption}
        if bounds is not None:
            figures[key].update(crop_normalized=bounds, source_rotation=rotation, displayed_rotation=0)

    for name in sorted(index):
        kind = Path(name).suffix.lower()
        if name.lower() == "task.md" or kind not in (".md", ".markdown", ".csv", ".tsv", ".pdf",
                                                    ".jpg", ".jpeg", ".png"):
            continue
        source = local(raw, name)
        count = len(evidence) + len(figures)
        try:
            if kind in (".md", ".markdown"):
                for locator, passage in manuscript_passages(source):
                    add_text(name, locator, passage)
            elif kind in (".csv", ".tsv"):
                # Reject an inconsistent table in full before registering any of its data.
                for locator, passage, cells in list(trial_records(source)):
                    add_text(name, locator, passage, cells)
            elif kind == ".pdf":
                read_paper(source, name, add_text, add_figure, warnings)
            else:
                read_plate(source, name, add_figure)
        except Exception as exc:
            detail = str(exc) if type(exc) is ValueError else type(exc).__name__
            warnings.append(f"{name}: cannot extract source ({detail})")
            continue
        if count == len(evidence) + len(figures):
            warnings.append(f"{name}: no usable evidence or figures")
    return {"evidence": evidence, "figures": figures, "warnings": warnings}


def _plot_values(chart):
    labels, values = [], []
    require(chart["type"] in ("bar", "column") and 1 <= len(chart["points"]) <= 8,
            "Choose one to eight bar or column measurements")
    for point in chart["points"]:
        label = point["label"]
        token = str(point["value"]).strip().replace("−", "-")
        require(re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", token),
                "The chart needs finite decimal values")
        number = Decimal(token)
        significant = len("".join(map(str, number.as_tuple().digits)).rstrip("0"))
        require(significant <= 15 and (-300 <= number.adjusted() <= 300 or not number),
                "The embedded spreadsheet cannot safely represent this precision or exponent")
        labels.append(label)
        values.append(number if number else Decimal(0))
    for text in labels + [chart["unit"]]:
        require(text.strip() and not text.lstrip().startswith(("=", "{=")) and
                not re.search(r"[\x00-\x1f]", text), "Use plain single-line chart labels and unit")
    require(len(labels) == len(set(labels)), "Use distinct chart category labels")
    return labels, values


def _plot_scale(values):
    low, high = min(min(values), Decimal(0)), max(max(values), Decimal(0))
    if low == high:
        return 0., 1., .25
    span = high - low
    # Provide room for outside labels on each populated side of the origin.
    step = Decimal(10) ** ((span / 4).adjusted())
    step *= next(v for v in (1, 2, Decimal("2.5"), 5, 10) if step * v >= span / 5)
    margin = span * Decimal("0.15")
    # Signed labels need a separate gutter at the low end of the value axis.
    if low < 0:
        margin = max(margin, span * Decimal("0.28"))
    bottom = -math.ceil((margin - low) / step) * step if low < 0 else Decimal(0)
    top = math.ceil((high + margin) / step) * step if high > 0 else Decimal(0)
    return float(bottom), float(top), float(step)


def _plot_format(values):
    data = [n.normalize() for n in values if n] or [Decimal(0)]
    places = max(-n.as_tuple().exponent for n in data)
    scientific = places > 5 or max(n.adjusted() for n in data) >= 7
    if scientific:
        places = max(len(n.as_tuple().digits) for n in data) - 1
    base = "0" + ("." + "0" * places if places > 0 else "") + ("E+00" if scientific else "")
    return base + ";-" + base + ";0"


def _plot_ticks(limits):
    bottom, top, step = [Decimal(str(x)) for x in limits]
    count = int((top - bottom) / step)
    return _plot_format([bottom + step * i for i in range(count + 1)])


def _plot_book_part(native):
    node = native._element.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}externalData")
    require(node is not None, "Chart has no source workbook")
    rid = node.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
    require(rid in native.part.rels, "Broken chart workbook reference")
    link = native.part.rels[rid]
    require(not link.is_external and link.reltype.endswith("/package"), "Expected an embedded workbook")
    return link.target_part


def _plot_freeze(part):
    # XlsxWriter records the current time in core properties on each build.
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(part.blob)) as originals, zipfile.ZipFile(buf, "w") as frozen:
        for name in sorted(originals.namelist()):
            data = originals.read(name)
            if name == "docProps/core.xml":
                data = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2000-01-01T00:00:00Z", data)
            frozen.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    part.blob = buf.getvalue()


def draw_chart(slide, region, chart):
    try:
        from pptx.chart.data import CategoryChartData
        from pptx.dml.color import RGBColor
        from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_LABEL_POSITION, XL_TICK_MARK
        from pptx.oxml.xmlchemy import OxmlElement
        from pptx.util import Pt
    except ImportError as exc:
        raise ValueError("Install python-pptx to build editable charts") from exc
    labels, values = _plot_values(chart)
    horizontal = chart["type"] == "bar"
    style = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
    data = CategoryChartData()
    data.categories = labels
    data.add_series(chart["unit"], values)
    shape = slide.shapes.add_chart(style, *(Pt(v) for v in region), data)
    native = shape.chart
    native.has_legend = native.has_title = False
    plot = native.plots[0]
    plot.gap_width = 72
    series = native.series[0]
    series.invert_if_negative = False
    series.format.fill.solid()
    series.format.fill.fore_color.rgb = RGBColor.from_string("087566")
    for point, number in zip(series.points, values):
        point.format.fill.solid()
        point.format.fill.fore_color.rgb = RGBColor.from_string("AD4A2E" if number < 0 else "087566")
        point.format.line.fill.background()
    for node in native._element.xpath(".//c:ser/c:dPt"):
        flag = OxmlElement("c:invertIfNegative")
        flag.set("val", "0")
        node.insert(1, flag)
    axis = native.value_axis
    limits = _plot_scale(values)
    axis.minimum_scale, axis.maximum_scale, axis.major_unit = limits
    axis.has_major_gridlines = True
    line = axis.major_gridlines.format.line
    line.color.rgb = RGBColor.from_string("D8E2E2")
    line.width = Pt(.65)
    axis.format.line.fill.background()
    native.category_axis.format.line.color.rgb = RGBColor.from_string("789294")
    native.category_axis.format.line.width = Pt(1)
    size = max(10, min(15, region[2] / 50, region[3] / 17))
    if horizontal:
        size = min(size, max(10, (region[3] - 38) / (len(labels) * 1.7)))
    if min(values) < 0:
        # Keep the labels outside the zero-crossing bars and away from category text.
        native.category_axis.tick_labels.offset = 175
        native.category_axis.format.line.fill.background()
        span = limits[1] - limits[0]
        available = (region[2] - 110 if horizontal else region[3] - 60)
        gutter = available * (float(min(values)) - limits[0]) / span
        needed = max(len(str(v)) for v in values if v < 0) * .6 if horizontal else 1.25
        require(gutter >= 10 * needed, "Signed chart needs more room for its negative labels", Review)
        size = min(size, gutter / needed)
    for current in (native.category_axis, axis):
        current.major_tick_mark = current.minor_tick_mark = XL_TICK_MARK.NONE
        current.tick_label_position = XL_TICK_LABEL_POSITION.LOW
        current.tick_labels.font.size = Pt(size if current is not axis else size * .9)
        current.tick_labels.font.color.rgb = RGBColor.from_string("294957")
    axis.tick_labels.number_format = _plot_ticks(limits)
    plot.has_data_labels = True
    tags = plot.data_labels
    tags.show_value = True
    tags.position = XL_LABEL_POSITION.OUTSIDE_END
    tags.number_format = _plot_format(values)
    tags.font.size = Pt(size)
    tags.font.bold = True
    tags.font.color.rgb = RGBColor.from_string("193746")
    # Fix both label backgrounds so a template theme cannot silently lower their contrast.
    for parent in (native._element, native._element.xpath("./c:chart/c:plotArea")[0]):
        props = OxmlElement("c:spPr")
        fill = OxmlElement("a:solidFill")
        color = OxmlElement("a:srgbClr")
        color.set("val", "FFFFFF")
        fill.append(color)
        props.append(fill)
        parent.insert_element_before(props, "c:txPr", "c:externalData", "c:extLst")
    _plot_freeze(_plot_book_part(native))
    return shape


def _plot_workbook(blob, unit, labels, values):
    import xml.etree.ElementTree as tree
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "Duplicate workbook member")
        book = tree.fromstring(archive.read("xl/workbook.xml"))
        tabs = book.findall("./" + ns + "sheets/" + ns + "sheet")
        require(len(tabs) == 1 and tabs[0].get("name") == "Sheet1", "Unexpected source sheet")
        refs = tree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        rid = tabs[0].get(rel + "id")
        require([r.get("Target") for r in refs if r.get("Id") == rid] == ["worksheets/sheet1.xml"],
                "Wrong source sheet relationship")
        texts = tree.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = ["".join(t.text or "" for t in entry.iter(ns + "t")) for entry in texts]
        sheet = tree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    expected = {"B1": unit}
    for i, (label, value) in enumerate(zip(labels, values), 2):
        expected.update({f"A{i}": label, f"B{i}": value})
    seen = set()
    for cell in sheet.iter(ns + "c"):
        loc = cell.get("r")
        require(loc in expected and loc not in seen and cell.find(ns + "f") is None,
                "Unexpected, duplicate or formula workbook cell")
        seen.add(loc)
        token = cell.findtext(ns + "v", "")
        if isinstance(expected[loc], str):
            require(cell.get("t") == "s" and token.isdigit() and int(token) < len(shared)
                    and shared[int(token)] == expected[loc], "Workbook label differs at " + loc)
        else:
            require(cell.get("t", "n") == "n" and Decimal(token) == expected[loc],
                    "Workbook value differs at " + loc)
    require(seen == set(expected), "Missing editable chart data")


def inspect_chart(shape, chart):
    import xml.etree.ElementTree as tree
    try:
        return _plot_audit(shape, chart)
    except (KeyError, AttributeError, ArithmeticError, TypeError, tree.ParseError, zipfile.BadZipFile) as exc:
        raise ValueError("Malformed chart data or workbook") from exc


def _plot_audit(shape, chart):
    """Read native chart caches, data links, axis bounds and embedded cells independently."""
    labels, values = _plot_values(chart)
    require(shape.has_chart, "Missing native chart")
    native = shape.chart
    root = native._element
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"

    def one(parent, path):
        found = parent.findall("/".join(ns + s for s in path.split("/")))
        require(len(found) == 1, "Expected exactly one chart element " + path)
        return found[0]

    plane = one(root, "chart/plotArea")
    bars = one(plane, "barChart")
    direction = "bar" if chart["type"] == "bar" else "col"
    require(one(bars, "barDir").get("val") == direction and len(list(plane.iter(ns + "ser"))) == 1,
            "Chart orientation or series count changed")
    series = one(bars, "ser")
    points = series.findall(ns + "dPt")
    require(len(points) == len(values), "Missing chart point formatting")
    for i, node in enumerate(points):
        require(one(node, "idx").get("val") == str(i), "Wrong category order")
    for node in [series] + points:
        require(one(node, "invertIfNegative").get("val") == "0", "Negative-bar inversion is enabled")
    for key, column, expected in (("tx", "B", [chart["unit"]]), ("cat", "A", labels), ("val", "B", values)):
        datatype = "num" if key == "val" else "str"
        ref = one(series, key + "/" + datatype + "Ref")
        addr = "$B$1" if key == "tx" else f"${column}$2:${column}${len(values) + 1}"
        require(one(ref, "f").text == "Sheet1!" + addr, "Chart references the wrong worksheet range")
        cache = one(ref, datatype + "Cache")
        items = cache.findall(ns + "pt")
        require(len(items) == len(expected) and one(cache, "ptCount").get("val") == str(len(items)),
                "Wrong chart cache size")
        for i, (item, expected_value) in enumerate(zip(items, expected)):
            token = one(item, "v").text
            require(item.get("idx") == str(i) and (Decimal(token) if key == "val" else token) == expected_value,
                    "Chart cache disagrees with its cited source")
    axis = one(plane, "valAx")
    scale = one(axis, "scaling")
    lower, upper = (float(one(scale, k).get("val")) for k in ("min", "max"))
    step = float(one(axis, "majorUnit").get("val"))
    require((lower, upper, step) == _plot_scale(values) and lower <= 0 <= upper and
            one(axis, "numFmt").get("formatCode") == _plot_ticks((lower, upper, step)) and
            scale.find(ns + "logBase") is None and one(axis, "crosses").get("val") == "autoZero",
            "Chart axis lost its zero baseline or no longer covers the measurements")
    display = one(bars, "dLbls")
    require(one(plane, "catAx/tickLblPos").get("val") == "low" and
            one(display, "dLblPos").get("val") == "outEnd", "Category and value labels may intersect")
    if min(values) < 0:
        require(int(one(plane, "catAx/lblOffset").get("val")) >= 150,
                "Negative labels have lost their category margin")
    require(one(display, "showVal").get("val") == "1" and
            one(display, "numFmt").get("formatCode") == _plot_format(values) and
            not list(plane.iter(ns + "dLbl")), "Chart value labels changed")
    _plot_workbook(_plot_book_part(native).blob, chart["unit"], labels, values)
    return {"type": chart["type"], "unit": chart["unit"], "labels": labels, "values": list(map(str, values)),
            "axis": [lower, upper], "invertIfNegative": 0, "workbook_matches": True}


# A cited number is a complete signed token. Codes and printed precision remain literal.
TOKEN = re.compile(r"(?<![\d.])[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+−-]?\d+)?|"
                   r"(?<!\d)[+−-]?\.\d+(?:[eE][+−-]?\d+)?")
UNITS = re.compile(r"^\s*(%|‰|°[CF]|(?:[A-Za-zµμ]+(?:\s*/\s*[A-Za-zµμ]+)+(?:[²³])?|"
                   r"(?:p|n|µ|μ|m|k|M)?(?:mol|g|L|Pa|m|W|J|V|s)|cm|t|ha|h|d|K|SPAD|ppm|days?|hours?)"
                   r"(?:\s+[A-Za-zμµ]+[−-]\d+)*(?![A-Za-z/]))")
ORIGINAL = re.compile(r"\b(?:we (?:found|observed|measured|recorded)|our (?:result|trial|baseline|study|plots?))\b"
                      r"|本研究发现|我们测得|本试验", re.I)
CODES = re.compile(r"(?:^|[\s_-])(?:id|code|year|cultivar|genotype|plot|arm|group|treatment|replicate|batch|"
                   r"block|treatment_id|accession|sample|date|index|n)(?:$|[\s_-])|品种|编码|编号|重复|小区", re.I)
PRIOR = re.compile(r"\b(?:prior (?:work|study|studies|baseline|research)|previous (?:work|research|studies|study)|"
                   r"literature (?:baseline|estimate)|published baseline|et al\.)|前人|既往研究|已有研究|文献基线", re.I)
CITATION = re.compile(r"\b[A-Z][A-Za-z'’-]+(?: et al\.\s*\(?(?:19|20)\d{2}[a-z]?\)?|"
                      r"(?: (?:and|&) [A-Z][A-Za-z'’-]+)?\s+\((?:19|20)\d{2}[a-z]?\))")
DIAGRAM = re.compile(r"\bschematic\b|conceptual diagram|hypothetical (?:values|data)|illustrative (?:values|data)|示意图|流程示意", re.I)
HEADING = re.compile(r"(?i)^(?:introduction|background|objectives?|results?|methods?|materials and methods|"
                     r"discussion|conclusions?|summary|findings|limitations?|references|thank you|"
                     r"summary of (?:the )?(?:findings|results)|discussion and conclusions?|research (?:aims|background)|"
                     r"研究背景与意义|研究背景|引言|实验结果|试验结果|研究结果|方法|结果|讨论|结论|致谢|总结)[.。:：]?$")


def canonical(s):
    return re.sub(r"\s+", " ", s.strip()).replace("−", "-").replace("–", "-").replace("％", "%")


def numbers(text):
    normal = canonical(text)
    for match in TOKEN.finditer(normal):
        unit = UNITS.match(normal[match.end():])
        yield match[0], re.sub(r"\s*/\s*", "/", unit[1]) if unit else ""


def token_present(label, text):
    # Check boundaries so a cultivar called 01 cannot match 101.
    label = canonical(label)
    start = r"(?<![a-zA-Z0-9])" if re.match("[A-Za-z0-9]", label) else ""
    end = r"(?![a-zA-Z0-9])" if re.search("[A-Za-z0-9]$", label) else ""
    return bool(re.search(start + re.escape(label) + end, canonical(text)))


def quantities(record):
    cells = record.get("cells", {})
    scales = [canonical(v) for k, v in cells.items() if k.strip().casefold() in
              {"unit", "units", "单位", "量纲", "measurement_unit"}]
    for header, value in cells.items():
        if CODES.search(header):
            continue
        explicit = [canonical(s) for s in re.findall(r"[\[(]([^)\]]+)[)\]]", header)]
        if UNITS.fullmatch(header.strip()):
            explicit.append(canonical(header))
        for number, suffix in numbers(value):
            if suffix:
                yield header, number, suffix
            elif canonical(value) == number:
                for unit in explicit or scales:
                    yield header, number, unit


def support(record, token, unit):
    if unit and "cells" in record:
        return any(value == token and scale == unit for _, value, scale in quantities(record))
    return any(value == token and (not unit or actual == unit) for value, actual in numbers(record["text"]))


def anchor_text(text, records, location, audit):
    require(not re.search(r"\{\{|\}\}|\b(?:TBD|TO[ -]?DO|LOREM IPSUM)\b", text, re.I),
            "Unfinished text in " + location, Review)
    for token, unit in numbers(text):
        matches = [key for key, rec in records.items() if support(rec, token, unit)]
        require(matches, f"{location} lacks evidence for {token} {unit}".strip(), Review)
        audit.append({"field": location, "token": token, "unit": unit, "sources": matches})


def datum(point, unit, records, where, audit):
    key = point["source"]
    require(key in records, "Point source is outside this page", Review)
    rec = records[key]
    label, token, unit = point["label"], canonical(point["value"]), canonical(unit)
    require(token_present(label, rec["text"]), f"{where} label absent from {key}", Review)
    require(not DIAGRAM.search(rec["text"]), "Schematic values cannot establish empirical quantities", Review)
    if "cells" in rec:
        cells = rec["cells"]
        matching = [h for h, value, scale in quantities(rec) if token == value and unit == scale]
        require(matching, f"{where} needs the exact value and unit in {key}", Review)
        if any(token_present(label, h) for h in cells) and not any(
                canonical(v) == canonical(label) for v in cells.values()):
            require(any(token_present(label, h) for h in matching), f"{where} cites a different column", Review)
    else:
        clauses = re.split(r"(?<=[.!?])\s+|[。！？;；]|\s+(?:versus|vs\.?|whereas|while)\s+",
                           rec["text"], flags=re.I)
        # Refuse an ambiguous list of numbers in prose. Cite distinct rows instead.
        matches = [clause for clause in clauses if token_present(label, clause) and
                   [v for v, u in numbers(clause) if u == unit] == [token]]
        require(matches, f"{where} needs one signed measurement with its label and unit in the same clause", Review)
    audit.append({"field": where, "token": token, "unit": unit, "label": label, "sources": [key]})


def cover_exposes(text, case_id):
    value = str(case_id).strip()
    if not value:
        return False
    return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", text, re.I))


def is_claim(s):
    title = s.strip()
    if HEADING.fullmatch(title) or re.search(r"[?!？！]|[。！；;]\s*\S|[.]\s+[A-Z]", title):
        return False
    if re.match(r"^(?:overview|summary|discussion|results|introduction|background) (?:of|to|and)\b",
                title, re.I):
        return False
    if len(re.findall(r"[\u3400-\u9fff]", title)) >= 5:
        return len(title) <= 44
    return 3 <= len(title.split()) <= 17 and len(title) <= 100


def table_matrix(table):
    """Keep the exact written precision of values and the leading zeros of cultivar codes."""
    headers = table["headers"]
    rows = [[str(value) for value in row] for row in table["rows"]]
    require(2 <= len(headers) <= 6 and 1 <= len(rows) <= 8, "Use 2–6 columns and 1–8 field rows", Review)
    require(all(len(row) == len(headers) for row in rows), "Ragged field table", Review)
    require(len({canonical(s).casefold() for s in headers}) == len(headers), "Repeated column label", Review)
    require(all(canonical(v) and not re.search(r"[\r\n\t]|\{\{|\}\}", v)
                for row in [headers, *rows] for v in row), "Unfinished or multiline table cell", Review)
    return [headers, *rows]


def table_grounding(table, records):
    """Require one matching raw observation per displayed row, without mixing treatments."""
    headers, *rows = table_matrix(table)
    columns = table.get("columns", headers)
    require(len(columns) == len(headers) and len(set(columns)) == len(headers),
            "Map one distinct source column to each table heading", Review)
    refs = table.get("sources")
    if "source" in table:
        require(refs is None, "Choose one source or one source per table row", Review)
        refs = [table["source"]] * len(rows)
    require(refs is None or len(refs) == len(rows), "Provide one citation per table row", Review)
    result = []
    for i, row in enumerate(rows):
        choices = [refs[i]] if refs else list(records)
        matches = []
        for key in choices:
            require(key in records, "Table row cites a source outside the page", Review)
            record = records[key]
            if DIAGRAM.search(record["text"]):
                continue
            if "cells" in record:
                cells = {canonical(k).casefold(): canonical(v) for k, v in record["cells"].items()}
                if not all(cells.get(canonical(k).casefold()) == canonical(v) for k, v in zip(columns, row)):
                    continue
                # An explicitly labeled unit must be present in the original header or unit field.
                units = {v for k, v in cells.items() if k in {"unit", "units", "measurement_unit", "单位"}}
                if any(canonical(unit) not in units and canonical(unit) not in canonical(col)
                       for h, col in zip(headers, columns) for unit in re.findall(r"[\[(]([^\])]+)[)\]]", h)):
                    continue
            else:
                # Text and PDF sources must contain an intact row in the specified order.
                text = canonical(record["text"])
                separators = r"(?:\s*[|,;]\s*|\s+)"
                pattern = separators.join(re.escape(canonical(v)) for v in row)
                if not re.search(r"(?<![\w.+-])" + pattern + r"(?![\w.]|\.\d)", text):
                    continue
            matches.append(key)
        require(len(matches) == 1, f"Table row {i+1} needs one exact cited observation", Review)
        result.append({"field": f"table row {i+1}", "cells": row, "columns": columns, "sources": matches})
    return result


def table_rule(side, row, count):
    if (row == 0 and side == "T") or (row == count-1 and side == "B"):
        return 1.6
    return .85 if row == 0 and side == "B" else 0


def draw_table(slide, region, table):
    """Write a PowerPoint table with only a top, header and bottom rule."""
    office()
    matrix = table_matrix(table)
    rows, cols = len(matrix), len(matrix[0])
    x, y, width, height = region
    row_height = min(56., height/rows)
    # Proportional widths with a margin for each cell. Fail before insertion if the type cannot fit.
    lengths = [max(advance(row[j]) for row in matrix) for j in range(cols)]
    font = min(20, int((row_height-5)/1.28), int((width-cols*16)/sum(lengths)))
    require(font >= 12, "Split the table or shorten field headings to keep 12 pt text", Review)
    extra = (width-sum(lengths)*font)/cols
    widths = [int(Pt(length*font+extra)) for length in lengths]
    widths[-1] += int(Pt(width))-sum(widths)
    box = (x, y+(height-rows*row_height)/2, width, rows*row_height)
    frame = slide.shapes.add_table(rows, cols, *(Pt(v) for v in box))
    frame.name = "data/field-table"
    native = frame.table
    native._tbl.tblPr.clear()
    for j, size in enumerate(widths):
        native.columns[j].width = size
    for i, row in enumerate(matrix):
        for j, text in enumerate(row):
            cell = native.cell(i, j)
            cell.margin_left = cell.margin_right = Pt(6)
            cell.margin_top = cell.margin_bottom = Pt(2)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.text_frame.word_wrap = False
            para = cell.text_frame.paragraphs[0]
            para.alignment = PP_ALIGN.LEFT if j == 0 else PP_ALIGN.RIGHT
            para.space_before = para.space_after = Pt(0)
            run = para.add_run()
            run.text = text
            run.font.name, run.font.size, run.font.bold = "Aptos", Pt(font), i == 0
            run.font.color.rgb = RGBColor.from_string(LEAF if i == 0 else INK)
            props = cell._tc.get_or_add_tcPr()
            for side in ("L", "R", "T", "B", "TlToBr", "BlToTr"):
                line = OxmlElement("a:ln" + side)
                thickness = table_rule(side, i, rows)
                line.set("w", str(int(Pt(thickness))))
                if thickness:
                    fill = OxmlElement("a:solidFill")
                    ink = OxmlElement("a:srgbClr")
                    ink.set("val", INK)
                    fill.append(ink)
                    line.append(fill)
                else:
                    line.append(OxmlElement("a:noFill"))
                props.append(line)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string("FFFFFF")
    return frame


def inspect_table(shape, table):
    expected = table_matrix(table)
    native = shape.table
    require(len(native.rows) == len(expected) and len(native.columns) == len(expected[0]),
            "Native field table dimensions changed", Review)
    for i, row in enumerate(expected):
        for j, text in enumerate(row):
            cell = native.cell(i, j)
            require(cell.text == text and not cell.is_spanned and not cell.is_merge_origin,
                    f"Table cell {i+1}:{j+1} differs from its cited source", Review)
            props = cell._tc.find(A + "tcPr")
            for side in ("L", "R", "T", "B", "TlToBr", "BlToTr"):
                borders = props.findall(A + "ln" + side)
                width = table_rule(side, i, len(expected))
                require(len(borders) == 1 and borders[0].get("w") == str(int(Pt(width))) and
                        (solid_rgb(borders[0], "table rule") == INK if width else
                         borders[0].find(A + "noFill") is not None and borders[0].find(A + "solidFill") is None),
                        f"Native table rule changed at {i+1}:{j+1}", Review)
            runs = cell.text_frame.paragraphs[0].runs
            require(len(runs) == 1 and runs[0].font.size and runs[0].font.size.pt >= 12,
                    "Field table text is missing or too small", Review)
            size = runs[0].font.size.pt
            require(advance(text)*size + 12 <= native.columns[j].width.pt + .05 and
                    size*1.28 + 4 <= native.rows[i].height.pt + .05, "Table cell may clip its contents", Review)
    return {"editable": True, "headers": expected[0], "rows": expected[1:],
            "rules": ["top", "header", "bottom"]}


def relative_luminance(rgb):
    require(isinstance(rgb, str) and re.fullmatch("[0-9A-Fa-f]{6}", rgb),
            "Expected an explicit sRGB color", Review)
    values = [int(rgb[i:i+2], 16)/255 for i in (0, 2, 4)]
    linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in values]
    return sum(a*b for a, b in zip(linear, (.2126, .7152, .0722)))


def contrast_ratio(foreground, background):
    a, b = sorted(map(relative_luminance, (foreground, background)))
    return (b+.05)/(a+.05)


def solid_rgb(node, role):
    colors = node.findall(A + "solidFill/" + A + "srgbClr") if node is not None else []
    require(len(colors) == 1 and not len(colors[0]), "Unresolved color or transparency in " + role, Review)
    return colors[0].get("val")


def inspect_contrast(slide):
    """Measure authored runs against their saved backgrounds, including table and chart text."""
    plates, samples = [], []

    def assess(role, color, ground):
        ratio = contrast_ratio(color, ground)
        require(ratio >= 4.5, f"WCAG contrast below 4.5 for {role} ({ratio:.3f})", Review)
        samples.append({"object": role, "foreground": color, "background": ground, "ratio": round(ratio, 5)})

    def text_check(frame, role, ground):
        for para in frame.paragraphs:
            for run in para.runs:
                if run.text.strip():
                    assess(role, solid_rgb(run._r.find(A+"rPr"), role), ground)

    for shape in slide.shapes:
        name = shape.name
        if name.startswith("art/"):
            if re.fullmatch(r"art/(?:ground|panel\d+|band|step-band\d+)", name):
                plates.append((region_of(shape), solid_rgb(shape._element.spPr, name)))
        elif name.startswith("text/"):
            x, y, w, h = region_of(shape)
            fills = [color for (left, top, width, height), color in plates if
                     x >= left-.01 and y >= top-.01 and x+w <= left+width+.01 and y+h <= top+height+.01]
            own = shape._element.spPr
            if own.find(A + "noFill") is None:
                fills.append(solid_rgb(own, name))
            require(fills, "Unresolved background for " + name, Review)
            text_check(shape.text_frame, name, fills[-1])
        elif shape.has_table:
            for i, row in enumerate(shape.table.rows, 1):
                for j, cell in enumerate(row.cells, 1):
                    role = f"{name}/{i}/{j}"
                    text_check(cell.text_frame, role, solid_rgb(cell._tc.find(A+"tcPr"), role))
        elif shape.has_chart:
            c = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
            root = shape.chart._element
            chart_ground = solid_rgb(root.find(c+"spPr"), name)
            area = root.find(c+"chart/"+c+"plotArea")
            plot_ground = solid_rgb(area.find(c+"spPr"), name)
            for role in ("catAx", "valAx", "dLbls"):
                props = area.findall(".//"+c+role+"/"+c+"txPr/"+A+"p/"+A+"pPr/"+A+"defRPr")
                require(len(props) == 1, "Missing chart label format for " + role, Review)
                assess(name + "/" + role, solid_rgb(props[0], name), plot_ground if role == "dLbls" else chart_ground)
    require(samples, "No measurable presentation text", Review)
    return {"standard": "WCAG", "threshold": 4.5, "minimum_ratio": min(a["ratio"] for a in samples),
            "checks": samples}


def page_facts(page, index, number, case_id):
    sources = page["sources"]
    require(all(k in index["evidence"] for k in sources), f"Unknown citation on page {number}", Review)
    records = {k: index["evidence"][k] for k in sources}
    kind = page["kind"]
    audit = []
    prior = {item["source"]: item["credit"] for item in page.get("prior", [])}
    require(len(prior) == len(page.get("prior", [])) and prior.keys() <= records.keys(),
            "Duplicate or unrelated literature credit", Review)
    for key, record in records.items():
        original = canonical(record["text"])
        if PRIOR.search(original) or CITATION.search(original):
            require(key in prior, "Identify prior work cited by " + key, Review)
        if key in prior:
            credit = canonical(pdf_passage(prior[key]))
            authors = set(CITATION.findall(original))
            require(len(credit) >= 3 and re.search(r"[^\W\d_]", credit) and credit in original
                    and len(authors) <= 1 and all(author in credit for author in authors),
                    "Quote the credited study exactly from " + key, Review)
    if kind == "cover":
        require(not any(cover_exposes(t, case_id) for t in [page["title"], *page["bullets"], *prior.values()]),
                "A cover cannot display the case identifier", Review)
    else:
        require(is_claim(page["title"]), f"Use a short claim as the title of page {number}", Review)
    fields = {"title": page["title"]}
    fields.update((key, value) for key, value in page.get("notes", {}).items()
                  if key in ("explain", "guide", "transition"))
    for i, line in enumerate(page.get("bullets", [])):
        fields[f"line {i+1}"] = line
    if kind == "columns":
        require(sum(len(c["lines"]) for c in page["columns"]) <= 5, "Limit the comparison to five points")
        for i, column in enumerate(page["columns"]):
            fields[f"heading {i+1}"] = column["heading"]
            for j, line in enumerate(column["lines"]):
                fields[f"column {i+1}.{j+1}"] = line
    if kind == "schematic":
        for i, step in enumerate(page["steps"]):
            fields[f"step {i+1}"] = step
    if kind == "figure":
        art = page["figure"]
        require(art["id"] in index["figures"], "Unknown figure", Review)
        doc = index["figures"][art["id"]]
        if doc["file"].lower().endswith(".pdf"):
            require(doc["dpi"] >= 220 and any(r["file"] == doc["file"] and
                    r["locator"].split(",")[0] == doc["locator"].split(",")[0] for r in records.values()),
                    "Cite the PDF page containing the crop", Review)
        context = " ".join((doc["caption"], art["caption"], Path(doc["file"]).stem))
        if not doc["caption"]:
            context += " " + " ".join(r["text"] for r in records.values())
        if DIAGRAM.search(context):
            require(art["type"] == "schematic", "A schematic cannot be labeled empirical", Review)
        fields["caption"] = art["caption"]
    for name, value in fields.items():
        eligible = records
        if prior and ORIGINAL.search(value):
            eligible = {key: rec for key, rec in records.items() if key not in prior}
            require(eligible, "A prior result is presented as this study's own", Review)
        anchor_text(value, eligible, name, audit)
    if kind == "table":
        audit.extend(table_grounding(page["table"], records))
    if kind == "chart":
        plot = page["chart"]
        require(not DIAGRAM.search(page["title"]), "Schematic quantities cannot become measured bars", Review)
        for i, item in enumerate(plot["points"]):
            datum(item, plot["unit"], records, f"bar {i+1}", audit)
    if kind == "metrics":
        for i, item in enumerate(page["metrics"]):
            datum(item, item["unit"], records, f"metric {i+1}", audit)
    return {"citations": {k: {"file": r["file"], "locator": r["locator"]} for k, r in records.items()},
            "grounding": audit, "prior": prior}


def budget(case):
    if "duration_seconds" in case:
        return case["duration_seconds"]
    if "duration_minutes" in case:
        return round(60 * float(case["duration_minutes"]))
    return case.get("talk_seconds")


def discipline(plan, case, index):
    pages = plan["pages"]
    require(len(pages) >= 2 and pages[0]["kind"] == "cover" and
            all(p["kind"] != "cover" for p in pages[1:]), "Use an opening cover and at least one claim", Review)
    require(sum(p["seconds"] for p in pages) == plan["duration"], "Speaker times must sum to duration", Review)
    require(budget(case) in (None, plan["duration"]), "Talk duration differs from the brief", Review)
    count = case.get("slide_count", case.get("page_count"))
    require(count in (None, len(pages)) and case.get("min_slides", 2) <= len(pages) <= case.get("max_slides", 150),
            "Slide count differs from the brief", Review)
    fixed = case.get("template", case.get("template_pptx"))
    require(fixed is None or fixed == plan["template"], "Use the assigned template", Review)
    require(plan["template"] is None or plan["template"] in index["templates"], "Template unavailable", Review)
    return [page_facts(p, index, i, case["case_id"]) for i, p in enumerate(pages, 1)]


def layouts_of(deck):
    return [layout for master in deck.slide_masters for layout in master.slide_layouts]


def region_of(shape):
    values = (shape.left, shape.top, shape.width, shape.height)
    if any(v is None for v in values):
        return None
    return [round(x / EMU, 3) for x in values]


def profile_template(file):
    office()
    deck = Presentation(io.BytesIO(file.read_bytes()))
    entries = []
    for i, layout in enumerate(layouts_of(deck), 1):
        fields = [{"index": p.placeholder_format.idx, "role": str(p.placeholder_format.type),
                   "region": region_of(p)} for p in layout.placeholders]
        entries.append({"number": i, "name": layout.name, "part": str(layout.part.partname), "slots": fields})
    require(entries, "No usable template layouts")
    return {"canvas": [deck.slide_width / EMU, deck.slide_height / EMU], "layouts": entries,
            "suggestion": min(entries, key=lambda x: (len(x["slots"]), x["number"]))["number"]}


def inventory(raw, work, files):
    data = extract_sources(raw, work, files)
    data["files"] = files
    data["brief"] = delivery.read_text(local(raw, "task.md"))
    data["templates"] = {}
    for name in files:
        if name.lower().endswith(".pptx") and not Path(name).name.startswith("~$"):
            try:
                data["templates"][name] = profile_template(local(raw, name))
            except Exception as exc:
                data["warnings"].append(f"{name}: cannot profile template ({type(exc).__name__})")
    return data


def suggest(case, data, requested):
    decks = sorted(path for path in requested if path.casefold().endswith(".pptx"))
    templates = data["templates"]
    fixed = case.get("template", case.get("template_pptx"))
    template = fixed if fixed in templates else next(iter(templates)) if len(templates) == 1 else None
    seconds = budget(case)
    language = "zh" if case.get("language") == "zh" else "en"
    plan = {"deck": decks[0] if len(decks) == 1 else "talk.pptx", "template": template,
            "duration": seconds if type(seconds) is int and 10 <= seconds <= 36000 else 120,
            "language": language, "pages": [], "responses": {}}
    if template:
        plan["layout"] = templates[template]["suggestion"]
    # A short extractive opening is useful only when the manuscript supports it.
    candidates = []
    for key, record in data["evidence"].items():
        if "cells" in record or PRIOR.search(record["text"]) or CITATION.search(record["text"]):
            continue
        for sentence in re.split(r"(?<=[.。！!])\s+|(?<=。)", record["text"]):
            title = re.sub(r"\s+", " ", sentence).strip().rstrip(".。")
            if 5 <= len(title) <= 96 and not HEADING.fullmatch(title) and not cover_exposes(title, case["case_id"]):
                candidates.append((key, title))
    if len(candidates) < 2:
        return plan
    key, title = candidates[0]
    findings = [(k, t) for k, t in candidates[1:] if is_claim(t) and t != title]
    if not findings:
        return plan
    fk, claim = findings[0]
    evidence = next(((k, t) for k, t in findings[1:] if t != claim), None)
    if evidence is None:
        return plan
    ek, detail = evidence
    lead = min(60, max(5, plan["duration"] // 4))
    talk = min(900, plan["duration"] - lead)
    if talk + lead != plan["duration"]:
        return plan
    if language == "zh":
        intro = ["论文汇报", "介绍研究对象和报告范围。", "说明论文所关注的问题。", "接下来核对主要发现。"]
        notes = ["说明观察到的结果及其条件。", "结合原文理解证据。", "讨论结论的适用范围。"]
    else:
        intro = ["Research briefing", "Introduce the study and its scope.", "Identify the research question.",
                 "Turn to the main observation."]
        notes = ["Describe the observation in context.", "Read the supporting passage alongside the finding.",
                 "Discuss the limits of this evidence."]
    plan["pages"] = [
        {"kind": "cover", "title": title, "seconds": lead, "sources": [key], "bullets": [intro[0]],
         "notes": dict(zip(("explain", "guide", "transition"), intro[1:]))},
        {"kind": "claim", "title": claim, "seconds": talk, "sources": list(dict.fromkeys((fk, ek))),
         "bullets": [detail], "notes": dict(zip(("explain", "guide", "transition"), notes))}
    ]
    return plan


def start_deck(raw, plan):
    office()
    if plan["template"]:
        deck = Presentation(io.BytesIO(local(raw, plan["template"]).read_bytes()))
    else:
        deck = Presentation()
        deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    layouts = layouts_of(deck)
    default = min(range(len(layouts)), key=lambda i: len(layouts[i].placeholders))
    slot = plan.get("layout", default + 1) - 1
    require(0 <= slot < len(layouts), "Unknown layout number")
    for ref in list(deck.slides._sldIdLst):
        deck.part.drop_rel(ref.rId)
        ref.getparent().remove(ref)
    return deck, layouts[slot]


def speaker(page, facts, index, chinese):
    keys = ("explain", "guide", "transition")
    labels = ("讲解", "看图指引", "衔接", "时间", "来源") if chinese else (
        "Explanation", "Reading guide", "Transition", "Time", "Evidence")
    notes = dict(page["notes"])
    if notes["explain"].strip() in (page["title"], *page.get("bullets", [])):
        # A pasted heading is not a speaking cue. Keep the author’s guide and transition.
        notes["explain"] = ("说明本页结论的适用范围，并指出原文证据的位置。" if chinese else
                            "Explain what this evidence supports and where the study limits the claim.")
    lines = [f"{labels[i]} — {notes[k]}" for i, k in enumerate(keys)]
    lines.append(f"{labels[3]} — {page['seconds']} s")
    for key, source in facts["citations"].items():
        credit = facts["prior"].get(key)
        suffix = " · " + credit if credit else ""
        lines.append(f"{labels[4]} {key} — {source['file']} · {source['locator']}{suffix}")
    if page["kind"] == "figure":
        photo = index["figures"][page["figure"]["id"]]
        lines.append(f"{labels[4]} — {photo['file']} · {photo['locator']}")
    return "\n".join(lines)


def advance(s):
    # Estimate character advances in ems, allowing extra room for font substitution.
    return sum(1.03 if unicodedata.east_asian_width(c) in ("W", "F") else
               .31 if c in " ilI.,'’!|:;()" else .91 if c in "mMW@%" else
               .68 if c.isupper() else .60 for c in s)


def wrap(text, width, size):
    parts = re.findall(r"[\u3000-\u9fff\uff00-\uffef]|[^\s\u3000-\u9fff\uff00-\uffef]+|\s+", text)
    lines, line = [], ""
    for part in parts:
        if line and not part.isspace() and advance(line + part) * size > width:
            lines.append(line.rstrip())
            line = ""
        if line or not part.isspace():
            line += part
    if line.strip():
        lines.append(line.strip())
    return lines


def fit_text(content, w, h, target, minimum):
    # Probe the line layout in memory. Do not resize a committed object or fall
    # through to a microscopic font when a narrow template cannot fit the title.
    floor = max(10, math.ceil(minimum))
    for size in range(round(target), floor-1, -1):
        lines = wrap(content, w * .986, size)
        if lines and len(lines) * size * 1.26 <= h and max(map(advance, lines)) * size <= w * .995:
            return size, lines
    raise Review(f"Text exceeds the frame at {floor} pt. Shorten " + content[:72])


def place_text(slide, role, value, rect, target, color=INK, bold=False, align="left", minimum=14):
    x, y, w, h = rect
    size, lines = fit_text(value, w, h, target, minimum)
    shape = slide.shapes.add_textbox(*(Pt(v) for v in rect))
    shape.name = "text/" + role
    frame = shape.text_frame
    frame.word_wrap, frame.auto_size = False, MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_top = frame.margin_right = frame.margin_bottom = 0
    for i, line in enumerate(lines):
        para = frame.add_paragraph() if i else frame.paragraphs[0]
        para.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
        para.space_before = para.space_after = Pt(0)
        para.line_spacing = Pt(size * 1.22)
        run = para.add_run()
        run.text = line
        run.font.name, run.font.size, run.font.bold = "Aptos", Pt(size), bold
        run.font.color.rgb = RGBColor.from_string(color)
        east = OxmlElement("a:ea")
        east.set("typeface", "Microsoft YaHei")
        run._r.get_or_add_rPr().append(east)
    return shape


def block(slide, role, rect, color, form=None):
    shape = slide.shapes.add_shape(form or MSO_SHAPE.RECTANGLE, *(Pt(v) for v in rect))
    shape.name = "art/" + role
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor.from_string(color)
    shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def distribute(slide, content, rect, tag, font, color=INK):
    x, y, w, h = rect
    row = h / len(content)
    for n, line in enumerate(content):
        block(slide, f"{tag}-mark{n}", (x, y + row*(n+.5)-4, 8, 8), LEAF, MSO_SHAPE.OVAL)
        place_text(slide, f"{tag}-{n}", line, (x+23, y+n*row+2, w-23, row-4), font, color)


def accent_motif(slide, x, y, scale):
    # A small ear of grain is drawn with editable shapes, without empirical marks.
    block(slide, "stem", (x, y, 2.5*scale, 185*scale), "8DD6BC")
    for row in range(6):
        for side in (-1, 1):
            dx = -30 if side == -1 else 5
            leaf = block(slide, f"grain{row}-{side}", (x+dx*scale, y+(row*23-6)*scale, 27*scale, 14*scale),
                         "D5E99E" if row < 2 else "8DD6BC", MSO_SHAPE.OVAL)
            leaf.rotation = 36 if side < 0 else 324


def compose(slide, page, facts, index, work, i, total, size, zh, framed):
    w, h = size
    scale = min(w / 720, h / 540, 1.5)
    require(.72 <= scale and 1.1 <= w / h <= 2.5, "Select a landscape presentation canvas", Review)
    edge = .065 * w
    width = w - 2*edge
    kind = page["kind"]
    cover = kind == "cover"
    inset = .028*h if framed else 0
    block(slide, "ground", (inset, inset, w-2*inset, h-2*inset), INK if cover else "FFFFFF")
    credit = " · ".join(dict.fromkeys(facts["prior"].values()))
    if cover:
        block(slide, "rule", (edge, .152*h, width*.125, 4*scale), "8DD6BC")
        place_text(slide, "title", page["title"], (edge, .21*h, width*.80, .37*h),
                   45*scale, "FFFFFF", True, minimum=round(25*scale))
        for n, line in enumerate(page["bullets"]):
            place_text(slide, f"subtitle-{n}", line, (edge, (.615+.097*n)*h, width*.82, .09*h),
                       22*scale, "C4E7DD", minimum=round(13*scale))
        accent_motif(slide, edge+width*.92, h*.32, scale)
        if credit:
            place_text(slide, "literature", ("前人研究 · " if zh else "Prior work · ") + credit,
                       (edge, .85*h, width, .09*h), 14*scale, "FFFFFF", minimum=10)
    else:
        badge = {"claim": ("主要发现", "FINDING"), "columns": ("比较", "COMPARISON"),
                 "table": ("试验数据", "FIELD RECORDS"),
                 "metrics": ("定量结果", "KEY MEASUREMENTS"), "chart": ("实测数据", "OBSERVED DATA"),
                 "figure": ("原文图件", "SOURCE FIGURE"), "schematic": ("示意图", "PROCESS")}[kind][0 if zh else 1]
        if kind == "schematic" or kind == "figure" and page["figure"]["type"] == "schematic":
            badge = "[Schematic]  " + badge
        place_text(slide, "section", badge, (edge, .055*h, width*.75, .046*h), 14*scale, LEAF, True, minimum=10)
        place_text(slide, "folio", f"{i:02d}  /  {total:02d}", (edge+width*.81, .055*h, width*.19, .046*h),
                   13*scale, MUTED, align="right", minimum=10)
        place_text(slide, "title", page["title"], (edge, .11*h, width, .158*h),
                   33*scale, INK, True, minimum=round(20*scale))
        block(slide, "rule", (edge, .285*h, width, 1.4*scale), "C9DBD8")
        top, length = .319*h, .504*h
        detail = page.get("bullets", [])
        if kind == "claim":
            distribute(slide, detail, (edge, top, width, length), "finding", 29*scale)
        elif kind == "columns":
            gap = .04*width
            col = (width-gap)/2
            for n, field in enumerate(page["columns"]):
                left = edge+n*(col+gap)
                block(slide, f"panel{n}", (left, top, col, length), SAND if n == 0 else "F8F3EA")
                place_text(slide, f"head{n}", field["heading"], (left+.04*col, top+.02*length, .92*col, .246*length),
                           22*scale, LEAF if not n else RUST, True)
                distribute(slide, field["lines"], (left+.04*col, top+.28*length, col*.92, .67*length),
                           f"arm{n}", 18*scale)
        else:
            available = length - (.105*h if detail else 0)
            if detail:
                place_text(slide, "takeaway", detail[0], (edge, top+length-.092*h, width, .092*h),
                           19*scale, INK, True, minimum=13)
            if kind == "metrics":
                group = page["metrics"]
                block(slide, "band", (edge, top, width, available), SAND)
                stride = width / len(group)
                for n, item in enumerate(group):
                    left = edge+stride*n
                    if n:
                        block(slide, f"divider{n}", (left, top+.14*available, 1.4, .72*available), "C5DCD2")
                    for what, y, depth, points, ink in (("label", .06, .25, 18, MUTED),
                                                        ("value", .32, .36, 38, LEAF),
                                                        ("unit", .70, .22, 16, MUTED)):
                        place_text(slide, f"{what}{n}", item[what],
                                   (left+stride*.04, top+y*available, stride*.92, depth*available),
                                   points*scale, ink, what == "value", "center", 12)
            if kind == "table":
                draw_table(slide, (edge, top, width, available), page["table"])
            if kind == "chart":
                plot = page["chart"]
                place_text(slide, "unit", plot["unit"], (edge, top, width, .045*h),
                           15*scale, MUTED, True, minimum=10)
                area = (edge, top+.047*h, width, available-.047*h)
                if plot["type"] == "column":
                    require(max(advance(p["label"]) for p in plot["points"]) * 10 <
                            (width-48) / len(plot["points"]), "Use shorter labels or a horizontal bar chart", Review)
                shape = draw_chart(slide, area, plot)
                shape.name = "data/bars"
            if kind == "figure":
                art = page["figure"]
                info = index["figures"][art["id"]]
                data = local(work, info["path"]).read_bytes()
                require(digest(data) == info["sha256"], "The chosen crop changed", Review)
                dw, dh = info["width"], info["height"]
                factor = min(width/dw, (available-.10*h)/dh)
                pw, ph = dw*factor, dh*factor
                region = (edge+(width-pw)/2, top+(available-.10*h-ph)/2, pw, ph)
                pic = slide.shapes.add_picture(io.BytesIO(data), *(Pt(u) for u in region))
                pic.name = "data/plate"
                place_text(slide, "caption", art["caption"], (edge, top+available-.097*h, width, .094*h),
                           16*scale, MUTED, align="center", minimum=11)
            if kind == "schematic":
                steps = page["steps"]
                gap = width*.044
                cell = (width-gap*(len(steps)-1)) / len(steps)
                for n, line in enumerate(steps):
                    left = edge + (cell+gap)*n
                    block(slide, f"step-band{n}", (left, top+.14*available, cell, .72*available), SAND)
                    place_text(slide, f"step{n}", line, (left+cell*.045, top+.17*available, cell*.91, .66*available),
                               20*scale, LEAF, True, "center", 12)
                    if n:
                        block(slide, f"arrow{n}", (left-gap*.8, top+available*.46, gap*.6, .08*available),
                              LEAF, MSO_SHAPE.CHEVRON)
        footer = ("前人研究 · " if zh else "Prior work · ") + credit if credit else (
            ("证据 · " if zh else "Evidence · ") + ", ".join(page["sources"]))
        place_text(slide, "source", footer, (edge, .857*h, width, .081*h), 13*scale, MUTED, minimum=10)
    frame = slide.notes_slide.notes_text_frame
    require(frame is not None, "The selected template has no speaker-notes body", Review)
    frame.text = speaker(page, facts, index, zh)


def template_members(raw, plan):
    if not plan["template"]:
        return {}
    with zipfile.ZipFile(local(raw, plan["template"])) as package:
        roots = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/notesMasters/")
        locked = {name: package.read(name) for name in package.namelist() if name.startswith(roots)}
        for name in list(locked):
            if name.endswith(".rels"):
                folder = posixpath.dirname(posixpath.dirname(name))
                for edge in ET.fromstring(locked[name]):
                    if edge.get("TargetMode") != "External":
                        ref = posixpath.normpath(posixpath.join(folder, edge.get("Target"))).lstrip("/")
                        locked[ref] = package.read(ref)
        return locked


def fixed_text(root):
    for body in root.iter(A + "bodyPr"):
        for item in list(body):
            if item.tag in {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}:
                item.tag = A + "noAutofit"
                item.attrib.clear()
                for child in list(item):
                    item.remove(child)


def compile_talk(raw, work, plan, index, facts):
    deck, layout = start_deck(raw, plan)
    canvas = deck.slide_width / EMU, deck.slide_height / EMU
    specs = []
    for i, (page, proof) in enumerate(zip(plan["pages"], facts), 1):
        slide = deck.slides.add_slide(layout)
        for item in list(slide.shapes):
            item._element.getparent().remove(item._element)
        compose(slide, page, proof, index, work, i, len(facts), canvas, plan.get("language") == "zh",
                bool(plan["template"]))
        fixed_text(slide._element)
        specs.append({"part": str(layout.part.partname), "geometry": geometry(slide),
                      "notes": slide.notes_slide.notes_text_frame.text})
    stream = io.BytesIO()
    deck.save(stream)
    # ZIP metadata is fixed independently of the time of the talk.
    target = io.BytesIO()
    locked = template_members(raw, plan)
    with zipfile.ZipFile(stream) as before, zipfile.ZipFile(target, "w") as after:
        for name in sorted(set(before.namelist()) | locked.keys()):
            data = locked[name] if name in locked else before.read(name)
            after.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    return target.getvalue(), specs, list(canvas)


def geometry(slide):
    boxes = []
    for s in slide.shapes:
        bounds = region_of(s)
        require(bounds is not None and s.name.startswith(("data/", "text/", "art/")),
                "Unknown or unpositioned slide object", Review)
        entry = {"name": s.name, "bounds_pt": bounds}
        if s.name.startswith("text/"):
            require(s.has_text_frame and s.text.strip(), "Empty text object", Review)
            sizes = []
            for paragraph in s.text_frame.paragraphs:
                require(len(paragraph.runs) == 1 and paragraph.runs[0].font.size, "Missing run size", Review)
                pt = paragraph.runs[0].font.size.pt
                require(advance(paragraph.text)*pt <= bounds[2]+.05, "Estimated horizontal text overflow", Review)
                sizes.append(pt)
            require(sum(sizes)*1.22 <= bounds[3]+.05, "Estimated vertical text overflow", Review)
            entry.update(text=s.text, point_sizes=sizes)
        elif s.has_text_frame:
            require(not s.text.strip(), "Unexpected text in artwork", Review)
        boxes.append(entry)
    return boxes


def clear_rectangles(boxes, canvas):
    used = []
    for entry in boxes:
        x, y, w, h = entry["bounds_pt"]
        require(min(x, y) >= -.01 and min(w, h) > 0 and x+w <= canvas[0]+.01 and y+h <= canvas[1]+.01,
                "Outside the slide boundary: " + entry["name"], Review)
        if entry["name"].startswith("art/"):
            continue
        for name, (a, b, c, d) in used:
            overlap = min(x+w, a+c)-max(x, a) > .05 and min(y+h, b+d)-max(y, b) > .05
            require(not overlap, f"Overlap between {name} and {entry['name']}", Review)
        used.append((entry["name"], entry["bounds_pt"]))


def inspect_deck(blob, plan, index, facts, specs, canvas, case_id):
    office()
    deck = Presentation(io.BytesIO(blob))
    require([deck.slide_width/EMU, deck.slide_height/EMU] == canvas, "Presentation dimensions changed", Review)
    require(len(deck.slides) == len(plan["pages"]) == len(specs), "Slide count mismatch", Review)
    audits = []
    for i, (slide, page, expected, fact) in enumerate(zip(deck.slides, plan["pages"], specs, facts), 1):
        require(not any(n.tag in {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}
                        for n in slide._element.iter()), "Automatic resizing found on slide " + str(i), Review)
        boxes = geometry(slide)
        clear_rectangles(boxes, canvas)
        require(str(slide.slide_layout.part.partname) == expected["part"], "Layout mismatch", Review)
        require(boxes == expected["geometry"], f"Page {i} text or geometry differs from the plan", Review)
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        require(notes is not None and notes.text ==
                speaker(page, fact, index, plan.get("language") == "zh") == expected["notes"],
                f"Page {i} speaker evidence or time changed", Review)
        if i == 1:
            visible = " ".join(b.get("text", "") for b in boxes)
            require(not cover_exposes(visible, case_id), "Identifier found on cover", Review)
        proof = dict(fact, page=i, layout=expected["part"], seconds=page["seconds"], kind=page["kind"],
                     wireframe=boxes, notes_sha256=digest(expected["notes"].encode("utf-8")))
        proof["contrast"] = inspect_contrast(slide)
        tables = [s for s in slide.shapes if s.has_table]
        require(len(tables) == int(page["kind"] == "table"), "Wrong native table count", Review)
        if tables:
            proof["table"] = inspect_table(tables[0], page["table"])
        charts = [s for s in slide.shapes if s.has_chart]
        images = [s for s in slide.shapes if s.name == "data/plate"]
        require(len(charts) == int(page["kind"] == "chart") and len(images) == int(page["kind"] == "figure"),
                "Wrong visual count", Review)
        if charts:
            proof["chart"] = inspect_chart(charts[0], page["chart"])
        if images:
            pic = images[0]
            item = index["figures"][page["figure"]["id"]]
            require(digest(pic.image.blob) == item["sha256"], "Figure pixels changed", Review)
            require(abs(pic.width/pic.height / (item["width"]/item["height"]) - 1) < .002,
                    "Figure aspect ratio changed", Review)
            proof["figure"] = dict(item, representation=page["figure"]["type"])
        audits.append(proof)
    return {"method": "wireframe", "minimum_contrast": min(p["contrast"]["minimum_ratio"] for p in audits),
            "canvas_pt": canvas, "pages": audits, "duration": plan["duration"],
            "pptx_sha256": digest(blob), "source_sha256": index["files"], "warnings": index["warnings"]}


def wireframes(audit):
    w, h = audit["canvas_pt"]
    gap = 30
    rows = len(audit["pages"])
    marks = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {(h+gap)*rows}">']
    for i, page in enumerate(audit["pages"]):
        marks.extend([f'<g transform="translate(0 {i*(h+gap)})">',
                      f'<rect width="{w}" height="{h}" fill="white" stroke="#193746"/>'])
        for block in page["wireframe"]:
            name = block["name"]
            if name.startswith("art/"):
                continue
            x, y, dw, dh = block["bounds_pt"]
            color = "#087566" if name.startswith("text/") else "#AD4A2E"
            marks.append(f'<rect x="{x}" y="{y}" width="{dw}" height="{dh}" stroke="{color}" fill="#EFF5F2"/>')
            marks.append(f'<text x="{x+3}" y="{y+12}" font-size="11" fill="{color}">{escape(name)}</text>')
        marks.append("</g>")
    return ("\n".join(marks + ["</svg>", ""])).encode("utf-8")


def execute(args):
    raw, work, out = [p.resolve() for p in (args.source, args.scratch, args.publish)]
    for a, b in ((raw, work), (raw, out), (work, out)):
        require(delivery.disjoint(a, b), "Use three disjoint roots")
    case = read(local(raw, "case.json"))
    keys, files = demands(case)
    receipt = local(out, "result.json")
    fixed = {"case_id": case["case_id"], "status": "partial", "issues": [], "deck": None,
             "page_count": None, "duration_seconds": None, "audit": None,
             "speaker_notes": None, "evidence_map": None, "reproduce": None}
    result = dict.fromkeys(keys)
    result.update(fixed)
    verify = args.action == "verify"
    release = delivery.Receipt(receipt, result, files, save, case.get("output_contract"))
    if not verify:
        release.save()
    try:
        for name in files:
            local(out, name)
        current = snapshot(raw)
        release.sources = current
        materials = local(work, "paper_index.json")
        settings = local(work, "deck_spec.json")
        if args.action == "init":
            index = inventory(raw, work, current)
            save(materials, index)
            draft = suggest(case, index, files)
            validate(draft)
            save(settings, draft)
            result["warnings"] = list(index["warnings"])
            release.save()
            return 0
        plan = read(settings)
        original_settings = packed(plan)
        index = read(materials)
        require(index["files"] == current, "Input changed since extraction", Review)
        complete_plan(plan, case, index, files)
        require(plan["responses"].keys() <= keys - fixed.keys(), "Use responses only for extra contract fields")
        delivery.protect(plan["responses"])
        result.update(plan["responses"])
        destination = local(out, plan["deck"])
        audit_path = local(out, "slide_audit.json")
        svg = local(out if "wireframes.svg" in files else work, "wireframes.svg")
        stamp = local(work, "publication.json")
        # Fresh extraction prevents manual edits to the evidence index from authorizing new numbers.
        with crop_workspace() as temp:
            fresh = inventory(raw, Path(temp).resolve(), current)
            require(packed(fresh) == packed(index), "Evidence index differs from the raw sources", Review)
        facts = discipline(plan, case, index)
        generated, specs, canvas = compile_talk(raw, work, plan, index, facts)
        blob = destination.read_bytes() if verify else generated
        locked = template_members(raw, plan)
        with zipfile.ZipFile(io.BytesIO(blob)) as package:
            require(all(package.read(name) == data for name, data in locked.items()),
                    "Template master, layout, linked artwork or theme changed", Review)
        audit = inspect_deck(blob, plan, index, facts, specs, canvas, case["case_id"])
        audit["protected_sha256"] = {name: digest(data) for name, data in locked.items()}
        result.update(visual_review(work, destination, blob, len(facts), None, verify, Review, local, save))
        result["warnings"] = list(dict.fromkeys(index["warnings"] + result.get("warnings", [])))
        ink = wireframes(audit)
        loader = importlib.util.spec_from_file_location("talk_evidence", Path(__file__).with_name("talk_evidence.py"))
        briefing = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(briefing)
        products = briefing.products(case["case_id"], plan, index, audit, specs)
        seal = {"plan": digest(packed(plan)), "deck": digest(blob), "index": digest(packed(index)),
                "supporting_files": {name: digest(data) for name, data in products.items()}}
        result.update(deck=plan["deck"], page_count=len(facts), duration_seconds=plan["duration"],
                      audit=audit_path.name, speaker_notes="speaker_notes.md",
                      evidence_map="evidence_map.json", reproduce="reproduce.py")
        for key in sorted(keys):
            if key not in release.optional and result[key] is None:
                result["issues"].append("Unanswered result field " + key)
        available = {plan["deck"], "result.json", "slide_audit.json", "wireframes.svg"}
        available.update(products)
        available.update(result.get("preview_sha256", {}))
        for missing in sorted(files - available):
            result["issues"].append("Unfulfilled deliverable " + missing)
        release.expected.update((plan["deck"], audit_path.name))
        release.expected.update(products)
        if verify:
            require(read(stamp) == seal, "Plan, source inventory or deck bytes changed", Review)
            require(audit_path.read_bytes() == packed(audit), "Audit file differs from the saved deck", Review)
            require(svg.read_bytes() == ink, "Wireframe preview changed", Review)
            for name, expected in products.items():
                path = local(out, name)
                require(path.is_file() and path.read_bytes() == expected,
                        "Missing or changed briefing evidence: " + name, Review)
            release.refresh()
            before = delivery.original(read(receipt))
            require(before.get("status") in {"partial", "completed"}, "Invalid prior status", Review)
            before["status"] = "partial"
            require(packed(before) == packed(result), "Result fields changed", Review)
            if not result["issues"]:
                result["status"] = "completed"
        else:
            save(destination, blob)
            require(destination.read_bytes() == blob, "Saved deck changed", Review)
            save(audit_path, audit)
            save(svg, ink)
            for name, content in products.items():
                path = local(out, name)
                save(path, content)
                require(path.read_bytes() == content, "Failed to read back " + name, Review)
            save(stamp, seal)
        require(snapshot(raw) == current and packed(read(settings)) == original_settings,
                "Inputs or settings changed during the run", Review)
        absent_on_disk = release.save(final=True)
        return absent_on_disk or int(bool(result["issues"]))
    except Exception as exc:
        result["issues"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Prepare an evidence-linked PowerPoint talk from a research paper.")
    steps = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("init", "Index manuscripts, data, images and template layouts"),
                            ("build", "Create an editable talk from the reviewed plan"),
                            ("verify", "Reopen the talk and recheck the raw evidence and timing")):
        cmd = steps.add_parser(name, help=help_text, description=help_text)
        cmd.add_argument("--source", "--input", type=Path, default=Path("/input"))
        cmd.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        cmd.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return execute(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if isinstance(exc, Review) or args.action == "verify" else 2


def main():
    return delivery.dispatch("panicle_talk", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
