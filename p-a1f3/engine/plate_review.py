import sys
sys.dont_write_bytecode = True

import contextlib
import math
import re
import xml.etree.ElementTree as ET


def t975(df):
    """Invert the central t probability via t = sqrt(df) tan(theta)."""
    if df < 1:
        raise ValueError("A sample variance needs at least two observations")

    def integral(angle):
        # Integrate cos(theta) ** (df - 1) on [0, angle] by reduction.
        k = df - 1
        sn, cs = math.sin(angle), math.cos(angle)
        value = sn if k % 2 else angle
        term = sn * cs ** (2 if k % 2 else 1)
        for power in range(3 if k % 2 else 2, k + 1, 2):
            value = ((power - 1) * value + term) / power
            term *= cs * cs
        return value

    lower, upper = 0.0, math.pi / 2
    target = .95 * integral(upper)
    for _ in range(56):
        middle = (lower + upper) / 2
        if integral(middle) < target:
            lower = middle
        else:
            upper = middle
    return math.sqrt(df) * math.tan((lower + upper) / 2)


def check_pdf(blob, notices=None):
    if not blob.startswith(b"%PDF-") or not blob.rstrip().endswith(b"%%EOF"):
        raise ValueError("Incomplete PDF")
    if len(re.findall(rb"/Type\s*/Page\b", blob)) != 1 or re.search(rb"/Subtype\s*/Image\b", blob):
        raise ValueError("Expected one vector PDF page without raster layers")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
    except (ImportError, OSError):
        return "structure only"
    if not hasattr(fitz, "open"):
        return "structure only"
    with contextlib.redirect_stdout(sys.stderr), fitz.open(stream=blob, filetype="pdf") as doc:
        page = doc[0]
        if not page.get_text().strip() or not page.get_drawings() or page.get_images():
            raise ValueError("PDF lost its live labels or vector marks")
        for x0, y0, x1, y1, *_ in page.get_text("words"):
            if min(x0, y0, page.rect.width - x1, page.rect.height - y1) < -0.25:
                raise ValueError("PDF label extends outside the page")
        pix = page.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
        pixels = pix.samples
        width = pix.width
        edges = pixels[:width] + pixels[-width:] + pixels[::width] + pixels[width-1::width]
        if min(pixels) > 215:
            raise ValueError("Blank PDF")
        if notices is not None:
            if min(edges) < 245:
                notices.append("Inspect ink at the PDF page edge.")
            if min(pixels) > 150:
                notices.append("Review PDF contrast in grayscale.")
    return "rendered"


def draft_svg(plot, data):
    """Keep a readable vector proof and all plotted coordinates without a plotting stack."""
    ns = "http://www.w3.org/2000/svg"
    root = ET.Element("svg", xmlns=ns, width="960", height="620", viewBox="0 0 960 620")
    ET.SubElement(root, "rect", width="960", height="620", fill="white")
    def label(x, y, text, align="middle", **attrs):
        ET.SubElement(root, "text", x=str(x), y=str(y), fill="#182730",
                      **{"font-size": "15", "text-anchor": align}, **attrs).text = str(text)

    label(85, 32, plot["headline"], "start")
    label(912, 32, "N = " + str(data["N"]), "end")
    label(422, 596, plot["xlabel"])
    label(24, 285, plot["ylabel"], transform="rotate(-90 24 285)")
    mode = plot["mode"]
    bands = data["bands"]
    glyphs = [g for b in bands for g in b["glyphs"]]
    xs = [g[0] for g in glyphs]
    ys = [g[1] + s * (g[2] or 0) for g in glyphs for s in (-1, 1)]
    categorical = mode in {"count", "strip", "bar"}
    if mode in {"bar", "count", "ecdf"}:
        ys.append(0.0)
    xlo, xhi = (-.5, len(bands)-.5) if categorical else (min(xs), max(xs))
    ylo, yhi = min(ys), max(ys)
    if ylo == yhi:
        ylo, yhi = ylo-1, yhi+1
    if xlo == xhi:
        xlo, xhi = xlo-1, xhi+1
    def xx(x):
        return 102 + 620 * (x-xlo) / (xhi-xlo)
    def yy(y):
        return 488 - 400 * (y-ylo) / (yhi-ylo)
    def line(x1, y1, x2, y2, color="#304453"):
        ET.SubElement(root, "line", x1=str(x1), y1=str(y1), x2=str(x2), y2=str(y2), stroke=color)
    for i in range(6):
        value = ylo+(yhi-ylo)*i/5
        line(102, yy(value), 722, yy(value), "#d4dfe6")
        label(93, yy(value)+5, f"{value:.4g}", "end")
        if not categorical:
            label(102+i*124, 516, f"{xlo+(xhi-xlo)*i/5:.4g}")
    if mode in ("bar", "count"):
        line(102, yy(0), 722, yy(0))
    for i, band in enumerate(bands):
        color = band["color"]
        if categorical:
            label(xx(i), 519, band["label"])
        label(750, 92+i*36, f"{i+1}. {band['label']} (n={band['n']})", "start")
        last = None
        for x, y, err, _ in band["glyphs"]:
            a, b = xx(x), yy(y)
            if mode in {"bar", "count"}:
                width = 356/len(bands)
                ET.SubElement(root, "rect", x=str(a-width/2), y=str(min(b, yy(0))), width=str(width),
                              height=str(abs(b-yy(0))), fill=color, stroke="#182730")
            else:
                if mode == "ecdf":
                    px, py = last or (a, yy(0))
                    line(px, py, a, py, color)
                    line(a, py, a, b, color)
                elif last and mode == "trend":
                    line(*last, a, b, color)
                last = (a, b)
                vertices = [(a+5*math.cos(math.tau*j/(i+3)), b+5*math.sin(math.tau*j/(i+3)))
                            for j in range(i+3)]
                ET.SubElement(root, "polygon", points=" ".join(f"{x:.2f},{y:.2f}" for x,y in vertices),
                              fill=color, stroke="#182730")
            if err is not None:
                line(a, yy(y-err), a, yy(y+err))
                for edge in (yy(y-err), yy(y+err)):
                    line(a-5, edge, a+5, edge)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
