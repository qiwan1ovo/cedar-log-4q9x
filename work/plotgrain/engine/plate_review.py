import sys
sys.dont_write_bytecode = True

from bisect import bisect_right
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


def trend_points(band):
    """Keep NaN in the renderer only. Ledgers use finite glyphs and explicit gaps."""
    holes = [[g["x"], math.nan, None, 0] for g in band.get("gaps", ())]
    return sorted(band["glyphs"] + holes, key=lambda g: g[0])


def tag_axes(ax):
    # SVG's physical frame comes from the exported patch, not the Agg canvas.
    limits = (*ax.get_xlim(), *ax.get_ylim())
    ax.patch.set_gid("grain-frame__" + "__".join(str(float(v)).replace("e+", "e") for v in limits))


def check_geometry(plot, evidence, root):
    """Read Plotgrain's linear SVG layers in viewBox units, including singleton runs."""
    mode = plot["mode"]
    bars = mode in {"bar", "count", "hist", "stacked"}
    if not bars and mode not in {"trend", "strip", "scatter"}:
        return
    ns = "{http://www.w3.org/2000/svg}"
    ids = {}

    def check(ok, detail):
        if not ok:
            raise ValueError("SVG geometry mismatch: " + detail)

    for node in root.iter():
        name = node.get("id", "")
        if name.startswith("grain-"):
            check(name not in ids, "duplicate " + name)
            ids[name] = node

    def layer(name):
        check(name in ids, "missing " + name)
        group = ids[name]
        check(not any("transform" in e.attrib or "transform:" in e.get("style", "")
                      for e in group.iter()), "unexpected transform on " + name)
        return group

    def path(node, commands, detail):
        # Require explicit absolute commands. Ignore marker outlines inside <defs>.
        tokens = node.get("d", "").replace(",", " ").split()
        if commands.endswith("Z"):
            check(tokens and tokens.pop() in ("z", "Z"), detail)
            commands = commands[:-1]
        check(len(tokens) == len(commands)*3 and "".join(tokens[::3]) == commands, detail)
        return [(float(x), float(y)) for x, y in zip(tokens[1::3], tokens[2::3])]

    def shape(group, commands, detail):
        items = [obj for obj in group if obj.tag in (ns+"path", ns+"rect")]
        check(len(items) == 1, detail)
        obj = items[0]
        if obj.tag == ns+"rect":
            check(commands == "MLLLZ", detail)
            x, y, w, h = (float(obj.get(k, "nan")) for k in ("x", "y", "width", "height"))
            return [(x, y+h), (x+w, y+h), (x+w, y), (x, y)]
        return path(obj, commands, detail)

    def match(actual, expected, detail):
        check(len(actual) == len(expected) and all(
            math.dist(a, b) <= .001 for a, b in zip(actual, expected)), detail)

    frames = [k for k in ids if k.startswith("grain-frame__")]
    check(len(frames) == 1, "missing or ambiguous axes frame")
    xmin, xmax, ymin, ymax = map(float, frames[0].split("__")[1:])
    frame = shape(layer(frames[0]), "MLLLZ", "axes frame")
    (left, bottom), (right, top) = frame[0], frame[2]
    check(xmin < xmax and ymin < ymax and left < right and top < bottom, "invalid axes frame")
    match(frame, [(left, bottom), (right, bottom), (right, top), (left, top)], "axes frame")

    def xy(x, y):
        return (left + (x-xmin)/(xmax-xmin)*(right-left), bottom + (y-ymin)/(ymax-ymin)*(top-bottom))

    if bars:
        origin = shape(layer("grain-origin"), "ML", "zero baseline")
        match(origin, [xy(xmin, 0), xy(xmax, 0)], "zero baseline")
    nb = len(evidence["bands"])
    for i, band in enumerate(evidence["bands"]):
        group = layer(f"grain-band-{i}")
        glyphs = band["glyphs"]
        if not bars:
            markers = [(float(m.get("x", "nan")), float(m.get("y", "nan"))) for m in group.iter(ns+"use")]
            expected = [xy(x, y) for x, y, *_ in glyphs]
            match(markers, expected, f"marker count/position in band {i}")
            if mode == "trend":
                gaps = sorted(g["x"] for g in band.get("gaps", ()))
                runs = [bisect_right(gaps, g[0]) for g in glyphs]
                commands = "".join("M" if j == 0 or run != runs[j-1] else "L" for j, run in enumerate(runs))
                match(shape(group, commands, "trend path"), expected, "trend path coordinates")
        else:
            best = max(range(len(glyphs)), key=lambda j: glyphs[j][1])
            for j, (x, height, extra, _) in enumerate(glyphs):
                box = group if j == best else layer(f"grain-bar-{i}-{j}")
                base = extra if mode == "stacked" else 0
                width = .6
                if mode == "hist":
                    width = extra * (.94 if nb == 1 else .88/nb)
                    x += width * (i - (nb-1)/2)
                verts = shape(box, "MLLLZ", "bar outline")
                target = [xy(x + dx*width, y) for dx in (-.5, .5) for y in (base, base+height)]
                match(sorted(verts), sorted(target), f"bar baseline/height in band {i}, column {j}")
        if mode in {"bar", "trend"}:
            errors = [(x, y, e) for x, y, e, _ in glyphs if e is not None]
            key = f"grain-error-{i}"
            check((key in ids) == bool(errors), "whisker layer")
            if errors:
                lines = layer(key).findall(ns+"path")
                check(len(lines) == len(errors), "whisker count")
                for line, (x, y, e) in zip(lines, errors):
                    match(path(line, "ML", "whiskers"), [xy(x, y-e), xy(x, y+e)], "whisker extent")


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
    if mode == "heatmap":
        x_cats = data.get("x_categories", [])
        y_cats = data.get("y_categories", [])
        cw = 620 / max(1, len(x_cats))
        ch = 400 / max(1, len(y_cats))
        for xi, xc in enumerate(x_cats):
            label(102 + (xi + 0.5) * cw, 519, xc)
        for yi, yc in enumerate(y_cats):
            label(93, 488 - (yi + 0.5) * ch + 5, yc, "end")
        for b in bands:
            for xi, yi, val, _ in b["glyphs"]:
                x0 = 102 + xi * cw
                y0 = 488 - (yi + 1) * ch
                ET.SubElement(root, "rect", x=str(x0), y=str(y0), width=str(cw), height=str(ch),
                              fill="#56B4E9", stroke="#FFFFFF")
                label(x0 + cw / 2, y0 + ch / 2 + 5, f"{val:.3g}")
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    glyphs = [g for b in bands for g in b["glyphs"] if g[1] is not None and math.isfinite(g[1])]
    xs = [g[0] for g in glyphs] or [0.0]
    if mode == "trend":
        xs.extend(g["x"] for b in bands for g in b.get("gaps", ()))
    if mode == "stacked":
        ys = [0.0] + [g[1] + (g[2] or 0) for g in glyphs]
    elif mode == "hist":
        ys = [0.0] + [g[1] for g in glyphs]
        xs = data.get("bin_edges") or xs
    elif mode in {"box", "violin"}:
        ys = []
        for b in bands:
            s = b.get("summary") or {}
            ys.extend([s.get("min", 0.0), s.get("max", 0.0)])
        ys = ys or [0.0, 1.0]
    else:
        ys = [g[1] + s * (g[2] or 0) for g in glyphs for s in (-1, 1)]
    categorical = mode in {"count", "strip", "bar", "box", "violin", "stacked"}
    if mode in {"bar", "count", "ecdf", "hist", "stacked"}:
        ys.append(0.0)
    n_cats = len(data.get("categories", [])) if mode == "stacked" else len(bands)
    xlo, xhi = (-.5, n_cats - .5) if categorical else (min(xs), max(xs))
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
        if not categorical and not data.get("date_ticks"):
            label(102+i*124, 516, f"{xlo+(xhi-xlo)*i/5:.4g}")
    ticks = data.get("date_ticks", [])
    for x, text in ticks[::max(1, math.ceil(len(ticks)/4))]:
        label(xx(x), 516, text)
    if mode in ("bar", "count", "hist", "stacked"):
        line(102, yy(0), 722, yy(0))
    if mode == "stacked":
        for xi, xc in enumerate(data.get("categories", [])):
            label(xx(xi), 519, xc)
    for i, band in enumerate(bands):
        color = band["color"]
        if categorical and mode != "stacked":
            label(xx(i), 519, band["label"])
        label(750, 92+i*min(36, 450/len(bands)), f"{i+1}. {band['label']} (n={band['n']})", "start")
        last = None
        if mode in {"box", "violin"}:
            s = band.get("summary") or {}
            a = xx(i)
            width = 300 / max(1, len(bands))
            q1, med, q3 = yy(s.get("q1", 0)), yy(s.get("median", 0)), yy(s.get("q3", 0))
            ET.SubElement(root, "rect", x=str(a - width / 2), y=str(min(q1, q3)),
                          width=str(width), height=str(max(2.0, abs(q1 - q3))),
                          fill=color, stroke="#182730")
            line(a - width / 2, med, a + width / 2, med, "#182730")
            continue
        points = trend_points(band) if mode == "trend" else band["glyphs"]
        for x, y, err, _ in points:
            if y is None or not math.isfinite(y):
                last = None
                continue
            a, b = xx(x), yy(y)
            if mode in {"bar", "count"}:
                width = 356/max(1, len(bands))
                ET.SubElement(root, "rect", x=str(a-width/2), y=str(min(b, yy(0))), width=str(width),
                              height=str(abs(b-yy(0))), fill=color, stroke="#182730")
            elif mode == "stacked":
                width = 356 / max(1, n_cats)
                bot = yy(err or 0)
                top = yy((err or 0) + y)
                ET.SubElement(root, "rect", x=str(a - width / 2), y=str(min(top, bot)),
                              width=str(width), height=str(abs(bot - top)), fill=color, stroke="#182730")
            elif mode == "hist":
                bw = abs(xx(x + (err or 1) / 2) - xx(x - (err or 1) / 2)) * 0.9 / max(1, len(bands))
                ET.SubElement(root, "rect", x=str(a - bw / 2), y=str(min(b, yy(0))),
                              width=str(max(1.0, bw)), height=str(abs(b - yy(0))), fill=color, stroke="#182730")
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
            if err is not None and mode in {"bar", "trend"}:
                line(a, yy(y-err), a, yy(y+err))
                for edge in (yy(y-err), yy(y+err)):
                    line(a-5, edge, a+5, edge)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
