"""Read-only research inventory and native, in-memory sources for the migration pipeline."""

import contextlib
import hashlib
import io
import math
import re
import statistics
import sys
from pathlib import Path

_RASTER = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif")
_HEADING = re.compile(
    r"^(?:#{1,6}\s+|(?:\d+\.)*\d+[.、]?\s+(?=[A-Za-z\u3400-\u9fff])|第[一二三四五六七八九十\d]+[章节])"
)
_TEX = re.compile(r"\\(title|(?:sub){0,2}section|chapter|caption)\*?(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{[^{}]*\})*)\}")
_CAPTION = re.compile(r"^(?:[>*_#\s]*)(?:fig(?:ure)?s?\.?|tables?|图|表)\s*(?:S?\d|[IVX]+\b|[一二三四五六七八九十])", re.I)
_QUANTITY = re.compile(
    r"[+\-−]?(?:\d+(?:[.,]\d+)?|\.\d+)(?:[Ee][+\-−]?\d+)?\s*\\?"
    r"(?:[%‰％℃]|°\s*[CF]|(?:[numkµμMG]?g|[numkµμ]?m(?:[²³23])?|[mµμ]?l|ha|h|s|min|days?|"
    r"kg|t|[nµμm]?mol|[kMG]?Pa|[kMG]?Hz|[kM]?W|[kM]?J|[mµμ]?V|ppm|ppb|SPAD)(?![a-zA-Z])|"
    r"千克|公斤|吨|克|毫米|厘米|米|公顷|亩|天|小时|倍|株)", re.I
)


def _pdf():
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    return fitz


def _scan_page(entry, number, text, titles=(), tex=False):
    """Keep source page coordinates for every extracted clue. No macro expansion or OCR."""
    def add(kind, value):
        value = " ".join(value.split())
        if value:
            item = {"page": number, "text": value}
            if not entry[kind] or entry[kind][-1] != item:
                entry[kind].append(item)

    for title in titles:
        add("headings", title)
    if tex:
        text = re.sub(r"(?m)(?<!\\)%.*$", "", text)
        for tag, value in _TEX.findall(text):
            add("captions" if tag == "caption" else "headings", value)
    first = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if _CAPTION.match(line):
            add("captions", line)
        elif _HEADING.match(line):
            add("headings", line.lstrip("# "))
        elif not first and len(line) < 140 and not line.startswith("\\"):
            first = line
        # A long paragraph can contain several measurements far apart.
        end = 0
        for match in _QUANTITY.finditer(line):
            if match.end() > end:
                end = min(len(line), match.end() + 100)
                add("metrics", line[max(0, match.start()-65):end])
    if first and number == 1 and not entry["headings"]:
        add("headings", first)


def _scan_pdf(path, entry):
    fitz = _pdf()
    with fitz.open(stream=path.read_bytes(), filetype="pdf") as doc:
        entry["pages"] = len(doc)
        if doc.needs_pass:
            raise ValueError("encrypted PDF")
        outline = {}
        for _, title, page in doc.get_toc():
            if 1 <= page <= len(doc):
                outline.setdefault(page, []).append(title)
        flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
        for number, page in enumerate(doc, 1):
            rows = []
            for block in page.get_text("dict", flags=flags, sort=True)["blocks"]:
                for line in block.get("lines", []):
                    spans = [s for s in line["spans"] if s["text"].strip()]
                    if spans:
                        rows.append(("".join(s["text"] for s in line["spans"]).strip(),
                                     max(s["size"] for s in spans)))
            median = statistics.median(size for _, size in rows) if rows else 0
            titles = outline.get(number, []) or [
                line for line, size in rows if size > median*1.15 and len(line) < 140 and not _CAPTION.match(line)]
            _scan_page(entry, number, "\n".join(line for line, _ in rows), titles)
        if not any(entry[key] for key in ("headings", "metrics", "captions")):
            entry["warning"] = "No text clues detected. Scanned figures need manual review."


def inspect_documents(raw, files, lines, local, read_text):
    """Index files by the same safe relative names and digests as the delivery snapshot."""
    sources = {}
    for name, digest in sorted(files.items()):
        suffix = Path(name).suffix.lower()
        if suffix not in (".pdf", ".md", ".txt", ".tex"):
            continue
        path = local(raw, name)
        entry = sources[name] = {"sha256": digest, "pages": 0, "headings": [], "captions": [], "metrics": []}
        try:
            if suffix == ".pdf":
                _scan_pdf(path, entry)
            else:
                text = read_text(path)
                pages = re.split(r"\f|\\(?:newpage|clearpage)\b" if suffix == ".tex" else r"\f", text)
                entry["pages"] = len(pages)
                for number, page in enumerate(pages, 1):
                    _scan_page(entry, number, page, tex=suffix == ".tex")
        except (ImportError, ValueError, OSError, RuntimeError) as exc:
            entry["warning"] = f"Could not read all text ({type(exc).__name__}). Review the original."
        lines.extend(["", f"## {name} — {entry['pages']} page(s)", ""])
        for key, label in (("headings", "Heading"), ("captions", "Caption"), ("metrics", "Measurement")):
            lines.extend(f"- {label} · p. {item['page']} — {item['text']}" for item in entry[key])
        if entry.get("warning"):
            lines.append("- " + entry["warning"])
    return sources


def _file(raw, value, engine):
    name = value if isinstance(value, str) else next(
        (value[k] for k in ("file", "source", "path") if k in value), None)
    if raw is None or not isinstance(name, str):
        raise ValueError("A figure or provenance reference needs a file under /input")
    name = name.removeprefix("/input/")
    path = engine["local"](raw, name)
    if not path.is_file():
        raise ValueError("Missing research source " + name)
    return name, path


def _provenance(raw, value, engine):
    for ref in value if isinstance(value, list) else [value]:
        name, path = _file(raw, ref, engine)
        if isinstance(ref, dict) and "page" in ref:
            number = ref["page"]
            if type(number) is not int or number < 1:
                raise ValueError("Page references start at 1")
            if path.suffix.lower() == ".pdf":
                with _pdf().open(stream=path.read_bytes(), filetype="pdf") as doc:
                    if number > len(doc):
                        raise ValueError("Page reference out of range in " + name)


def _crop_pdf(data, request):
    fitz = _pdf()
    number, box = request.get("page"), request.get("box")
    if type(number) is not int or number < 1 or not isinstance(box, list) or len(box) != 4 or not all(
            type(v) in (float, int) and math.isfinite(v) for v in box):
        raise ValueError("A PDF picture requires a 1-based page and box [x0,y0,x1,y1] in points")
    with fitz.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass or number > len(doc):
            raise ValueError("Cannot access the selected PDF page")
        page = doc[number - 1]
        region = fitz.Rect(*box)
        if region.is_empty or region.is_infinite or not page.rect.contains(region):
            raise ValueError("PDF crop lies outside the selected page")
        scale = min(3, math.sqrt(24_000_000 / (region.width * region.height)))
        if max(region.width, region.height) * scale > 32768:
            raise ValueError("PDF crop is too long to rasterize safely")
        return page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, colorspace=fitz.csRGB,
                               alpha=False, annots=False).tobytes("png")


def _picture(slide, raw, request, engine):
    from pptx.util import Pt
    request = {"file": request} if isinstance(request, str) else request
    name, path = _file(raw, request, engine)
    data = path.read_bytes()
    source = {"file": name, "source_sha256": hashlib.sha256(data).hexdigest()}
    if path.suffix.lower() == ".pdf":
        data = _crop_pdf(data, request)
        source.update(page=request["page"], box=request["box"])
    elif path.suffix.lower() in _RASTER:
        if "page" in request or "box" in request:
            raise ValueError("Only PDF figures accept a page or crop box")
        with engine["Image"].open(io.BytesIO(data)) as img:
            if img.format not in {"JPEG", "PNG", "BMP", "TIFF", "GIF", "WEBP"}:
                raise ValueError("Unsupported image encoding in " + name)
            if img.format not in {"JPEG", "PNG"}:
                out = io.BytesIO()
                img.convert("RGBA" if "A" in img.getbands() or "transparency" in img.info else "RGB").save(
                    out, format="PNG")
                data = out.getvalue()
                slide._field_warnings.append(f"Converted {name} ({img.format}, first frame) to PNG.")
            else:
                img.verify()
    else:
        raise ValueError("Unsupported figure format " + name)
    frame = slide.shapes.add_picture(io.BytesIO(data), Pt(40), Pt(140), width=Pt(240))
    source["image_sha256"] = hashlib.sha256(data).hexdigest()
    source["source_shape_id"] = frame.shape_id
    if request.get("caption") or request.get("alt"):
        source["caption"] = request.get("caption") or request["alt"]
        frame._element.find(".//" + engine["P"] + "cNvPr").set("descr", source["caption"])
    slide._field_figures.append(source)
    return frame


def annotate(record, original, page):
    """Carry original media hashes, extraction parameters and claims into the audited record."""
    if "provenance" in page:
        record["provenance"] = page["provenance"]
    if original._field_figures:
        record["figure_sources"] = original._field_figures
    record["warnings"].extend(original._field_warnings)


def card_slots(region, n):
    x, y, width, height = region
    gap = min(10, width/(n*5))
    width = (width - gap*(n-1))/n
    return [(x + index*(width+gap), y, width, height) for index in range(n)]


def _metric(slide, request, n, accent, engine):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Pt
    frame = slide.shapes.add_textbox(Pt(32), Pt(132), Pt(240), Pt(68))
    frame.name = f"Metric {n}"
    frame.fill.solid()
    frame.fill.fore_color.rgb = RGBColor.from_string(accent)
    frame.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.text_frame.word_wrap = True
    frame.text = f"{request['label']}\n{request['value']} {request.get('unit', '')}".rstrip()
    for idx, paragraph in enumerate(frame.text_frame.paragraphs):
        paragraph.alignment = PP_ALIGN.CENTER
        paragraph.space_before = paragraph.space_after = Pt(0)
        for run in paragraph.runs:
            run.font.bold = idx > 0
            run.font.color.rgb = RGBColor.from_string(engine["ink"](accent))


def _table_or_chart(slide, raw, kind, value, engine):
    """Build native objects for inline values or a CSV nested inside one exhibit."""
    if "file" in value:
        name, _ = _file(raw, value, engine)
        rows = engine["field_rows"](raw, dict(value, type=kind, file=name))
    elif kind == "table":
        rows = [[str(v) if v is not None else "" for v in row] for row in [value["headers"], *value["rows"]]]
        if not rows[0] or any(len(row) != len(rows[0]) for row in rows):
            raise ValueError("Invalid inline table rows")
    else:
        labels = [str(category) for category in value["categories"]]
        series = value.get("series") or [{"name": value.get("name", "Series 1"), "values": value["values"]}]
        if not labels or any(len(item["values"]) != len(labels) for item in series):
            raise ValueError("Chart categories and series lengths differ")
        if not all(math.isfinite(float(v)) for item in series for v in item["values"]):
            raise ValueError("Inline charts require finite measurements")
        rows = [["", *[str(s["name"]) for s in series]]]
        rows.extend([label, *[s["values"][i] for s in series]] for i, label in enumerate(labels))
    bounds = (40, 140, 280, 220)
    if kind == "table":
        return engine["native_table"](slide, bounds, None, rows, None, {})
    chart_type = value.get("chart_type", value.get("type", "column"))
    if chart_type == "chart":
        chart_type = "column"
    if chart_type not in ("column", "bar", "line"):
        raise ValueError("Unsupported chart type " + str(chart_type))
    frame = engine["field_chart"](slide, bounds, rows, chart_type)
    if "title" in value:
        frame.chart.chart_title.text_frame.text = value["title"]
    elif "file" not in value:
        frame.chart.has_title = False
    return frame


def _text(value):
    if isinstance(value, list):
        return "\n".join(value)
    return value or ""


def _exhibit(slide, raw, item, n, engine):
    from pptx.util import Pt
    if isinstance(item, str) and item.lower().endswith(_RASTER):
        item = {"picture": item}
    elif isinstance(item, (str, list)):
        item = {"text": item}
    kind = item.get("type", item.get("kind"))
    if kind in ("table", "chart", "image", "picture", "figure") and kind not in item:
        kind = "picture" if kind in ("image", "figure") else kind
        item = {kind: item}
    elif any(k in item for k in ("file", "source", "path")) and not any(
            k in item for k in ("picture", "image", "table", "chart")):
        item = {"picture": item}
    choices = [k for k in ("picture", "image", "table", "chart", "text", "body", "lines", "bullets") if k in item]
    if len(choices) != 1:
        raise ValueError("Each exhibit needs exactly one picture, table, chart or text block")
    key = choices[0]
    if key in ("picture", "image"):
        value = item[key]
        if isinstance(value, str):
            value = {k: item[k] for k in ("caption", "page", "box", "alt") if k in item}
            value["file"] = item[key]
        frame = _picture(slide, raw, value, engine)
    elif key in ("table", "chart"):
        frame = _table_or_chart(slide, raw, key, item[key], engine)
    else:
        frame = slide.shapes.add_textbox(Pt(40), Pt(140), Pt(280), Pt(220))
        frame.text = _text(item[key])
        if not frame.text.strip():
            raise ValueError("An exhibit cannot be empty")
        frame.text_frame.word_wrap = True
    frame.name = f"Exhibit {n} {key}"


def _exhibits(page):
    if "exhibits" in page and any(key in page for key in ("left", "right")):
        raise ValueError("Choose exhibits or left/right for a comparison")
    columns = page.get("exhibits", [page[k] for k in ("left", "right") if k in page])
    if len(columns) > 2:
        raise ValueError("At most two comparison columns are supported")
    result = list(columns)
    for key in ("image", "picture"):
        if key in page:
            result.append({key: page[key]})
    result.extend({"picture": v} if isinstance(v, str) else v for v in page.get("figures", []))
    # The main engine promotes top-level CSV requests to objects[] and audits those independently.
    result.extend({key: page[key]} for key in ("table", "chart") if key in page and "file" not in page[key])
    return result


def compose_source(spec, template_blob, raw, engine):
    """Construct the same native draft for layout selection, migration and independent audit."""
    pages = spec.get("pages")
    if not pages:
        raise ValueError("Provide a source draft PPTX or non-empty pages[] to compose")
    target = engine["template_deck"](template_blob)
    layouts = engine["layout_list"](target)
    deck = engine["Presentation"]()
    deck.slide_width, deck.slide_height = target.slide_width, target.slide_height
    for idx, page in enumerate(pages, 1):
        if "provenance" in page:
            _provenance(raw, page["provenance"], engine)
        exhibits = _exhibits(page)
        subtitle = page.get("subtitle", "")
        body = _text(next((page[key] for key in ("lines", "bullets", "body") if key in page), ""))
        content = "\n".join(v for v in (subtitle, body, page.get("credit")) if v and v.strip())
        external = any(obj["slide"] == idx for obj in spec.get("objects", []))
        cover = idx == 1 and not exhibits and not external and not page.get("metrics")
        slide = deck.slides.add_slide(deck.slide_layouts[0 if cover else 1])
        slide._field_figures, slide._field_warnings = [], []
        slide.shapes.title.text = page.get("title", page.get("heading", ""))
        slide.placeholders[1].text = content
        for n, item in enumerate(exhibits, 1):
            _exhibit(slide, raw, item, n, engine)
        if page.get("metrics"):
            selected = spec.get("layouts", [])
            index = selected[idx-1] if len(selected) >= idx else 1
            if not 1 <= index <= len(layouts):
                raise ValueError("Metric page has no matching target layout")
            palette = engine["palette"](layouts[index-1])
            for n, metric in enumerate(page["metrics"], 1):
                _metric(slide, metric, n, palette.get("accent1") or "416C53", engine)
        if page.get("notes"):
            slide.notes_slide.notes_text_frame.text = page["notes"]
    return deck
