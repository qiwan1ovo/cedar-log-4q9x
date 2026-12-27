"""Measure a returned figure, restore local edits, and export inspection views."""
import hashlib
import heapq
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
        if isinstance(value, dict):
            value = value.get("boxes", value.get("box"))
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


def _shift_tolerant_delta(a, final, radius=2):
    """Find unmatched colors in both directions within a local displacement window."""
    w, h = a.size
    if min(w, h) <= 2 * radius:
        return Image.new("L", a.size)
    fwd = rev = _delta(a, final)
    for dx in range(-radius, radius + 1):
        for dy in range(-radius, radius + 1):
            if dx or dy:
                diff = _delta(ImageChops.offset(a, dx, dy), final)
                fwd = ImageChops.darker(fwd, diff)
                # Each pair is also evidence at its source coordinate. Reuse its
                # channel-max difference to detect strokes missing from the edit.
                rev = ImageChops.darker(rev, ImageChops.offset(diff, -dx, -dy))
    structural = ImageChops.lighter(fwd, rev)
    # Suppress every coordinate at which offset could have wrapped an edge.
    if radius:
        structural.paste(0, (0, 0, w, radius))
        structural.paste(0, (0, h - radius, w, h))
        structural.paste(0, (0, 0, radius, h))
        structural.paste(0, (w - radius, 0, w, h))
    return structural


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


def _components(mask, count_mask=None):
    """Merge 8-connected runs, counting only real pixels when grouping dilated ink."""
    data, width = mask.tobytes(), mask.width
    counted = count_mask.tobytes() if count_mask is not None else None
    groups, previous = {}, []
    for y in range(mask.height):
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
            key = roots.pop() if roots else (y, x)
            group = groups.setdefault(key, dict(bbox=[x, y, r, y + 1], changed_pixels=0))
            bounds = group["bbox"]
            bounds[:] = min(bounds[0], x), bounds[1], max(bounds[2], r), y + 1
            start = y * width
            group["changed_pixels"] += (r - x if counted is None else
                                        counted.count(b"\xff", start + x, start + r))
            for old in roots:
                other = groups.pop(old)
                l, t, u, _ = other["bbox"]
                bounds[:] = min(bounds[0], l), min(bounds[1], t), max(bounds[2], u), y + 1
                group["changed_pixels"] += other["changed_pixels"]
            if roots:
                for run in previous[left:] + runs:
                    if run[2] in roots:
                        run[2] = key
            runs.append([x, r, key])
        previous = runs
    return list(groups.values())


def _regions(mask):
    """Grow approximate 4 px components only for feathering, never for the drift gate."""
    cells = mask.reduce(4).point(lambda x: 255 if x else 0)
    for component in _components(cells):
        cells_box = component["bbox"]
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
    span = a.width - 2 * edge, a.height - 2 * edge
    scale = min(1, 96 / max(span))
    size = tuple(min(n, max(16, round(n * scale))) for n in span)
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


def _diagnostics(a, b, work, areas, wide_banner):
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
    jobs = [(key, _extend(box, a.size, 12), None) for key, box in areas if box]
    if not areas or len(jobs) < len(areas):
        jobs.extend((None, (0, i * h // 3, w, (i + 1) * h // 3), None) for i in range(3))
    if wide_banner:
        width = min(w, max(24, w // 10))
        jobs.extend([(None, (0, 0, width, h), "left"), (None, (w - width, 0, w, h), "right")])
    index = []
    for key, (l, t, r, bot), margin in jobs:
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
                if margin:
                    index[-1]["margin"] = margin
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


def _crossing_strokes(contrast):
    """Trace continuous paths between edges, leaving attached letter strokes auditable."""
    w, h = contrast.size
    # A dark sentinel frame outside the binary mask prevents wraparound in the search.
    stride = w + 2
    padded = Image.new("L", (stride, h + 2))
    padded.paste(contrast, (1, 1))
    ink = padded.tobytes()
    edges = [range(stride + 1, stride + w + 1), range(h * stride + 1, h * stride + w + 1),
             range(stride + 1, (h + 1) * stride, stride), range(stride + w, (h + 1) * stride, stride)]
    hits = [[p for p in edge if ink[p]] for edge in edges]
    hits = [edge for edge in hits if edge]
    steps = [(dy * stride + dx, 14 if dx and dy else 10)
             for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy]
    bridge = bytearray(len(ink))
    if len(hits) < 2:
        return Image.new("L", contrast.size)
    for start in hits:
        # Weighted 8-neighbour distances include diagonal connectors and bends.
        dist = dict.fromkeys(start, 0)
        queue = [(0, p) for p in start]
        while queue:
            cost, pos = heapq.heappop(queue)
            if cost != dist[pos]:
                continue
            for step, weight in steps:
                q = pos + step
                if ink[q] and cost + weight < dist.get(q, math.inf):
                    dist[q] = cost + weight
                    heapq.heappush(queue, (cost + weight, q))
        paths = [p for edge in hits if edge is not start for p in edge if p in dist]
        seen = set()
        while paths:
            pos = paths.pop()
            if pos in seen:
                continue
            seen.add(pos)
            bridge[pos] = 255
            paths.extend(pos + step for step, weight in steps
                         if dist.get(pos + step) == dist[pos] - weight)
    return Image.frombytes("L", padded.size, bytes(bridge)).crop((1, 1, w + 1, h + 1))


def _deletion(original, final, box, key):
    before, after = original.crop(box), final.crop(box)
    w, h = before.size
    inset = min(3, (min(w, h) - 1) // 2)
    interior = inset, inset, w - inset, h - inset
    ring = Image.new("L", before.size, 255)
    if inset:
        ring.paste(0, interior)
    # Pick the dominant color cluster in the three-pixel rim, ignoring thin connectors.
    colors = before.quantize(colors=16)
    peak = max(enumerate(colors.histogram(ring)), key=lambda pair: pair[1])[0]
    paper = tuple(colors.getpalette()[peak * 3:peak * 3 + 3])
    background = Image.new("RGB", before.size, paper)
    old, new = _delta(before, background), _delta(after, background)
    crossing = _crossing_strokes(old.point(lambda v: 255 if v > 30 else 0))
    # Include the one-pixel fringe of a diagonal or bent connector in its footprint.
    ink = ImageChops.subtract(old.point(lambda v: 255 if v > 25 else 0),
                              crossing.filter(ImageFilter.MaxFilter(3)))
    count = ink.histogram()[255]
    remaining = sum(new.histogram(ink)[19:])
    ratio = remaining / count if count else 0
    line = crossing.crop(interior)
    strokes = line.histogram()[255]
    interior_patch = after.crop(interior)
    stats = ImageStat.Stat(interior_patch)
    flatness = max(stats.stddev)
    local = Image.new("RGB", interior_patch.size, tuple(stats.median))
    kept = sum(_delta(interior_patch, local).histogram(line)[31:])
    defects = []
    if remaining >= 4 and ratio >= .08:
        defects.append("residual_delete_ink")
    if strokes and kept < .2 * strokes and flatness < 2.5:
        defects.append("delete_cut_crossing_line")
    return dict(label_id=key, bbox=list(box), paper=paper, orig_ink=count, remaining_ink=remaining,
                remaining_ratio=ratio, crossing_pixels=strokes, remaining_crossing_pixels=kept,
                interior_stddev=flatness, defects=defects)


def _outside_clusters(a, final, changed, targets, mode):
    excluded = targets.filter(ImageFilter.MaxFilter(5))
    if mode != "full":
        return _components(ImageChops.subtract(changed, excluded)), 16

    structural = _shift_tolerant_delta(a, final)
    residual = ImageChops.subtract(structural.point(lambda v: 255 if v > 45 else 0), excluded)
    groups = _components(residual.filter(ImageFilter.MaxFilter(3)), count_mask=residual)
    for group in groups:
        # The masked two-pixel border ensures the grouping halo was never clipped.
        x, y, r, b = group["bbox"]
        group["bbox"] = [x + 1, y + 1, r - 1, b - 1]
    return groups, 24


def _pixel_gates(a, final, delta, jobs, targets, mode, check_outside):
    changed = delta.point(lambda v: 255 if v > 12 else 0)
    blocking, per_label, deletions = [], [], []
    for key, action, boxes, bounds in jobs:
        if not bounds:
            continue
        x, y, r, b = bounds
        union = Image.new("L", (r - x, b - y))
        for l, t, right, bottom in boxes:
            union.paste(255, (l - x, t - y, right - x, bottom - y))
        area = union.histogram()[255]
        count = changed.crop(bounds).histogram(union)[255]
        defects = []
        if action == "retain" and count >= max(4, int(.005 * area)):
            defects.append("retain_box_mutated")
        if action in ("edit", "delete") and not count:
            defects.append("target_unchanged")
        for code in defects:
            blocking.append(dict(code=code, label_id=key, bbox=list(bounds), changed_pixels=count))
        if action == "delete":
            for box in boxes:
                check = _deletion(a, final, box, key)
                deletions.append(check)
                for code in check["defects"]:
                    blocking.append(dict(code=code, label_id=key, bbox=list(box)))
                    defects.append(code)
        per_label.append(dict(label_id=key, action=action, box_area=area, changed_pixels=count,
                              defects=defects))
    clusters = []
    if check_outside:
        clusters, minimum = _outside_clusters(a, final, changed, targets, mode)
        blocking.extend(dict(code="outside_drift_detected", **cluster)
                        for cluster in clusters if cluster["changed_pixels"] >= minimum)
    return dict(per_label_audit=per_label, deletion_audit=deletions,
                outside_drift_clusters=clusters, blocking_defects=blocking)


def audit(original, candidate, labels, scenario, work, exact=False, mask=None, composite=False,
          final_transform=None):
    """Return the proposed release and evidence. Inputs and publication stay untouched."""
    w, h = original.size
    wide_banner = w / h >= 1.8
    drift = abs(candidate.width * h - candidate.height * w) / (candidate.height * w)
    if candidate.size != original.size:
        candidate = candidate.resize(original.size, _RESAMPLE.LANCZOS)
    targets = Image.new("L", original.size)
    jobs, all_boxed = [], True
    for row in labels:
        action = row.get("action") or ("delete" if row.get("delete") else "edit")
        if action == "absent_skip" or row.get("not_in_figure"):
            continue
        boxes = list(dict.fromkeys(_boxes(row, original.size)))
        if action in ("edit", "delete"):
            all_boxed = all_boxed and bool(boxes)
            for rect in boxes:
                targets.paste(255, rect)
        bounds = None
        if boxes:
            xs, ys, rs, bs = zip(*boxes)
            bounds = min(xs), min(ys), max(rs), max(bs)
        jobs.append((row.get("label_id"), action, boxes, bounds))
    if exact and mask is not None:
        targets = mask
    a, b = _visible(original), _visible(candidate)
    changed = _delta(a, b).point(lambda v: 255 if v > 12 else 0)
    fraction = changed.histogram()[255] / (w * h)
    allowed = targets if jobs and all_boxed else None
    localized = (bool(composite) and not exact and fraction <= .45
                 and (scenario != "glossary_translate" or allowed is not None))
    dx, dy = _register(a, b, targets) if localized else (0, 0)
    aligned = candidate
    if dx or dy:
        aligned = original.copy()
        aligned.paste(candidate, (dx, dy))
        b = _visible(aligned)
        changed = _delta(a, b).point(lambda v: 255 if v > 12 else 0)
    regions, offsets, warnings = [], [], []
    if wide_banner and drift > .02:
        warnings.append(f"Wide banner aspect drift {drift:.2%} exceeds 2%. Inspect both margins.")
    if localized:
        mode = "localized"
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
    if final_transform is not None:
        result = final_transform(result)
    final = _visible(result)
    # A glyph that fills a cell must not bleed into neighbouring control cells.
    control = Image.composite(a, final, targets) if exact else final
    corr, cosine = _scores(a, control, targets)
    if corr < 0.88:
        warnings.append("Inspect the alignment and structure of the figure.")
    if cosine < 0.92:
        warnings.append("Compare the original foreground colors with the edited figure.")
    delta = _delta(a, final)
    edge = delta.copy()
    if min(w, h) > 4:
        edge.paste(0, (2, 2, w - 2, h - 2))
    if edge.getextrema()[1] > 12:
        warnings.append("Inspect changed ink in the outer two pixels.")
    # Retain the exact outside count alongside the anti-alias-tolerant cluster check.
    outside = ImageChops.subtract(delta, targets)
    outside_hist = outside.histogram()
    outside_count = w * h - outside_hist[0]
    advisory_fraction = sum(outside_hist[13:]) / (w * h)
    has_targets = any(action in ("edit", "delete") for _, action, _, _ in jobs)
    gates = _pixel_gates(a, final, delta, jobs, targets, mode, (has_targets and all_boxed) or exact or localized)
    if mode == "full" and advisory_fraction > .05 and not gates["blocking_defects"]:
        warnings.append("Raw changes outside targets exceed 5% of the canvas. "
                        "Consider --composite for local edits if capability_scope permits.")
    final_changed_fraction = delta.point(lambda v: 255 if v > 12 else 0).histogram()[255] / (w * h)
    areas = [(key, bounds) for key, _, _, bounds in jobs]
    strips = _diagnostics(a, final, work, areas, wide_banner)
    composition = dict(mode=mode, shift=[dx, dy], changed_fraction=fraction,
                       final_changed_fraction=final_changed_fraction, regions=regions,
                       tone_offsets=offsets, margin_px=10, feather_px=3)
    return result, dict(grid_corr=corr, aspect_drift=drift, color_cosine=cosine, wide_banner=wide_banner,
                        outside_changed_pixels=outside_count, outside_advisory_fraction=advisory_fraction,
                        warnings=warnings,
                        composition=composition, strips=strips, **gates)
