"""Physical-page evidence and visual assets. Indexed rectangles use display points."""
import contextlib
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PIL import Image, ImageOps

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf as pdf
    except ImportError:
        import fitz as pdf


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def normalize(text):
    # NFKC would also flatten exponents, subscripts and unit symbols.
    text = text.translate(str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi",
                                         "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}))
    text = re.sub(r"\u00ad[ \t]*(?:\r?\n[ \t]*)?", "", text)
    text = re.sub(r"(?<=[^\W\d_])-[ \t]*\r?\n[ \t]*(?=[a-z])", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s*\n\s*(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.split())


CAPTION = re.compile(r"^(?:Fig(?:ure)?\.?|图)\s*[A-Za-z]?\d+", re.I)
SUP = str.maketrans("0123456789+-−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻")
SUB = str.maketrans("0123456789+-−", "₀₁₂₃₄₅₆₇₈₉₊₋₋")


def _line(spans):
    base = max(spans, key=lambda s: s["size"])
    chunks = []
    for span in spans:
        text = span["text"]
        if span["flags"] & 1:
            text = text.translate(SUP)
        elif (span["size"] < base["size"] * .88 and
              span["origin"][1] - base["origin"][1] > base["size"] * .1):
            text = text.translate(SUB)
        chunks.append(text)
    return "".join(chunks).strip()


def _order(lines, width):
    """Read columns within each band delimited by a spanning heading or figure."""
    def column(r, cuts):
        return sum(r.x0 >= x for x in cuts) if not any(r.x0 < x < r.x1 for x in cuts) else -1

    def score(cuts):
        counts = [0] * (len(cuts) + 2)
        for r, _ in lines:
            counts[column(r, cuts)] += 1
        return min(counts[:-1]) * (len(cuts) + 1) - counts[-1]

    options = [(width * i / 100,) for i in (50, 47, 53, 44, 56)]
    options.append((width / 3, 2 * width / 3))
    cuts = max(options, key=score)
    lines.sort(key=lambda e: (round(e[0].y0, 1), e[0].x0))
    if score(cuts) < 1:
        return lines
    ordered, band = [], []
    for rect, text in lines:
        col = column(rect, cuts)
        if col < 0:
            ordered.extend(sorted(band, key=lambda e: column(e[0], cuts)))
            ordered.append((rect, text))
            band.clear()
        else:
            band.append((rect, text))
    return ordered + sorted(band, key=lambda e: column(e[0], cuts))


def _near(rect, caps):
    # Work in the PDF's unrotated text frame even for landscape display pages.
    for cap in caps:
        box = pdf.Rect(cap["box"])
        overlap = min(rect.x1, box.x1) - max(rect.x0, box.x0)
        gap = max(box.y0 - rect.y1, rect.y0 - box.y1, 0)
        if overlap >= .35 * min(rect.width, box.width) and gap <= 72:
            yield gap, cap["text"]


def _candidates(page, caps):
    regions = [(pdf.Rect(i["bbox"]), "raster") for i in page.get_image_info()]
    drawings = page.get_drawings()
    if drawings:
        if hasattr(page, "cluster_drawings"):
            groups = page.cluster_drawings(drawings=drawings, x_tolerance=12, y_tolerance=12)
        else:
            groups = []
        for r in groups or [g["rect"] for g in drawings]:
            # An isolated horizontal trace can have a zero-height drawing bbox.
            pad = 6 if min(r.width, r.height) < 2 else 5
            regions.append((r + (-pad, -pad, pad, pad), "vector"))
    combined = {}
    for r, kind in regions:
        if min(r.width, r.height) < 12 or (kind == "vector" and r.get_area() > .98 * page.rect.get_area()):
            continue
        caption = min(_near(r, caps), default=(0, ""))[1]
        # Nearby vector panels may be separate paths with one shared caption.
        key = (kind, caption or len(combined))
        combined[key] = combined.get(key, pdf.Rect()) | r
    for (kind, label), rect in combined.items():
        box = rect * page.rotation_matrix & page.rect
        if not box.is_empty:
            yield dict(kind=kind, crop_box=list(box), caption=label if isinstance(label, str) else "")


def _page(page, name, warnings):
    lines, caps = [], []
    flags = pdf.TEXTFLAGS_DICT & ~pdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags)["blocks"]:
        cap = None
        for line in block.get("lines", []):
            text = _line(line["spans"]) if line["spans"] else ""
            if not text:
                continue
            rect = pdf.Rect(line["bbox"])
            lines.append((rect, text))
            if CAPTION.match(text):
                cap = dict(box=list(rect), text=text)
                caps.append(cap)
            elif cap and abs(cap["box"][0] - rect.x0) < 15 and 0 < rect.y0 - prev.y0 < 1.5 * rect.height:
                cap["text"] += " " + text
            else:
                cap = None
            prev = rect
    lines = _order(lines, page.cropbox.width)
    ref = dict(source=name, page=page.number + 1)
    if not lines:
        warnings.append(f"{name} p.{ref['page']}: no extractable text; check OCR")
    figures = []
    try:
        for i, candidate in enumerate(_candidates(page, caps), 1):
            figures.append(dict(**ref, figure_id=f"{name}#p{ref['page']}-{i}", **candidate))
    except Exception as exc:
        warnings.append(f"{name} p.{ref['page']}: automatic figures unavailable ({exc})")
    return dict(**ref, text="\n".join(text for _, text in lines), width=page.rect.width,
                height=page.rect.height, rotation=page.rotation, figures=figures,
                captions_unrotated=caps)


def _template(path, name):
    # Reading the package directly works for both PPTX and POTX content types.
    with ZipFile(path) as package:
        size = ET.fromstring(package.read("ppt/presentation.xml")).find("{*}sldSz")
        layouts, slides = [], []
        for member in package.namelist():
            if re.fullmatch(r"ppt/slideLayouts/slideLayout\d+\.xml", member):
                layout = ET.fromstring(package.read(member))
                layouts.append(dict(name=layout.find("{*}cSld").get("name", ""),
                                    type=layout.get("type"), part=member))
            if re.fullmatch(r"ppt/slides/slide\d+\.xml", member):
                slides.append(member)
        return dict(source=name, layouts=layouts, slide_count=len(slides),
                    width=int(size.get("cx")) / 12700, height=int(size.get("cy")) / 12700)


def _text_pages(path, name, ext):
    text = decode(path.read_bytes())
    if ext == ".json":
        json.loads(text)
    for i, raw in enumerate(text.split("\f"), 1):
        entry = dict(source=name, page=i, text=raw, width=None, height=None, rotation=0, figures=[])
        if ext in (".csv", ".tsv"):
            sep = "," if ext == ".csv" else "\t"
            entry["rows"] = list(csv.reader(io.StringIO(raw), delimiter=sep))
        yield entry


def read_sources(root):
    from delivery import safe

    pages, figures, templates, warnings = [], [], [], []
    for directory, folders, files in os.walk(root):
        folders[:] = sorted(d for d in folders if not (Path(directory) / d).is_symlink()
                            and not getattr(Path(directory) / d, "is_junction", lambda: False)())
        for leaf in sorted(files):
            path = Path(directory) / leaf
            if path.is_symlink() or leaf.lower() in {"task.md", "case.json", "output_contract.json"}:
                continue
            name, ext = path.relative_to(root).as_posix(), path.suffix.lower()
            try:
                path = safe(root, name)
                if ext == ".pdf":
                    with pdf.open(path) as doc:
                        if doc.needs_pass:
                            raise ValueError("encrypted PDF")
                        for page in doc:
                            entry = _page(page, name, warnings)
                            pages.append(entry)
                            figures.extend(entry["figures"])
                elif ext in (".txt", ".md", ".tex", ".csv", ".tsv", ".json"):
                    pages.extend(_text_pages(path, name, ext))
                elif ext in (".png", ".jpg", ".jpeg"):
                    with Image.open(path) as img:
                        figures.append(dict(source=name, page=1, figure_id=name, caption="",
                                            kind="image", width=img.width, height=img.height))
                elif ext in (".pptx", ".potx"):
                    templates.append(_template(path, name))
            except Exception as exc:
                warnings.append(f"{name}: {exc}")
    papers = {p["source"] for p in pages if p["text"].strip()}
    main = {p for p in papers if p.lower().endswith(".pdf")} or {
        p for p in papers if p.lower().endswith((".txt", ".md", ".tex"))} or papers
    return dict(pages=pages, figures=figures, templates=templates, warnings=warnings,
                paper=next(iter(main)) if len(main) == 1 else None)


def _box(coords):
    if not (isinstance(coords, list) and len(coords) == 4 and
            all(type(x) in (int, float) and math.isfinite(x) for x in coords)):
        raise ValueError("crop_box must contain four finite points")
    rect = pdf.Rect(coords)
    if rect.is_empty:
        raise ValueError("empty crop_box")
    return rect


def crop_figure(root, index, slide, target):
    from delivery import atomic_write, safe

    spec = slide["figure"]
    fid = spec.get("figure_id")
    found = next((f for f in index["figures"] if f["figure_id"] == fid), None)
    if fid is not None and not found:
        raise ValueError(f"unknown figure_id: {fid}")
    if found and found["kind"] == "image":
        if "crop_box" in spec or "caption_anchor" in spec:
            raise ValueError("crop_box and caption_anchor require a PDF")
        with Image.open(safe(root, fid)) as img:
            rgba = ImageOps.exif_transpose(img).convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        meta = found.copy()
    else:
        name, n = slide.get("source") or index["paper"], slide["page"]
        if found and (name, n) != (found["source"], found["page"]):
            raise ValueError("figure_id must match the cited page")
        item = next((p for p in index["pages"] if (p["source"], p["page"]) == (name, n)), None)
        if not item or not name.lower().endswith(".pdf"):
            raise ValueError("missing PDF page for crop")
        dpi, mode = spec.get("dpi", 300), spec.get("coord_mode", "display")
        if type(dpi) is not int or not 220 <= dpi <= 600 or mode not in {"display", "unrotated"}:
            raise ValueError("expected 220–600 dpi and display or unrotated coordinates")
        rect = _box(spec.get("crop_box", (found or {}).get("crop_box")))
        with pdf.open(safe(root, name)) as doc:
            page = doc[n - 1]
            if mode == "unrotated" and "crop_box" in spec:
                rect = rect * page.rotation_matrix
            if not page.rect.contains(rect):
                raise ValueError("crop_box outside PDF page")
            nearby = list(_near(rect * page.derotation_matrix, item["captions_unrotated"]))
            caption = min(nearby, default=(0, ""))[1]
            if "caption_anchor" in spec:
                anchor = normalize(spec["caption_anchor"])
                pattern = re.escape(anchor) + (r"(?!\d)" if anchor[-1:].isdigit() else "")
                matches = [t for _, t in nearby if anchor and re.search(pattern, normalize(t), re.I)]
                if len(matches) != 1:
                    raise ValueError("caption_anchor requires one same-column caption within 72 pt")
                caption = matches[0]
            pix = page.get_pixmap(clip=rect, dpi=dpi, alpha=False, annots=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if any(abs(px - pt * dpi / 72) > 2.01 for px, pt in zip(image.size, (rect.width, rect.height))):
            raise ValueError("unexpected PDF crop aspect ratio")
        meta = dict(source=name, page=n, figure_id=fid, crop_box=list(rect), coord_mode="display",
                    dpi=dpi, caption=caption)
    if min(image.size) < 2 or all(a == b for a, b in image.getextrema()):
        raise ValueError("empty or solid-color figure")
    stream = io.BytesIO()
    image.save(stream, "PNG", dpi=(meta.get("dpi", 96),) * 2)
    data = stream.getvalue()
    atomic_write(target, data)
    return dict(**meta, pixels=list(image.size), sha256=hashlib.sha256(data).hexdigest())


def digest(index):
    config = dict(index.get("constraints", {}))
    task = config.pop("task", "")
    schema = config.pop("result_schema", {})
    if schema.get("required"):
        config["required_fields"] = schema["required"]
    lines = ["# panicle-talk · physical pages", "Default paper: " + (index["paper"] or "(select source)"),
             task, "Constraints: " + json.dumps(config, ensure_ascii=False)]
    for tpl in index["templates"]:
        lines.append(f"- {tpl['source']} · {tpl['slide_count']} slides · " +
                     ", ".join(l["name"] or str(l["type"]) for l in tpl["layouts"]))
    lines += ["- Warning: " + w for w in index["warnings"]]
    for p in index["pages"]:
        dims = f" · {p['width']:g} × {p['height']:g} pt · {p['rotation']}°" if p["width"] else ""
        lines.extend([f"\n## {p['source']} · p.{p['page']}{dims}", normalize(p["text"])[:400]])
    lines.append("\n## Figures · display points")
    for f in index["figures"]:
        box = [round(x, 2) for x in f.get("crop_box", [])]
        lines.append(f"- {f['figure_id']} · {f['kind']} {box or ''} {f['caption']}")
    return "\n".join(lines) + "\n"
