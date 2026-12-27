"""Agronomy proof generation, independent readback, and portable edition records."""
import base64
import contextlib
import csv
import io
import math
import re
import shutil
import struct
import subprocess
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

from ink_common import delivery, encode, local, require
from svg_pipeline import PortableCanvas, count_assets, scientific_fingerprint, validate_uses, visible_text
from style_engine import effective_style, fraction, freeze_style, series_style
from plan_config import resolve_panel


def check_geometry(canvas, root):
    def outside(a, b, tolerance=0.5):
        return (a[0] < b[0]-tolerance or a[1] < b[1]-tolerance or
                a[2] > b[2]+tolerance or a[3] > b[3]+tolerance)

    def overlaps(a, b):
        dx = min(a[2], b[2])-max(a[0], b[0])
        dy = min(a[3], b[3])-max(a[1], b[1])
        return (dx > max(1.5, .2*min(a[2]-a[0], b[2]-b[0])) and
                dy > max(1.5, .35*min(a[3]-a[1], b[3]-b[1])))

    if root.get("viewBox"):
        x, y, w, h = map(float, re.split(r"[\s,]+", root.get("viewBox").strip()))
    else:
        x, y, w, h = canvas.bounds(root)
        if not w or not h:
            canvas.errors.append("Review unspecified SVG viewport")
            w, h = 300, 150
    require(w > 0 and h > 0, "Invalid SVG viewport")
    frame, labels, icons = (x, y, x+w, y+h), [], []
    for node, style in canvas.styles.items():
        for key, value in style.items():
            if key.split("}")[-1] == "href" and value[1:] not in canvas.ids:
                canvas.errors.append("Broken " + value)
            for ref in canvas.fragment.finditer(value):
                if ref[1] not in canvas.ids:
                    canvas.errors.append("Broken #" + ref[1])
    suppressed = set()
    for node in canvas.visible:
        kind = canvas.kind(node)
        if (canvas.parents.get(node) in suppressed or canvas.styles[node].get("display") == "none" or
                not fraction(canvas.styles[node].get("opacity", "1"))):
            suppressed.add(node)
            continue
        if canvas.styles[node].get("visibility") in {"hidden", "collapse"}:
            continue
        icon = kind == "use" or "data-icon" in node.attrib or node.get("role") == "img" or (
            "icon" in node.get("class", "").split())
        if kind not in canvas.shapes | {"text"} and not icon:
            continue
        previous = len(canvas.errors)
        box = canvas.bounds(node)
        if box is None:
            if icon:
                canvas.errors.append("Review icon bounds")
            continue
        name = node.get("id") or node.get("data-asset") or node.text or kind
        rect = canvas.move(node, box)
        # Rotated shapes have no reliable axis-aligned estimate here.
        if len(canvas.errors) != previous:
            continue
        tolerance = max(.5, box[3]*.25) if kind == "text" else .5
        if outside(rect, frame, tolerance):
            canvas.errors.append("Clipping: " + name)
        ancestor = node
        while ancestor is not None:
            match = canvas.fragment.search(canvas.styles[ancestor].get("clip-path", ""))
            clip = canvas.ids.get(match[1]) if match else None
            if clip is not None and len(clip) == 1 and canvas.kind(clip[0]) == "rect":
                if clip.get("clipPathUnits") == "objectBoundingBox" or clip.get("transform"):
                    canvas.errors.append("Review transformed clip at " + name)
                elif outside(rect, canvas.move(ancestor, canvas.bounds(clip[0])), tolerance):
                    canvas.errors.append("Rectangular clip: " + name)
            ancestor = canvas.parents.get(ancestor)
        if kind == "text":
            labels.append((name, rect, node))
        if icon:
            icons.append((name, rect, node))
    for i, (name, rect, label) in enumerate(labels):
        for other, area, item in labels[i+1:] + icons:
            if label not in item.iter() and overlaps(rect, area):
                canvas.errors.append("Overlap: " + name + " / " + other)
    return len(labels), len(icons)


def restore_if_worse(drawing, original, proof, edited):
    """Compare introduced geometric defects against the unedited, self-contained source."""
    kinds = ("clipping:", "rectangular clip:", "overlap:", "node, layout")
    defects = [e for e in proof["errors"] if e.lower().startswith(kinds)]
    if not defects or drawing.get("css") or proof["used"]:
        return edited
    prior = PortableCanvas()
    root = prior.mount(drawing)
    prior.geometry(root)
    prior_defects = [e for e in prior.errors if e.lower().startswith(kinds)]
    if len(defects) <= len(prior_defects):
        return edited
    proof["rollback"] = "Original SVG restored after a new collision, clipped label or geometry change."
    proof["errors"].append(proof["rollback"])
    _, proof["style_audit"] = series_style(drawing["xml"], {}, audit_only=True)
    return original


def svg_view(data):
    """Resolve the image viewport before asking a native library to allocate it."""
    root = ET.fromstring(data)
    view = [float(x) for x in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if x]
    if view and (len(view) != 4 or min(view[2:]) <= 0 or not all(map(math.isfinite, view))):
        raise ValueError("Invalid SVG viewBox")
    units = {"": 1, "px": 1, "pt": 96/72, "pc": 16, "in": 96, "cm": 96/2.54, "mm": 96/25.4}

    def dimension(key, default):
        value = root.get(key, "").strip()
        if not value or value == "auto":
            return default
        size = re.fullmatch(r"([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*(px|pt|pc|cm|mm|in|%)?", value)
        if not size:
            raise ValueError("Unresolved SVG dimension " + key)
        return float(size[1]) * (default / 100 if size[2] == "%" else units[size[2] or ""])

    w = dimension("width", view[2] if view else 300)
    h = dimension("height", view[3] if view else 150)
    if view and ("width" in root.attrib) != ("height" in root.attrib):
        if "width" in root.attrib:
            h = w * view[3] / view[2]
        else:
            w = h * view[2] / view[3]
    w, h = math.ceil(w), math.ceil(h)
    if min(w, h) <= 0 or w*h > 40000000:
        raise ValueError("Invalid or oversized SVG viewport")
    return w, h


def renderer_copy(data, size):
    # Freeze the outer size and dual-write fragment links for older SVG 1.1 readers.
    # Resolve the static cascade on a disposable copy. Some native SVG readers ignore
    # !important, CSS transforms and class rules inside a referenced symbol.
    canvas = PortableCanvas()
    root = canvas.mount({"xml": data.decode("utf-8-sig")})
    if not canvas.errors:
        freeze_style(canvas, root, {})
    root.set("width", str(size[0]))
    root.set("height", str(size[1]))
    for node in root.iter():
        if node.get("transform") == "none":
            node.attrib.pop("transform")
        href = node.get("href")
        if href:
            node.set("{http://www.w3.org/1999/xlink}href", href)
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    return ET.tostring(root, encoding="utf-8")


def mupdf_png(data, size):
    with contextlib.redirect_stdout(sys.stderr):
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
        except ImportError as exc:
            raise ImportError("PyMuPDF unavailable") from exc
        with fitz.open(stream=data, filetype="svg") as document:
            page = document[0]
            if abs(page.rect.width - size[0]) > .01 or abs(page.rect.height - size[1]) > .01:
                raise ValueError("SVG viewport mismatch")
            png = page.get_pixmap(alpha=True).tobytes("png")
    # MuPDF may silently omit arrowheads or draw hidden/translucent objects as opaque.
    if re.search(rb"<(?:\w+:)?marker\b|\brgba\(|\bdisplay\s*(?:=|:)\s*['\x22]?none\b", data, re.I):
        raise ValueError("Requires SVG marker, visibility or alpha support")
    return png


def cairo_png(data, size):
    try:
        import cairosvg
    except ImportError as exc:
        raise ImportError("CairoSVG unavailable") from exc
    return cairosvg.svg2png(bytestring=data, output_width=size[0], output_height=size[1])


def resvg_png(data, size):
    try:
        import resvg_py
    except ImportError as exc:
        raise ImportError("resvg_py unavailable") from exc
    return resvg_py.svg_to_bytes(svg_string=data.decode("utf-8"), width=size[0], height=size[1])


def librsvg_png(data, size):
    binary = shutil.which("rsvg-convert")
    if not binary:
        raise FileNotFoundError("rsvg-convert")
    proc = subprocess.run([binary, "--format=png", "--width", str(size[0]), "--height", str(size[1])],
                          input=data, capture_output=True, check=True, timeout=20)
    return proc.stdout


def valid_preview(png, size):
    if (not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            or not png.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
            or b"IDAT" not in png or struct.unpack(">II", png[16:24]) != size):
        raise ValueError("Renderer returned an invalid or incorrectly sized PNG")
    try:
        from PIL import Image
    except ImportError:
        return png
    with Image.open(io.BytesIO(png)) as frame:
        frame.load()
    return png


def svg_proofs(drawings, browser, renderers=None):
    """Use one renderer for every image in the comparison."""
    sizes = [svg_view(data) for data in drawings]
    if len(set(sizes)) != 1:
        raise ValueError("SVG viewport changed during editing")
    size = sizes[0]
    prepared = [renderer_copy(data, size) for data in drawings]
    converters = renderers or (mupdf_png, cairo_png, resvg_png, librsvg_png)
    names = ("pymupdf/fitz", "cairosvg", "resvg_py", "rsvg-convert", "playwright")
    engines = zip(names, (*converters, None))
    for name, convert in engines:
        try:
            if convert is None:
                images = browser(prepared, size)
            else:
                images = [convert(data, size) for data in prepared]
            if len(images) == len(drawings):
                return name, [valid_preview(png, size) for png in images]
        except ImportError:
            continue
        except Exception:
            # Missing shared libraries, browser binaries, unsupported SVGs and invalid PNGs
            # all invalidate this attempt. Never mix results from different renderers.
            continue
    return None, []


@contextmanager
def browser_page():
    # Keep startup failures separate from validation errors raised by the caller.
    with contextlib.ExitStack() as stack:
        try:
            from playwright.sync_api import sync_playwright
            driver = stack.enter_context(sync_playwright())
            browser = driver.chromium.launch()
            stack.callback(browser.close)
            page = browser.new_page(viewport={"width": 1280, "height": 720},
                                    reduced_motion="reduce", service_workers="block")
            page.route("**/*", lambda route: route.abort())
            page.set_content('<meta http-equiv="Content-Security-Policy" '
                             'content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">'
                             '<body style="margin:0">')
        except ImportError:
            page = None
        except Exception:
            # Playwright can be installed while the browser executable or OS libraries are absent.
            page = None
        yield page


def browser_proofs(drawings, size, active=None):
    """Last resort only. The browser receives already checked static image bytes."""
    context = contextlib.nullcontext(active) if active is not None else browser_page()
    with context as page:
        if page is None:
            raise RuntimeError("Chromium unavailable")
        result = []
        for data in drawings:
            uri = "data:image/svg+xml;base64," + base64.b64encode(data).decode("ascii")
            page.set_content('<meta http-equiv="Content-Security-Policy" '
                             'content="default-src &apos;none&apos;; img-src data:">'
                             f'<img width="{size[0]}" height="{size[1]}" src="{uri}">')
            result.append(page.locator("img").screenshot(omit_background=True, timeout=15000))
        return result


def sheet_names(path):
    return path, str(PurePosixPath(path).with_suffix(".png"))


def caption_text(spec, output):
    if spec.get("caption"):
        return (spec["caption"].strip() + "\n").encode("utf-8")
    lines = ["# Figure captions"]
    for name in spec["sheet_targets"].values():
        canvas = PortableCanvas()
        canvas.mount({"xml": delivery.decode(output[name])})
        labels = [" ".join(visible_text(node).split()) for node in canvas.visible if canvas.kind(node) == "text"]
        lines.extend(["", "## " + name, "", " · ".join(filter(None, labels)) or "No visible text labels."])
    return ("\n".join(lines) + "\n").encode("utf-8")


def proof_pdf(png):
    """Print the checked PNG at its SVG viewport scale. Omit variable IDs and timestamps."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            with fitz.open() as document:
                width, height = struct.unpack(">II", png[16:24])
                page = document.new_page(width=width * .75, height=height * .75)
                page.insert_image(page.rect, stream=png)
                return document.tobytes(no_new_id=True, deflate=True, garbage=4)
    except (ImportError, OSError, AttributeError, RuntimeError, ValueError, TypeError):
        from PIL import Image
        with Image.open(io.BytesIO(png)) as frame:
            rgba = frame.convert("RGBA")
            paper = Image.new("RGB", frame.size, "white")
            paper.paste(rgba, mask=rgba.getchannel("A"))
            buffer = io.BytesIO()
            paper.save(buffer, format="PDF", resolution=96, quality=100, creationDate=False, modDate=False)
            return buffer.getvalue()


def bind_publication(output, spec, copies):
    originals = dict(output)
    for target, source in copies.items():
        if source == "caption.md":
            originals[source] = caption_text(spec, output)
        elif source.endswith(".pdf") and source not in originals:
            png = sheet_names(source)[1]
            if png in originals:
                originals[source] = proof_pdf(originals[png])
        if source in originals:
            require(target not in output or output[target] == originals[source],
                    "Conflicting output names for " + target)
            output[target] = originals[source]


def approved_image(work, filename):
    data = local(work, filename).read_bytes()
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("Pillow is required to validate approved bitmap input")
    with Image.open(io.BytesIO(data)) as image:
        require(image.format in {"PNG", "JPEG"} and image.width * image.height <= 40000000,
                "Unsupported or oversized bitmap")
        image.load()
        require(getattr(image, "n_frames", 1) == 1, "Expected one still image")
        result = io.BytesIO()
        image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB").save(
            result, format="PNG")
        return valid_preview(result.getvalue(), image.size)


def replay_script(work, spec, source):
    drafts = {}
    for field in ("supplies", "generated_svg", "generated_image"):
        for name in spec.get(field, {}).values():
            drafts[name] = base64.b64encode(local(work, name).read_bytes()).decode("ascii")
    bundle = base64.b64encode(encode({"spec": spec, "source": source, "drafts": drafts})).decode("ascii")
    return ('''import sys
sys.dont_write_bytecode = True

import argparse
import base64
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description="Rebuild the checked figure series in fresh directories.")
mounted = Path("/skills/weekly-skill")
parser.add_argument("--kit", type=Path)
parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/replay-work"))
parser.add_argument("--publish", "--output", type=Path, default=Path("/app/replay-output"))
args = parser.parse_args()
if args.kit is None:
    args.kit = mounted if (mounted / "engine").is_dir() else Path.cwd()
bundle = json.loads(base64.b64decode("''' + bundle + '''"))
for folder in (args.scratch, args.publish):
    if folder.exists() and any(folder.iterdir()):
        raise SystemExit("Choose empty replay directories")

def run(verb):
    subprocess.run([sys.executable, "-B", args.kit / "engine" / "canopy_ink.py", verb,
                    "--source", args.source, "--scratch", args.scratch, "--publish", args.publish], check=True)

run("init")
if json.loads((args.scratch / "intake.json").read_bytes())["sha256"] != bundle["source"]:
    raise SystemExit("Source content differs from the published edition")
for name, data in bundle["drafts"].items():
    target = (args.scratch / name).resolve()
    if not target.is_relative_to(args.scratch.resolve()):
        raise SystemExit("Invalid approved drawing path")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(base64.b64decode(data))
(args.scratch / "spec.json").write_bytes(json.dumps(bundle["spec"], ensure_ascii=False).encode("utf-8"))
run("build")
run("verify")
''').encode("utf-8")


def evidence(work, spec, src, pieces, notes, issues, assets):
    def cell(text):
        return str(text).replace("|", "\\|").replace("\n", " ")

    rows = ["# Field-trial figure review", "", f"Reviewed {len(pieces)} panels for typography and asset placement.",
            "Confirm units, treatment order and arrowheads against the original trial. Check inference against the study records.", "",
            "| Panel | Labels | Visible asset counts | Line widths | Preview |",
            "|---|---:|---|---|---|"]
    for name, piece in sorted(pieces.items()):
        counts = "、".join(f"{k} × {v}" for k, v in sorted(piece["asset_counts"].items()))
        widths = "、".join(piece["style_audit"]["stroke_widths"])
        label_count = piece["labels"] if piece["labels"] is not None else "unavailable for bitmap"
        rows.append("| " + " | ".join(map(cell, (name, label_count, counts or "none", widths or "none",
                                                 piece["renderer"] or "unavailable"))) + " |")
    rows += ["", "## Agronomy terms", "", "| Source term | Approved term |", "|---|---|"]
    rows.extend(f"| {cell(k)} | {cell(v)} |" for k, v in sorted(spec["lexicon"].items()))
    if not spec["lexicon"]:
        rows.append("| No substitutions | Preserved original |")
    for title, items in (("Advisories", notes), ("Outstanding evidence", issues)):
        rows.extend(["", "## " + title, ""] + ["- " + cell(m) for m in (items or ["none"])])
    return {"report.md": ("\n".join(rows)+"\n").encode("utf-8"),
            "figure_details.json": encode(pieces), "spec.json": encode(spec),
            "style.json": encode(effective_style(spec["ink"])),
            "terms.csv": term_table(spec["lexicon"]),
            "assets_map.json": encode({"assets": assets, "labels": spec.get("labels", {}),
                                        "sheet_targets": spec["sheet_targets"],
                                        "required_counts": spec.get("required_counts", {})}),
            "reproduce.py": replay_script(work, spec, src)}


def term_table(terms):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(("variant", "preferred"))
    writer.writerows(sorted(terms.items()))
    return stream.getvalue().encode("utf-8")


def count_issues(rules, pieces, library, targets=None):
    """Compare both orientations of a count table against visible instances."""
    targets = dict(targets or {})
    for panel in pieces:
        if panel not in targets.values():
            targets.setdefault(panel, panel)
    totals = Counter()
    for piece in pieces.values():
        totals.update(piece["asset_counts"])
    problems = []

    def compare(token, key, expected):
        require(key in library, "Unknown required asset " + key)
        require(type(expected) is int and expected >= 0, "Invalid required_counts")
        panel = None
        if token is not None:
            source = resolve_panel(token, targets)
            if source is None:
                problems.append(f"{token} / {key}: unknown panel in required_counts")
                return
            panel = targets[source]
        current = pieces.get(panel, {}).get("asset_counts", {}) if panel else totals
        actual = current.get(key, 0)
        if actual != expected or (panel and panel not in pieces):
            problems.append(f"{panel or 'series'} / {key}: required_counts={expected}, observed={actual}")

    for key, value in rules.items():
        if isinstance(value, dict):
            for other, expected in value.items():
                if key in library:
                    compare(other, key, expected)
                else:
                    compare(key, other, expected)
        else:
            compare(None, key, value)
    return problems


def check_vector(xml, baseline, library, counts):
    """Reopen a standalone SVG without the source CSS or the editing context."""
    validate_uses(xml)
    observed = scientific_fingerprint({"xml": xml})
    altered = sorted(key for key in baseline.keys() | observed.keys()
                     if baseline.get(key) != observed.get(key))
    require(not altered, "Scientific content changed in " + ", ".join(altered))
    require(count_assets(xml, library) == counts, "Visible asset counts changed on readback")


def readback_issues(out, published, copies, pieces, library):
    """Check the bytes actually published, including whitelisted copies and renames."""
    issues = []
    for name in sorted(published):
        if not name.lower().endswith(".svg"):
            continue
        piece = pieces.get(copies.get(name, name))
        if not piece:
            issues.append(name + " / No scientific baseline for this panel")
            continue
        try:
            xml = delivery.read_text(local(out, name))
            check_vector(xml, piece["science"], library, piece["asset_counts"])
        except (OSError, ValueError, KeyError, ET.ParseError) as exc:
            issues.append(f"{name} / SVG readback failed: {exc}")
    return issues


def preview_name(spec, wanted):
    """Reserve a comparison sheet only on request, never a generic new treatment."""
    target = spec.get("contact_sheet", False)
    if isinstance(target, str):
        require(target.lower().endswith(".png"), "contact_sheet requires a PNG path")
        return delivery.contract_name(target)
    return next((name for name in wanted if PurePosixPath(name).name == "contact_sheet.png"),
                "contact_sheet.png" if target else None)


def contact_sheet(pieces, output):
    """Place proofs at the same scale. Bound the composite's pixel allocation."""
    if not pieces or any(not p.get("preview") for p in pieces.values()):
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    data = [output[p["preview"]] for p in pieces.values()]
    sizes = [struct.unpack(">II", png[16:24]) for png in data]
    gap = 16
    width = sum(w for w, _ in sizes)
    height = max(h for _, h in sizes)
    scale = min(1, 16000 / width, 8000 / height, math.sqrt(16000000 / (width * height)))
    scaled = [(max(1, round(w * scale)), max(1, round(h * scale))) for w, h in sizes]
    canvas = Image.new("RGB", (sum(w for w, _ in scaled) + gap * (len(data) + 1),
                               max(h for _, h in scaled) + 2 * gap), "#e1e5e8")
    x = gap
    for png, size in zip(data, scaled):
        with Image.open(io.BytesIO(png)) as frame:
            layer = frame.convert("RGBA")
            if frame.size != size:
                layer = layer.resize(size, getattr(Image, "Resampling", Image).LANCZOS)
            canvas.paste("white", (x, gap, x + size[0], gap + size[1]))
            canvas.paste(layer, (x, gap), layer.getchannel("A"))
        x += size[0] + gap
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()
