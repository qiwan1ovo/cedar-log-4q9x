import sys
sys.dont_write_bytecode = True

import argparse
import importlib.util
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import statistics
import tempfile
import warnings
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)
_print = importlib.util.spec_from_file_location("plate_review", Path(__file__).with_name("plate_review.py"))
proof = importlib.util.module_from_spec(_print)
_print.loader.exec_module(proof)

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "chart-encoding.schema.json"
COLORS = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000")
MARKS = ("o", "s", "^", "D", "v", "P", "X", "h")
HATCHES = ("///", "\\\\\\", "...", "xx", "++", "oo", "||", "--")
DASHES = ("-", "--", "-.", ":", (0, (7, 2)), (0, (2, 2, 5, 2)), (0, (5, 2, 1, 2, 1, 2)), (0, (1, 3)))
EDGE = "#182730"
SQL_EXT = {".db", ".sqlite", ".sqlite3", ".db3"}
MISSING = {"", "NA", "N/A", "NAN", "NULL", "ND", "<LOD", "-999"}
CATEGORY = re.compile(r"(cultivar|variety|genotype|treatment|strain|group|factor|batch|class|replicate|"
                      r"品种|处理|批次|基因型|(?:^|[_\W])(?:code|id|plot|block|rep)(?:$|[_\W]))", re.I)
SUFFIXES = {"svg": ".svg", "png": ".png", "pdf": ".pdf", "caption": ".caption.txt", "points": ".points.json"}


class Incomplete(Exception):
    """A required output or an integrity check needs attention."""


def demand(condition, detail, exception=ValueError):
    if not condition:
        raise exception(detail)


def distinct(items):
    values = {}
    for key, val in items:
        demand(key not in values, "Duplicate JSON property " + key)
        values[key] = val
    return values


def read(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=distinct,
                      parse_constant=lambda v: int(v))


def serialize(record):
    return (json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")


def store_bytes(dest, payload):
    delivery.atomic_write(dest, payload if isinstance(payload, bytes) else serialize(payload))


def beneath(root, relative):
    demand(isinstance(relative, str) and not re.search(r"[:\\\x00-\x1f]", relative),
           "Use forward slashes in relative filenames")
    path = root
    for part in relative.split("/"):
        demand(part not in {"", ".", ".."} and not part.endswith((" ", ".")), "Invalid path " + relative)
        path /= part
        demand(not path.is_symlink() and path.resolve().is_relative_to(root), "Unsafe path " + relative)
    return path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    manifest = {}
    for item in sorted(root.rglob("*")):
        demand(not item.is_symlink(), "Linked inputs are unsupported")
        if item.is_file():
            key = item.relative_to(root).as_posix()
            h = hashlib.sha256()
            with beneath(root, key).open("rb") as f:
                for block in iter(lambda: f.read(1048576), b""):
                    h.update(block)
            manifest[key] = h.hexdigest()
    return manifest


def requirements(case):
    return delivery.requirements(case.get("output_contract", {}))


def check_spec(spec):
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    error = next(Draft202012Validator(read(SCHEMA)).iter_errors(spec), None)
    if error:
        raise ValueError(f"{error.json_path} {error.message}")


def complete_plan(spec, tables, case=None):
    """Apply display defaults without guessing channels or replacing a stated sample size."""
    spec = delivery.normalize_plan(spec, case or {})
    check_spec(spec)
    spec.setdefault("responses", {})
    for number, plot in enumerate(spec["plots"], 1):
        feed = plot["feed"]
        choices = [rel for name, rel in tables if name == feed["file"]]
        if "relation" not in feed:
            demand(len(choices) == 1, "Select one inventoried relation in " + feed["file"])
            feed["relation"] = choices[0]
        key = feed["file"], feed["relation"]
        demand(key in tables, "Choose an inventoried file and exact SQLite relation")
        x, y = plot["horizontal"], plot.setdefault("vertical", None)
        plot.setdefault("stem", "crop" if number == 1 else f"crop{number}")
        plot.setdefault("split", None)
        plot.setdefault("origin", 0)
        plot.setdefault("palette", "Okabe-Ito")
        plot.setdefault("dpi", 320)
        plot.setdefault("whiskers", "none")
        plot.setdefault("xlabel", x + " / " + plot["split"] if plot["split"] and
                        plot["mode"] in ("bar", "strip", "count") else x)
        plot.setdefault("ylabel", y or ("Observations" if plot["mode"] == "count" else "Cumulative fraction"))
        plot.setdefault("headline", f"{y} by {x}" if y else f"Distribution of {x}")
        plot.setdefault("names", {})
        if "N" not in plot:
            plot["N"] = len(observations(plot, tables[key])[0])
    check_spec(spec)
    return spec


def text_table(path):
    with io.StringIO(delivery.read_text(path), newline="") as stream:
        reader = csv.reader(stream, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
        columns = next(reader, [])
        rows = []
        for row in reader:
            if not row:
                row = [""] * len(columns)
            demand(len(row) == len(columns), f"Ragged data in {path.name}, line {reader.line_num}")
            rows.append((reader.line_num, dict(zip(columns, row))))
    demand(columns and all(c.strip() for c in columns) and len(set(columns)) == len(columns),
           "Missing or duplicate headers in " + path.name)
    return columns, rows


def sqlite_tables(path):
    # immutable prevents SQLite creating shared-memory sidecars. Require a closed snapshot.
    for ending in ("-wal", "-journal"):
        log = path.with_name(path.name + ending)
        demand(not log.exists() or not log.stat().st_size, "Supply a checkpointed SQLite snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        demand(db.execute("PRAGMA query_only").fetchone()[0] == 1, "Read-only guard failed")
        db.execute("PRAGMA trusted_schema=OFF")
        schema = db.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        for table, ddl in schema:
            if table.lower().startswith("sqlite_") or re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl or "", re.I):
                continue
            quoted = '"' + table.replace('"', '""') + '"'
            cols = [c[0] for c in db.execute("SELECT * FROM " + quoted + " LIMIT 0").description]
            order = ", ".join(str(i + 1) for i in range(len(cols)))
            query = "SELECT * FROM " + quoted + " ORDER BY " + order
            rows = []
            for i, values in enumerate(db.execute(query), 1):
                tokens = ["" if v is None else str(v) if not isinstance(v, bytes) else "<BLOB>" for v in values]
                rows.append((i, dict(zip(cols, tokens))))
            yield table, cols, rows


def missing(token):
    text = token.strip().upper().replace("−", "-")
    if text in MISSING:
        return True
    try:
        return float(text) == -999
    except (ValueError, OverflowError):
        return False


def decimal_value(token):
    if missing(token):
        return None
    try:
        n = float(token.replace("−", "-"))
    except (ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def characterize(columns, rows):
    stats = {}
    for col in columns:
        values = [r[col] for _, r in rows]
        observed = [v for v in values if not missing(v)]
        numbers = [decimal_value(v) for v in observed]
        numeric = sum(x is not None for x in numbers)
        coded = bool(CATEGORY.search(col))
        if not coded and observed and numeric == len(observed):
            coded = (len(set(observed)) <= 6 and all(x.is_integer() for x in numbers)
                     and any(re.fullmatch(r"0\d+", v) for v in observed))
        # An unnamed repeated integer factor is a candidate, not proof of a continuous scale.
        values_set = set(numbers)
        consecutive = (numeric == len(observed) and 2 <= len(values_set) <= 8
                       and len(observed) >= 2 * len(values_set) and min(values_set) in (0, 1)
                       and all(x.is_integer() for x in numbers)
                       and max(values_set) - min(values_set) + 1 == len(values_set))
        quantitative = re.search(r"day|time|week|dose|hour|temp|spad|yield|age|日|天|小时|温度|浓度", col, re.I)
        coded = coded or bool(consecutive and not quantitative)
        stats[col] = {"measured": numeric, "missing": len(values) - len(observed),
                      "distinct": len(set(observed)), "coded": coded,
                      "nonnumeric": len(observed) - numeric}
    return stats


def survey(raw, fingerprints):
    catalog = {}
    for name in fingerprints:
        path = raw / name
        ext = path.suffix.lower()
        if ext in SQL_EXT:
            tables = sqlite_tables(path)
        elif ext in {".csv", ".tsv"}:
            tables = [(None, *text_table(path))]
        else:
            continue
        for relation, columns, rows in tables:
            catalog[name, relation] = (columns, rows, characterize(columns, rows))
    demand(catalog, "No CSV, TSV or ordinary SQLite table was found")
    return catalog


def observations(plot, table):
    columns, rows, stats = table
    x, y, hue, mode = (plot[k] for k in ("horizontal", "vertical", "split", "mode"))
    channels = [v for v in (x, y, hue) if v is not None]
    demand(set(channels) <= set(columns), "Column selection is absent from the chosen table")
    demand(len(set(channels)) == len(channels), "Each channel requires a distinct column")
    categorical = mode in {"bar", "strip", "count"}
    for key in (None if categorical else x, y):
        if key is not None:
            demand(not stats[key]["coded"], f"{key} is a code or identifier, not a measurement")
            demand(stats[key]["measured"], "No finite observations in " + key)
    included, excluded, pairs = [], [], {}
    for ordinal, row in rows:
        bad = {}
        for col in channels:
            value = row[col]
            if missing(value):
                bad[col] = {"kind": "missing", "token": value}
            elif (col == y or (col == x and not categorical)) and decimal_value(value) is None:
                bad[col] = {"kind": "invalid_number", "token": value}
        if bad:
            excluded.append({"record": ordinal, "causes": bad})
            continue
        band = row[x] if categorical else row[hue] if hue else "All"
        if hue and categorical:
            group = row[x], row[hue]
            band = " / ".join(group)
            demand(pairs.setdefault(band, group) == group, "Ambiguous combined category labels")
        included.append({"record": ordinal, "x": row[x] if categorical else decimal_value(row[x]),
                         "y": decimal_value(row[y]) if y else None,
                         "band": band})
    demand(included, "No complete observations")
    return included, excluded


def draft(catalog, required):
    choices = [(key, tbl) for key, tbl in catalog.items() if tbl[1] and
               any(s["missing"] < len(tbl[1]) for s in tbl[2].values())]
    demand(choices, "The available tables contain no observations")
    (name, relation), table = choices[0]
    headers, rows, stats = table
    measured = [k for k in headers if stats[k]["measured"] and not stats[k]["coded"]]
    factors = [k for k in headers if k not in measured and 0 < stats[k]["distinct"] <= len(COLORS)]
    factors.sort(key=lambda k: (not stats[k]["coded"], stats[k]["distinct"]))
    if factors and measured:
        mode, x, y = "strip", factors[0], measured[0]
    elif len(measured) >= 2:
        mode, x, y = "scatter", measured[0], measured[1]
    elif measured:
        mode, x, y = "ecdf", measured[0], None
    else:
        mode, x, y = "count", (factors or [k for k in headers if stats[k]["distinct"]])[0], None
    plot = {"feed": {"file": name, "relation": relation}, "mode": mode,
            "horizontal": x, "vertical": y, "split": None, "whiskers": "none", "origin": 0,
            "palette": "Okabe-Ito", "dpi": 320, "stem": "crop", "xlabel": x,
            "ylabel": y or ("Observations" if mode == "count" else "Cumulative fraction"),
            "headline": f"{y} by {x}" if y else f"Distribution of {x}"}
    names = {}
    for kind, ending in SUFFIXES.items():
        matches = [p for p in required if p.lower().endswith(ending)]
        if kind == "caption" and not matches:
            matches = [p for p in required if p.lower().endswith((".txt", ".md"))]
        if len(matches) == 1:
            names[kind] = matches[0]
    if names:
        plot["names"] = names
    plot["N"] = len(observations(plot, table)[0])
    return {"plots": [plot], "responses": {}}


def uncertainty(values, whiskers):
    if whiskers == "none":
        return None
    demand(len(values) > 1, f"{whiskers} needs at least two observations per displayed estimate")
    sd = statistics.stdev(values)
    if whiskers == "SD":
        return sd
    se = sd / math.sqrt(len(values))
    if whiskers == "SE":
        return se
    try:
        from scipy.stats import t
    except (ImportError, OSError):
        return se * proof.t975(len(values) - 1)
    return se * float(t.ppf(0.975, len(values) - 1))


def derive(plot, table, fingerprint):
    rows, excluded = observations(plot, table)
    n, mode = len(rows), plot["mode"]
    demand(n == plot["N"], f"Declared N={plot['N']} but {n} complete records were found")
    buckets = defaultdict(list)
    for item in rows:
        buckets[item["band"]].append(item)
    demand(len(buckets) <= len(COLORS), "Split more than eight groups into separate panels")
    if mode == "strip":
        ordinates = [item["y"] for item in rows]
        close = (max(ordinates) - min(ordinates)) * .045
    bands = []
    for i, (label, observations_here) in enumerate(buckets.items()):
        values = [point["y"] for point in observations_here]
        glyphs = []
        if mode == "count":
            glyphs.append([i, len(values), None, len(values)])
        elif mode == "bar":
            glyphs.append([i, statistics.fmean(values), uncertainty(values, plot["whiskers"]), len(values)])
        elif mode == "strip":
            # Center isolated points. Spread only local collisions, avoiding a
            # spurious left-to-right rise across each class of observations.
            clusters = []
            for value in sorted(values):
                if not clusters or value - clusters[-1][-1] > close:
                    clusters.append([])
                clusters[-1].append(value)
            for cluster in clusters:
                step = min(.028 * len(buckets), .64 / max(1, len(cluster) - 1))
                slots = sorted(range(len(cluster)), key=lambda k: abs(2*k - len(cluster) + 1))
                for slot, y in zip(slots, cluster):
                    x = i + step * (slot - (len(cluster) - 1) / 2)
                    glyphs.append([x, y, None, 1])
        elif mode == "trend":
            grouped = defaultdict(list)
            for record in observations_here:
                grouped[record["x"]].append(record["y"])
            demand(len(grouped) >= 2, "Each trend needs at least two different ordered coordinates")
            for x, series in sorted(grouped.items()):
                glyphs.append([x, statistics.fmean(series), uncertainty(series, plot["whiskers"]), len(series)])
        elif mode == "scatter":
            glyphs = [[p["x"], p["y"], None, 1] for p in observations_here]
        elif mode == "ecdf":
            counts = Counter(p["x"] for p in observations_here)
            cumulative = 0
            for x, count in sorted(counts.items()):
                cumulative += count
                glyphs.append([x, cumulative / len(observations_here), None, count])
        symbol = HATCHES[i] if mode in ("bar", "count") else MARKS[i]
        bands.append({"label": label, "n": len(observations_here), "color": COLORS[i],
                      "redundancy": symbol, "glyphs": glyphs})
    return {"feed": plot["feed"], "source_sha256": fingerprint, "mode": mode, "N": n,
            "whiskers": plot["whiskers"], "included": rows, "excluded": excluded,
            "glyph_order": ["x", "y", "half_width", "n"], "bands": bands}


def describe(plot, evidence):
    mode = plot["mode"]
    summary = {
        "strip": "Each marker represents one record. Horizontal offsets separate records within a class.",
        "count": "Bar height counts records in each class. Bars start at zero.",
        "bar": "Bars show arithmetic means from a zero baseline.",
        "trend": "Markers show arithmetic means at the observed coordinates. Lines connect adjacent measurements.",
        "scatter": "Each marker shows a complete pair of measurements.",
        "ecdf": "Each step gives the fraction of observations at or below its horizontal coordinate."
    }[mode]
    if mode in ("bar", "trend"):
        summary += " " + {"SD": "Whiskers span one sample standard deviation (SD) on either side.",
                          "SE": "Whiskers span one standard error (SE) on either side.",
                          "CI95": "Whiskers show two-sided 95% Student t intervals for the means (CI95).",
                          "none": "No uncertainty intervals are shown."}[plot["whiskers"]]
    labels = ", ".join(f"{b['label']} (n = {b['n']})" for b in evidence["bands"])
    src = plot["feed"]["file"]
    if plot["feed"]["relation"] is not None:
        src += " / " + plot["feed"]["relation"]
    chinese = {"strip": "每个点对应一条记录，横向错开仅用于避免重叠。",
               "count": "柱高表示记录数，柱形从零开始。", "bar": "柱高为算术均值，柱形从零开始。",
               "trend": "同一坐标的点为算术均值，按坐标顺序连线。",
               "scatter": "每个点表示一对完整测量值。", "ecdf": "阶梯表示不超过横轴取值的累计比例。"}[mode]
    interval = {"none": "无误差棒。", "SD": "误差棒为均值上下一个样本标准差。",
                "SE": "误差棒为均值上下一个标准误。",
                "CI95": "误差棒为均值的双侧 95% Student t 置信区间。"}[plot["whiskers"]]
    return (f"{plot['headline']}. {plot['ylabel']} by {plot['xlabel']}. {summary}\n"
            f"N = {evidence['N']} complete records. {labels}. "
            f"Excluded {len(evidence['excluded'])} incomplete or invalid records. "
            f"Source file {src}.\n\n"
            f"{plot['headline']}。横轴为 {plot['xlabel']}，纵轴为 {plot['ylabel']}。{chinese}{interval}\n"
            f"有效记录 N = {evidence['N']}，分组为 {labels}。排除 {len(evidence['excluded'])} 条不完整或无效记录。"
            f"数据来自 {src}。\n").encode("utf-8")


def tone(color):
    rgb = [int(color[i:i+2], 16) for i in (1, 3, 5)]
    return round(sum(c * w for c, w in zip(rgb, (.299, .587, .114))), 1)


def bar_ink(color):
    return "#FFFFFF" if tone(color) < 110 else EDGE


def render(plot, evidence, work):
    cache = beneath(work, "font-cache")
    cache.mkdir(exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(cache)
    try:
        import matplotlib as mpl
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib import font_manager
    except (ImportError, OSError):
        return proof.draft_svg(plot, evidence), None, None
    cfg = {"pdf.fonttype": 42, "svg.fonttype": "none", "svg.hashsalt": "plotgrain-1", "text.usetex": False,
           "font.family": ["DejaVu Sans"], "font.size": 10.5,
           "axes.labelcolor": EDGE, "axes.edgecolor": EDGE, "text.color": EDGE,
           "xtick.color": EDGE, "ytick.color": EDGE, "hatch.linewidth": 0.9,
           "axes.spines.right": False, "axes.spines.top": False, "axes.unicode_minus": True}
    if "text.parse_math" in mpl.rcParams:
        cfg["text.parse_math"] = False
    faces = {f.name for f in font_manager.fontManager.ttflist}
    for face in ("Noto Sans CJK SC", "Microsoft YaHei", "SimHei", "WenQuanYi Zen Hei"):
        if face in faces:
            cfg["font.family"].append(face)
            break
    with mpl.rc_context(cfg), warnings.catch_warnings():
        warnings.filterwarnings("error", message=r"Glyph .* missing from .*")
        fig = Figure(figsize=(7.5, 4.8), dpi=100, facecolor="white")
        FigureCanvasAgg(fig)
        ax = fig.subplots()
        bands, mode = evidence["bands"], plot["mode"]
        ax.set_axisbelow(True)
        ax.yaxis.grid(True, color="#D9E2E7", linewidth=0.65)
        ax.tick_params(length=3.5, pad=5, width=0.8)
        title = ax.set_title(plot["headline"], loc="left", fontweight="bold", fontsize=14, pad=18)
        sample = ax.set_title(f"N = {evidence['N']}", loc="right", fontsize=10, pad=18)
        ax.set_xlabel(plot["xlabel"], labelpad=10)
        ax.set_ylabel(plot["ylabel"], labelpad=11)
        all_bounds = [0.0]
        for i, b in enumerate(bands):
            xs, ys, errs, _ = zip(*b["glyphs"])
            color = b["color"]
            if mode in {"bar", "count"}:
                artist = ax.bar(xs, ys, width=0.60, bottom=0, color=color, edgecolor=bar_ink(color),
                                linewidth=1, hatch=b["redundancy"])[0]
                all_bounds.extend([ys[0] - (errs[0] or 0), ys[0] + (errs[0] or 0)])
            else:
                style = DASHES[i] if mode in ("trend", "ecdf") else "none"
                if mode == "ecdf":
                    xs, ys = (xs[0], *xs), (0, *ys)
                artist, = ax.plot(xs, ys, color=color, marker=b["redundancy"], markersize=7.5,
                                  markeredgewidth=1.1, markeredgecolor=EDGE, linestyle=style,
                                  linewidth=1.7, label=b["label"], zorder=3,
                                  drawstyle="steps-post" if mode == "ecdf" else "default")
            artist.set_gid("grain-band-" + str(i))
            if errs[0] is not None:
                bars = ax.errorbar(xs, ys, yerr=errs, fmt="none", capsize=5,
                                   ecolor=EDGE, elinewidth=1.4, capthick=1.4, zorder=5)
                bars[2][0].set_gid("grain-error-" + str(i))
        if mode in ("count", "bar", "strip"):
            ticks = [b["label"] for b in bands]
            ax.set_xticks(range(len(ticks)))
            rotate = max(map(len, ticks)) > 12 or sum(map(len, ticks)) > 62
            ax.set_xticklabels(ticks, rotation=32 if rotate else 0, ha="right" if rotate else "center")
            ax.set_xlim(-0.58, len(ticks) - 0.42)
        else:
            ax.margins(x=0.065, y=0.10)
            if plot["split"]:
                ax.legend(frameon=False, loc="upper left", bbox_to_anchor=(1.015, 1),
                          borderaxespad=0, title=plot["split"])
        if mode in ("count", "bar"):
            ax.axhline(0, color=EDGE, linewidth=1.1, gid="grain-origin")
            lo, hi = min(all_bounds), max(all_bounds)
            ax.set_ylim(lo * 1.14, hi * 1.14 if hi else (1 if lo == 0 else 0))
        elif mode == "ecdf":
            ax.set_ylim(-0.03, 1.05)
        fig.tight_layout(pad=1.65)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        demand(not title.get_window_extent(renderer).overlaps(sample.get_window_extent(renderer)),
               "Shorten the headline to leave room for the sample size")
        labels = [t.get_window_extent(renderer) for t in ax.get_xticklabels() if t.get_visible()]
        demand(not any(a.overlaps(b) for a, b in zip(labels, labels[1:])),
               "Horizontal labels overlap. Shorten labels or split this figure")
        framed = ax.get_tightbbox(renderer)
        demand(framed.xmin >= -1 and framed.ymin >= -1 and framed.xmax <= fig.bbox.width+1
               and framed.ymax <= fig.bbox.height+1, "Figure text exceeds the canvas")
        ylabels = [t.get_window_extent(renderer) for t in ax.get_yticklabels() if t.get_visible()]
        demand(not any(a.overlaps(b) for a, b in zip(ylabels, ylabels[1:])), "Vertical labels overlap")
        svg, png, pdf = io.BytesIO(), io.BytesIO(), io.BytesIO()
        fig.savefig(svg, format="svg", metadata={"Date": None, "Creator": "Plotgrain"})
        # PNG stores an integer number of pixels per metre. Avoid rounding below 300 DPI.
        fig.savefig(png, format="png", dpi=max(301, plot["dpi"]), pil_kwargs={"compress_level": 2},
                    metadata={"Software": "Plotgrain"})
        fig.savefig(pdf, format="pdf", metadata={"CreationDate": None, "ModDate": None, "Creator": "Plotgrain"})
        fig.clear()
    return svg.getvalue(), png.getvalue(), pdf.getvalue()


def examine(plot, evidence, svg, png, notices):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Install Pillow for image verification") from exc
    with Image.open(io.BytesIO(png)) as image:
        demand(image.format == "PNG" and image.n_frames == 1, "Expected a static PNG")
        nominal = max(301, plot["dpi"])
        dpi = image.info.get("dpi", (0, 0))
        demand(min(dpi) >= 300 and all(abs(d - nominal) < .03 for d in dpi), "PNG resolution is incorrect")
        demand(all(abs(q * nominal - actual) <= 1 for q, actual in zip((7.5, 4.8), image.size)),
               "PNG physical dimensions changed")
        gray = image.convert("L")
        low, high = gray.getextrema()
        demand(high - low >= 40, "Blank or unreadable PNG")
        if high - low < 120:
            notices.append("Review the PNG grayscale contrast.")
        dimensions = list(image.size)
        ink_box = gray.point([255] * 245 + [0] * 11).getbbox()
        demand(ink_box, "Blank PNG")
        if min(ink_box[0], ink_box[1], image.width - ink_box[2], image.height - ink_box[3]) <= 1:
            notices.append("Inspect ink close to the outer PNG edge.")
    root = ET.fromstring(svg)
    ids = {node.get("id"): node for node in root.iter() if node.get("id")}
    ns = "{http://www.w3.org/2000/svg}"
    demand(root.tag == ns + "svg" and root.find(".//" + ns + "image") is None,
           "A vector plot with editable text is required")
    labels = {"".join(t.itertext()) for t in root.iter(ns + "text")}
    required = {plot["headline"], plot["xlabel"], plot["ylabel"], f"N = {evidence['N']}"}
    if plot["split"] or plot["mode"] in {"strip", "bar", "count"}:
        required.update(b["label"] for b in evidence["bands"])
    demand(required <= labels, f"Missing editable labels: {sorted(required-labels)}")
    bars = plot["mode"] in {"bar", "count"}
    demand(not bars or "grain-origin" in ids, "Missing zero line")
    shapes, pigment = set(), []
    for pos, band in enumerate(evidence["bands"]):
        name = "grain-band-" + str(pos)
        demand(name in ids, "Missing graphical layer " + name)
        group = ids[name]
        markup = ET.tostring(group, encoding="unicode").lower()
        expected = COLORS[pos]
        if bars:
            pattern_id = re.search(r"fill:\s*url\(#([^)]+)\)", markup)
            demand(pattern_id and pattern_id.group(1) in ids, "Bar has no independent hatch")
            mark = ids[pattern_id.group(1)]
            markup += ET.tostring(mark, encoding="unicode").lower()
            edge = bar_ink(expected)
            if abs(tone(expected) - tone(edge)) < 70:
                notices.append("Review the grayscale hatch contrast.")
            correct = expected.lower() in markup
        else:
            ref = next(group.iter(ns + "use"), None)
            demand(ref is not None, "Series has no marker")
            token = ref.get("{http://www.w3.org/1999/xlink}href", ref.get("href", ""))
            mark = ids.get(token.lstrip("#"))
            demand(mark is not None, "Marker is unresolved")
            markup += ET.tostring(mark, encoding="unicode").lower()
            edge = EDGE
            # SVG's initial fill is black. Matplotlib elides that declaration on black markers.
            implicit = expected == "#000000" and "fill:" not in ref.get("style", "") and "fill" not in ref.attrib
            correct = expected.lower() in markup or implicit
        demand(correct and edge.lower() in markup,
               "Unexpected palette or missing high-contrast edge")
        geometry = tuple(p.get("d") for p in mark.iter(ns + "path") if p.get("d"))
        demand(geometry and geometry not in shapes, "Groups share the same grayscale encoding")
        shapes.add(geometry)
        pigment.append(tone(expected))
        demand(("grain-error-" + str(pos) in ids) == (plot["whiskers"] != "none"),
               "Error bars disagree with the declared type")
    return {"dimensions": dimensions, "dpi": round(min(dpi), 3), "live_labels": len(labels),
            "gray_levels": pigment, "distinct_geometries": len(shapes), "png_ink_bounds": list(ink_box)}


def targets(plot):
    paths = {k: plot["stem"] + suffix for k, suffix in SUFFIXES.items()}
    paths.update({k: name for k, name in plot.get("names", {}).items() if k in SUFFIXES})
    for kind, path in paths.items():
        ending = (".txt", ".md") if kind == "caption" else (".json",) if kind == "points" else ("." + kind,)
        demand(path.lower().endswith(ending), "Mismatched extension for " + kind)
    return paths


def products(spec, tables, fingerprints, work, out, verify, notices, manifest=None):
    planned, paths = [], {"result.json"}
    for plot in spec["plots"]:
        feed = plot["feed"]
        key = feed["file"], feed["relation"]
        demand(key in tables, "Choose an inventoried file and exact SQLite relation")
        names = targets(plot)
        for dest in names.values():
            beneath(out, dest)
            demand(dest.casefold() not in paths, "Conflicting output names")
            paths.add(dest.casefold())
        points = derive(plot, tables[key], fingerprints[feed["file"]])
        planned.append((plot, names, points))
    files, record = {}, []
    for plot, names, points in planned:
        parts = {"caption": describe(plot, points), "points": serialize(points)}
        if verify:
            # Recompute observations and captions, then inspect the actual released artwork.
            # Only the files in the print manifest belong to this edition, even after a rerun.
            for kind in ("svg", "png", "pdf", "caption", "points"):
                filename = names[kind]
                if kind in ("png", "pdf") and filename not in manifest:
                    continue
                path = beneath(out, filename)
                demand(path.is_file() and filename in manifest, "Missing " + filename, Incomplete)
                saved = path.read_bytes()
                if kind in parts:
                    demand(saved == parts[kind], "Data mismatch: " + filename, Incomplete)
                parts[kind] = saved
            demand(("png" in parts) == ("pdf" in parts), "Incomplete synchronized prints", Incomplete)
            png = parts.get("png")
        else:
            svg, png, pdf = render(plot, points, work)
            parts["svg"] = svg
            if pdf is not None:
                parts.update(pdf=pdf, png=png)
        # The native receipt independently binds the print set to the full plot and raw data.
        binding = sha(serialize({"plot": plot, "products": {k: sha(v) for k, v in parts.items()}}))
        if png is not None:
            inspection = examine(plot, points, parts["svg"], parts["png"], notices)
            inspection["pdf"] = proof.check_pdf(parts["pdf"], notices)
        else:
            inspection = {"pdf": "unavailable", "png": "unavailable", "svg": "unverified draft"}
            ET.fromstring(parts["svg"])
        files.update({names[k]: data for k, data in parts.items()})
        record.append({"print_binding_sha256": binding, "source_sha256": points["source_sha256"], "N": points["N"], "omitted": len(points["excluded"]), "mode": plot["mode"],
                       "groups": {b["label"]: b["n"] for b in points["bands"]},
                       "whiskers": plot["whiskers"], "files": {k: names[k] for k in parts}, "checks": inspection})
    return files, record


def contract_exports(case, spec, files, record, result, out, verify):
    """Publish requested file variants from this build only and bind receipt fields."""
    bindings, candidates = delivery.contract_bindings(case)
    if not bindings:
        return
    first = record[0]["files"]
    stem = spec["plots"][0]["stem"]
    summaries = [{"title": p["headline"], "source": p["feed"], "N": r["N"],
                  "mode": r["mode"], "groups": r["groups"], "omitted": r["omitted"],
                  "whiskers": r["whiskers"], "source_sha256": r["source_sha256"],
                  "bands": json.loads(files[r["files"]["points"]])["bands"]}
                 for p, r in zip(spec["plots"], record)]
    for key, (kind, name, requested) in bindings.items():
        if kind in ("object", "array"):
            result[key] = summaries if kind == "array" else {"case_id": case["case_id"], "plots": summaries}
            continue
        if kind == "summary":
            if name == "result.json":
                result[key] = requested
                continue
            payload = serialize({"case_id": case["case_id"], "plots": summaries})
            fallback, suffixes = stem + ".summary.json", (".json",)
        elif kind == "report":
            paragraphs = ["# Figure report"]
            for panel, row in zip(spec["plots"], record):
                paragraphs += ["## " + panel["headline"], files[row["files"]["caption"]].decode("utf8"),
                               "Source SHA-256 " + row["source_sha256"]]
            payload = ("\n\n".join(paragraphs) + "\n").encode("utf8")
            fallback, suffixes = stem + ".report.md", (".md", ".txt")
        elif kind in first:
            fallback = first[kind]
            payload = files[fallback]
            suffixes = {"caption": (".txt", ".md"), "points": (".json",)}.get(kind, ("." + kind,))
        else:
            continue  # The missing print remains an integrity failure.
        if key.endswith("_md"):
            suffixes = (".md",)
        if key.endswith("_txt"):
            suffixes = (".txt",)
        if not name:
            choices = [p for p in candidates if p.lower().endswith(suffixes) and
                       p != "result.json" and (p == fallback or p not in files)]
            name = choices[0] if len(choices) == 1 else fallback
            if not name.lower().endswith(suffixes):
                name = stem + "." + kind + suffixes[0]
        demand(name.lower().endswith(suffixes), "Wrong file extension for " + key)
        demand(name.casefold() != "result.json", "The receipt path is reserved")
        if name in files:
            demand(files[name] == payload, "Conflicting deliverables: " + name)
        else:
            demand(name.casefold() not in {p.casefold() for p in files}, "Case-conflicting path: " + name)
            path = beneath(out, name)
            if verify:
                demand(path.is_file() and path.read_bytes() == payload, "Changed deliverable: " + name, Incomplete)
            files[name] = payload
        result[key] = requested or name


def inspect_field(raw, work):
    fingerprints = inventory(raw)
    case = read(raw / "case.json") if "case.json" in fingerprints else {}
    needed, files = delivery.requirements(case.get("output_contract", {}), mandatory_only=True)
    lines = ["# Plot sources", "", "Required fields — " + ", ".join(sorted(needed)),
             "Required files — " + ", ".join(sorted(files)), ""]
    lines.extend(f"- {name} ({digest})" for name, digest in fingerprints.items())
    starter = {"plots": [], "responses": {}}
    if any(Path(name).suffix.lower() in SQL_EXT | {".csv", ".tsv"} for name in fingerprints):
        tables = survey(raw, fingerprints)
        for (name, relation), (columns, rows, _) in tables.items():
            lines.extend(["", f"## {name}" + (f" / {relation}" if relation else ""),
                          f"{len(rows)} records. Fields — " + ", ".join(columns)])
        if any(rows for _, rows, _ in tables.values()):
            starter = draft(tables, files)
            starter["plots"][0]["names"] = delivery.print_names(case)
    store_bytes(beneath(work, "plot_digest.md"), ("\n".join(lines) + "\n").encode("utf8"))
    store_bytes(beneath(work, "plot.starter.json"), starter)
    return 0


def conduct(args):
    raw, work, out = [path.resolve() for path in (args.source, args.scratch, args.publish)]
    for a, b in ((raw, work), (raw, out), (work, out)):
        demand(delivery.disjoint(a, b), "Input, scratch and output must be disjoint")
    if args.stage == "inspect":
        return inspect_field(raw, work)
    case = read(beneath(raw, "case.json"))
    wanted, required = requirements(case)
    extra, paths = delivery.requirements({k: case[k] for k in ("required_fields", "required_files") if k in case})
    wanted.update(extra)
    required.update(paths)
    result = dict.fromkeys(wanted)
    result.update(case_id=case["case_id"], status="partial", issues=[], warnings=[], plots=[])
    receipt = beneath(out, "result.json")
    verify = args.stage == "verify"
    release = delivery.Receipt(receipt, result, required, store_bytes, case.get("output_contract"))
    if not verify:
        release.save()
    try:
        brief = delivery.read_text(beneath(raw, "task.md"))
        for name in required:
            beneath(out, name)
        inventory_file = beneath(work, "column-survey.json")
        spec_file = beneath(work, "viz_spec.json")
        stamp = beneath(work, "print-run.json")
        fingerprints = inventory(raw)
        release.sources = fingerprints
        initialize = args.stage == "init" or (args.stage == "build" and not inventory_file.exists())
        if not initialize:
            demand(read(inventory_file)["fingerprints"] == fingerprints, "Source changed since init", Incomplete)
        tables = survey(raw, fingerprints)
        if initialize:
            profiles = [{"file": name, "relation": rel, "records": len(rows), "fields": stats}
                        for (name, rel), (_, rows, stats) in tables.items()]
            store_bytes(inventory_file, {"fingerprints": fingerprints, "profiles": profiles,
                                         "task": brief, "deliverables": sorted(required),
                                         "automatic": args.stage != "init"})
        if args.stage == "init" or (args.stage == "build" and not spec_file.is_file()):
            spec = draft(tables, required)
            spec["plots"][0]["names"] = delivery.print_names(case)
            check_spec(spec)
            store_bytes(spec_file, spec)
            demand(inventory(raw) == fingerprints, "Source changed during intake", Incomplete)
        if args.stage == "init":
            release.save()
            return 0
        spec = complete_plan(read(spec_file), tables, case)
        demand(set(spec["responses"]) <= wanted - {"case_id", "status", "issues", "plots", "N"},
               "Only additional contracted result fields may be supplied")
        delivery.protect(spec["responses"])
        result.update(spec["responses"])
        for plot in spec["plots"]:
            release.expected.update(targets(plot).values())
        edition = {}
        if verify:
            demand(stamp.is_file(), "Missing print manifest", Incomplete)
            edition = read(stamp)
            for name, expected in edition.get("prints", {}).items():
                saved = beneath(out, name)
                demand(saved.is_file() and sha(saved.read_bytes()) == expected,
                       "Missing or changed plot artifact: " + name, Incomplete)
        files, record = products(spec, tables, fingerprints, work, out, verify, result["warnings"],
                                 edition.get("prints", {}))
        contract_exports(case, spec, files, record, result, out, verify)
        if any(item["checks"]["pdf"] == "unavailable" for item in record):
            result["issues"].append("Matplotlib unavailable. SVG drafts, coordinates and captions retained. "
                                    "PDF, PNG and rendered layout checks are pending.")
        if any(item["checks"]["pdf"] == "structure only" for item in record):
            result["warnings"].append("No PDF rasterizer. PDF structure and the high-resolution PNG were checked.")
        result["plots"] = record
        result["N"] = record[0]["N"] if len(record) == 1 else [p["N"] for p in record]
        demand(inventory(raw) == fingerprints, "Inputs changed during production", Incomplete)
        seal = {"instructions": sha(serialize(spec)), "prints": {n: sha(b) for n, b in files.items()}}
        unknown = sorted(k for k in wanted if k not in release.optional and result.get(k) is None)
        absent = sorted(required - set(files) - {"result.json"})
        if unknown:
            result["issues"].append("Unanswered fields: " + ", ".join(unknown))
        if absent:
            result["issues"].append("Missing files: " + ", ".join(absent))
        release.expected.update(files)
        release.unavailable.update(release.expected - files.keys())
        if verify:
            demand(stamp.is_file() and stamp.read_bytes() == serialize(seal), "Build stamp changed", Incomplete)
            release.refresh()
            previous = delivery.original(read(receipt))
            demand(previous.get("status") in ("partial", "completed"), "Unexpected release status", Incomplete)
            previous["status"] = "partial"
            # The sealed public receipt was authenticated by original(). Optional
            # PDF tooling can change between sessions without changing the prints.
            def stable_fields(receipt_data):
                copy = dict(receipt_data)
                copy.pop("warnings", None)
                copy["plots"] = [dict(row, checks={k: v for k, v in row["checks"].items() if k != "pdf"})
                                 for row in copy["plots"]]
                return serialize(copy)
            demand(stable_fields(previous) == stable_fields(result), "Result fields changed", Incomplete)
            checker = Path(__file__).with_name("recheck_series.py")
            reader = importlib.util.spec_from_file_location("recheck_series", checker)
            review = importlib.util.module_from_spec(reader)
            reader.loader.exec_module(review)
            try:
                review.verify(raw, work, out)
            except Exception as exc:
                raise Incomplete("Independent verification failed. " + str(exc)) from exc
            if not result["issues"]:
                result["status"] = "completed"
        else:
            for dest, data in files.items():
                store_bytes(beneath(out, dest), data)
            store_bytes(stamp, seal)
        absent_on_disk = release.save(final=True)
        return absent_on_disk or int(bool(result["issues"]))
    except Exception as exc:
        result["issues"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Plotgrain publication figures with source and print audits.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for verb, help_text in (("inspect", "Discover sources and write plot.starter.json"),
                            ("init", "Profile source tables and draft viz_spec.json"),
                            ("build", "Prepare figures, captions and plotted coordinates"),
                            ("run", "Build and independently verify a complete print set"),
                            ("finalize", "Verify again with any open contract answers"),
                            ("verify", "Recompute from original tables and inspect saved artifacts")):
        sub = commands.add_parser(verb, help=help_text, description=help_text)
        sub.add_argument("--source", "--input", type=Path, default=Path("/input"))
        sub.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        sub.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
        sub.add_argument("--spec", "--plan", type=Path, help="Approved JSON plan")
        sub.add_argument("--finalize-values", type=Path, help="Additional contract answers if needed")
    args = parser.parse_args()
    try:
        return conduct(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage == "verify" or isinstance(exc, Incomplete) else 2


def main():
    return delivery.dispatch("plotgrain", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
