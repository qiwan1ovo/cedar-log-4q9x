"""Measure a returned figure, restore local edits, and export inspection views."""
import hashlib
import math
import re

from PIL import Image, ImageChops, ImageFilter, ImageStat, PngImagePlugin

_RESAMPLE = getattr(Image, "Resampling", Image)


def _visible(im):
    if "A" not in im.getbands():
        return im.convert("RGB") if im.mode != "RGB" else im
    paper = Image.new("RGB", im.size, "white")
    paper.paste(im, mask=im.getchannel("A"))
    return paper


def _extend(box, size, pad):
    x, y, r, b = box
    return max(0, x - pad), max(0, y - pad), min(size[0], r + pad), min(size[1], b + pad)


def _boxes(row, size):
    for key in ("box", "erase"):
        value = row.get(key)
        if not isinstance(value, (tuple, list)):
            continue
        for box in ([value] if value and isinstance(value[0], (float, int)) else value):
            if isinstance(box, (tuple, list)) and len(box) == 4:
                x, y, r, b = _extend(tuple(round(n) for n in box), size, 0)
                if r > x and b > y:
                    yield x, y, r, b


def _delta(a, b):
    r, g, blue = ImageChops.difference(a, b).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), blue)


def _register(a, b, targets):
    """Score each displacement on identical support, with no wrapped edge pixels."""
    w, h = a.size
    if min(w, h) < 10:
        return 0, 0
    common = (4, 4, w - 4, h - 4)
    sample = a.crop(common)
    mask = ImageChops.invert(targets.crop(common))
    if not mask.getbbox() or all(lo == hi for lo, hi in ImageStat.Stat(sample, mask).extrema):
        # Blank margins carry no positional evidence. Moving the candidate could
        # otherwise appear to improve the score by pushing a label off the page.
        return 0, 0

    def score(shift):
        dx, dy = shift
        patch = b.crop((4 - dx, 4 - dy, w - 4 - dx, h - 4 - dy))
        hist = ImageChops.difference(sample, patch).histogram(mask)
        # The denominator is constant. Prefer the shortest shift on exact ties.
        return sum((v % 256) * n for v, n in enumerate(hist)), dx * dx + dy * dy

    return min(((x, y) for x in range(-4, 5) for y in range(-4, 5)), key=score)


def _regions(mask):
    """Group touching runs of occupied 4 px cells, then tighten at native resolution."""
    cells = mask.reduce(4).point(lambda x: 255 if x else 0)
    data, width = cells.tobytes(), cells.width
    groups, previous = {}, []
    for y in range(cells.height):
        row = data[y * width:(y + 1) * width]
        runs, left = [], 0
        for match in re.finditer(b"\xff+", row):
            x, r = match.span()
            while left < len(previous) and previous[left][1] < x:
                left += 1
            roots = set()
            for i in range(left, len(previous)):
                if previous[i][0] > r:
                    break
                roots.add(previous[i][2])
            key = (y, x)
            bounds = [x, y, r, y + 1]
            for old in roots:
                other = groups.pop(old)
                bounds = [min(bounds[0], other[0]), min(bounds[1], other[1]),
                          max(bounds[2], other[2]), y + 1]
            if roots:
                for run in previous[left:] + runs:
                    if run[2] in roots:
                        run[2] = key
            groups[key] = bounds
            runs.append([x, r, key])
        previous = runs
    for cells_box in groups.values():
        x, y, r, b = _extend([n * 4 for n in cells_box], mask.size, 0)
        l, t, u, v = mask.crop((x, y, r, b)).getbbox()
        yield _extend((x + l, y + t, x + u, y + v), mask.size, 10)


def _blend(original, aligned, a, b, changed, allowed):
    canvas, regions, offsets = original.copy(), [], []
    for box in _regions(changed):
        x, y, r, bot = box
        w, h = r - x, bot - y
        core = changed.crop(box)
        ring = Image.new("L", (w, h), 255)
        if min(w, h) > 6:
            ring.paste(0, (3, 3, w - 3, h - 3))
        ring = ImageChops.subtract(ring, core)
        diff = ImageChops.subtract(a.crop(box), b.crop(box), offset=128)
        tone = [m - 128 for m in ImageStat.Stat(diff, ring).median] if ring.getbbox() else [0] * 3
        patch = aligned.crop(box)
        lut = [max(0, min(255, n + d)) for d in tone for n in range(256)]
        if patch.mode == "RGBA":
            lut.extend(range(256))
        patch = patch.point(lut)
        # The ring fades into the source. Keep every changed stroke fully opaque.
        surround = Image.new("L", (w, h))
        if min(w, h) > 8:
            surround.paste(255, (4, 4, w - 4, h - 4))
        alpha = ImageChops.lighter(core, surround.filter(ImageFilter.GaussianBlur(3)))
        if allowed is not None:
            alpha = ImageChops.multiply(alpha, allowed.crop(box))
        canvas.paste(patch, box, alpha)
        regions.append(box)
        offsets.append(tone)
    return canvas, regions, offsets


def _scores(a, b, targets):
    edge = 2 if min(a.size) > 8 else 0
    interior = (edge, edge, a.width - edge, a.height - edge)
    size = min(64, a.width - 2 * edge), min(64, a.height - 2 * edge)
    clear = targets.resize(size, _RESAMPLE.BOX, box=interior).filter(ImageFilter.MaxFilter(3))
    grids = [im.resize(size, _RESAMPLE.BOX, box=interior).filter(ImageFilter.GaussianBlur(0.8))
             for im in (a, b)]

    def pixels(im):
        return im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()

    ab = list(zip(*(pixels(g) for g in grids)))
    sample = [p for p, flag in zip(ab, pixels(clear)) if not flag] or ab
    values = [(sum(u) / 3, sum(v) / 3) for u, v in sample]
    n = len(values)
    ma, mb = [sum(t) / n for t in zip(*values)]
    va = sum((x - ma) ** 2 for x, y in values)
    vb = sum((y - mb) ** 2 for x, y in values)
    if min(va, vb) < n:
        rms = math.sqrt(sum((x - y) ** 2 for x, y in values) / n)
        corr = 0.0 if va > 25 * n and vb < n else max(0.0, 1 - rms / 96)
    else:
        corr = sum((x - ma) * (y - mb) for x, y in values) / math.sqrt(va * vb)
    ink = [(x, y) for u, v in sample if min(u + v) < 245 for x, y in zip(u, v)]
    norm = math.sqrt(sum(x * x for x, y in ink) * sum(y * y for x, y in ink))
    cosine = sum(x * y for x, y in ink) / norm if norm else float(all(x == y for x, y in ink))
    return round(corr, 6), round(cosine, 6)


def _save_view(view, path):
    if path.is_symlink():
        raise ValueError(f"Refusing to overwrite linked diagnostic {path}")
    note = PngImagePlugin.PngInfo()
    note.add_text("Software", "Lamina Type")
    view.save(path, pnginfo=note)


def _diagnostics(a, b, work, areas):
    tiles, strips = work / "audit_tiles", work / "audit_strips"
    for folder in (tiles, strips):
        if folder.resolve().parent != work.resolve():
            raise ValueError(f"Diagnostic folder must be inside work: {folder}")
        folder.mkdir(parents=True, exist_ok=True)
    delta = _delta(a, b)
    heat = delta.convert("P")
    heat.putpalette([n for v in range(256) for n in
                     (min(255, v * 7), min(255, v * 2), max(0, v - 140))])
    _save_view(heat, work / "diff_heatmap.png")
    w, h = a.size
    for i in range(4):
        x, y = i % 2, i // 2
        box = (x * w // 2, y * h // 2, max(1, (x + 1) * w // 2), max(1, (y + 1) * h // 2))
        _save_view(b.crop(box), tiles / ("q%d.png" % (i + 1)))
    jobs = [(key, _extend(box, a.size, 8)) for key, box in areas if box]
    if not areas or len(jobs) < len(areas):
        jobs.extend((None, (0, i * h // 3, w, (i + 1) * h // 3)) for i in range(3))
    index = []
    for key, (l, t, r, bot) in jobs:
        for y in range(t, bot, 640):
            for x in range(l, r, 2048):
                box = x, y, min(r, x + 2048), min(bot, y + 640)
                pw, ph = box[2] - x, box[3] - y
                pair = Image.new("RGB", (pw, 2 * ph))
                pair.paste(a.crop(box))
                pair.paste(b.crop(box), (0, ph))
                path = strips / ("%03d.png" % (len(index) + 1))
                _save_view(pair.resize((3 * pw, 6 * ph), _RESAMPLE.NEAREST), path)
                index.append(dict(label_id=key, box=box, path=path.relative_to(work).as_posix(),
                                  sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    for path in strips.glob("*.png"):
        if path.is_symlink() or not re.fullmatch(r"[0-9]{3,}", path.stem) or int(path.stem) <= len(index):
            continue
        try:
            with Image.open(path) as previous:
                owned = previous.info.get("Software") == "Lamina Type"
            if owned:
                path.unlink()
        except OSError:
            pass
    return index


def audit(original, candidate, labels, scenario, work, exact=False, mask=None):
    """Return the proposed release and evidence. Inputs and publication stay untouched."""
    w, h = original.size
    drift = abs(candidate.width * h - candidate.height * w) / (candidate.height * w)
    if candidate.size != original.size:
        candidate = candidate.resize(original.size, _RESAMPLE.LANCZOS)
    targets = Image.new("L", original.size)
    areas = []
    for row in labels:
        boxes = list(_boxes(row, original.size))
        for rect in boxes:
            targets.paste(255, rect)
        bounds = None
        if boxes:
            xs, ys, rs, bs = zip(*boxes)
            bounds = min(xs), min(ys), max(rs), max(bs)
        areas.append((row.get("label_id"), bounds))
    if exact and mask is not None:
        targets = mask
    a, b = _visible(original), _visible(candidate)
    changed = _delta(a, b).point(lambda v: 255 if v > 12 else 0)
    fraction = changed.histogram()[255] / (w * h)
    localized = not exact and scenario != "glossary_translate" and fraction <= 0.45
    dx, dy = _register(a, b, targets) if localized else (0, 0)
    aligned = candidate
    if dx or dy:
        aligned = original.copy()
        aligned.paste(candidate, (dx, dy))
        b = _visible(aligned)
        changed = _delta(a, b).point(lambda v: 255 if v > 12 else 0)
    regions, offsets, warnings = [], [], []
    if localized:
        mode = "localized"
        allowed = targets if areas and all(box for _, box in areas) else None
        if allowed is not None:
            changed = ImageChops.multiply(allowed, changed)
        if aligned.mode != original.mode:
            aligned = b if original.mode == "RGB" else aligned.convert(original.mode)
        result, regions, offsets = _blend(original, aligned, a, b, changed, allowed)
        if not regions:
            warnings.append("No significant local changes detected. Check the requested labels.")
    else:
        mode, result = ("exact" if exact else "full"), candidate
        dx = dy = 0
    # A glyph that fills a cell must not bleed into neighbouring control cells.
    control = Image.composite(a, b, targets) if exact else b
    corr, cosine = _scores(a, control, targets)
    if corr < 0.88:
        warnings.append("Inspect the alignment and structure of the figure.")
    if cosine < 0.92:
        warnings.append("Compare the original foreground colors with the edited figure.")
    final = _visible(result)
    delta = _delta(a, final)
    edge = _delta(a, b)
    if min(w, h) > 4:
        edge.paste(0, (2, 2, w - 2, h - 2))
    if edge.getextrema()[1] > 12:
        warnings.append("Inspect changed ink in the outer two pixels.")
    outside = ImageChops.subtract(delta, targets)
    outside_count = w * h - outside.histogram()[0]
    strips = _diagnostics(a, final, work, areas)
    composition = dict(mode=mode, shift=[dx, dy], changed_fraction=fraction, regions=regions,
                       tone_offsets=offsets, margin_px=10, feather_px=3)
    return result, dict(grid_corr=corr, aspect_drift=drift, color_cosine=cosine,
                        outside_changed_pixels=outside_count, warnings=warnings,
                        composition=composition, strips=strips)
