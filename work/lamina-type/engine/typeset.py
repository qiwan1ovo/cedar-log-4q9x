"""Masked label replacement on the original pixel lattice. Rectangles are half-open."""
import os
import re
from functools import lru_cache, reduce
from itertools import groupby
from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageStat

try:
    from fontTools.ttLib import TTFont
except ImportError:
    TTFont = None


def _rect(box, size):
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError(f"Expected [x1,y1,x2,y2], got {box!r}")
    x, y, r, b = (round(float(v)) for v in box)
    if not (0 <= x < r <= size[0] and 0 <= y < b <= size[1]):
        raise ValueError(f"Invalid box {box} for {size}")
    return x, y, r, b


def _parts(row, size, roots):
    """Yield erase rectangles, each with an optional local binary stencil."""
    erase = row.get("erase")
    mask = row.get("mask") or row.get("erase_mask")
    if isinstance(erase, dict):
        mask = erase.get("mask", mask)
        erase = erase.get("boxes", erase.get("box"))
    if isinstance(erase, (str, Path, Image.Image)):
        mask, erase = erase, None
    if mask is not None:
        if not isinstance(mask, Image.Image):
            path = next((root / mask for root in reversed(roots) if (root / mask).is_file()), None)
            if path is None:
                raise ValueError(f"Missing erase mask {mask}")
            with Image.open(path) as file:
                mask = file.convert("L")
        mask = mask.convert("L").point(lambda n: 255 if n else 0)
        if mask.size != size:
            x, y, r, b = _rect(row.get("box"), size)
            if mask.size != (r - x, b - y):
                raise ValueError("Mask must match the canvas or label box")
            local, mask = mask, Image.new("L", size)
            mask.paste(local, (x, y))
        if not mask.getbbox():
            raise ValueError("Empty erase mask")
    if erase is None or isinstance(erase, bool):
        erase = mask.getbbox() if mask is not None else row.get("box")
    boxes = erase if erase and isinstance(erase[0], (tuple, list)) else [erase]
    for box in boxes:
        box = _rect(box, size)
        yield box, mask.crop(box) if mask is not None else None


def _union(size, pieces):
    allowed = Image.new("L", size)
    for box, stencil in pieces:
        allowed.paste(255, box, stencil)
    return allowed


def _jobs(size, labels, roots):
    for row in labels:
        if row.get("action", "edit") in ("edit", "delete") and not row.get("not_in_figure"):
            yield row, list(_parts(row, size, roots))


def erase_mask(size, labels, roots):
    return _union(size, (piece for _, parts in _jobs(size, labels, roots) for piece in parts))


def _background(original, allowed, box, stencil, tolerance=12):
    x, y, r, b = box
    outer = max(0, x - 2), max(0, y - 2), min(original.width, r + 2), min(original.height, b + 2)
    crop = original.crop(outer)
    part = Image.new("L", crop.size)
    u, v = x - outer[0], y - outer[1]
    part.paste(255, (u, v, u + r - x, v + b - y), stencil)
    ring = ImageChops.subtract(part.filter(ImageFilter.MaxFilter(5)), allowed.crop(outer))
    stats = ImageStat.Stat(crop, ring)
    if not stats.count[0] or any(sd**2 + (avg - mid)**2 > tolerance**2
                                 for sd, avg, mid in zip(stats.stddev, stats.mean, stats.median)):
        raise ValueError(f"Cannot infer flat background at {box}. Supply --clean with text erased.")
    return tuple(stats.median)


@lru_cache(maxsize=1)
def _installed():
    directory = os.environ.get("LAMINA_FONT_DIR")
    folders = [Path(directory)] if directory else [
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts",
        Path("/System/Library/Fonts"), Path("/Library/Fonts")]
    found = {}
    for directory in folders:
        if directory.is_dir():
            for path in sorted(directory.rglob("*")):
                if path.suffix.lower() in {".ttf", ".otf", ".ttc", ".otc"}:
                    found.setdefault(path.name.lower(), path)
    return found


def _faces(style, roots):
    bold = style.get("bold") or str(style.get("weight", "")).lower() in ("bold", "700")
    choices = ["DejaVuSans-Bold.ttf", "NotoSans-Bold.ttf", "arialbd.ttf", "segoeuib.ttf",
               "NotoSansCJK-Bold.ttc", "msyhbd.ttc"] if bold else []
    choices += ["DejaVuSans.ttf", "NotoSans-Regular.ttf", "arial.ttf", "segoeui.ttf",
                "LiberationSans-Regular.ttf", "NotoSansCJK-Regular.ttc", "NotoSansCJKsc-Regular.otf",
                "NotoSansSC-VF.ttf", "msyh.ttc", "simhei.ttf", "wqy-zenhei.ttc", "PingFang.ttc",
                "Arial Unicode.ttf", "Arial.ttf", "calibri.ttf", "cambria.ttc", "simsun.ttc",
                "NotoSansMath-Regular.ttf", "STIXGeneral.otf", "DejaVuSerif.ttf"]
    preferred = style.get("font_path") or style.get("font") or style.get("font_family")
    if preferred:
        choices.insert(0, str(preferred))
    seen = set()
    for name in choices:
        names = [name] if Path(name).suffix else [name + ext for ext in (".ttf", ".ttc", ".otf")]
        for filename in names:
            path = next((d / filename for root in roots for d in (root, root / "fonts")
                         if (d / filename).is_file()), None) or _installed().get(filename.lower())
            if not path or path in seen:
                continue
            seen.add(path)
            sc = path.name.lower().startswith("notosanscjk") and path.suffix.lower() == ".ttc"
            index = style.get("font_index") if sc or name == preferred else None
            yield str(path), int(index if index is not None else 2 if sc else 0)


@lru_cache(maxsize=96)
def _font(face, size):
    font = ImageFont.truetype(face[0], size, index=face[1])
    # Some variable CJK fonts start at weight 100, even for an ordinary sans request.
    if font.getname()[1].lower() in ("thin", "hairline"):
        try:
            if b"Regular" in font.get_variation_names():
                font.set_variation_by_name("Regular")
        except (OSError, ValueError, AttributeError):
            pass
    return font


@lru_cache(maxsize=16)
def _coverage(face):
    if TTFont is not None:
        try:
            with TTFont(face[0], fontNumber=face[1], lazy=True) as font:
                return frozenset(code for code, glyph in (font.getBestCmap() or {}).items()
                                 if glyph != ".notdef")
        except Exception:  # A font may be readable only through FreeType.
            pass
    return None


@lru_cache(maxsize=4096)
def _supports(face, char):
    try:
        probe = _font(face, 42)
        cmap = _coverage(face)
        if cmap is not None:
            return ord(char) in cmap
        # Compare both dimensions and coverage against this face's missing-glyph bitmap.
        ink, missing = probe.getmask(char), probe.getmask(chr(0x10FFFF))
        return (char.isspace() or ink.getbbox()) and (ink.size != missing.size or bytes(ink) != bytes(missing))
    except (OSError, ValueError, UnicodeError):
        return False


def _select(text, style, roots):
    faces = list(_faces(style, roots))
    selected = {}
    for char in dict.fromkeys(text.replace("\n", "")):
        face = next((face for face in faces if _supports(face, char)), None)
        if face is None:
            raise ValueError(f"No usable glyph for {char!r} U+{ord(char):04X}. Supply a covering font_path.")
        selected[char] = face
    return selected


_NUMBER = r"[−+-]?\d+(?:\.\d+)?"
_POWER = r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+"
_UNIT = (r"\s*(?:°[CF]|[%‰℃]|(?:[kMGcmnµμ]?m|[kµμmn]?g|[mkµμn]?mol|[mµμ]?L|ha|[kM]?Pa|Hz|s|h|d|W)"
         rf"(?:{_POWER})?(?![A-Za-z]))")
_KEEP = re.compile(
    r"\([^()]*\)|（[^（）]*）"
    r"|(?:\b[pPnNqQ]\s*[<>=≤≥≈]+|[<>≤≥≈]|(?<![A-Za-z])(?:R²|r²|F|t|r)\s*=)"
    rf"\s*{_NUMBER}(?:\s*×\s*10{_POWER})?(?:{_UNIT})*"
    rf"|{_NUMBER}\s*×\s*10{_POWER}(?:{_UNIT})*"
    rf"|{_NUMBER}(?:\s*(?:×|±)\s*\d+(?:\.\d+)?)?(?:{_POWER})?(?:{_UNIT})+"
)


def _balanced(text, selected):
    """Choose a single semantic break, weighting visual width over character count."""
    forbidden = {i for match in _KEEP.finditer(text) for i in range(match.start() + 1, match.end())}
    widths = [0]
    for char in text:
        widths.append(widths[-1] + _font(selected[char], 32).getlength(char))
    scores = []
    for i in range(1, len(text)):
        a, b = text[i - 1], text[i]
        if i in forbidden or a in "（([“" or b in "，。、；：？！）)]”":
            continue
        if not (a.isspace() or a in ",;:，；：" or re.search(r"[\u3400-\u9fff]", a + b)):
            continue
        left, right = text[:i].rstrip(), text[i:].lstrip()
        if not left or not right:
            continue
        score = abs(2 * widths[i] - widths[-1]) / max(1, widths[-1])
        if re.search(r"\b(?:a|the|in|of|for|to|and|or|with|by|on)$", left, re.I):
            score += 0.2
        if left[-1] in ",;:，；：" or re.match(r"(?:in|of|for|to|and|with|under|across)\b", right, re.I):
            score -= 0.08
        scores.append((score, i, left, right))
    return list(min(scores)[2:]) if scores else [text]


def _ink(lines, selected, size, gap, align, room):
    """Use a shared baseline for font runs so exponents keep their native vertical metrics."""
    blocks = []
    for line in lines:
        x = 0
        runs, boxes = [], []
        for face, chars in groupby(line, key=selected.__getitem__):
            font, string = _font(face, size), "".join(chars)
            l, t, r, b = font.getbbox(string, anchor="ls")
            boxes.append((round(x) + l, t, round(x) + r, b))
            runs.append((round(x), string, font))
            x += font.getlength(string)
        l, t, r, b = [fn(vals) for fn, vals in zip((min, min, max, max), zip(*boxes))]
        if r - l > room[0] or b - t > room[1]:
            return None
        layer = Image.new("L", (max(r - l, 1), max(b - t, 1)))
        draw = ImageDraw.Draw(layer)
        for x, string, font in runs:
            draw.text((x - l, -t), string, font=font, anchor="ls", fill=255)
        if not layer.getbbox():
            raise ValueError(f"Empty glyph bitmap for {line!r}")
        blocks.append(layer.crop(layer.getbbox()))
    width = max(part.width for part in blocks)
    out = Image.new("L", (width, sum(part.height for part in blocks) + gap * (len(blocks) - 1)))
    y = 0
    for part in blocks:
        out.paste(part, (round((width - part.width) * align), y))
        y += part.height + gap
    return out


def _sample_ink(original, box):
    """Estimate lettering against the two-pixel paper rim before erasure."""
    patch = original.crop(box).convert("RGB")
    w, h = patch.size
    if w <= 4 or h <= 4:
        return "#111111"
    rim = Image.new("L", patch.size, 255)
    rim.paste(0, (2, 2, w - 2, h - 2))
    paper = tuple(ImageStat.Stat(patch, rim).median)
    delta = ImageChops.difference(patch, Image.new("RGB", patch.size, paper))
    contrast = reduce(ImageChops.lighter, delta.split())
    mask = ImageChops.subtract(contrast.point(lambda d: 255 if d > 30 else 0), rim)
    ink = ImageStat.Stat(patch, mask)
    if ink.count[0] < 8:
        return "#111111"
    rgb = tuple(ink.median)
    return rgb + (255,) if original.mode == "RGBA" else rgb


def _typeset(canvas, original, row, pieces, rules, roots, warnings):
    style = {**rules, **(row.get("style") or {}), **row}
    x, y, r, b = box = _rect(row.get("box"), canvas.size)
    rotation = int(style.get("rotation", 0)) % 360
    if rotation not in (0, 90, 270):
        raise ValueError("Use a rotation of 0, 90 or 270 degrees")
    w, h = (b - y, r - x) if rotation else (r - x, b - y)
    pad = max(0, int(style.get("padding", 1)))
    align = {"left": 0, "right": 1}.get(str(style.get("alignment", style.get("align"))).lower(), .5)
    lines = [s.strip() for s in row["expected_text"].replace("\t", " ").splitlines() if s.strip()]
    if not lines:
        raise ValueError(f"Empty replacement for {row['label_id']}. Set delete=true to erase.")
    selected = _select("".join(lines), style, roots)
    wrap = style.get("lines", style.get("wrap", style.get("max_lines")))
    single = str(style.get("wrap", wrap)).lower() in {"false", "1", "0", "off"}
    force_wrap = not single and str(wrap).lower() in {"2", "true", "balanced", "semantic", "two"}
    if len(lines) == 1 and force_wrap:
        lines = _balanced(lines[0], selected)
        if len(lines) == 1:
            warnings.append(f"{row['label_id']}: no safe line break")
    allowed = _union((r - x, b - y), (((u - x, v - y, s - x, t - y), mask)
                                     for (u, v, s, t), mask in pieces))
    requested = style.get("font_size") or style.get("size") or style.get("max_size") or h * 2
    minimum = int(style.get("min_size", 8))

    def fit(candidate):
        low, high, best = 2, min(max(2, int(float(requested))), h * 2), None
        while low <= high:
            size = (low + high) // 2
            gap = max(0, int(style.get("line_gap", max(1, round(size * .18)))))
            ink = _ink(candidate, selected, size, gap, align, (w - 2 * pad, h - 2 * pad))
            if ink is not None and ink.height <= h - 2 * pad:
                local = Image.new("L", (w, h))
                local.paste(ink, (pad + round((w - 2 * pad - ink.width) * align), (h - ink.height) // 2))
                if rotation:
                    local = local.rotate(rotation, expand=True)
                if not ImageChops.subtract(local, allowed).getbbox():
                    best = size, local
                    low = size + 1
                    continue
            high = size - 1
        return best

    best = fit(lines)
    if len(lines) == 1 and not single and not force_wrap and (not best or best[0] < minimum):
        wrapped = _balanced(lines[0], selected)
        if len(wrapped) == 2:
            alternative = fit(wrapped)
            if alternative and (not best or alternative[0] > best[0]):
                best, lines = alternative, wrapped
    if not best:
        raise ValueError(f"{row['label_id']}: no complete text fits inside the authorized erase mask")
    size, ink = best
    if size < minimum:
        warnings.append(f"{row['label_id']}: inspect small {size}px text at reading scale")
    color = style.get("color")
    if color is None:
        color = _sample_ink(original, box)
    if isinstance(color, str):
        color = ImageColor.getcolor(color, canvas.mode)
    elif isinstance(color, (tuple, list)):
        color = tuple(color[:len(canvas.getbands())])
    canvas.paste(color, box, ink)
    fonts = [f"{Path(name).name}#{index}" for name, index in dict.fromkeys(selected.values())]
    ink_box = [off + v for off, v in zip((x, y, x, y), ink.getbbox())]
    return dict(label_id=row["label_id"], lines=lines, font_size=size, fonts=fonts, ink_box=ink_box)


def render(original, clean, labels, rules, roots, uniform=False):
    """Replace only authorized pixels. Never mutate either input image."""
    size = original.size
    jobs = list(_jobs(size, labels, roots))
    allowed = _union(size, (piece for _, pieces in jobs for piece in pieces))
    canvas = original.copy()
    warnings = []
    if clean is not None:
        base = clean.convert(original.mode)
        if base.size != size:
            base = base.resize(size, getattr(Image, "Resampling", Image).LANCZOS)
        canvas.paste(base, (0, 0), allowed)
        # A near-white eraser can leave a rectangular seam on slightly tinted paper.
        # Only adjust a solid patch when the unedited perimeter agrees on one shade.
        for row, pieces in jobs:
            for box, stencil in pieces:
                extrema = base.crop(box).getextrema()
                if stencil is not None or any(a != b for a, b in extrema):
                    continue
                try:
                    color = _background(original, allowed, box, None, tolerance=1)
                except ValueError:
                    continue
                drift = max(abs(a - c) for (a, _), c in zip(extrema, color))
                if 0 < drift <= 24:
                    canvas.paste(color, box)
                    warnings.append(f"{row['label_id']}: matched solid fill to the surrounding paper.")
    elif uniform:
        for _, pieces in jobs:
            for box, stencil in pieces:
                canvas.paste(_background(original, allowed, box, stencil), box, stencil)
    elif jobs:
        raise ValueError("Supply --clean or use --uniform-bg on flat backgrounds")
    results = []
    for row, pieces in jobs:
        if row.get("delete") or row.get("action") == "delete":
            results.append(dict(label_id=row["label_id"], lines=[], fonts=[], ink_box=None))
        else:
            results.append(_typeset(canvas, original, row, pieces, rules, roots, warnings))
    canvas.paste(original, (0, 0), ImageChops.invert(allowed))
    delta = reduce(ImageChops.lighter, ImageChops.difference(original, canvas).split())
    outside = ImageChops.subtract(delta, allowed)
    changed = size[0] * size[1] - outside.histogram()[0]
    return canvas, dict(outside_changed_pixels=changed, warnings=warnings, labels=results)
