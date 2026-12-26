import sys
sys.dont_write_bytecode = True

import argparse
import copy
import csv
import hashlib
import importlib.util
import io
import json
import math
import posixpath
import re
import tempfile
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

RULES = Path(__file__).resolve().parents[1] / "schemas" / "layout-transfer.schema.json"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
POINT = 12700
PROTECTED = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/notesMasters/")
NUMBER = re.compile(r"[+−-]?(?:\d+(?:[.,·]\d+)*|\.\d+)(?:[eE][+−-]?\d+)?%?")
FOOT = {"ftr", "hdr", "dt", "sldNum"}
TITLE = {"title", "ctrTitle"}
BAD_FIT = {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}
COLORS = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}


def visual_review(*args):
    spec = importlib.util.spec_from_file_location("deck_proof", Path(__file__).with_name("deck_proof.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check(*args)


class Hold(Exception):
    """Migration needs an explicit choice or a different layout."""


def require(ok, reason, error=ValueError):
    if not ok:
        raise error(reason)


def libraries():
    global ET, Presentation, Part, PackURI, Image, Validator
    try:
        from lxml import etree as ET
        from pptx import Presentation
        from pptx.opc.package import Part
        from pptx.opc.packuri import PackURI
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Install python-pptx, lxml, Pillow") from exc
    try:
        from jsonschema import Draft202012Validator as Validator
    except ImportError:
        Validator = delivery.LocalValidator


def pairs(items):
    data = {}
    for key, value in items:
        require(key not in data, "Duplicate JSON property " + key)
        data[key] = value
    return data


def load(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=pairs)


def packed(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def save(path, content):
    delivery.atomic_write(path, content if isinstance(content, bytes) else packed(content))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def local(base, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Invalid path")
    path = base
    for part in name.split("/"):
        require(part not in ("", ".", "..") and not part.endswith((" ", ".")), "Unsafe relative path")
        path /= part
        require(not path.is_symlink() and path.resolve().is_relative_to(base), "Path escapes root")
    return path


def survey(base):
    index = {}
    for f in sorted(base.rglob("*")):
        require(not f.is_symlink(), "Linked inputs are unsupported")
        if f.is_file():
            name = f.relative_to(base).as_posix()
            index[name] = digest(local(base, name).read_bytes())
    return index


def contract(case):
    return delivery.deck_contract(case, "trellis_layout")


def check(data):
    issue = next(Validator(load(RULES)).iter_errors(data), None)
    if issue:
        raise ValueError(f"{issue.json_path} {issue.message}")
    require(data["min_pt"] <= min(data["body_pt"], data["title_pt"]), "Font floor exceeds starting size")
    require(all(r["slide"] <= len(data["layouts"]) for r in data.get("objects", [])),
            "Each additional field object needs an existing slide")


def archive(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as bag:
        require(len(bag.namelist()) == len(set(bag.namelist())), "Duplicate package member")
        return {key: bag.read(key) for key in bag.namelist()}


def locks(parts):
    """Protect exact template part bytes and their linked master/layout artwork."""
    keys = {k for k in parts if k.startswith(PROTECTED)}
    for key in list(keys):
        if key.endswith(".rels"):
            base = posixpath.dirname(posixpath.dirname(key))
            for link in ET.fromstring(parts[key]):
                if link.get("TargetMode") == "External":
                    continue
                target = posixpath.normpath(posixpath.join(base, link.get("Target"))).lstrip("/")
                require(target in parts, "Unresolved template resource " + target, Hold)
                keys.add(target)
    return {k: digest(parts[k]) for k in sorted(keys)}


def encode_deck(deck, originals):
    stream = io.BytesIO()
    deck.save(stream)
    parts = archive(stream.getvalue())
    for path in locks(originals):
        parts[path] = originals[path]
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for path in sorted(parts):
            package.writestr(zipfile.ZipInfo(path), parts[path], compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def node(parent, name, **attrs):
    item = parent.find(name)
    if item is None:
        item = ET.SubElement(parent, name)
    for prop, value in attrs.items():
        item.set(prop, str(value))
    return item


def remove(item):
    item.getparent().remove(item)


def ph(element):
    return element.find("./*/" + P + "nvPr/" + P + "ph")


def kind(element):
    label = ph(element)
    return label.get("type", "obj") if label is not None else None


def page_field(element):
    return any(f.get("type", "").lower() == "slidenum" for f in element.iter(A + "fld"))


def lines(element):
    for paragraph in element.iter(A + "p"):
        yield "".join(t.text or "" for t in paragraph.iter(A + "t")
                      if t.getparent().get("type", "").lower() != "slidenum")


def text(element):
    return "\n".join(lines(element))


def erase_tag(element, tag):
    for old in list(element.iter(tag)):
        remove(old)


def clean_cover(element, case_id):
    # Do not discard numeric observations just because the case identifier is numeric.
    value = str(case_id)
    if not value:
        return
    prefix = r"(?:case[_ ]?id|案例编号)\s*[:=：]?\s*"
    bare = re.escape(value)
    token = (r"(?<![\w-])(?:" + prefix + r")?" + bare + r"(?![\w-])" if not value.isdecimal()
             else prefix + bare + r"(?!\d)")
    for paragraph in element.iter(A + "p"):
        runs = [t for t in paragraph.iter(A + "t") if t.getparent().tag != A + "fld"]
        merged = "".join(t.text or "" for t in runs)
        spans = [m.span() for m in re.finditer(token, merged, re.I)]
        if merged.strip() == value:
            spans = [(0, len(merged))]
        offset = 0
        for t in runs:
            s = t.text or ""
            t.text = "".join(c for i, c in enumerate(s, offset)
                             if not any(a <= i < b for a, b in spans))
            offset += len(s)


def numbers(element):
    return Counter(NUMBER.findall(text(element)))


def chart_numbers(slide, exclude=()):
    values = Counter()
    chart_namespace = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
    for shape in slide.shapes:
        if shape.has_chart and shape.shape_id not in exclude:
            for item in shape.chart._element.iter():
                if item.tag in (chart_namespace + "v", A + "t"):
                    values.update(NUMBER.findall(item.text or ""))
    return values


def box(shape):
    raw = (shape.left, shape.top, shape.width, shape.height)
    if any(v is None for v in raw):
        return None
    return tuple(round(v / POINT, 3) for v in raw)


def intersects(a, b, gap=0):
    x, y, w, h = a
    l, t, u, v = b
    return min(x + w, l + u) + gap > max(x, l) and min(y + h, t + v) + gap > max(y, t)


def inside(a, canvas):
    x, y, w, h = a
    return w > 0 and h > 0 and min(x, y) >= -.1 and x + w <= canvas[0] + .1 and y + h <= canvas[1] + .1


def largest_clear(area, fences):
    # Split in both axes at a collision. A small corner logo need not consume a full band.
    free = [area]
    for obstacle in fences:
        x, y, w, h = obstacle
        choices = []
        for r in free:
            if not intersects(r, obstacle, 3):
                choices.append(r)
                continue
            a, b, u, v = r
            pieces = [(a, b, x - a - 3, v), (x+w+3, b, a+u-x-w-3, v),
                      (a, b, u, y-b-3), (a, y+h+3, u, b+v-y-h-3)]
            choices.extend(c for c in pieces if c[2] > 12 and c[3] > 8)
        free = sorted(set(choices), key=lambda r: (-r[2]*r[3], r))[:64]
    require(free, "No clear rectangle remains in this layout", Hold)
    return free[0]


def slots(area, count):
    if not count:
        return []
    x, y, w, h = area
    cols = max(1, min(count, round(math.sqrt(count * w / h / 1.6))))
    rows = math.ceil(count / cols)
    dx, dy = (w+10) / cols, (h+10) / rows
    require(dx > 26 and dy > 24, "Too many objects for the layout", Hold)
    return [(x + i % cols * dx, y + i // cols * dy, dx-10, dy-10) for i in range(count)]


def decorative(shape, canvas):
    tag = kind(shape._element)
    if tag in FOOT or page_field(shape._element):
        return True
    if tag or not box(shape):
        return False
    x, y, w, h = box(shape)
    edge = y+h <= .20*canvas[1] or y >= .80*canvas[1]
    return bool(re.search(r"footer|header|logo|页脚|页眉|校徽", shape.name, re.I) or
                edge and (shape._element.tag == P + "pic" or h <= 24))


def blocked(layout, sample, canvas):
    areas = set()
    for parent in (layout.slide_master, layout, sample):
        if parent is None:
            continue
        for item in parent.shapes:
            area = box(item)
            if area and decorative(item, canvas) and min(area[2:]) > 0:
                areas.add(area)
    return sorted(areas)


def layout_list(deck):
    return [layout for master in deck.slide_masters for layout in master.slide_layouts]


def canvas_of(deck):
    return deck.slide_width / POINT, deck.slide_height / POINT


def layout_info(deck, layout):
    return {"name": layout.name, "part": str(layout.part.partname),
            "obstacles": blocked(layout, None, canvas_of(deck)),
            "slots": [{"role": kind(s._element), "index": s.placeholder_format.idx,
                       "bounds_pt": box(s)} for s in layout.placeholders]}


def template_deck(blob):
    """Open a true Office template as a presentation without rewriting the source."""
    parts = archive(blob)
    kind = b"application/vnd.openxmlformats-officedocument.presentationml.template.main+xml"
    if kind not in parts["[Content_Types].xml"]:
        return Presentation(io.BytesIO(blob))
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        kind, b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for key, data in parts.items():
            package.writestr(key, data)
    return Presentation(io.BytesIO(stream.getvalue()))


def select_pair(case, index):
    found = [n for n in index if n.lower().endswith((".pptx", ".potx")) and not Path(n).name.startswith("~$")]
    drafts = [s for s in found if s.lower().endswith(".pptx")]
    def source_name(s):
        return re.search(r"source|draft|原稿|草稿", Path(s).stem, re.I)

    def model_name(s):
        return (s.lower().endswith(".potx") or
                re.search(r"template|master|theme|模板|母版|主题", Path(s).stem, re.I))

    template = case.get("template", case.get("template_pptx"))
    draft = case.get("draft", case.get("source_pptx"))
    if not template:
        options = [s for s in found if s != draft and not source_name(s)]
        marked = [s for s in options if model_name(s)]
        if len(marked) == 1:
            template = marked[0]
        elif len(options) == 1 and (draft or any(source_name(s) for s in drafts)):
            template = options[0]
    if not draft and template:
        options = [s for s in drafts if s != template and (source_name(s) or not model_name(s))]
        marked = [s for s in options if source_name(s)]
        if marked:
            options = marked
        if len(options) == 1:
            draft = options[0]
    require(draft in drafts and template in found and draft != template,
            "Declare distinct draft and template paths in case.json", Hold)
    return draft, template


def match_layouts(source, target):
    """Score every draft slide independently. Template samples never cap the page count."""
    layouts = layout_list(target)
    require(len(source.slides) and layouts, "Missing pages or target layouts")
    mapping = []
    for i, slide in enumerate(source.slides):
        def score(layout):
            tags = [kind(s._element) for s in layout.placeholders]
            cover = "ctrTitle" in tags or "subTitle" in tags
            bodies = sum(t in ("obj", "body", "subTitle") for t in tags)
            count = sum(bool(text(s._element).strip()) or s._element.tag == P + "pic"
                        for s in slide.shapes if kind(s._element) not in TITLE | FOOT)
            return (cover == (i == 0), bool(TITLE.intersection(tags)),
                    -abs(max(1, min(2, count)) - bodies), layout.name == slide.slide_layout.name)
        mapping.append(1 + max(range(len(layouts)), key=lambda j: score(layouts[j])))
    return mapping


def normalize(spec, case):
    delivery.normalize_paths(spec)
    delivery.use_aliases(spec, {"layouts": ("layout_ids", "layout_names", "layout_map"),
                                "objects": ("add_objects", "elements")})
    spec.setdefault("objects", copy.deepcopy(case.get("objects", [])))
    for obj in spec["objects"]:
        delivery.use_aliases(obj, {"slide": ("page", "slide_number"), "type": ("op", "kind"),
                                   "file": ("feed", "source", "data"), "columns": ("fields",)})
        if isinstance(obj, dict) and isinstance(obj.get("file"), str):
            obj["file"] = obj["file"].removeprefix("/input/")


def inspect_layouts(raw, work, files, case, draft, lines):
    candidates = [p for p in files if p.lower().endswith((".pptx", ".potx")) and not Path(p).name.startswith("~$")]
    if not candidates:
        return
    draft["candidate_decks"] = candidates
    libraries()
    try:
        chosen, profile = choose(raw, case, files, contract(case)[1])
    except (Hold, ValueError, OSError, KeyError, zipfile.BadZipFile) as exc:
        lines.extend(["", "Choose the draft and template explicitly before building. " + str(exc)])
        return
    draft.update(chosen)
    draft["available_layouts"] = {str(i): layout["name"] for i, layout in enumerate(profile["layouts"], 1)}
    lines.extend(["", f"Draft — {chosen['draft']}", f"Template — {chosen['template']}", ""])
    lines.extend(f"- Layout {i} — {name}" for i, name in draft["available_layouts"].items())
    if not (work / "migration.json").exists():
        save(work / "template_inventory.json", profile)


def complete_spec(spec, raw, case, index, deliverables):
    """Supply omissions from the selected decks and apply bounds to the effective settings."""
    require(isinstance(spec, dict), "Use a JSON object for layout settings")
    normalize(spec, case)
    # Resolve layout names against the selected template, without guessing between duplicates.
    selected = spec.get("layouts")
    if isinstance(selected, list) and any(isinstance(value, str) for value in selected):
        _, model = select_pair({**case, **{k: spec[k] for k in ("draft", "template") if k in spec}}, index)
        names = [item.name.casefold() for item in layout_list(template_deck(local(raw, model).read_bytes()))]
        for i, value in enumerate(selected):
            if isinstance(value, str):
                if value.isdecimal():
                    selected[i] = int(value)
                else:
                    require(names.count(value.casefold()) == 1, "Unknown or ambiguous layout name " + value)
                    selected[i] = 1 + names.index(value.casefold())
    issue = next(Validator(load(RULES)).iter_errors(spec), None)
    if issue:
        raise ValueError(f"{issue.json_path} {issue.message}")
    selection = dict(case)
    selection.update((k, spec[k]) for k in ("draft", "template") if k in spec)
    draft, template = select_pair(selection, index)
    spec.update(draft=draft, template=template)
    names = sorted(f for f in deliverables if f.lower().endswith(".pptx"))
    if len(names) == 1:
        spec["deliver"] = names[0]
    spec.setdefault("deliver", "adapted.pptx")
    spec.setdefault("body_pt", 18)
    spec.setdefault("title_pt", 28)
    spec.setdefault("min_pt", min(14, spec["body_pt"], spec["title_pt"]))
    spec.setdefault("step_pt", 2)
    spec.setdefault("responses", {})
    if not spec.get("layouts"):
        source = Presentation(str(local(raw, draft)))
        target = template_deck(local(raw, template).read_bytes())
        spec["layouts"] = match_layouts(source, target)
        check(spec)
        return source, target
    check(spec)
    return None


def choose(raw, case, index, deliverables):
    spec = {}
    source, target = complete_spec(spec, raw, case, index, deliverables)
    layouts = layout_list(target)
    profile = {"inputs": index, "canvas_pt": canvas_of(target),
               "layouts": [layout_info(target, layout) for layout in layouts],
               "pages": [{"number": n, "objects": len(s.shapes), "numbers": dict(numbers(s._element))}
                         for n, s in enumerate(source.slides, 1)]}
    return spec, profile


def palette(layout):
    master = layout.slide_master
    mapping = dict(COLORS)
    cm = master._element.find(P + "clrMap")
    if cm is not None:
        mapping.update(cm.attrib)
    rgb = {"lt1": "FFFFFF", "dk1": "000000"}
    for relation in master.part.rels.values():
        if relation.reltype.endswith("/theme"):
            root = ET.fromstring(relation.target_part.blob)
            for item in root.find(".//" + A + "clrScheme"):
                if len(item):
                    rgb[ET.QName(item).localname] = item[0].get("lastClr", item[0].get("val"))
    return {**rgb, **{k: rgb.get(v) for k, v in mapping.items()}}


def tone(owner, colors, fallback):
    if owner is None:
        return fallback
    value = owner.find(A + "srgbClr")
    role = owner.find(A + "schemeClr")
    if value is not None:
        result = value.get("val")
    elif role is not None:
        result = colors.get(role.get("val"))
        value = role
    else:
        return fallback
    require(result and re.fullmatch("[0-9a-fA-F]{6}", result), "Unresolved theme color", Hold)
    alpha = value.find(A + "alpha")
    if alpha is not None:
        weight = int(alpha.get("val")) / 100000
        return "".join(f"{round(int(result[i:i+2],16)*weight + int(fallback[i:i+2],16)*(1-weight)):02X}"
                       for i in (0, 2, 4))
    return result.upper()


def background(slide, colors):
    for parent in (slide, slide.slide_layout, slide.slide_layout.slide_master):
        bg = parent._element.find("./" + P + "cSld/" + P + "bg")
        if bg is not None:
            direct = bg.find(".//" + A + "solidFill")
            if direct is not None:
                return tone(direct, colors, "FFFFFF")
            ref = bg.find(P + "bgRef")
            if ref is not None:
                return tone(ref, colors, "FFFFFF")
            raise Hold("A picture or gradient background requires a solid template layout")
    return "FFFFFF"


def luminance(rgb):
    def linear(i):
        c = int(rgb[i:i+2], 16) / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
    return sum(linear(i) * w for i, w in ((0, .2126), (2, .7152), (4, .0722)))


def ratio(a, b):
    x, y = sorted((luminance(a), luminance(b)))
    return (y + .05) / (x + .05)


def ink(bg):
    return max(("000000", "FFFFFF"), key=lambda x: ratio(x, bg))


def set_color(prop, rgb):
    for child in list(prop):
        if child.tag in {A + k for k in ("solidFill", "noFill", "gradFill", "pattFill", "blipFill", "grpFill")}:
            remove(child)
    fill = ET.Element(A + "solidFill")
    ET.SubElement(fill, A + "srgbClr", val=rgb)
    prop.insert(int(prop.find(A + "ln") is not None), fill)


def overflow(body, region, pt):
    # Latin advances and full-width CJK advances are measured in ems.
    w, h = region[2] - 14.4, region[3] - 7.2
    rows = 0
    for paragraph in body.iter(A + "p"):
        used = 0
        rows += 1
        for part in paragraph:
            if part.tag == A + "br":
                used = 0
                rows += 1
            for t in part.iter(A + "t"):
                for c in t.text or "":
                    width = pt * (1.0 if unicodedata.east_asian_width(c) in ("W", "F") else
                                  .30 if c in " iI.,':" else .84 if c in "MW@" else .56)
                    if used > 0 and used + width > w:
                        used = 0
                        rows += 1
                    used += width
    return round(max(0, rows * pt * 1.23 - h, pt - w), 3)


def title_overflow(body, region, pt):
    """Estimate native word wrapping in points, including hard line breaks."""
    width = region[2] - 14.4
    rows = 0
    widest = 0
    for paragraph in body.iter(A + "p"):
        visible = "".join("\n" if item.tag == A + "br" else item.text or ""
                          for item in paragraph.iter() if item.tag in (A + "br", A + "t"))
        for line in visible.split("\n"):
            rows += 1
            used = 0
            for word in re.findall(r"[\u3000-\u9fff]|[^\s\u3000-\u9fff]+", line):
                extent = pt * sum(1 if unicodedata.east_asian_width(c) in ("W", "F") else
                                  .31 if c in "ijlI.,':" else .88 if c in "MW@" else .59 for c in word)
                widest = max(widest, extent)
                gap = .3 * pt if used and word.isascii() else 0
                if used and used + gap + extent > width:
                    rows += 1
                    used = 0
                    gap = 0
                used += extent + gap
    return round(max(0, widest-width, rows * pt * 1.23 - (region[3]-7.2)), 3)


def fit(body, region, start, spec, bg, audit, where, title=False):
    if title:
        start = min(28, max(14, start))
    base = (title_overflow if title else overflow)(body, region, start)
    final, error, action = start, base, "unchanged"
    if title and base:
        for size in range(start-1, max(14, spec["min_pt"])-1, -1):
            cost = title_overflow(body, region, size)
            if cost < error:
                final, error, action = size, cost, "reduced"
            if not cost:
                break
        if final == start:
            action = "rollback"
    elif base:
        trial = max(spec["min_pt"], start - spec["step_pt"])
        cost = overflow(body, region, trial)
        if cost < base:
            final, error, action = trial, cost, "reduced"
        else:
            action = "rollback"
    audit["fits"].append({"object": where, "start": start, "final": final, "before": base,
                          "after": error, "action": action, "title": title})
    if error:
        audit["warnings"].append(f"{where}: estimated overflow {error} pt")
    for tag in (A + "r", A + "fld", A + "br"):
        for run in body.iter(tag):
            props = run.find(A + "rPr")
            if props is None:
                props = ET.Element(A + "rPr")
                run.insert(0, props)
            props.set("sz", str(round(final * 100)))
            set_color(props, ink(bg))
    for t in ("endParaRPr", "defRPr"):
        for prop in body.iter(A + t):
            prop.set("sz", str(round(final * 100)))
            set_color(prop, ink(bg))


def no_auto(element):
    for prop in element.iter(A + "bodyPr"):
        for item in list(prop):
            if item.tag in BAD_FIT | {A + "noAutofit"}:
                remove(item)
        prop.insert(int(prop.find(A + "prstTxWarp") is not None), ET.Element(A + "noAutofit"))


def reshape(element, region):
    if element.tag == P + "graphicFrame":
        host = node(element, P + "xfrm")
    else:
        owner = node(element, P + ("grpSpPr" if element.tag == P + "grpSp" else "spPr"))
        host = owner.find(A + "xfrm")
        if host is None:
            host = ET.Element(A + "xfrm")
            owner.insert(0, host)
    x, y, w, h = [round(v * POINT) for v in region]
    node(host, A + "off", x=x, y=y)
    node(host, A + "ext", cx=w, cy=h)


def proportional(items, attr, extent):
    masses = [int(e.get(attr)) for e in items]
    require(masses and sum(masses) > 0, "Missing table dimensions")
    lengths = [round(extent * POINT * v / sum(masses)) for v in masses]
    lengths[-1] += round(extent * POINT) - sum(lengths)
    for item, length in zip(items, lengths):
        item.set(attr, str(length))
    return [v / POINT for v in lengths]


def table_style(table, area, bg, colors, audit, spec, label):
    columns = table.findall("./" + A + "tblGrid/" + A + "gridCol")
    rows = table.findall(A + "tr")
    widths = proportional(columns, "w", area[2])
    heights = proportional(rows, "h", area[3])
    for j, row in enumerate(rows):
        for i, cell in enumerate(row.findall(A + "tc")):
            if cell.get("hMerge") == "1" or cell.get("vMerge") == "1":
                continue
            prop = node(cell, A + "tcPr")
            fill = prop.find(A + "solidFill")
            if fill is None:
                require(not any(prop.find(A + k) is not None for k in ("gradFill", "pattFill", "blipFill")),
                        "Unsupported cell fill", Hold)
                node(prop, A + "noFill")
            surface = tone(fill, colors, bg)
            area = (0, 0, sum(widths[i:i+int(cell.get("gridSpan", 1))]),
                    sum(heights[j:j+int(cell.get("rowSpan", 1))]))
            body = cell.find(A + "txBody")
            if body is not None and text(body).strip():
                fit(body, area, spec["body_pt"], spec, surface, audit, f"{label}[{j+1},{i+1}]")
                audit["contrast"].append({"surface": surface, "ink": ink(surface),
                                          "ratio": round(ratio(ink(surface), surface), 3)})


def rule_width(row, count, side):
    if (side == "lnT" and not row) or (side == "lnB" and row == count-1):
        return 19050
    if side == "lnB" and not row:
        return 9525
    return 0


def three_rules(table, surface):
    """Native cell edges form a top line, header separator and closing line."""
    rows = table.findall(A + "tr")
    props = node(table, A + "tblPr")
    props.set("bandRow", "0")
    props.set("bandCol", "0")
    for n, row in enumerate(rows):
        for cell in row.findall(A + "tc"):
            prop = node(cell, A + "tcPr")
            for old in list(prop):
                if old.tag in {A + tag for tag in ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr")}:
                    remove(old)
            for index, edge in enumerate(("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr")):
                weight = rule_width(n, len(rows), edge)
                line = ET.Element(A + edge, w=str(weight))
                prop.insert(index, line)
                if weight:
                    fill = ET.SubElement(line, A + "solidFill")
                    ET.SubElement(fill, A + "srgbClr", val=ink(surface))
                    ET.SubElement(line, A + "prstDash", val="solid")
                else:
                    ET.SubElement(line, A + "noFill")


def check_rules(table):
    rows = table.findall(A + "tr")
    for n, row in enumerate(rows):
        for cell in row.findall(A + "tc"):
            for side in ("lnL", "lnR", "lnT", "lnB", "lnTlToBr", "lnBlToTr"):
                lines = cell.findall("./" + A + "tcPr/" + A + side)
                need = rule_width(n, len(rows), side)
                fill = "solidFill" if need else "noFill"
                require(len(lines) == 1 and lines[0].get("w") == str(need)
                        and lines[0].find(A + fill) is not None, "Table ruling changed", Hold)


def table_values(table):
    return [[text(cell) for cell in row.findall(A + "tc")] for row in table.findall(A + "tr")]


def field_rows(raw, request):
    path = local(raw, request["file"])
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    rows = list(csv.reader(io.StringIO(delivery.read_text(path), newline=""), delimiter=delimiter, strict=True))
    require(len(rows) > 1 and rows[0] and all(x.strip() for x in rows[0]), "No usable field observations")
    header = rows[0]
    require(len(set(header)) == len(header) and all(len(row) == len(header) for row in rows),
            "Ambiguous field headers or ragged observations")
    columns = request["columns"]
    require(set(columns) <= set(header), "Unknown plot column")
    selected = [header.index(name) for name in columns]
    values = [[row[i] for i in selected] for row in rows]
    if request["type"] == "chart":
        require(len({row[0] for row in values[1:]}) == len(values)-1, "Duplicate chart categories")
        for label in columns + [row[0] for row in values[1:]]:
            require(label.strip() and not label.lstrip().startswith(("=", "+", "@"))
                    and "://" not in label, "Use literal field labels in the workbook")
        for row in values[1:]:
            for x in row[1:]:
                require(x.strip() and math.isfinite(float(x)), "A chart measurement is missing or nonfinite")
    else:
        require("chart_type" not in request, "Only a chart may select chart_type")
    return values


def native_table(slide, area, original, values, origin, cache):
    """Build a real table frame while retaining merged cells, paragraphs and links from a draft."""
    frame = slide.shapes.add_table(len(values), len(values[0]), *(round(v*POINT) for v in area))
    if original is not None:
        mirror_relations(original, origin, slide.part, cache)
        target = frame._element.find(".//" + A + "tbl")
        target.getparent().replace(target, original)
    else:
        for i, row in enumerate(values):
            for j, item in enumerate(row):
                cell = frame.table.cell(i, j)
                cell.text = item
                cell.fill.background()
    return frame


def field_chart(slide, area, rows, requested):
    try:
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
    except ImportError as exc:
        raise ValueError("Install python-pptx for native trial charts") from exc
    kinds = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
             "line": XL_CHART_TYPE.LINE_MARKERS}
    data = CategoryChartData()
    data.categories = [row[0] for row in rows[1:]]
    for j, name in enumerate(rows[0][1:], 1):
        data.add_series(name, tuple(float(row[j]) for row in rows[1:]))
    frame = slide.shapes.add_chart(kinds[requested], *(round(v*POINT) for v in area), data)
    chart = frame.chart
    chart.has_legend = len(rows[0]) > 2
    chart.has_title = True
    chart.chart_title.text_frame.text = " / ".join(rows[0][1:])
    # Workbook timestamps can otherwise change the digest of an identical migration.
    book = chart.part.chart_workbook.xlsx_part
    parts = archive(book.blob)
    if "docProps/core.xml" in parts:
        parts["docProps/core.xml"] = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
                                              b"2000-01-01T00:00:00Z", parts["docProps/core.xml"])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for key, value in sorted(parts.items()):
            package.writestr(zipfile.ZipInfo(key), value, compress_type=zipfile.ZIP_DEFLATED)
    book.blob = output.getvalue()
    return frame


def verify_field_chart(shape, rows, chart_type):
    try:
        from pptx.enum.chart import XL_CHART_TYPE
    except ImportError as exc:
        raise ValueError("Install python-pptx to audit trial charts") from exc
    expected = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
                "line": XL_CHART_TYPE.LINE_MARKERS}
    chart = shape.chart
    require(chart.chart_type == expected[chart_type] and len(chart.series) == len(rows[0])-1,
            "Chart series or type changed", Hold)
    require([c.label for c in chart.plots[0].categories] == [r[0] for r in rows[1:]],
            "Chart categories changed", Hold)
    for i, series in enumerate(chart.series, 1):
        require(series.name == rows[0][i] and list(series.values) == [float(r[i]) for r in rows[1:]],
                "Chart cache differs from field records", Hold)
    sheet = archive(chart.part.chart_workbook.xlsx_part.blob)
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    strings = ["".join(t.text or "" for t in item.iter(namespace+"t"))
               for item in ET.fromstring(sheet["xl/sharedStrings.xml"])]
    xml = ET.fromstring(sheet["xl/worksheets/sheet1.xml"])
    require(not list(xml.iter(namespace+"f")), "Unexpected workbook formula", Hold)
    cells = {}
    for cell in xml.iter(namespace+"c"):
        val = cell.findtext(namespace+"v")
        if val is not None:
            cells[cell.get("r")] = strings[int(val)] if cell.get("t") == "s" else float(val)
    wanted = {chr(65+j)+str(i+1): (value if not i or not j else float(value))
              for i, row in enumerate(rows) for j, value in enumerate(row) if i or j}
    require(wanted == cells, "Workbook measurements differ from field records", Hold)


def chart_binding(shape):
    chart = shape.chart
    values = [[n.text or "" for n in series.iter() if n.tag in (C+"v", A+"t")]
              for series in chart._element.iter(C+"ser")]
    linked = chart._element.find(C+"externalData")
    if linked is None:
        workbook = None
    else:
        relation = chart.part.rels[linked.get(R+"id")]
        require(not relation.is_external, "External chart workbooks are unsupported", Hold)
        workbook = digest(relation.target_part.blob)
    return {"series": values, "workbook_sha256": workbook}


def notes_text(slide):
    if not slide.has_notes_slide:
        return ""
    body = slide.notes_slide.notes_text_frame
    return body.text if body is not None else ""


class DraftChartData:
    """Supply the original chart XML and workbook as native chart data, including formulas."""

    def __init__(self, chart):
        self.tree = copy.deepcopy(chart._element)
        self.external = self.tree.find(C+"externalData")
        self.index = self.tree.index(self.external)
        self.workbook = chart.part.chart_workbook.xlsx_part
        self.xlsx_blob = self.workbook.blob
        self.tree.remove(self.external)

    def xml_bytes(self, chart_type):
        # python-pptx attaches the workbook to the new chart with a new relationship ID.
        return ET.tostring(self.tree, encoding="utf-8", xml_declaration=True)


def transfer_chart(slide, source, area, cache):
    """Materialize an embedded native chart without reinterpreting category IDs or formulas."""
    chart = source.chart
    binding = chart_binding(source)
    if not binding["workbook_sha256"]:
        return None
    try:
        chart_type = chart.chart_type
    except (NotImplementedError, ValueError, KeyError):
        # Keep unrecognized compound and specialized chart structures in their original parts.
        return None
    data = DraftChartData(chart)
    frame = slide.shapes.add_chart(chart_type, *(round(v*POINT) for v in area), data)
    native = frame.chart
    ext = native._element.find(C+"externalData")
    data.external.set(R+"id", ext.get(R+"id"))
    native._element.remove(ext)
    mirror_relations(native._element, chart.part, native.part, cache)
    native._element.insert(data.index, data.external)
    require(chart_binding(frame) == binding, "Transferring chart changed its workbook or series", Hold)
    return frame


def mirror_relations(element, origin, dest, cache):
    for item in element.iter():
        for attr, rid in list(item.attrib.items()):
            if not attr.startswith(R):
                continue
            rel = origin.rels[rid]
            if rel.is_external:
                require(rel.reltype.endswith("/hyperlink"), "Linked media must be embedded", Hold)
                new_id = dest.relate_to(rel.target_ref, rel.reltype, is_external=True)
            else:
                linked = rel.target_part
                if linked.package is dest.package:
                    target = linked
                else:
                    if linked not in cache:
                        require(not rel.reltype.endswith("/slide"), "Unresolved internal slide link", Hold)
                        partname = PackURI("/ppt/trellis" + str(linked.partname))
                        target = Part(partname, linked.content_type, dest.package, linked.blob)
                        cache[linked] = target
                        if len(linked.rels):
                            require(str(linked.partname).endswith(".xml"), "Unsupported linked binary object", Hold)
                            xml = ET.fromstring(linked.blob)
                            mirror_relations(xml, linked, target, cache)
                            target.blob = ET.tostring(xml, encoding="UTF-8", xml_declaration=True)
                    target = cache[linked]
                new_id = dest.relate_to(target, rel.reltype)
            item.set(attr, new_id)


def insert(slide, shape, origin, cache):
    mirror_relations(shape, origin, slide.part, cache)
    tree = slide.shapes._spTree
    highest = max(int(el.get("id")) for el in tree.iter(P + "cNvPr"))
    for el in shape.iter(P + "cNvPr"):
        highest += 1
        el.set("id", str(highest))
    tree.insert_element_before(shape, "p:extLst")


def dimensions(shape):
    with Image.open(io.BytesIO(shape.image.blob)) as image:
        x = 1 - shape.crop_left - shape.crop_right
        y = 1 - shape.crop_top - shape.crop_bottom
        require(x > 0 and y > 0, "Image crop has no visible area", Hold)
        return image.width * x / (image.height * y)


def photo(shape, region, audit):
    aspect = dimensions(shape)
    x, y, w, h = region
    w2, h2 = min(w, h*aspect), min(h, w/aspect)
    audit["images"].append({"ratio": aspect, "sha256": digest(shape.image.blob)})
    return x+(w-w2)/2, y+(h-h2)/2, w2, h2


def slide_objects(slide, first, case_id):
    items = []
    for item in slide.shapes:
        el = copy.deepcopy(item._element)
        require(el.tag != P + "grpSp", "Ungroup the draft artwork before transferring it", Hold)
        if page_field(el):
            for f in list(el.iter(A + "fld")):
                if f.get("type", "").lower() == "slidenum":
                    remove(f)
            if not text(el).strip():
                continue
        if first:
            clean_cover(el, case_id)
        if kind(el) in TITLE and text(el).strip() in ("Title 1", "Click to add title"):
            continue
        if kind(el) and el.tag == P + "sp" and not text(el).strip():
            continue
        if el.tag == P + "sp" and item.has_text_frame and item.text.strip() and not text(el).strip():
            continue
        items.append((item, el))
    return items


def placements(items, layout, fences, canvas, first):
    title = next((i for i, (_, e) in enumerate(items) if kind(e) in TITLE), None)
    if title is None and first:
        title = next((i for i, (_, e) in enumerate(items) if e.tag == P + "sp" and text(e).strip()), None)
    roles = [(s, box(s)) for s in layout.placeholders if box(s) and inside(box(s), canvas)]
    clear = [(s, r) for s, r in roles if not any(intersects(r, z) for z in fences)]
    placements = {}
    w, h = canvas
    if title is not None:
        reserved = next(((s, r) for s, r in clear if kind(s._element) in TITLE), None)
        if not reserved:
            reserved = None, largest_clear((18, 12, w-36, h*.16), fences)
        placements[title] = (*reserved, True)
        fences = fences + [reserved[1]]
    rest = [i for i in range(len(items)) if i != title]
    body = []
    for s, area in clear:
        if kind(s._element) in ("obj", "body", "subTitle") and not any(
                intersects(area, r) for r in fences + [p[1] for p in body]):
            body.append((s, area))
    if len(body) >= len(rest):
        for i, (s, area) in zip(rest, body):
            placements[i] = (s, area, False)
    elif rest:
        region = largest_clear((18, 12, w-36, h-24), fences)
        for i, area in zip(rest, slots(region, len(rest))):
            placements[i] = (None, area, False)
    return placements


def migrate(original, slide, sample, spec, case_id, page, canvas, cache, raw):
    try:
        from pptx.enum.text import MSO_ANCHOR
    except ImportError as exc:
        raise ValueError("Install python-pptx for title anchoring") from exc
    layout = slide.slide_layout
    fences = blocked(layout, sample, canvas)
    record = {"page": page, "layout": str(layout.part.partname), "keep_out_pt": fences,
              "fits": [], "contrast": [], "images": [], "warnings": [], "inherited": []}
    colors = palette(layout)
    for shape in list(slide.shapes):
        remove(shape._element)
    if sample is not None:
        old_bg = sample._element.find("./" + P + "cSld/" + P + "bg")
        if old_bg is not None:
            new_bg = copy.deepcopy(old_bg)
            mirror_relations(new_bg, sample.part, slide.part, cache)
            slide._element.find(P + "cSld").insert(0, new_bg)
        for shape in sample.shapes:
            if not decorative(shape, canvas) or page_field(shape._element):
                continue
            el = copy.deepcopy(shape._element)
            if page == 1:
                clean_cover(el, case_id)
            if kind(el) and not text(el).strip():
                continue
            if kind(el) and box(shape):
                reshape(el, box(shape))
            insert(slide, el, sample.part, cache)
    number = next((s for parent in (sample, original, layout) if parent is not None
                   for s in parent.shapes if page_field(s._element)), None)
    if number is not None:
        el = copy.deepcopy(number._element)
        if number.part is original.part:
            # The static text adjacent to the field is migrated as a content object.
            for run in list(el.iter(A + "r")):
                remove(run)
            for f in list(el.iter(A + "fld")):
                if f.get("type", "").lower() != "slidenum":
                    remove(f)
        if page == 1:
            clean_cover(el, case_id)
        slot = next((s for s in layout.placeholders if kind(s._element) == "sldNum"), None)
        if slot is not None:
            owner = el.find("./" + P + "nvSpPr/" + P + "nvPr")
            if owner is not None:
                erase_tag(owner, P + "ph")
                owner.append(copy.deepcopy(ph(slot._element)))
                require(box(slot) is not None, "Missing page field geometry", Hold)
                reshape(el, box(slot))
        insert(slide, el, number.part, cache)
    record["slide_number"] = number is not None
    bg = background(slide, colors)
    record["background"] = bg
    items = slide_objects(original, page == 1, case_id)
    extra = [r for r in spec.get("objects", []) if r["slide"] == page]
    offset = len(items)
    items.extend((None, ET.Element(P+"graphicFrame")) for _ in extra)
    assigned = placements(items, layout, fences, canvas, page == 1)
    record["objects"] = []
    for i, (shape, el) in enumerate(items):
        slot, area, title = assigned[i]
        if shape is None:
            request = extra[i-offset]
            values = field_rows(raw, request)
            if request["type"] == "table":
                target = native_table(slide, area, None, values, None, cache)
                table = target._element.find(".//"+A+"tbl")
                table_style(table, area, bg, colors, record, spec, request["file"])
                three_rules(table, bg)
            else:
                target = field_chart(slide, area, values, request.get("chart_type", "column"))
            target.name = f"Field {request['type']} {i-offset+1}"
            record["objects"].append({"shape_id": target.shape_id, "kind": request["type"],
                                      "file": request["file"], "columns": request["columns"],
                                      "source_sha256": digest(local(raw, request["file"]).read_bytes()),
                                      "row_count": len(values)-1, "bounds_pt": list(box(target))})
            continue
        label = f"source {shape.shape_id}"
        is_text = el.tag == P + "sp" and text(el).strip()
        if is_text and slot is not None:
            # Materialize inherited geometry in the slide, retaining its native slot identity.
            native = copy.deepcopy(slot._element)
            erase_tag(native, P + "txBody")
            native.append(copy.deepcopy(el.find(P + "txBody")))
            reshape(native, area)
            el = native
            record["inherited"].append(slot.placeholder_format.idx)
        else:
            erase_tag(el, P + "ph")
            if el.tag == P + "pic":
                area = photo(shape, area, record)
                owner = node(el.find(P + "nvPicPr"), P + "cNvPicPr")
                node(owner, A + "picLocks", noChangeAspect="1")
            reshape(el, area)
        if is_text:
            body = el.find(P + "txBody")
            surface = tone(el.find("./" + P + "spPr/" + A + "solidFill"), colors, bg)
            fit(body, area, spec["title_pt"] if title else spec["body_pt"], spec, surface, record, label, title)
        target = None
        if shape.has_table:
            table = el.find(".//"+A+"tbl")
            table_style(table, area, bg, colors, record, spec, label)
            three_rules(table, bg)
            target = native_table(slide, area, table, table_values(table), original.part, cache)
        elif shape.has_chart:
            target = transfer_chart(slide, shape, area, cache)
        if target is None:
            insert(slide, el, original.part, cache)
            target = slide.shapes[-1]
        else:
            # Retain the source object's accessible name, description and hyperlink metadata.
            old = el.find(P+"nvGraphicFramePr")
            new = target._element.find(P+"nvGraphicFramePr")
            old.find(P+"cNvPr").set("id", str(target.shape_id))
            mirror_relations(old, original.part, slide.part, cache)
            target._element.replace(new, old)
        category = ("table" if shape.has_table else "chart" if shape.has_chart else
                    "picture" if el.tag == P+"pic" else "text" if is_text else "shape")
        record["objects"].append({"shape_id": target.shape_id, "source_shape_id": shape.shape_id,
                                  "source_name": shape.name, "kind": category, "bounds_pt": list(box(target))})
        if title and is_text:
            target.text_frame.word_wrap = True
            target.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            record["title_id"] = target.shape_id
    if original.has_notes_slide:
        source_notes = original.notes_slide.notes_text_frame
        if source_notes is not None and source_notes.text:
            target_notes = slide.notes_slide.notes_text_frame
            require(target_notes is not None, "Target has no writable notes body", Hold)
            target_notes.text = source_notes.text
    no_auto(slide._element)
    return record


def build(raw, spec, case_id):
    draft, template = [local(raw, spec[k]).read_bytes() for k in ("draft", "template")]
    source = Presentation(io.BytesIO(draft))
    target = template_deck(template)
    layouts = layout_list(target)
    indices = spec["layouts"]
    require(len(indices) == len(source.slides) and max(indices) <= len(layouts),
            "Supply exactly one valid layout per draft slide")
    samples = list(target.slides)
    for ref in list(target.slides._sldIdLst):
        target.part.drop_rel(ref.rId)
        remove(ref)
    pages = [target.slides.add_slide(layouts[int(idx)-1]) for idx in indices]
    cache = {s.part: p.part for s, p in zip(source.slides, pages)}
    records = []
    for i, (old, page) in enumerate(zip(source.slides, pages)):
        sample = samples[i] if i < len(samples) else next(
            (s for s in samples if s.slide_layout == page.slide_layout), None)
        rec = migrate(old, page, sample, spec, case_id, i+1, canvas_of(target), cache, raw)
        records.append(rec)
    return encode_deck(target, archive(template)), records


def check_objects(original, slide, records, spec, raw, page, case_id):
    """Verify exact table cells, chart caches and workbook payloads against the original evidence."""
    current = {s.shape_id: s for s in slide.shapes}
    sources = slide_objects(original, page == 1, case_id)
    extras = [r for r in spec.get("objects", []) if r["slide"] == page]
    require(len(records) == len(sources)+len(extras) and len({o["shape_id"] for o in records}) == len(records),
            "Object map does not cover the requested slide", Hold)
    added = set()
    for i, item in enumerate(records):
        target = current.get(item["shape_id"])
        require(target is not None, "Missing transferred shape", Hold)
        if i < len(sources):
            source, element = sources[i]
            require(item["source_shape_id"] == source.shape_id and source.has_table == target.has_table
                    and source.has_chart == target.has_chart, "Native object identity changed", Hold)
            if source.has_chart:
                require(chart_binding(target) == chart_binding(source), "Source chart or workbook changed", Hold)
            elif source.has_table:
                expected = table_values(element.find(".//"+A+"tbl"))
            elif text(element).strip():
                require(text(element) == text(target._element), "Text changed during layout migration", Hold)
                item["text"] = text(element)
            elif element.tag == P+"pic":
                item["image_sha256"] = digest(source.image.blob)
                require(item["image_sha256"] == digest(target.image.blob), "Picture provenance changed", Hold)
        else:
            request = extras[i-len(sources)]
            require(item["file"] == request["file"] and item["columns"] == request["columns"]
                    and item["source_sha256"] == digest(local(raw, request["file"]).read_bytes()),
                    "Supplemental field source changed", Hold)
            expected = field_rows(raw, request)
            require(item["kind"] == request["type"] and
                    (target.has_table if item["kind"] == "table" else target.has_chart),
                    "Field material lost its native object type", Hold)
            if target.has_chart:
                verify_field_chart(target, expected, request.get("chart_type", "column"))
            added.add(target.shape_id)
        if target.has_table:
            table = target._element.find(".//"+A+"tbl")
            check_rules(table)
            require(table_values(table) == expected, "Table cells differ from source", Hold)
            item["cells"] = expected
        if target.has_chart:
            item["chart"] = chart_binding(target)
    return added


def audit(raw, spec, case_id, blob, records):
    input_deck, target_file = [local(raw, spec[k]).read_bytes() for k in ("draft", "template")]
    source = Presentation(io.BytesIO(input_deck))
    deck = Presentation(io.BytesIO(blob))
    protected = locks(archive(target_file))
    actual = locks(archive(blob))
    require(all(actual.get(k) == v for k, v in protected.items()), "Master, theme or layout drift", Hold)
    require(len(deck.slides) == len(source.slides) == len(records), "Slide count mismatch", Hold)
    canvas = canvas_of(deck)
    for i, (original, slide, log) in enumerate(zip(source.slides, deck.slides, records)):
        root = slide._element
        require(str(slide.slide_layout.part.partname) == log["layout"], "Wrong slide layout", Hold)
        require(not any(e.tag in BAD_FIT for e in root.iter()), "Autofit still active", Hold)
        require(page_field(root) == log["slide_number"], "Lost native number field", Hold)
        if not i:
            probe = copy.deepcopy(root)
            clean_cover(probe, case_id)
            require(text(probe) == text(root), "Case identifier on cover", Hold)
        saved = numbers(root)
        required = Counter()
        for _, el in slide_objects(original, i == 0, case_id):
            required.update(numbers(el))
        missing = required - saved
        require(not missing, f"Slide {i+1} lost source numbers {dict(missing)}", Hold)
        added = check_objects(original, slide, log["objects"], spec, raw, i+1, case_id)
        chart_values = chart_numbers(original)
        require(chart_values == chart_numbers(slide, added), f"Page {i+1} chart values changed", Hold)
        log["chart_occurrences"] = dict(chart_values)
        log["numeric_occurrences"] = dict(required)
        log["lost_numbers"] = []
        if original.has_notes_slide:
            old_notes = original.notes_slide.notes_text_frame
            if old_notes is not None and old_notes.text:
                saved_notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
                require(saved_notes is not None and saved_notes.text == old_notes.text,
                        "Speaker notes differ", Hold)
        images, native = [], []
        colors = palette(slide.slide_layout)
        under = background(slide, colors)
        log["picture_error"] = []
        for s in slide.shapes:
            el = s._element
            if s.shape_id == log.get("title_id"):
                props = el.find("./" + P + "txBody/" + A + "bodyPr")
                require(props is not None and props.get("wrap") == "square" and props.get("anchor") == "ctr",
                        "Title wrapping or middle anchor changed", Hold)
                require(all(1400 <= int(r.get("sz", "0")) <= 2800 for r in el.iter(A + "rPr")),
                        "Title size outside 14–28 pt", Hold)
            if kind(el) and el.tag == P + "sp":
                transform = el.find("./" + P + "spPr/" + A + "xfrm")
                require(transform is not None and transform.find(A + "off") is not None
                        and transform.find(A + "ext") is not None, "Missing explicit placeholder geometry", Hold)
            if page_field(el) or kind(el) in FOOT:
                continue
            if kind(el) and el.tag == P + "sp":
                require(text(el).strip(), "Empty placeholder", Hold)
                slot = slide.slide_layout.placeholders.get(s.placeholder_format.idx)
                require(slot is not None and box(slot) is not None and box(s) is not None and
                        all(abs(x-y) < .02 for x, y in zip(box(s), box(slot))), "Placeholder moved from layout", Hold)
                native.append(s.placeholder_format.idx)
            area = box(s)
            require(area is not None and inside(area, canvas), f"Slide {i+1} object outside canvas", Hold)
            if not any(all(abs(x-y) < .02 for x, y in zip(area, zone)) for zone in log["keep_out_pt"]):
                require(not any(intersects(area, zone) for zone in log["keep_out_pt"]),
                        f"Slide {i+1} object intrudes on header or footer", Hold)
            if s.has_table:
                for cell in el.iter(A + "tc"):
                    prop = cell.find("./" + A + "tcPr/" + A + "solidFill")
                    surface = tone(prop, colors, under)
                    for r in cell.iter(A + "r"):
                        color = r.find("./" + A + "rPr/" + A + "solidFill")
                        require(color is not None, "Missing table text color", Hold)
                        contrast = ratio(tone(color, colors, surface), surface)
                        require(contrast >= 4.0, "Cell contrast falls below 4.0", Hold)
                        if contrast < 4.5:
                            note = f"Table {s.shape_id} has contrast {contrast:.2f}. Review the cell against its background."
                            if note not in log["warnings"]:
                                log["warnings"].append(note)
            if el.tag == P + "pic" and any(digest(s.image.blob) == x["sha256"] for x in log["images"]):
                error = abs(area[2] / area[3] / dimensions(s) - 1)
                require(error <= .02, "Picture distortion exceeds 2%", Hold)
                lock = el.find(".//" + A + "picLocks")
                require(lock is not None and lock.get("noChangeAspect") in ("1", "true"), "Unlocked picture", Hold)
                log["picture_error"].append(round(error, 7))
                images.append(digest(s.image.blob))
        require(sorted(native) == sorted(log["inherited"]), "Wrong native slots", Hold)
        require(Counter(images) == Counter(img["sha256"] for img in log["images"]), "Missing picture", Hold)
        for entry in log["fits"]:
            delta = entry["start"] - entry["final"]
            bound = entry["start"] - 14 if entry.get("title") else spec["step_pt"]
            require(0 <= delta <= bound and (not delta or entry["after"] < entry["before"]),
                    "Unjustified type reduction", Hold)
    return {"protected_sha256": protected, "pages": records, "pptx_sha256": digest(blob)}


def replay_script(spec, inputs):
    """Embed only the reviewed plan and the expected hashes. Field files stay private."""
    program = '''import sys
sys.dont_write_bytecode = True

import argparse
import json
import runpy
from pathlib import Path

SOURCES = __SOURCES__
PLAN = json.loads(__PLAN__)


def main():
    parser = argparse.ArgumentParser(description="Replay a reviewed field deck migration from the original sources.")
    parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, required=True)
    parser.add_argument("--publish", "--output", type=Path, required=True)
    parser.add_argument("--finalize-values", type=Path)
    cfg = parser.parse_args()
    kit = cfg.kit_home if (cfg.kit_home / "engine").is_dir() else Path(".")
    entry = kit / "engine" / "trellis_layout.py"
    engine = runpy.run_path(str(entry))
    safety = engine["delivery"]
    raw, work, out = map(safety.safe_root, (cfg.source, cfg.scratch, cfg.publish))
    if safety.file_map(raw) != SOURCES:
        parser.error("The original field files changed. Reconcile the source deck before replay.")
    if not all(safety.disjoint(a, b) for a, b in ((raw, work), (raw, out), (work, out))):
        parser.error("Use three separate directories.")
    options = ["--source", str(raw), "--scratch", str(work), "--publish", str(out)]
    if cfg.finalize_values:
        options += ["--finalize-values", str(safety.safe_root(cfg.finalize_values))]
    for phase in ("init", "build", "verify", "finalize"):
        sys.argv = [str(entry), phase, *options]
        status = engine["main"]()
        if status:
            return status
        if phase == "init":
            engine["save"](safety.safe_root(work / "adapt_spec.json"), PLAN)
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    return program.replace("__SOURCES__", repr(dict(sorted(inputs.items()))), 1).replace(
        "__PLAN__", repr(packed(spec).decode("utf-8")), 1).encode("utf-8")


def companions(blob, proof, spec, inputs, case_id):
    """Make the speaker copy and object map from the reopened, audited presentation."""
    deck = Presentation(io.BytesIO(blob))
    slides = []
    markdown = ["# Speaker notes", ""]
    for slide, page in zip(deck.slides, proof["pages"]):
        number = page["page"]
        notes = notes_text(slide)
        title = next((shape.text for shape in slide.shapes if shape.shape_id == page.get("title_id")), "")
        heading = " ".join(title.split())
        markdown.extend([f"## Slide {number}" + (" — " + heading if heading else ""), ""])
        if notes.strip():
            markdown.extend([notes, ""])
        else:
            markdown.extend(["_Suggested cues from visible material. The draft supplied no speaker notes._", ""])
            for item in page["objects"]:
                if item.get("text") and item.get("shape_id") != page.get("title_id"):
                    markdown.append("- " + " ".join(item["text"].split()))
                elif item["kind"] == "table":
                    markdown.append("- Read the table in column order — " + " / ".join(item["cells"][0]) + ".")
                elif item["kind"] == "chart":
                    markdown.append("- Compare the values on the chart using its displayed units and categories.")
                elif item["kind"] == "picture":
                    markdown.append("- Identify the crop stage and treatment shown in the source photograph.")
            if not markdown[-1]:
                markdown.append("- Introduce the study topic shown on the slide.")
            markdown.append("")
        slides.append({"slide": number, "draft_slide": number, "layout": page["layout"],
                       "title": title, "notes_sha256": digest(notes.encode("utf-8")),
                       "speaker_copy": "source_notes" if notes.strip() else "suggested_cues",
                       "source_numbers": page["numeric_occurrences"], "objects": page["objects"]})
    speaker = ("\n".join(markdown) + "\n").encode("utf-8")
    replay = replay_script(spec, inputs)
    evidence = {"case_id": case_id, "draft": spec["draft"], "template": spec["template"],
                "sources": inputs, "deck": spec["deliver"], "deck_sha256": proof["pptx_sha256"],
                "plan_sha256": digest(packed(spec)), "slides": slides,
                "speaker_notes_sha256": digest(speaker), "reproduce_sha256": digest(replay)}
    return {"speaker_notes.md": speaker, "evidence_map.json": packed(evidence), "reproduce.py": replay}


def run(args):
    raw, work, out = (path.resolve() for path in (args.source, args.scratch, args.publish))
    for a, b in ((raw, work), (raw, out), (work, out)):
        require(delivery.disjoint(a, b), "Use disjoint directories")
    case = load(local(raw, "case.json"))
    keys, files = contract(case)
    receipt = local(out, "result.json")
    report = dict.fromkeys(keys)
    report.update(case_id=case["case_id"], status="partial", issues=[], deck=None, page_count=None)
    verifying = args.action == "verify"
    release = delivery.Receipt(receipt, report, files, save, case.get("output_contract"))
    if not verifying:
        release.save()
    try:
        libraries()
        delivery.read_text(local(raw, "task.md"))
        for filename in files:
            local(out, filename)
        inputs = survey(raw)
        release.sources = inputs
        sheet = local(work, "adapt_spec.json")
        manifest = local(work, "template_inventory.json")
        stamp = local(work, "migration.json")
        details = local(out, "transfer_audit.json")
        if args.action == "init":
            spec, profile = choose(raw, case, inputs, files)
            save(manifest, profile)
            save(sheet, spec)
            release.save()
            return 0
        if delivery.prepare():
            choice = load(sheet) if sheet.exists() else {}
            delivery.normalize_paths(choice)
            selected = {**case, **{k: choice[k] for k in ("draft", "template") if k in choice}}
            starter, profile = choose(raw, selected, inputs, files)
            if manifest.is_file():
                require(load(manifest)["inputs"] == inputs, "Changed inputs since inspection", Hold)
            save(manifest, profile)
            if not sheet.is_file():
                save(sheet, starter)
        require(load(manifest)["inputs"] == inputs, "Changed inputs since init", Hold)
        spec = load(sheet)
        original_settings = packed(spec)
        complete_spec(spec, raw, case, inputs, files)
        require(set(spec["responses"]) <= keys - {"case_id", "status", "issues", "deck", "page_count",
                                              "speaker_notes", "evidence_map", "reproduce"},
                "Only additional contract fields can be supplied")
        delivery.protect(spec["responses"])
        report.update(spec["responses"])
        deliver = local(out, spec["deliver"])
        if verifying:
            saved = load(stamp)
            require(saved["settings"] == digest(packed(spec)), "Changed specification", Hold)
            blob = deliver.read_bytes()
            proof = audit(raw, spec, case["case_id"], blob, saved["pages"])
            require(saved["file"] == digest(blob), "PPTX bytes changed", Hold)
            report.update(visual_review(work, deliver, blob, len(proof["pages"]),
                                        local(raw, spec["draft"]).read_bytes(), True, Hold, local, save))
            require(details.read_bytes() == packed(proof), "Audit differs from disk", Hold)
        else:
            blob, pages = build(raw, spec, case["case_id"])
            proof = audit(raw, spec, case["case_id"], blob, pages)
            try:
                report.update(visual_review(work, deliver, blob, len(pages),
                                            local(raw, spec["draft"]).read_bytes(), False, Hold, local, save))
            except Hold:
                # Preserve the rejected fit measurements without mislabeling the retained file.
                proof["trial_sha256"] = proof.pop("pptx_sha256")
                proof["pptx_sha256"] = digest(deliver.read_bytes()) if deliver.is_file() else None
                proof["rollback"] = True
                save(details, proof)
                raise
            save(deliver, blob)
            save(details, proof)
            save(stamp, {"settings": digest(packed(spec)), "file": digest(blob), "pages": pages})
        evidence = companions(blob, proof, spec, inputs, case["case_id"])
        if keys.intersection({"report", "report_md", "audit_md"}) or "transfer_report.md" in files:
            lines = ["# Template transfer", "", f"Draft — {spec['draft']}", f"Template — {spec['template']}",
                     f"Verified deck — {spec['deliver']}", f"SHA-256 — {proof['pptx_sha256']}", "",
                     f"Protected template parts checked — {len(proof['protected_sha256'])}", ""]
            for page in proof["pages"]:
                lines.extend([f"## Slide {page['page']}", "", f"Layout — {page['layout']}",
                              f"Objects checked — {len(page['objects'])}", ""])
                lines.extend("- " + warning for warning in page["warnings"])
            evidence["transfer_report.md"] = ("\n".join(lines) + "\n").encode("utf-8")
        for name, data in evidence.items():
            artifact = local(out, name)
            if verifying:
                require(artifact.is_file() and artifact.read_bytes() == data, "Changed companion: " + name, Hold)
            else:
                save(artifact, data)
        report.update(speaker_notes="speaker_notes.md", evidence_map="evidence_map.json",
                      reproduce="reproduce.py")
        report["deck"] = spec["deliver"]
        report["page_count"] = len(proof["pages"])
        report.setdefault("warnings", []).extend([f"Page {p['page']} {msg}" for p in proof["pages"] for msg in p["warnings"]])
        report["issues"].extend("Unanswered " + k for k in sorted(keys) if k not in release.optional and report[k] is None)
        report["issues"].extend("Missing " + f for f in sorted(files - {spec["deliver"], details.name, receipt.name, *evidence, *report.get("preview_sha256", {})}))
        require(inputs == survey(raw) and packed(load(sheet)) == original_settings,
                "Input or layout settings changed during migration", Hold)
        release.expected.update((spec["deliver"], details.name, *evidence))
        if verifying:
            release.refresh()
            previous = delivery.original(load(receipt))
            require(previous.get("status") in ("partial", "completed"), "Unexpected status", Hold)
            previous["status"] = "partial"
            require(packed(previous) == packed(report), "Result fields changed", Hold)
            if not report["issues"]:
                report["status"] = "completed"
        absent_on_disk = release.save(final=verifying)
        if not verifying and not delivery.automatic():
            # A staged status becomes completed only on the independent readback.
            check = load(receipt).get("output_contract_check", {})
            pending = set(check.get("needs_agent_mapping", ())) - {"status"}
            absent_on_disk = int(bool(pending or check.get("missing_files")))
        return absent_on_disk or int(bool(report["issues"]))
    except Exception as exc:
        report["issues"].append(str(exc))
        report["status"] = "partial"
        release.save()
        raise


def legacy_main():
    cli = argparse.ArgumentParser(description="Transfer research slides into an existing PowerPoint template.")
    commands = cli.add_subparsers(dest="action", required=True)
    for action, hint in (("init", "Inventory template layouts and source pages"),
                         ("build", "Transfer content and check a native deck"),
                         ("verify", "Reopen the saved presentation and verify migration")):
        cmd = commands.add_parser(action, help=hint, description=hint)
        cmd.add_argument("--source", "--input", type=Path, default=Path("/input"))
        cmd.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        cmd.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = cli.parse_args()
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.action == "verify" or isinstance(exc, Hold) else 2


def main():
    return delivery.dispatch("trellis_layout", legacy_main, inspect_layouts)


if __name__ == "__main__":
    sys.exit(main())
