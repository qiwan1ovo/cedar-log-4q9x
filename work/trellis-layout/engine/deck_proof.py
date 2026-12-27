"""Offline render gate. All PDF and native object coordinates are in points."""
import sys
sys.dont_write_bytecode = True

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _collisions(lines):
    """Ignore touching ascenders and duplicate painting of exactly the same text."""
    active = []
    for line in sorted(lines, key=lambda row: row[1]):
        left, top, right, bottom, text = line[:5]
        active = [b for b in active if b[3] > top]
        for previous in active:
            x, y, r, b, other = previous[:5]
            if text == other and abs(left-x) + abs(top-y) < 1:
                continue
            width = min(right, r) - max(left, x)
            height = min(bottom, b) - top
            if width > max(2, .45 * min(right-left, r-x)) and height > .54 * min(bottom-top, b-y):
                yield previous, line
        active.append(line)


def collisions(lines):
    return sum(1 for _ in _collisions(lines))


_LINEAR = tuple(v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
                for v in (channel / 255 for channel in range(256)))


def _luminance(rgb):
    return sum(weight * _LINEAR[value] for weight, value in zip((.2126, .7152, .0722), rgb))


def _contrast(a, b):
    dark, light = sorted((_luminance(a), _luminance(b)))
    return (light + .05) / (dark + .05)


def _background(pixels, width, height, scale, bounds, ink):
    """Sample the rendered surface, including a narrow rim for small or bold glyphs.

    Group nearby RGB values so that JPEG noise and smooth gradients do not let a
    repeated antialiasing shade win the vote. Keep the measured RGB, not the bin.
    """
    x, y, r, b = bounds
    x, y = max(0, int(x*scale)), max(0, int(y*scale))
    r, b = min(width, int(r*scale+.999)), min(height, int(b*scale+.999))
    if x >= r or y >= b:
        return ink
    dx, dy = max(1, (r-x)//52), max(1, (b-y)//22)
    inside, rim, grid = Counter(), Counter(), []
    for row in range(y, b, dy):
        offset = row*width*3
        samples = [pixels[i:i+3] for i in range(offset+x*3, offset+r*3, dx*3)]
        grid.append(samples)
        inside.update(samples)
    for row in (y-1, b):
        if 0 <= row < height:
            for col in range(x, r, dx):
                start = (row*width+col)*3
                rim[pixels[start:start+3]] += 1
    for col in (x-1, r):
        if 0 <= col < width:
            for row in range(y, b, dy):
                start = (row*width+col)*3
                rim[pixels[start:start+3]] += 1
    # A span of invisible white text on white must still be measured as 1:1.
    if inside[ink] >= .94 * sum(inside.values()):
        return ink
    # A narrow light strip across a dark photo can disappear in the global
    # histogram. Require stable support across several scanlines, away from
    # the edges, to avoid mistaking antialiasing or a table rule for a strip.
    if len(grid) >= 10 and len(grid[0]) >= 12:
        for scan in (grid, list(zip(*grid))):
            margin = max(1, len(scan)//10)
            runs = Counter()
            for line in scan[margin:-margin]:
                color, frequency = Counter(line).most_common(1)[0]
                if frequency >= len(line) * (.9 if color == ink else .55):
                    runs[color] += 1
            risky = [c for c, n in runs.items() if n >= max(3, .16*len(scan)) and _contrast(ink, c) < 4.5]
            if risky:
                return min(risky, key=lambda c: _contrast(ink, c))
    common, count = inside.most_common(1)[0]
    if common != ink and count > .5 * sum(inside.values()):
        return common
    buckets = Counter()
    hist = inside + rim
    for color, count in hist.items():
        if max(abs(a-b) for a, b in zip(ink, color)) > 3:
            buckets[tuple(c >> 4 for c in color)] += count
    if not buckets:
        return common
    dominant = buckets.most_common(1)[0][0]
    return max((rgb for rgb in hist if tuple(c >> 4 for c in rgb) == dominant),
               key=hist.get)


def _rect(entry):
    x, y, w, h = entry["bounds_pt"] if isinstance(entry, dict) else entry
    return x, y, x+w, y+h


def _hits(first, second):
    return (first[0] < second[2] and second[0] < first[2] and
            first[1] < second[3] and second[1] < first[3])


def _contains_center(region, bounds):
    x, y, r, b = bounds
    return region[0] <= (x+r)/2 <= region[2] and region[1] <= (y+b)/2 <= region[3]


def inspect_pdf(data, fitz, pages=None):
    """Measure each visible span and distinguish editable content from frozen artwork."""
    results = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            width, height = page.rect.width, page.rect.height
            if min(width, height) <= 0:
                raise ValueError("Empty PDF viewport")
            guide = pages[page.number] if pages and page.number < len(pages) else {}
            editable = guide.get("editable_objects", guide.get("objects", []))
            boxes = [(_rect(obj), obj) for obj in editable]
            frozen = [_rect(zone) for zone in guide.get("frozen_boxes", guide.get("keep_out_pt", []))]
            scale = min(1.5, 1500/max(width, height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB,
                                  alpha=False, annots=False)
            pixels = pix.samples
            blank = bool(pixels) and pixels.count(pixels[:3]) == pix.width*pix.height
            lines, defects, inherited, spans = [], [], [], []
            low_cells = set()
            flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
            flags &= ~getattr(fitz, "TEXT_MEDIABOX_CLIP", 0)
            for block in page.get_text("dict", flags=flags, clip=fitz.INFINITE_RECT())["blocks"]:
                for line in block.get("lines", []):
                    visible = []
                    for span in line["spans"]:
                        value = span["text"].strip()
                        if not value or span.get("alpha", 255) == 0:
                            continue
                        bounds = span["bbox"]
                        x, y, r, b = bounds
                        owners = [obj for rect, obj in boxes if _hits(rect, bounds)]
                        ids = [obj["shape_id"] for obj in owners if "shape_id" in obj]
                        locked = not owners and any(_contains_center(zone, bounds) for zone in frozen)
                        ink = (span["color"] & 0xFFFFFF).to_bytes(3, "big")
                        bg = _background(pixels, pix.width, pix.height, scale, bounds, ink)
                        alpha = span.get("alpha", 255) / 255
                        if alpha < 1:
                            ink = bytes(round(a*alpha + d*(1-alpha)) for a, d in zip(ink, bg))
                        ratio = _contrast(ink, bg)
                        measurement = {"text": value, "bbox": [round(v, 3) for v in bounds],
                                       "foreground": ink.hex().upper(), "background": bg.hex().upper(),
                                       "contrast": round(ratio, 5), "shape_ids": ids, "inherited": locked}
                        table = next((obj for obj in owners if obj.get("kind") == "table"), None)
                        if table:
                            cell = next((c for c in table.get("cell_boxes", ())
                                         if _contains_center(_rect(c), bounds)), None)
                            if cell:
                                measurement["cell"] = [cell["row"], cell["col"]]
                        visible.append(measurement)
                        spans.append(measurement)
                        if ratio < 4.5:
                            if locked:
                                inherited.append(f"Frozen text {value!r} has PDF contrast {ratio:.2f}:1")
                            else:
                                defects.append(dict(measurement, kind="low_contrast"))
                                if table:
                                    key = measurement.get("cell", [round(x), round(y)])
                                    low_cells.add((table["shape_id"], *key))
                        if x < -2 or y < -2 or r > width+2 or b > height+2:
                            if locked:
                                inherited.append(f"Frozen text {value!r} crosses the PDF edge")
                            else:
                                defects.append(dict(measurement, kind="edge_overflow"))
                    if visible:
                        lines.append((*line["bbox"], "".join(s["text"] for s in visible), visible))
            for left, right in _collisions(lines):
                participants = left[5] + right[5]
                if all(s["inherited"] for s in participants):
                    inherited.append(f"Frozen text overlaps: {left[4]!r} / {right[4]!r}")
                else:
                    defects.append({"kind": "overlap", "bbox": list(right[:4]),
                                    "shape_ids": sorted({k for s in participants for k in s["shape_ids"]}),
                                    "text": [left[4], right[4]]})
            for anomaly in guide.get("title_hierarchy_anomalies", []):
                defects.append({"kind": "title_hierarchy", "detail": anomaly,
                                "shape_ids": [guide["title_id"]] if "title_id" in guide else []})
            counts = Counter(d["kind"] for d in defects)
            results.append({"page": page.number+1, "blank": blank and not spans, "text_lines": len(lines),
                            "overlapping_lines": counts["overlap"], "edge_overflow": counts["edge_overflow"],
                            "min_contrast": min((s["contrast"] for s in spans if not s["inherited"]), default=None),
                            "low_contrast_spans": counts["low_contrast"], "low_contrast_cells": len(low_cells),
                            "inherited_render_warnings": inherited, "defects": defects, "spans": spans,
                            "render_size": [pix.width, pix.height], "pixels_sha256": sha(pixels)})
    return results


class RenderedPages(list):
    """Carry preview bytes to the publication step after native and visual checks."""


@contextlib.contextmanager
def _office_queue(timeout):
    """Lock a byte beyond this module's EOF so independent workspaces serialize.

    The kernel releases it after a crash. No stale lockfile or write access to the
    installed skill is needed.
    """
    deadline = time.monotonic() + timeout
    with open(__file__, "rb") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(1 << 29)

            def acquire():
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        waited = False
        while True:
            try:
                acquire()
                break
            except (BlockingIOError, PermissionError):
                waited = True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired("LibreOffice queue", timeout)
                time.sleep(min(.05, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("LibreOffice queue", timeout)
        yield remaining if waited else timeout


def validate_export(blob):
    # Linked media must never be fetched by an office converter.
    with zipfile.ZipFile(io.BytesIO(blob)) as package:
        for name in package.namelist():
            if name.lower().endswith("vbaproject.bin"):
                raise ValueError("Embedded VBA")
            if name.endswith(".rels"):
                for link in ET.fromstring(package.read(name)):
                    if link.get("TargetMode") == "External" and not link.get("Type", "").endswith("/hyperlink"):
                        raise ValueError("External asset")


def export_pdfs(blobs, work, profile=None):
    """Run one serialized Impress job over a batch, indexed by exact native input digest."""
    names = ("soffice.com", "soffice.exe", "soffice") if os.name == "nt" else ("libreoffice", "soffice")
    binary = next((path for name in names if (path := shutil.which(name))), None)
    if not binary:
        raise ImportError("LibreOffice unavailable")
    # Deep Windows work paths can make Impress silently skip PDF export.
    with tempfile.TemporaryDirectory(prefix="crop_") as folder:
        root = Path(folder).resolve()
        files = {}
        for i, blob in enumerate(blobs):
            validate_export(blob)
            candidate = root / ("slides.pptx" if not i else f"slides-{i}.pptx")
            candidate.write_bytes(blob)
            files[sha(blob)] = candidate
        profile = profile or root / "profile"
        cmd = [binary, "-env:UserInstallation=" + profile.as_uri(), "--headless",
               "--norestore", "--nodefault", "--nolockcheck", "--convert-to",
               "pdf:impress_pdf_Export", "--outdir", str(root), *map(str, files.values())]
        with _office_queue(int(os.environ.get("SOFFICE_TIMEOUT", "90"))) as remaining:
            subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, check=True,
                           timeout=remaining, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {key: path.with_suffix(".pdf").read_bytes() for key, path in files.items()}


def convert(blob, work, pages=None):
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
    except ImportError as exc:
        raise ImportError("PyMuPDF unavailable") from exc
    pdf = export_pdfs([blob], work)[sha(blob)]
    with contextlib.redirect_stdout(sys.stderr):
        checked = RenderedPages(inspect_pdf(pdf, fitz, pages))
        checked.previews = {"slides.pdf": pdf}
        with fitz.open(stream=pdf, filetype="pdf") as document:
            for page in document:
                width = max(1, page.rect.width)
                scale = min(2, 1800 / width)
                checked.previews[f"previews/slide-{page.number + 1:03d}.png"] = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale), alpha=False, annots=False).tobytes("png")
        return checked


def _minimum(pages):
    return min((p["min_contrast"] for p in pages if p.get("min_contrast") is not None), default=None)


def evaluate(blob, work, count, pages=None):
    record = {"deck_sha256": sha(blob), "count": count, "pages": [], "warnings": [],
              "rendered": False, "inherited_render_warnings": [], "render_min_contrast": None}
    try:
        measured = convert(blob, work) if pages is None else convert(blob, work, pages)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (ImportError, ValueError)) else type(exc).__name__
        record["warnings"].append("PDF preview unavailable (" + detail + "). Only native document checks ran.")
        return record
    record.update(rendered=True, pages=measured, render_min_contrast=_minimum(measured))
    if len(measured) != count:
        record["warnings"].append(f"Rendered {len(measured)} of {count} slides. Check hidden pages.")
    for page in measured:
        at = "Slide " + str(page["page"])
        if page["blank"]:
            record["warnings"].append(at + " rendered as a solid color")
        if page["edge_overflow"]:
            record["warnings"].append(at + " has text crossing the PDF edge")
        if page["overlapping_lines"]:
            record["warnings"].append(at + " has overlapping text in the PDF")
        if page.get("low_contrast_spans"):
            record["warnings"].append(at + " has editable text below 4.5:1 in the PDF")
        record["inherited_render_warnings"].extend(
            f"{at} — {warning}" for warning in page.get("inherited_render_warnings", ()))
    record["warnings"].extend(record["inherited_render_warnings"])
    return record


def _count(page):
    if "defects" in page:
        return int(page["blank"]) + len(page["defects"])
    # Older render summaries lack span and ownership data for line intersections.
    return int(page["blank"]) + page["edge_overflow"] + page.get("low_contrast_spans", 0)


def _hashes(pages):
    return {str(page["page"]): page.get("pixels_sha256") for page in pages}


def _attempt(before, problems, number):
    changed = [p["page"] for p in problems]
    return {"round": number, "pages": changed, "before_defects": sum(map(_count, problems)),
            "after_defects": None, "before_min_contrast": _minimum(problems), "after_min_contrast": None,
            "unchanged_pages": [p["page"] for p in before if p["page"] not in changed],
            "before_pixels_sha256": _hashes(before), "after_pixels_sha256": {},
            "zero_regression": False, "accepted": False, "comparisons": [], "reason": ""}


def _compare(trial, before, after):
    """A total score cannot hide a regression on one of the edited pages."""
    trial["after_pixels_sha256"] = _hashes(after)
    if [p["page"] for p in before] != [p["page"] for p in after]:
        trial["reason"] = "Rendered page sequence changed"
        return
    unchanged = [str(n) for n in trial["unchanged_pages"]]
    trial["zero_regression"] = all(trial["before_pixels_sha256"][n] and
                                  trial["before_pixels_sha256"][n] == trial["after_pixels_sha256"][n]
                                  for n in unchanged)
    modified = [p for p in after if p["page"] in trial["pages"]]
    trial.update(after_defects=sum(map(_count, modified)), after_min_contrast=_minimum(modified))
    for old, new in zip(before, after):
        if old["page"] not in trial["pages"]:
            if _count(new):
                trial["reason"] = "New defect on an untouched slide"
            continue
        a, b = old.get("min_contrast"), new.get("min_contrast")
        trial["comparisons"].append({"page": old["page"], "before_defects": _count(old),
                                     "after_defects": _count(new), "before_min_contrast": a,
                                     "after_min_contrast": b,
                                     "before_issues": old.get("defects", []),
                                     "after_issues": new.get("defects", [])})
        improved = _count(new) < _count(old) or (
            _count(new) == _count(old) and a is not None and b is not None and b - a >= .25)
        if not improved or new["blank"]:
            trial["reason"] = f"Insufficient improvement on slide {old['page']}"
    if not trial["zero_regression"]:
        trial["reason"] = "Untouched slide pixels changed"
    trial["accepted"] = not trial["reason"]


def check(work, target, blob, count, original, verifying, hold, local, save, pages=None, repair=None):
    """Keep trial bytes private until a fresh native audit and render pass both succeed."""
    record = local(work, "render_review.json")
    source = local(work, "versions/" + sha(original) + ".pptx") if original is not None else None

    def stage(data):
        path = local(work, "versions/" + sha(data) + ".pptx")
        save(path, data)
        if path.read_bytes() != data:
            raise hold("Version readback failed")

    if verifying:
        saved = local(work, "versions/" + sha(blob) + ".pptx")
        proof = json.loads(record.read_bytes())
        if (proof.get("deck_sha256") != sha(blob) or proof.get("count") != count or
                saved.read_bytes() != blob or (source and source.read_bytes() != original) or
                proof.get("rejected")):
            raise hold("Deck or rendering record changed. Rebuild from the locked inputs.")
    else:
        if source is not None:
            save(source, original)
        stage(blob)
        proof = evaluate(blob, work, count, pages)
        history = []
        for number in (1, 2):
            problems = [p for p in proof["pages"] if _count(p)]
            if (not problems or not repair or any(p["blank"] for p in problems)
                    or len(proof["pages"]) != count):
                break
            trial = _attempt(proof["pages"], problems, number)
            trial["before_sha256"] = sha(blob)
            history.append(trial)
            try:
                revised, native_pages = repair(blob, problems, number)
                stage(revised)
                candidate = evaluate(revised, work, count, native_pages)
                trial["trial_sha256"] = sha(revised)
                if not candidate["rendered"]:
                    trial["reason"] = "Repair could not be rendered: " + " ".join(candidate["warnings"])
                    break
                _compare(trial, proof["pages"], candidate["pages"])
            except Exception as exc:
                trial["reason"] = f"Repair failed: {exc}"
                break
            if not trial["accepted"]:
                break
            blob, proof = revised, candidate
        proof["previous_sha256"] = sha(original) if original is not None else None
        proof["repair_history"] = history
        proof["zero_regression"] = all(t["zero_regression"] for t in history)
        severe = [p["page"] for p in proof["pages"] if _count(p)]
        if proof["rendered"] and len(proof["pages"]) != count:
            severe = list(range(1, count+1))
        if severe:
            if history and history[-1]["accepted"]:
                history[-1].update(accepted=False, reason="Unresolved defects after two rounds")
            if not target.exists() and original is not None:
                save(target, original)
            proof["rejected"] = severe
            proof["retained_sha256"] = sha(target.read_bytes()) if target.is_file() else None
            save(record, proof)
            raise hold("Blank page, missing slide or unresolved PDF defect. Previous bytes retained. "
                       "See render_review.json.")
        exports = getattr(proof["pages"], "previews", {})
        proof["preview_sha256"] = {key: sha(value) for key, value in exports.items()}
        for key, value in exports.items():
            save(local(work, "versions/" + sha(blob) + "/" + key), value)
        save(record, proof)
    for name, expected in proof.get("preview_sha256", {}).items():
        cached = local(work, "versions/" + sha(blob) + "/" + name)
        if sha(cached.read_bytes()) != expected:
            raise hold("Rendered evidence changed: " + name)
    return {"preview_sha256": proof.get("preview_sha256", {}), "rendered": proof["rendered"],
            "render_review_sha256": sha(record.read_bytes()), "warnings": proof["warnings"]}

