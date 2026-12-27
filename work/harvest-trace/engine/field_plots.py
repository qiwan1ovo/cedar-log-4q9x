"""Publication figures with an identical vector and print drawing model.

The SVG is native XML. The optional raster pass uses the same points and labels
and never changes the sample or the estimates when fonts are unavailable.
"""
import sys
sys.dont_write_bytecode = True

import io
import math
import statistics as stat
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict

INK = "#163b37"
MUTED = "#486460"
GRID = "#d6e2df"
TEAL = "#007965"
ORANGE = "#ae4821"
BLUE = "#146ba0"
WHITE = "#ffffff"
COLORS = (BLUE, TEAL, "#8b5186", "#ac571a", "#475da2", "#966578")


def fmt(value):
    return "unavailable" if value is None else format(value, ".10g")


def wrap(value, width):
    """Wrap unbroken identifiers and double-width script without truncating."""
    lines, buf, units = [], "", 0
    for char in " ".join(str(value).split()):
        size = 2 if unicodedata.east_asian_width(char) in "FW" else 1
        if units + size > width:
            if " " in buf and buf.rfind(" ") >= len(buf)//2:
                head, buf = buf.rsplit(" ", 1)
                lines.append(head)
                units = sum(2 if unicodedata.east_asian_width(c) in "FW" else 1 for c in buf)
            else:
                lines.append(buf)
                buf, units = "", 0
        buf += char
        units += size
    return lines + [buf]


class Canvas:
    def __init__(self, width, height, rows, digest):
        self.w, self.h, self.digest = width, height, digest
        self.rows = rows
        self.svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width),
                              height=str(height), viewBox=f"0 0 {width} {height}")
        self.svg.set("xml:space", "preserve")
        ET.SubElement(self.svg, "metadata").text = digest
        self.image = None
        try:
            from matplotlib import font_manager
            from PIL import Image, ImageDraw, ImageFont
        except (ImportError, OSError):
            pass
        else:
            # Limit print-memory usage on high-dimensional matrices. The
            # vector master always retains all features at full resolution.
            self.scale = min(2.5, math.sqrt(18000000 / (width * height)))
            self.image = Image.new("RGB", self.pt(width, height), WHITE)
            self.draw = ImageDraw.Draw(self.image)
            self.fonts = {}
            self.truetype = ImageFont.truetype
            available = {f.name for f in font_manager.fontManager.ttflist}
            cjk = next((name for name in ("Microsoft YaHei", "Noto Sans CJK SC",
                                          "SimHei", "SimSun") if name in available), "DejaVu Sans")
            self.paths = {(bold, wide): font_manager.findfont(font_manager.FontProperties(
                family=cjk if wide else "DejaVu Sans", weight="bold" if bold else "normal"))
                for bold in (False, True) for wide in (False, True)}
        self.rect(0, 0, width, height, WHITE)

    def pt(self, *coords):
        return tuple(round(v * self.scale) for v in coords)

    def elem(self, kind, tag=None, **attrs):
        if tag:
            attrs["id"] = tag
        return ET.SubElement(self.svg, kind, {k.replace("_", "-"): format(v, ".6f")
            if isinstance(v, float) else str(v) for k, v in attrs.items()})

    def text(self, x, y, value, size=14, color=INK, align="start", bold=False, limit=None):
        value = " ".join(str(value).splitlines())
        wide = any(unicodedata.east_asian_width(c) in "FW" for c in value)
        if limit:
            # Conservative bounds also apply when running without a font engine.
            units = sum(1.05 if unicodedata.east_asian_width(c) in "FW" or c in "MW@"
                        else .76 if c.isupper() else .65 for c in value)
            size = min(size, limit / max(units, 1))
        self.elem("text", x=x, y=y, fill=color, font_family="DejaVu Sans, Microsoft YaHei, sans-serif",
                  font_size=size, text_anchor=align, font_weight="bold" if bold else "normal").text = value
        if self.image:
            key = (self.paths[bold, wide], max(1, round(size * self.scale)))
            if key not in self.fonts:
                self.fonts[key] = self.truetype(*key)
            self.draw.text(self.pt(x, y), value, fill=color, font=self.fonts[key],
                           anchor={"start": "ls", "middle": "ms", "end": "rs"}[align])

    def line(self, x, y, a, b, color=GRID, width=1, tag=None):
        self.elem("line", tag, x1=x, x2=a, y1=y, y2=b, stroke=color, stroke_width=width)
        if self.image:
            self.draw.line(self.pt(x, y, a, b), fill=color, width=max(1, round(width * self.scale)))

    def dot(self, x, y, tag, color, r=4, edge=WHITE):
        self.elem("circle", tag, cx=x, cy=y, r=r, fill=color, stroke=edge, stroke_width=.8)
        if self.image:
            self.draw.ellipse(self.pt(x-r, y-r, x+r, y+r), fill=color, outline=edge,
                              width=max(1, round(.8 * self.scale)))

    def rect(self, x, y, w, h, color, tag=None):
        self.elem("rect", tag, x=x, y=y, width=w, height=h, fill=color)
        if self.image:
            self.draw.rectangle(self.pt(x, y, x+w, y+h), fill=color)

    def heading(self, title, stats):
        self.rect(36, 28, 5, 48, TEAL)
        self.text(55, 47, title, 24, bold=True, limit=self.w-240)
        self.text(55, 74, stats, 16, MUTED, limit=self.w-105)
        self.text(self.w-40, 46, f"N = {len(self.rows)}", 19, TEAL, "end", True)
        self.line(36, 93, self.w-36, 93)

    def finish(self, *prefixes):
        raw = ET.tostring(self.svg, encoding="utf-8", xml_declaration=True)
        tree = ET.fromstring(raw)
        for prefix in prefixes:
            actual = Counter(e.get("id") for e in tree.iter() if e.get("id", "").startswith(prefix))
            expected = Counter(prefix + str(r["record"]) for r in self.rows)
            if actual != expected:
                raise ValueError("Figure observation coverage failed")
        if not self.image:
            return raw, None
        from PIL import Image, PngImagePlugin
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Description", self.digest)
        metadata.add_text("Population", str(len(self.rows)))
        metadata.add_text("Software", "Harvest Trace")
        out = io.BytesIO()
        self.image.save(out, format="PNG", pnginfo=metadata, compress_level=2, dpi=(320, 320))
        with Image.open(io.BytesIO(out.getvalue())) as image:
            if min(image.info.get("dpi", (0,))) < 300 or image.info.get("Description") != self.digest:
                raise ValueError("PNG resolution or table binding failed")
            pixels = image.convert("L")
            w, h = pixels.size
            edges = ((0, 0, w, 2), (0, 0, 2, h), (w-2, 0, w, h), (0, h-2, w, h))
            if pixels.getextrema()[0] >= 150 or any(pixels.crop(box).getextrema()[0] <= 248 for box in edges):
                raise ValueError("Blank PNG or ink on the outer canvas edge")
        return raw, out.getvalue()


def interval(values):
    if len(values) < 2:
        return None
    try:
        from scipy.stats import t
    except ImportError:
        return None
    mean = stat.fmean(values)
    half = float(t.ppf(.975, len(values)-1)) * stat.stdev(values) / math.sqrt(len(values))
    return [mean-half, mean+half]


def spread(values):
    lo, hi = min(values), max(values)
    margin = .08 * (hi-lo) if hi > lo else .05 * (abs(lo) or 1.)
    return lo-margin, hi+margin


def axis(canvas, limits, start, end, baseline, far, vertical=True, ticks=5, positions=None):
    lo, hi = limits

    def convert(value):
        return start + (end-start) * ((value-lo) / (hi-lo))

    if positions is None:
        positions = [lo + (hi-lo) * i / ticks for i in range(ticks + 1)]
    for value in positions:
        position = convert(value)
        label = format(value, ".5g")
        if vertical:
            canvas.line(baseline, position, far, position)
            canvas.text(baseline-13, position+5, label, 13, MUTED, "end", limit=84)
        else:
            canvas.line(position, baseline, position, far)
            canvas.text(position, baseline+24, label, 13, MUTED, "middle", limit=86)
    return convert


def error_bar(c, x, scale, mean, ci, key):
    if ci:
        a, b = map(scale, ci)
        c.line(x, a, x, b, ORANGE, 2, f"ci-{key}")
        for ypos in (a, b):
            c.line(x-8, ypos, x+8, ypos, ORANGE, 2)
    c.dot(x, scale(mean), f"mean-{key}", ORANGE, 6)


def grouped(records, arms, spec, fit, digest, ylabel):
    groups = defaultdict(list)
    for row in records:
        groups[row["arm"]].append(row)
    levels = [a for a in arms if a in groups] + sorted(set(groups) - set(arms))
    labels = [wrap(a, 21) for a in levels]
    w = max(960, 174 + 215 * len(levels))
    bottom = 476
    c = Canvas(w, bottom + 121 + 18 * max(map(len, labels)), records, digest)
    tested = fit.get("primary", {}).get("welch", fit)
    test = tested.get("method", "Response by group").replace("_", " ")
    subtitle = test + ("     p = " + fmt(tested.get("p")) if test != "describe" else "")
    c.heading(spec.get("figure_title") or "Response by group", subtitle)
    c.text(112, 125, ylabel, 16, bold=True, limit=w-170)
    values = [[r["value"] for r in groups[a]] for a in levels]
    indexed = fit.get("groups_by_arm", {})
    intervals = [indexed[a]["interval"] if "interval" in indexed.get(a, {}) else interval(v)
                 for a, v in zip(levels, values)]
    full = [v for s in values + [ci for ci in intervals if ci] for v in s]
    sy = axis(c, spread(full), bottom, 146, 112, w-45)
    step = (w-157) / len(levels)
    for i, (arm, vals, ci, label) in enumerate(zip(levels, values, intervals, labels)):
        x = 112 + (i+.5) * step
        color = COLORS[i % len(COLORS)]
        q1, median, q3 = stat.quantiles(vals, n=4, method="inclusive") if len(vals)>1 else vals*3
        c.rect(x-28, sy(q3), 56, sy(q1)-sy(q3), "#dcebe6", f"iqr-{i}")
        for level in (q1, q3):
            c.line(x-28, sy(level), x+28, sy(level), TEAL, 1.3)
        c.line(x-28, sy(median), x+28, sy(median), INK, 2.5, f"median-{i}")
        error_bar(c, x+55, sy, stat.fmean(vals), ci, i)
        for j, r in enumerate(groups[arm]):
            offset = ((j+1)*.61803398875 % 1 - .5) * 39
            c.dot(x-54+offset, sy(r["value"]), "observation-" + str(r["record"]),
                  WHITE if r.get("tail") else color, 3.2 if len(vals)>100 else 5, color if r.get("tail") else WHITE)
        c.text(x, bottom+26, f"n = {len(vals)}", 15, TEAL, "middle", True)
        for j, part in enumerate(label):
            c.text(x, bottom+48+18*j, part, 14, INK, "middle", limit=step-16)
    if spec.get("arm") and levels != ["Observed"]:
        c.text((w+67)/2, c.h-56, spec["arm"], 15, INK, "middle", True, limit=w-160)
    note = "Points show individual plots. Boxes span the IQR with a median line. Orange marks show means"
    note += " and 95% CIs where estimable." if any(intervals) else "."
    if any(r.get("tail") for r in records):
        note += " Open points mark sensitivity exclusions."
    c.text(38, c.h-22, note, 13, MUTED, limit=w-76)
    return c


def ranks(values):
    positions = defaultdict(list)
    for i, v in enumerate(sorted(values), 1):
        positions[v].append(i)
    averages = {v: stat.fmean(indices) for v, indices in positions.items()}
    return [averages[v] for v in values]


def trend(xs, ys):
    mx, my = stat.fmean(xs), stat.fmean(ys)
    denominator = math.fsum((x-mx)**2 for x in xs)
    slope = math.fsum((x-mx)*(y-my) for x, y in zip(xs, ys))/denominator if denominator else 0.
    return [my + slope*(x-mx) for x in xs]


def scatter(records, fit, digest, ylabel):
    c = Canvas(980, 613, records, digest)
    mode = fit["method"]
    ys = [r["value"] for r in records]
    if mode == "ols":
        xs = fit["fitted"]
        title = "Observed vs predicted"
        stats = "     ".join(s + " = " + fmt(fit.get(k)) for s, k in
                             [("R²", "r_squared"), ("Adj R²", "adj_r_squared"), ("RMSE", "rmse")])
        xlabel, ylabel = "Predicted " + ylabel, "Observed " + ylabel
        xlim = ylim = spread(xs + ys)
        a, b = xlim
        low, high = a, b
        note = "The orange line shows 1:1 agreement. Red points exceed the Cook's D threshold."
        tag = "reference-1-to-1"
    else:
        xs = [r["x"] for r in records]
        ranked = mode == "spearman"
        if ranked:
            xs, ys = ranks(xs), ranks(ys)
        title = mode.capitalize() + " correlation"
        stats = ("rho" if ranked else "r") + " = " + fmt(fit.get("estimate"))
        stats += "     p = " + fmt(fit.get("p")) + "     " + str(fit.get("p_method") or "unavailable")
        xlabel = ("Rank of " if ranked else "") + fit["x"]
        ylabel = ("Rank of " if ranked else "") + fit["y"]
        line = trend(xs, ys)
        xlim, ylim = spread(xs), spread(ys + line)
        a, b = min(xs), max(xs)
        low, high = line[xs.index(a)], line[xs.index(b)]
        note = ("Tied values use average ranks. The line fits paired ranks." if ranked else
                "The line shows the least squares trend over the observed range.")
        tag = "rank-trend" if ranked else "linear-trend"
    c.heading(title, stats)
    c.text(112, 125, ylabel, 16, bold=True, limit=812)
    sx = axis(c, xlim, 112, 910, 491, 146, False)
    sy = axis(c, ylim, 491, 146, 112, 910)
    c.line(sx(a), sy(low), sx(b), sy(high), ORANGE, 2.2, tag)
    influential = set(fit.get("influential_ids", []))
    for x, y, r in zip(xs, ys, records):
        c.dot(sx(x), sy(y), "observation-" + str(r["record"]),
              "#ab2e35" if r["id"] in influential else BLUE, 3.5 if len(records)>200 else 5.2)
    c.text(511, 553, xlabel, 16, INK, "middle", True, limit=816)
    c.text(38, 590, note, 14, MUTED, limit=901)
    return c


def paired(records, fit, digest, ylabel):
    c = Canvas(960, 578, records, digest)
    c.heading("Paired change", fit["method"].replace("_", " ") + "     p = " + fmt(fit.get("p")))
    values = [r["value"] for r in records]
    mean, ci = stat.fmean(values), interval(values)
    c.text(112, 125, "Paired readings", 16, bold=True)
    c.text(636, 125, ylabel, 16, bold=True, limit=277)
    sy = axis(c, spread([r[k] for r in records for k in ("before", "after")]), 464, 147, 112, 487)
    dy = axis(c, spread([0.] + values + (ci or [])), 464, 147, 636, 915)
    c.line(636, dy(0), 915, dy(0), MUTED, 1.2)
    for i, r in enumerate(records):
        color = TEAL if r["value"] >= 0 else BLUE
        offset = (i*.61803398875 % 1 - .5) * 20
        c.line(163+offset, sy(r["before"]), 437+offset, sy(r["after"]), color, 1.2,
               "observation-" + str(r["record"]))
        for x, key in ((163, "before"), (437, "after")):
            c.dot(x+offset, sy(r[key]), None, color)
        c.dot(727+2*offset, dy(r["value"]), None, color)
    error_bar(c, 831, dy, mean, ci, "change")
    for x, label in ((163, "Before"), (437, "After"), (727, "Changes"), (831, "Mean")):
        c.text(x, 494, label, 14, INK, "middle", True)
    note = "Mean after − before = " + fmt(mean)
    if ci:
        note += "     95% CI [" + fmt(ci[0]) + ", " + fmt(ci[1]) + "]"
    c.text(38, 550, note + "     Tested pairs only.", 15, MUTED, limit=884)
    return c

def shade(value):
    if value is None:
        return "#e5e8e9"
    deep = (2, 103, 95) if value >= 0 else (176, 63, 25)
    amount = min(abs(value), 1.)
    return "#" + "".join(f"{round(p*(1-amount) + q*amount):02x}" for p, q in zip((249,250,246), deep))


def matrix(records, fit, digest):
    cols = fit["columns"]
    labels = [wrap(col, 26) for col in cols]
    count = len(cols)
    cell = 49 if count <= 17 else 40 if count <= 35 else 26
    height = max(cell, 15 * max(map(len, labels)) + 12)
    w = max(950, 338 + count * cell)
    x0, y0 = (w - cell*count + 233) / 2, 153
    bottom = y0 + count*height
    c = Canvas(w, bottom+140, records, digest)
    c.heading("Feature correlations", "Pearson r above the diagonal     Spearman rho below     Pairwise complete observations")
    for i, label in enumerate(labels):
        y = y0 + height*i
        for j, part in enumerate(label):
            c.text(x0-50, y+height/2+5 + 15*(j-(len(label)-1)/2), part, 13,
                   INK, "end", limit=211)
        c.text(x0-14, y+height/2+5, i+1, 13, TEAL, "end", True)
        c.text(x0+cell*(i+.5), y0-13, i+1, 13, TEAL, "middle", True, limit=cell-3)
        for j in range(count):
            mode = "pearson" if i <= j else "spearman"
            value = fit[mode + "_matrix"][i][j]
            x = x0 + cell*j
            c.rect(x, y, cell-1, height-1, shade(value), f"{mode}-{i}-{j}")
            label = "NA" if value is None else f"{value:.2f}"
            if cell >= 39:
                c.text(x+cell/2, y+height/2+4, label, 12,
                       WHITE if value is not None and abs(value) >= .65 else INK, "middle", limit=cell-4)
    c.text(40, bottom+34, "Correlation", 14, bold=True)
    for i in range(9):
        x = 149+i*40
        c.rect(x, bottom+19, 40, 16, shade((i-4)/4))
    for x, val in ((149, "−1"), (329, "0"), (509, "+1")):
        c.text(x, bottom+54, val, 12, MUTED, "middle")
    c.rect(565, bottom+19, 16, 16, shade(None))
    c.text(591, bottom+33, "Not estimable", 14, MUTED)
    c.text(40, bottom+86, "Completeness by input record", 14, bold=True)
    step = (w-80) / len(records)
    for i, row in enumerate(records):
        present = sum(v is not None for v in row["x"])
        c.rect(40+step*i, bottom+98, step, 13, shade(present/count), "observation-" + str(row["record"]))
    return c


def response(records, arms, spec, fit, digest):
    mode = fit.get("method")
    reading = spec.get("reading") or fit.get("reading") or "Response"
    unit = spec.get("unit")
    ylabel = f"{reading} ({unit})" if unit and reading != unit else reading
    if not records:
        c = Canvas(960, 270, records, digest)
        c.heading(spec.get("figure_title", "Field observations"), "No estimable observations")
    elif mode == "exploratory" and fit.get("columns") and fit.get("pearson_matrix"):
        c = matrix(records, fit, digest)
    elif (mode in ("pearson", "spearman") and fit.get("x") and fit.get("y")
          or mode == "ols" and fit.get("fitted")):
        c = scatter(records, fit, digest, ylabel)
    elif mode in ("paired_t", "wilcoxon"):
        c = paired(records, fit, digest, ylabel)
    else:
        c = grouped(records, arms or [], spec, fit, digest, ylabel)
    return c.finish("observation-")


def residuals(records, fit):
    mode = fit.get("method")
    values = [r["value"] for r in records]
    if mode == "ols" and fit.get("residuals"):
        return fit["residuals"], "Residuals from the fitted model"
    if mode in ("pearson", "spearman"):
        xs = [r["x"] for r in records]
        if mode == "spearman":
            xs, values = ranks(xs), ranks(values)
        fitted = trend(xs, values)
        note = "Deviations from the rank trend" if mode == "spearman" else "Deviations from the linear trend"
    elif mode == "exploratory":
        values = [sum(x is not None for x in r["x"]) for r in records]
        fitted = [stat.fmean(values)] * len(records)
        note = "Per-record counts of available features, centered at their mean"
    else:
        groups = defaultdict(list)
        for r in records:
            groups[r["arm"]].append(r["value"])
        averages = {k: stat.fmean(v) for k, v in groups.items()}
        fitted = [averages[r["arm"]] for r in records]
        note = "Deviations from group means" if len(groups)>1 else "Deviations from the sample mean"
    return [y-mu for y, mu in zip(values, fitted)], note


def diagnostics(records, digest, fit):
    c = Canvas(1120, 517, records, digest)
    n = len(records)
    if not n:
        c.heading("Residual diagnostics", "No estimable observations")
        return c.finish("order-", "quantile-")
    series, note = residuals(records, fit)
    high = set(fit.get("influential_ids", []))
    c.heading("Residual diagnostics", note)
    normal = [stat.NormalDist().inv_cdf((i+.5)/n) for i in range(n)]
    extent = max(map(abs, series)) or 1.
    rank = sorted(range(n), key=series.__getitem__)
    for name, left, positions, indices, title in (
            ("order", 111, list(range(1, n+1)), range(n), "Residual by record order"),
            ("quantile", 667, normal, rank, "Normal quantile comparison")):
        right = left + 376
        c.text(left, 126, title, 16, bold=True)
        sy = axis(c, (-1.12*extent, 1.12*extent), 399, 151, left, right, ticks=4)
        ticks = sorted({round(1 + i*(n-1)/4) for i in range(5)}) if name == "order" else None
        sx = axis(c, spread(positions), left, right, 399, 151, False, ticks=4, positions=ticks)
        c.line(left, sy(0.), right, sy(0.), MUTED, 1.2)
        if name == "quantile" and n>1:
            # First and third quartiles define the reference without letting
            # one large residual dictate the line through the center.
            q1, _, q3 = stat.quantiles(series, n=4, method="inclusive")
            slope = (q3-q1)/(2*stat.NormalDist().inv_cdf(.75))
            lo, hi = min(positions), max(positions)
            center = (q1+q3)/2
            if slope:
                lo, hi = max(lo, (-extent-center)/slope), min(hi, (extent-center)/slope)
            c.line(sx(lo), sy(center+lo*slope), sx(hi), sy(center+hi*slope), MUTED, 1.2, "qq-reference")
        for v, j in zip(positions, indices):
            row = records[j]
            flagged = row["id"] in high
            color = "#b93422" if flagged else (TEAL if name == "order" else BLUE)
            c.dot(sx(v), sy(series[j]), f'{name}-{row["record"]}', color,
                  5.5 if flagged else 3.3 if n>100 else 4.5)
            if flagged:
                ET.SubElement(c.svg[-1], "title").text = f"High Cook's D — {row['id']}"
        c.text((left+right)/2, 453, "Observation order" if name == "order" else "Theoretical normal quantile",
               14, INK, "middle")
    if fit.get("cook_threshold") is not None:
        note = "Red points show Cook's D > " + fmt(fit["cook_threshold"]) + f"  (4/n).   Flagged plots = {len(high)}."
    else:
        note = "Both panels use the exact tested records. The quantile line joins the first and third quartiles."
    c.text(38, 493, note, 14, MUTED, limit=1044)
    return c.finish("order-", "quantile-")
