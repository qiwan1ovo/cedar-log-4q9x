import sys
sys.dont_write_bytecode = True

import os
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


import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


def sha(data):
    return hashlib.sha256(data).hexdigest()


def collisions(lines):
    """Count substantial overlaps between distinct lines, ignoring touching glyph ascenders."""
    active, count = [], 0
    for left, top, right, bottom, text in sorted(lines, key=lambda row: row[1]):
        active = [b for b in active if b[3] > top]
        for x, y, r, b, other in active:
            if text == other and abs(left-x) + abs(top-y) < 1:
                continue
            width = min(right, r) - max(left, x)
            height = min(bottom, b) - top
            if width > max(2, .45 * min(right-left, r-x)) and height > .54 * min(bottom-top, b-y):
                count += 1
        active.append((left, top, right, bottom, text))
    return count


def inspect_pdf(data, fitz):
    pages = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            width, height = page.rect.width, page.rect.height
            if min(width, height) <= 0:
                raise ValueError("Empty PDF viewport")
            scale = min(1.5, 1500/max(width, height))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY,
                                  alpha=False, annots=False)
            pixels = pix.samples
            blank = bool(pixels) and pixels.count(pixels[:1]) == len(pixels)
            lines, outside = [], 0
            flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
            for block in page.get_text("dict", flags=flags, clip=fitz.INFINITE_RECT())["blocks"]:
                for line in block.get("lines", []):
                    value = "".join(span["text"] for span in line["spans"]).strip()
                    if value:
                        x, y, r, b = line["bbox"]
                        outside += int(x < -2 or y < -2 or r > width+2 or b > height+2)
                        lines.append((x, y, r, b, value))
            pages.append({"page": page.number + 1, "blank": blank, "text_lines": len(lines),
                          "overlapping_lines": collisions(lines), "edge_overflow": outside,
                          "render_size": [pix.width, pix.height], "pixels_sha256": sha(pixels)})
    return pages


class RenderedPages(list):
    """Carry preview bytes to the publication step after native and visual checks."""


def convert(blob, work):
    binary = shutil.which("soffice") or shutil.which("libreoffice")
    if not binary:
        raise ImportError("LibreOffice unavailable")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
    except ImportError as exc:
        raise ImportError("PyMuPDF unavailable") from exc
    # Linked media must never be fetched by an office converter.
    with zipfile.ZipFile(io.BytesIO(blob)) as package:
        for name in package.namelist():
            if name.lower().endswith("vbaproject.bin"):
                raise ValueError("Embedded VBA")
            if name.endswith(".rels"):
                for link in ET.fromstring(package.read(name)):
                    if link.get("TargetMode") == "External" and not link.get("Type", "").endswith("/hyperlink"):
                        raise ValueError("External asset")
    with crop_workspace() as folder:
        root = Path(folder)
        candidate = root / "slides.pptx"
        candidate.write_bytes(blob)
        cmd = [binary, "-env:UserInstallation=" + (root/"profile").as_uri(), "--headless",
               "--norestore", "--nodefault", "--nolockcheck", "--convert-to",
               "pdf:impress_pdf_Export", "--outdir", str(root), str(candidate)]
        subprocess.run(cmd, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, check=True,
                       timeout=int(os.environ.get("SOFFICE_TIMEOUT", "90")),
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with contextlib.redirect_stdout(sys.stderr):
            pdf = (root / "slides.pdf").read_bytes()
            checked = RenderedPages(inspect_pdf(pdf, fitz))
            checked.previews = {"slides.pdf": pdf}
            with fitz.open(stream=pdf, filetype="pdf") as document:
                for page in document:
                    width = max(1, page.rect.width)
                    scale = min(2, 1800 / width)
                    try:
                        checked.previews[f"previews/slide-{page.number + 1:03d}.png"] = page.get_pixmap(
                            matrix=fitz.Matrix(scale, scale), alpha=False, annots=False).tobytes("png")
                    except Exception as exc:
                        checked[page.number]["preview_error"] = type(exc).__name__
            return checked


def issue(page, category, detail, action, severity="warning", obj="PDF"):
    return {"page": page, "severity": severity, "category": category, "object": obj,
            "detail": detail, "suggested_action": action}


def evaluate(blob, work, count):
    record = {"deck_sha256": sha(blob), "count": count, "pages": [], "warnings": [],
              "rendered": False, "repair_plan": []}

    def flag(*args):
        item = issue(*args)
        record["warnings"].append(item["detail"])
        record["repair_plan"].append(item)

    try:
        pages = convert(blob, work)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, (ImportError, ValueError)) else type(exc).__name__
        flag(None, "preview_unavailable", "PDF preview unavailable (" + detail + "). Only native document checks ran.",
             "Check the converter, PDF reader and timeout. Rebuild to inspect the rendered slides.")
        return record
    record.update(rendered=True, pages=pages)
    if len(pages) != count:
        flag(min(len(pages), count) + 1, "page_count",
             f"Rendered {len(pages)} of {count} slides. Check hidden pages.",
             "Check hidden slides and the export range, then render the whole deck.", "error")
    for page in pages:
        n = page["page"]
        at = "Slide " + str(n)
        if page["blank"]:
            flag(n, "blank", at + " rendered as a solid color",
                 "Restore visible objects and check master visibility before exporting again.", "error")
        if page["edge_overflow"]:
            flag(n, "edge_overflow", at + " has text crossing the PDF edge",
                 "Shorten the affected text and move its frame inside the safe canvas.", "error")
        if page["overlapping_lines"]:
            flag(n, "text_overlap", at + " has overlapping text in the PDF",
                 "Inspect font substitution, line spacing and chart labels. Split dense material.")
        if page.get("preview_error"):
            flag(n, "page_preview", at + " PNG unavailable (" + page["preview_error"] + ")",
                 "Retry the single-page rasterization and verify its digest.", "warning", "PNG")
    return record


def check(work, target, blob, count, original, verifying, hold, local, save, options=None):
    """Stage an exact history in scratch and never overwrite an accepted file with a bad trial."""
    options = options or {}
    record = local(work, "render_review.json")
    saved = local(work, "versions/" + sha(blob) + ".pptx")
    source = local(work, "versions/" + sha(original) + ".pptx") if original is not None else None
    if verifying:
        proof = json.loads(record.read_bytes())
        if (proof.get("deck_sha256") != sha(blob) or proof.get("count") != count or
                saved.read_bytes() != blob or (source and source.read_bytes() != original) or
                proof.get("rejected")):
            raise hold("Deck or rendering record changed. Rebuild from the locked inputs.")
    else:
        if source is not None:
            save(source, original)
        proof = evaluate(blob, work, count)
        proof["repair_plan"] = list(options.get("repairs", [])) + proof["repair_plan"]
        proof["native_checks"] = options.get("native_checks", [])
        proof["previous_sha256"] = sha(original) if original is not None else None
        save(saved, blob)
        if saved.read_bytes() != blob:
            raise hold("Version readback failed")
        severe = [p for p in proof["pages"] if p["blank"] or p["edge_overflow"]]
        if severe and original:
            prior = evaluate(original, work, count)
            # Pre-existing empty or clipped pages merit a warning, not a failed revision.
            if prior["rendered"]:
                old = prior["pages"]
                severe = [p for p in severe if p["page"] > len(old) or
                          p["blank"] > old[p["page"]-1]["blank"] or
                          p["edge_overflow"] > old[p["page"]-1]["edge_overflow"]]
        if severe:
            if not target.exists() and original is not None:
                save(target, original)
            proof["rejected"] = [p["page"] for p in severe]
            proof["retained_sha256"] = sha(target.read_bytes()) if target.is_file() else None
        if not severe:
            exports = getattr(proof["pages"], "previews", {})
            routes = options.get("routes", {name: name for name in exports})
            proof["preview_sha256"] = {}
            for key, src in routes.items():
                # A partial export cannot establish slide numbering for the deck.
                if src in exports and len(proof["pages"]) == count:
                    value = exports[src]
                    save(local(work, "versions/" + sha(blob) + "/" + key), value)
                    proof["preview_sha256"][key] = sha(value)
            for name in sorted(set(options.get("required", [])) - proof["preview_sha256"].keys()):
                src = routes.get(name, "")
                page = int(Path(src).stem.split("-")[-1]) if src.startswith("previews/slide-") else None
                proof["repair_plan"].append(issue(page, "required_preview", "Missing preview " + name,
                    "Check the required path, allowed_files, page number and converter, then rebuild.", "error", name))
        save(record, proof)
        if severe:
            raise hold("Blank page or text beyond the PDF edge on slides " +
                       ", ".join(map(str, proof["rejected"])) + ". Previous bytes retained. See render_review.json.")
    for name, expected in proof.get("preview_sha256", {}).items():
        cached = local(work, "versions/" + sha(blob) + "/" + name)
        if sha(cached.read_bytes()) != expected:
            raise hold("Rendered evidence changed: " + name)
    return {"preview_sha256": proof.get("preview_sha256", {}), "rendered": proof["rendered"], "render_review_sha256": sha(record.read_bytes()),
            "warnings": proof["warnings"]}
