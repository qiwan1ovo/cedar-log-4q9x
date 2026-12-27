"""Reopen the deck independently of the authoring code and prove native contents."""
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import os
import re
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.oxml.ns import qn

from delivery import safe, sha


def contrast(front, back):
    def luminance(color):
        rgb = bytes.fromhex(str(color).lstrip("#"))
        linear = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4
                  for x in (v / 255 for v in rgb)]
        return sum(a * b for a, b in zip(linear, (.2126, .7152, .0722)))
    a, b = sorted([luminance(front), luminance(back)])
    return (b + .05) / (a + .05)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def color(node):
    if node is not None:
        solid = node.find(qn("a:solidFill") + "/" + qn("a:srgbClr"))
        if solid is not None:
            return solid.get("val")


def background(slide, warnings, page):
    for owner in (slide, slide.slide_layout, slide.slide_layout.slide_master):
        bg = owner._element.find(qn("p:cSld") + "/" + qn("p:bg"))
        if bg is None:
            continue
        rgb = color(bg.find(qn("p:bgPr")))
        if rgb:
            return rgb
        if bg.find(qn("p:bgRef")) is None or bg.find(".//" + qn("a:schemeClr") + "[@val='bg1']") is None:
            warnings.append(f"theme_review p{page}: inherited background needs review")
        break
    return "FFFFFF"


def check_ink(node, bg, warnings, page):
    for kind in ("a:rPr", "a:defRPr"):
        for props in node.iter(qn(kind)):
            rgb = color(props)
            if rgb:
                ratio = contrast(rgb, bg)
                require(ratio >= 4.5, f"WCAG p{page}: #{rgb} on #{bg} = {ratio:.2f}:1")
                yield ratio
            elif props.find(qn("a:solidFill")) is not None:
                warnings.append(f"theme_review p{page}: unresolved text color")


def check_table(shape, spec):
    t = shape.table
    expected = [spec["headers"], *spec["rows"]]
    require(len(t.rows) == len(expected) and len(t.columns) == len(expected[0]), "Table dimensions changed")
    for r, row in enumerate(expected):
        require(len(row) == len(t.columns), "Table column count")
        for c, value in enumerate(row):
            cell = t.cell(r, c)
            require(cell.text == str(value), f"Table cell changed at {r + 1},{c + 1}")
            for side in "TBLR":
                edge = cell._tc.tcPr.find(qn("a:ln" + side))
                visible = side == "T" and r == 0 or side == "B" and r in (0, len(expected) - 1)
                require(edge is not None and (
                    int(edge.get("w", 0)) > 0 and edge.find(qn("a:solidFill")) is not None
                    if visible else edge.find(qn("a:noFill")) is not None), f"Three-line table rule {r},{c},{side}")


def check_chart(shape, spec):
    from openpyxl import load_workbook
    chart = shape.chart
    rows = [[None, *[s["name"] for s in spec["series"]]]]
    for i, label in enumerate(spec["categories"]):
        rows.append([str(label), *[float(str(s["values"][i]).replace("−", "-")) for s in spec["series"]]])
    book = load_workbook(BytesIO(chart.part.chart_workbook.xlsx_part.blob), read_only=True)
    try:
        require(len(book.worksheets) == 1, "Unexpected worksheet")
        cells = [list(row) for row in book.worksheets[0].values]
        require(rows == cells, "Chart workbook differs from plan")
    finally:
        book.close()

    def cache(ser, tag):
        data = ser.find(qn("c:" + tag))
        points = list(data.iter(qn("c:pt")))
        count = data.find(".//" + qn("c:ptCount"))
        require(count is not None and int(count.get("val")) == len(points), "Chart cache size")
        require(all(int(p.get("idx")) == i for i, p in enumerate(points)), "Chart cache index")
        return [p.findtext(qn("c:v")) for p in points]

    series = list(chart._chartSpace.iter(qn("c:ser")))
    require(len(series) == len(spec["series"]), "Chart series count")
    for j, ser in enumerate(series, 1):
        require(cache(ser, "tx") == [cells[0][j]], "Chart title cache mismatch")
        require(cache(ser, "cat") == [r[0] for r in cells[1:]], "Chart categories cache mismatch")
        require(list(map(float, cache(ser, "val"))) == [r[j] for r in cells[1:]], "Chart data cache mismatch")


def template_lock(root, plan, path):
    name = plan.get("template") or plan.get("seed_deck")
    if not name:
        return {}
    locked = {}
    with ZipFile(safe(root, name)) as original, ZipFile(path) as saved:
        for key in original.namelist():
            if key.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/notesMasters/")):
                data = original.read(key)
                require(data == saved.read(key), f"Template part changed: {key}")
                locked[key] = sha(data)
    return locked


def verify_deck(path, plan, config, root, warnings, evidence):
    from claim_audit import is_schematic, notes_text
    prs = Presentation(path)
    n = len(prs.slides)
    require(n == 1 + len(plan["slides"]), "Unexpected slide count")
    require(config.get("min_slides", 1) <= n <= config.get("max_slides", n)
            and config.get("exact_slides", n) == n, "Slide count violates task")
    protected = template_lock(root, plan, path)
    pages = []
    slides = [dict(title=plan["title"], notes=plan["cover_notes"], seconds=plan["cover_seconds"]), *plan["slides"]]
    for idx, (slide, s) in enumerate(zip(prs.slides, slides), 1):
        bg = background(slide, warnings, idx)
        ratios, visible, kinds = [], [], []
        for sh in slide.shapes:
            require(sh.left >= -12700 and sh.top >= -12700 and
                    sh.left + sh.width <= prs.slide_width + 12700 and
                    sh.top + sh.height <= prs.slide_height + 12700, f"Shape outside p{idx}: {sh.name}")
            if sh.has_table:
                kinds.append("table")
                check_table(sh, s["table"])
                for row in sh.table.rows:
                    for cell in row.cells:
                        visible.append(cell.text)
                        ratios.extend(check_ink(cell._tc, color(cell._tc.tcPr) or bg, warnings, idx))
            elif sh.has_chart:
                kinds.append("chart")
                check_chart(sh, s["chart"])
                chart_bg = color(sh.chart._chartSpace.find(qn("c:spPr"))) or bg
                ratios.extend(check_ink(sh.chart._chartSpace, chart_bg, warnings, idx))
            elif sh.name == "Figure":
                kinds.append("figure")
                require(sha(sh.image.blob) == evidence[idx - 2]["figure"]["sha256"], "Figure image changed")
                w, h = sh.image.size
                require(abs((sh.width / sh.height) / (w / h) - 1) < .01, "Stretched figure")
            elif sh.has_text_frame:
                visible.append(sh.text)
                fill = color(sh._element.find(qn("p:spPr")))
                require(not (fill and sh.width * sh.height > .90 * prs.slide_width * prs.slide_height),
                        "Full-slide opaque overlay")
                ratios.extend(check_ink(sh._element, fill or bg, warnings, idx))
        expected = s.get("kind")
        require(kinds == ([expected] if expected in ("table", "chart", "figure") else []), "Missing native visual")
        require(s["title"] in visible, f"Missing title p{idx}")
        if idx > 1 and is_schematic(s):
            require("[Schematic]" in " ".join(visible), "Missing [Schematic] label")
        notes = slide.notes_slide.notes_text_frame.text.strip()
        norm = lambda text: " ".join(text.split())
        require(notes and norm(notes) == norm(notes_text(s["notes"])), f"Speaker notes changed p{idx}")
        overlap = max((SequenceMatcher(None, norm(notes), norm(t)).ratio() for t in visible if t), default=0)
        require(overlap < 1 and norm(notes) != norm(" ".join(visible)), f"Copied slide text p{idx}")
        if overlap >= .65:
            warnings.append(f"notes_overlap p{idx}: {overlap:.0%}")
        zh = plan["language"] == "zh"
        words = len(re.findall(r"[\u3400-\u9fff]|[A-Za-z0-9]+", notes) if zh else notes.split())
        pace = words / s["seconds"] if s["seconds"] else None
        lo, hi = (3.5, 4.5) if zh else (2, 2.8)
        if pace is not None and not lo <= pace <= hi:
            warnings.append(f"pacing p{idx}: {pace:.1f}/s")
        require(ratios, f"No measurable text color p{idx}")
        pages.append(dict(slide=idx, seconds=s["seconds"], rate=round(pace, 2) if pace is not None else None,
                          notes_overlap=round(overlap, 3), min_contrast=round(min(ratios), 3)))
    if n >= 4 and not any(s.get("role") == "limitation" or re.search(
            r"边界|局限|限制|未验证|未测试|limitation|untested|not tested", s["title"], re.I) for s in slides):
        warnings.append("storyline: no explicit limitation slide")
    return {"page_count": n, "slides": pages, "min_contrast": min(p["min_contrast"] for p in pages),
            "template_locked": bool(protected), "protected_sha256": protected}


def wireframes(deck, folder):
    prs = Presentation(deck)
    scale = 1280 / prs.slide_width
    height = round(prs.slide_height * scale)
    for i, slide in enumerate(prs.slides, 1):
        image = Image.new("RGB", (1280, height + 48), "#F8FAF9")
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 1280, 45), fill="#193746")
        draw.text((22, 10), f"WIREFRAME   /   SLIDE {i:03d}   /   NOT AN OFFICE RENDER",
                  font=ImageFont.load_default(size=22), fill="white")
        for j, shape in enumerate(slide.shapes, 1):
            x, y = round(shape.left * scale), 48 + round(shape.top * scale)
            w, h = round(shape.width * scale), round(shape.height * scale)
            draw.rectangle((x, y, x + w, y + h), outline="#087566", width=2)
            if h > 16 and w > 38:
                label = re.sub(r"[^\x20-\x7e]", "", shape.name)
                draw.text((x + 4, y + 3), f"{j} {label}"[:w // 8], fill="#193746", font=ImageFont.load_default(size=13))
        image.save(folder / f"slide-{i:03d}.png")


def render(deck, folder, mode, warnings):
    out = folder / "previews"
    out.mkdir(exist_ok=True)
    if mode != "wireframe":
        try:
            import pymupdf
            exe = shutil.which("soffice") or shutil.which("libreoffice")
            require(exe, "LibreOffice unavailable")
            with tempfile.TemporaryDirectory(dir=folder) as name:
                tmp = Path(name)
                subprocess.run([exe, "-env:UserInstallation=" + (tmp / "profile").as_uri(),
                                "--headless", "--convert-to", "pdf", "--outdir", str(tmp), str(deck)],
                               check=True, capture_output=True, timeout=float(os.getenv("SOFFICE_TIMEOUT", "90")))
                pdf = tmp / deck.with_suffix(".pdf").name
                with pymupdf.open(pdf) as doc:
                    require(len(doc) == len(Presentation(deck).slides), "Office page count differs")
                    for i, page in enumerate(doc, 1):
                        pix = page.get_pixmap(dpi=110)
                        require(not pix.is_monochrome or page.get_text().strip(), f"Blank Office page {i}")
                        pix.save(out / f"slide-{i:03d}.png")
                pdf.replace(folder / "slides.pdf")
            return "office"
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            warnings.append(f"office_fallback: {error}")
    wireframes(deck, out)
    return "wireframe"
