import sys
sys.dont_write_bytecode = True

import argparse
import colorsys
import copy
import statistics
import time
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

def helper(name):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


delivery = helper("delivery")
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
    global deck_proof
    if "deck_proof" not in globals():
        deck_proof = helper("deck_proof")
    return deck_proof.check(*args)


class Hold(Exception):
    """Migration needs an explicit choice or a different layout."""


def require(ok, reason, error=ValueError):
    if not ok:
        raise error(reason)


def libraries():
    global ET, Presentation, Part, PackURI, Image, Validator, exhibits, field_sources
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
    if "exhibits" not in globals():
        exhibits = helper("exhibit_style")
        field_sources = helper("field_sources")
    exhibits.bind(fit, tone, proportional, ink, ratio, Hold, overflow)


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
    root = Path(base).resolve()
    path = root
    for part in name.split("/"):
        require(part not in ("", ".", "..") and not part.endswith((" ", ".")), "Unsafe relative path")
        path /= part
        require(not path.is_symlink() and path.resolve().is_relative_to(root), "Path escapes root")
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
    pending = [key for key in keys if key.endswith(".rels")]
    while pending:
        key = pending.pop()
        base = posixpath.dirname(posixpath.dirname(key))
        for link in ET.fromstring(parts[key]):
            if link.get("TargetMode") == "External":
                continue
            target = posixpath.normpath(posixpath.join(base, link.get("Target"))).lstrip("/")
            require(target in parts, "Unresolved template resource " + target, Hold)
            keys.add(target)
            folder, name = posixpath.split(target)
            related = posixpath.join(folder, "_rels", name+".rels")
            if related in parts and related not in keys:
                keys.add(related)
                pending.append(related)
    return {k: digest(parts[k]) for k in sorted(keys)}


def encode_deck(deck, originals):
    stream = io.BytesIO()
    deck.save(stream)
    parts = archive(stream.getvalue())
    for path in locks(originals):
        parts[path] = originals[path]
    return repack(parts)


def repack(parts):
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
    for shape in leaves(slide.shapes):
        if shape.has_chart and shape.shape_id not in exclude:
            for item in shape.chart._element.iter():
                if item.tag in (chart_namespace + "v", A + "t"):
                    values.update(NUMBER.findall(item.text or ""))
    return values


def box(shape):
    # Resolve the native ancestor once when a layout inherits its entire transform.
    # A partially explicit transform still uses python-pptx's per-coordinate fallback.
    el = shape._element
    if ph(el) is not None and el.tag == P+"sp" and el.find(P+"spPr/"+A+"xfrm") is None:
        ancestor = getattr(shape, "_base_placeholder", None)
        if ancestor is not None:
            return box(ancestor)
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


def backdrop(shape, canvas):
    area = box(shape)
    if not area:
        return False
    x, y, w, h = area
    coverage = max(0, min(canvas[0], x+w)-max(0, x)) * max(0, min(canvas[1], y+h)-max(0, y))
    if coverage < .90 * canvas[0] * canvas[1]:
        return False
    el = shape._element
    return (el.tag == P+"pic" or el.find("./"+P+"spPr/"+A+"blipFill") is not None or
            (el.tag == P+"sp" and not text(el).strip() and
             el.find("./"+P+"spPr/"+A+"noFill") is not None))


def decorative(shape, canvas):
    tag = kind(shape._element)
    if tag in FOOT or page_field(shape._element):
        return True
    if tag or not box(shape) or backdrop(shape, canvas):
        return False
    x, y, w, h = box(shape)
    edge = y <= .22*canvas[1] or y >= .80*canvas[1]
    return bool(re.search(r"footer|header|logo|页脚|页眉|校徽", shape.name, re.I) or
                shape._element.tag == P+"grpSp" or
                edge and (shape._element.tag == P + "pic" or h <= 100))


def blocked(layout, sample, canvas):
    areas = set()
    for parent in (layout.slide_master, layout, sample):
        if parent is None:
            continue
        for item in parent.shapes:
            if not decorative(item, canvas):
                continue
            area = box(item)
            if area and min(area[2:]) > 0:
                areas.add(area)
    return sorted(areas)


def layout_list(deck):
    return [layout for master in deck.slide_masters for layout in master.slide_layouts]


def canvas_of(deck):
    return deck.slide_width / POINT, deck.slide_height / POINT


def layout_info(deck, layout):
    return {"name": layout.name, "part": str(layout.part.partname), "theme": palette(layout),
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


def deck_candidates(index):
    return [n for n in index if n.lower().endswith((".pptx", ".potx")) and not Path(n).name.startswith("~$")]


def select_pair(case, index, allow_compose=False):
    found = deck_candidates(index)
    drafts = [s for s in found if s.lower().endswith(".pptx")]
    def source_name(s):
        return re.search(r"source|draft|原稿|草稿", Path(s).stem, re.I)

    def model_name(s):
        return (s.lower().endswith(".potx") or
                re.search(r"template|master|theme|模板|母版|主题", Path(s).stem, re.I))

    template = case.get("template", case.get("template_pptx"))
    draft = case.get("draft", case.get("source_pptx"))
    if allow_compose and draft is None:
        if not template:
            marked = [s for s in found if model_name(s)]
            if len(marked) == 1:
                template = marked[0]
            elif len(found) == 1:
                template = found[0]
        require(template in found, "Declare a valid template path in case.json or the plan", Hold)
        return None, template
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


def leaves(shapes):
    for shape in shapes:
        if shape._element.tag == P+"grpSp":
            yield from leaves(shape.shapes)
        else:
            yield shape


def role_of(slide, page, spec=None):
    kinds, titles, cards = [], [], 0
    for shape in leaves(slide.shapes):
        tag = kind(shape._element)
        value = text(shape._element).strip()
        if tag in FOOT:
            continue
        if tag in TITLE:
            if value:
                titles.append(value)
        elif shape.has_table:
            kinds.append("table")
        elif shape.has_chart:
            kinds.append("chart")
        elif shape._element.tag == P+"pic":
            kinds.append("figure")
        elif value:
            if re.fullmatch(r"Metric \d+", shape.name) and hasattr(slide, "_field_figures"):
                cards += 1
            else:
                kinds.append("content")
    kinds.extend(o["type"] for o in (spec or {}).get("objects", []) if o["slide"] == page)
    if slide.slide_layout._element.get("type") == "title" or (
            page == 1 and not cards and not any(k != "content" for k in kinds) and len(kinds) <= 1):
        return "cover"
    if len(kinds) == 2 or sum(k != "content" for k in kinds) == 2:
        return "comparison"
    for kind_name in ("table", "chart", "figure"):
        if kind_name in kinds:
            return kind_name
    title = "\n".join(titles)
    result = (r"\d|[%°±=<>≤≥。；：，！?、\n]|[.;:,!]\s*$|"
              r"\b(?:kg|mg|g|mm|ha|cm|ml|pa|mpa|hz|spad|yielded|was|were|is|are|has|had|"
              r"show\w*|increas\w*|decreas\w*|improv\w*|reduc\w*|remain\w*|exceed\w*|"
              r"reach\w*|chang\w*|affect\w*|suggest\w*|indicat\w*|predict\w*|found|rose|fell)\b|"
              r"提高|降低|增加|减少|变化|改善|抑制|显著|达到|表明|发现|呈现|显示|导致|影响|升高|下降|千克|公顷")
    if (not kinds and not cards and title and len(title) <= 40 and len(title.split()) <= 6
            and not re.search(result, title, re.I)):
        return "section"
    return "content"


def layout_type(layout):
    tags = [kind(s._element) for s in layout.placeholders if kind(s._element) not in FOOT]
    typ = layout._element.get("type", "cust")
    if not tags:
        return "blank"
    if typ == "secHead" or re.search(r"section header|章节标题", layout.name, re.I):
        return "section"
    if "ctrTitle" in tags or "subTitle" in tags or typ == "title":
        return "cover"
    if sum(t in ("body", "obj", "pic") for t in tags) >= 2:
        return "comparison"
    if TITLE.intersection(tags):
        return "content" if any(t in ("obj", "body", "pic") for t in tags) else "title"
    return "other"


def match_layouts(source, target, spec=None):
    layouts = layout_list(target)
    require(len(source.slides) and layouts, "Missing pages or target layouts")
    mapping = []
    for i, slide in enumerate(source.slides, 1):
        role = role_of(slide, i, spec)
        order = {"cover": ["cover", "content", "title", "comparison"],
                 "section": ["section", "title", "content", "comparison", "cover"],
                 "comparison": ["comparison", "content", "title", "cover"]}.get(
                     role, ["content", "title", "comparison", "cover"])
        order = [*order, "other", "blank"]

        def score(index):
            layout = layouts[index]
            family = layout_type(layout)
            typ = layout._element.get("type")
            return (order.index(family), typ not in ("obj", "title", "twoObj", "titleOnly", "secHead"),
                    layout.name != slide.slide_layout.name, index)

        eligible = [j for j, layout in enumerate(layouts) if layout_type(layout) in order]
        require(eligible, f"Slide {i} needs a non-section layout", Hold)
        mapping.append(1 + min(eligible, key=score))
    return mapping


def effective_layouts(source, target, spec):
    """A saved starter can acquire new exhibits after inspection. Recheck section slots."""
    layouts = layout_list(target)
    selected = list(spec["layouts"])
    require(len(selected) == len(source.slides) and max(selected) <= len(layouts),
            "Supply exactly one valid layout per draft slide")
    suggested = None
    for i, number in enumerate(selected):
        if layout_type(layouts[number-1]) == "section" and role_of(source.slides[i], i+1, spec) != "section":
            if suggested is None:
                suggested = match_layouts(source, target, spec)
            selected[i] = suggested[i]
    return selected


def native_size(layout, subtitle=False):
    tags = {"subTitle"} if subtitle else TITLE
    for parent in (layout, layout.slide_master):
        for shape in parent.placeholders:
            if kind(shape._element) not in tags:
                continue
            body = shape._element.find(P+"txBody")
            if body is None:
                continue
            for path in (A+"lstStyle/"+A+"lvl1pPr/"+A+"defRPr", A+"p/"+A+"pPr/"+A+"defRPr",
                         A+"p/"+A+"r/"+A+"rPr", A+"p/"+A+"endParaRPr"):
                prop = body.find(path)
                if prop is not None and prop.get("sz"):
                    return round(int(prop.get("sz"))/100)
    style = P+("bodyStyle" if subtitle else "titleStyle")
    prop = layout.slide_master._element.find(P+"txStyles/"+style+"/"+A+"lvl1pPr/"+A+"defRPr")
    return round(int(prop.get("sz"))/100) if prop is not None and prop.get("sz") else (20 if subtitle else 36)


def page_plan(slide, layout, page, spec):
    role = role_of(slide, page, spec)
    native = native_size(layout)
    body = spec["body_pt"]
    requested = spec["title_pt"]
    if role == "cover":
        title = max(36, min(54, native))
        body = max(18, min(24, native_size(layout, True)))
    else:
        title = max(28, min(36, native), body+4)
    if requested != 28:
        title = min(54, requested)
    return {"role": role, "layout_name": layout.name, "title_pt": title, "body_pt": body}


def normalize(spec, case):
    delivery.normalize_paths(spec)
    delivery.use_aliases(spec, {"layouts": ("layout_ids", "layout_names", "layout_map"),
                                "objects": ("add_objects", "elements"),
                                "pages": ("slides", "compose_pages")})
    for key in ("flatten_groups", "table_style"):
        if key in case:
            spec.setdefault(key, copy.deepcopy(case[key]))
    spec.setdefault("objects", copy.deepcopy(case.get("objects", [])))
    if "pages" not in spec and "pages" in case:
        spec["pages"] = copy.deepcopy(case["pages"])
    for obj in spec["objects"]:
        delivery.use_aliases(obj, {"slide": ("page", "slide_number"), "type": ("op", "kind"),
                                   "file": ("feed", "source", "data"), "columns": ("fields",)})
        if isinstance(obj, dict) and isinstance(obj.get("file"), str):
            obj["file"] = obj["file"].removeprefix("/input/")


def compose_starter(raw, template, files, deliverables):
    target = template_deck(local(raw, template).read_bytes())
    profile = {"inputs": files, "canvas_pt": canvas_of(target),
               "layouts": [layout_info(target, layout) for layout in layout_list(target)], "pages": []}
    names = sorted(f for f in deliverables if f.lower().endswith(".pptx"))
    deliver = names[0] if len(names) == 1 else "adapted.pptx"
    starter = dict(draft=None, template=template, deliver=deliver, layouts=[], pages=[],
                   body_pt=18, title_pt=28, min_pt=14, step_pt=2, responses={})
    starter["available_layouts"] = {str(i): layout["name"] for i, layout in enumerate(profile["layouts"], 1)}
    return starter, profile


def inspect_layouts(raw, work, files, case, draft, lines):
    libraries()
    draft["document_sources"] = field_sources.inspect_documents(raw, files, lines, local, delivery.read_text)
    candidates = deck_candidates(files)
    if not candidates:
        return
    draft["candidate_decks"] = candidates
    try:
        chosen, profile = choose(raw, case, files, contract(case)[1])
    except (Hold, ValueError, OSError, KeyError, zipfile.BadZipFile) as exc:
        if len(candidates) == 1:
            template = candidates[0]
            starter, profile = compose_starter(raw, template, files, contract(case)[1])
            draft.update(starter)
            lines.extend(["", "Draft — (none; compose slides via pages[])", f"Template — {template}", ""])
            lines.extend(f"- Layout {i} — {name}" for i, name in draft["available_layouts"].items())
            if not (work / "migration.json").exists():
                save(work / "template_inventory.json", profile)
            return
        lines.extend(["", "Choose the draft and template explicitly before building. " + str(exc)])
        return
    draft.update(chosen)
    draft["page_plan"] = profile["pages"]
    lines.extend(f"- Slide {p['number']} — {p['role']} / {p['layout_name']} "
                 f"({p['title_pt']} pt, {p['body_pt']} pt)" for p in profile["pages"])
    draft["available_layouts"] = {str(i): layout["name"] for i, layout in enumerate(profile["layouts"], 1)}
    lines.extend(["", f"Draft — {chosen['draft']}", f"Template — {chosen['template']}", ""])
    lines.extend(f"- Layout {i} — {name}" for i, name in draft["available_layouts"].items())
    if not (work / "migration.json").exists():
        save(work / "template_inventory.json", profile)


def _resolve_layout_ref(value, names):
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        if value.isdecimal():
            return int(value)
        require(names.count(value.casefold()) == 1, "Unknown or ambiguous layout name " + value)
        return 1 + names.index(value.casefold())
    raise ValueError("Invalid layout selector")


def compose_source(spec, template_blob, raw=None):
    return field_sources.compose_source(spec, template_blob, raw, globals())


def complete_spec(spec, raw, case, index, deliverables):
    """Supply omissions from the selected decks and apply bounds to the effective settings."""
    require(isinstance(spec, dict), "Use a JSON object for layout settings")
    normalize(spec, case)
    compose = bool(spec.get("pages")) and spec.get("draft", case.get("draft", case.get("source_pptx"))) is None
    # Promote page-level CSV table/chart references into objects[] for unified audit.
    if compose:
        existing_objs = {(o.get("slide"), o.get("type"), o.get("file"), tuple(o.get("columns", ())))
                         for o in spec.get("objects", []) if isinstance(o, dict)}
        for idx, page in enumerate(spec.get("pages", []), 1):
            if not isinstance(page, dict):
                continue
            for kind_name in ("table", "chart"):
                sub = page.get(kind_name)
                if isinstance(sub, dict) and sub.get("file") and sub.get("columns"):
                    entry = {"slide": idx, "type": kind_name,
                             "file": str(sub["file"]).removeprefix("/input/"),
                             "columns": list(sub["columns"])}
                    if kind_name == "chart" and (sub.get("chart_type") or sub.get("type")):
                        entry["chart_type"] = sub.get("chart_type", sub.get("type"))
                    sig = (entry["slide"], entry["type"], entry["file"], tuple(entry["columns"]))
                    if sig not in existing_objs:
                        spec.setdefault("objects", []).append(entry)
                        existing_objs.add(sig)
    # Resolve layout names against the selected template, without guessing between duplicates.
    selection = dict(case)
    selection.update((k, spec[k]) for k in ("draft", "template") if k in spec)
    selected = spec.get("layouts")
    if isinstance(selected, list) and any(isinstance(value, str) for value in selected):
        _, model = select_pair(selection, index, allow_compose=compose)
        names = [item.name.casefold() for item in layout_list(template_deck(local(raw, model).read_bytes()))]
        for i, value in enumerate(selected):
            if isinstance(value, str):
                selected[i] = _resolve_layout_ref(value, names)
    issue = next(Validator(load(RULES)).iter_errors(spec), None)
    if issue:
        raise ValueError(f"{issue.json_path} {issue.message}")
    draft, template = select_pair(selection, index, allow_compose=compose)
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
        template_blob = local(raw, template).read_bytes()
        target = template_deck(template_blob)
        source = compose_source(spec, template_blob, raw) if draft is None else Presentation(str(local(raw, draft)))
        default_map = match_layouts(source, target, spec)
        if draft is None and spec.get("pages"):
            layout_names = [item.name.casefold() for item in layout_list(target)]
            spec["layouts"] = [
                _resolve_layout_ref(p["layout"], layout_names) if isinstance(p, dict) and p.get("layout") is not None
                else default_map[i]
                for i, p in enumerate(spec["pages"])
            ]
        else:
            spec["layouts"] = default_map
        check(spec)
        return source, target
    check(spec)
    return None


def choose(raw, case, index, deliverables, choice=None):
    spec = {}
    if isinstance(choice, dict):
        for k in ("draft", "template", "pages", "layouts", "objects", "deliver",
                  "body_pt", "title_pt", "min_pt", "step_pt", "responses", "flatten_groups", "table_style"):
            if k in choice:
                spec[k] = copy.deepcopy(choice[k])
    source_target = complete_spec(spec, raw, case, index, deliverables)
    if source_target is not None:
        source, target = source_target
    else:
        template_blob = local(raw, spec["template"]).read_bytes()
        target = template_deck(template_blob)
        source = compose_source(spec, template_blob, raw) if spec.get("draft") is None else Presentation(str(local(raw, spec["draft"])))
    layouts = layout_list(target)
    selected = effective_layouts(source, target, spec)
    profile = {"inputs": index, "canvas_pt": canvas_of(target),
               "layouts": [layout_info(target, layout) for layout in layouts],
               "pages": [{"number": n, "objects": len(s.shapes), "numbers": dict(numbers(s._element)),
                          **page_plan(s, layouts[selected[n-1]-1], n, spec)}
                         for n, s in enumerate(source.slides, 1)]}
    return spec, profile


def theme_part(layout):
    return next((r.target_part for r in layout.slide_master.part.rels.values()
                 if r.reltype.endswith("/theme") and not r.is_external), None)


def palette(layout):
    mapping = dict(COLORS)
    for owner, path in ((layout.slide_master, P+"clrMap"), (layout, ".//"+A+"overrideClrMapping")):
        cmap = owner._element.find(path)
        if cmap is not None:
            mapping.update(cmap.attrib)
    rgb = {"lt1": "FFFFFF", "dk1": "000000"}
    part = theme_part(layout)
    if part is not None:
        root = ET.fromstring(part.blob)
        scheme = root.find(".//"+A+"clrScheme")
        for item in ([] if scheme is None else scheme):
            if len(item):
                rgb[ET.QName(item).localname] = tone(item, rgb, "FFFFFF")
        for key in ("majorFont", "minorFont"):
            family = root.find(".//"+A+key)
            if family is not None:
                latin = family.find(A+"latin")
                rgb[key] = latin.get("typeface", "") if latin is not None else ""
                east = [family.find(A+"ea")] + [family.find(A+f"font[@script='{s}']")
                                                for s in ("Hans", "Hant", "Jpan", "Hang")]
                rgb[key+"EA"] = next((e.get("typeface") for e in east
                                     if e is not None and e.get("typeface")), rgb[key])
    return {**rgb, **{k: rgb[v] for k, v in mapping.items() if v in rgb}}


def channels(rgb):
    return [int(rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]


def hex_rgb(values):
    return "".join(f"{math.floor(255*min(1, max(0, c))+.500000001):02X}" for c in values)


def linear(c):
    return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4


def srgb(c):
    return 12.92*c if c <= .0031308 else 1.055*c**(1/2.4)-.055


def tone(owner, colors, fallback):
    if owner is None:
        return fallback
    color = next((c for c in owner if c.tag in (A+"srgbClr", A+"schemeClr", A+"sysClr")), None)
    if color is None:
        return fallback
    value = color.get("lastClr", color.get("val"))
    if color.tag == A+"schemeClr":
        value = colors.get(value)
    require(value and re.fullmatch("[0-9a-fA-F]{6}", value), "Unresolved theme color", Hold)
    rgb, opacity = channels(value), 1
    for transform in color:
        tag = ET.QName(transform).localname
        if tag not in ("lumMod", "lumOff", "satMod", "tint", "shade", "alpha"):
            continue
        val = float(transform.get("val", 0)) / 100000
        if tag == "alpha":
            opacity = min(1, max(0, val))
        elif tag in ("tint", "shade"):
            # DrawingML mixes white/black in linear RGB, in document order.
            rgb = [srgb(linear(c)*val + (1-val if tag == "tint" else 0)) for c in rgb]
        else:
            h, l, s = colorsys.rgb_to_hls(*rgb)
            if tag == "lumMod":
                l *= val
            elif tag == "lumOff":
                l += val
            else:
                s *= val
            rgb = list(colorsys.hls_to_rgb(h, max(0, min(1, l)), max(0, min(1, s))))
    return hex_rgb(c*opacity + b*(1-opacity) for c, b in zip(rgb, channels(fallback)))


def background(slide, colors, log=None, canvas=None):
    base = colors.get("bg1") or "FFFFFF"
    layout = slide.slide_layout

    def result(rgb, kind="solid", values=()):
        if log is not None:
            log.update(background=rgb, background_type=kind)
            if values:
                light = [luminance(c) for c in values]
                log["background_luminance_range"] = [round(min(light), 5), round(max(light), 5)]
            if kind != "solid":
                message = f"Review local contrast on the {kind} background (representative #{rgb})."
                if message not in log.setdefault("warnings", []):
                    log["warnings"].append(message)
        return rgb

    def sample(part, blip):
        try:
            relation = part.rels[blip.get(R+"embed")]
            require(not relation.is_external, "External background image", Hold)
            with Image.open(io.BytesIO(relation.target_part.blob)) as im:
                image = im.convert("RGBA")
                image.thumbnail((96, 96))
                w, h = image.size
                field = image.crop((int(w*.1), int(h*.2), max(1, round(w*.9)), max(1, round(h*.8))))
                ground = Image.new("RGB", field.size, "#"+base)
                ground.paste(field, mask=field.getchannel("A"))
                samples = [(r, g, b) for r, g, b in (ground.get_flattened_data()
                           if hasattr(ground, "get_flattened_data") else ground.getdata())]
                rgb = hex_rgb(statistics.median(c)/255 for c in zip(*samples))
                return result(rgb, "image", ["%02X%02X%02X" % pixel for pixel in set(samples)])
        except (OSError, KeyError, ValueError, AttributeError):
            if log is not None:
                log.setdefault("warnings", []).append("Unable to decode background image. Check the rendered page.")
            return result(base, "image")

    parents = (slide, layout, layout.slide_master)
    if canvas is None:
        presentation = slide.part.package.presentation_part.presentation
        canvas = canvas_of(presentation)
    if canvas:
        for parent in parents:
            for shape in reversed(list(parent.shapes)):
                blip = shape._element.find(".//"+A+"blip")
                if blip is not None and backdrop(shape, canvas):
                    return sample(parent.part, blip)
    for parent in parents:
        bg = parent._element.find("./"+P+"cSld/"+P+"bg")
        if bg is None:
            continue
        part = parent.part
        ref = bg.find(P+"bgRef")
        if ref is not None:
            base = tone(ref, colors, base)
            idx = int(ref.get("idx", "0"))
            part = theme_part(layout)
            if idx < 1001 or part is None:
                return result(base)
            styles = ET.fromstring(part.blob).find(".//"+A+"bgFillStyleLst")
            if styles is None or idx-1001 >= len(styles):
                return result(base)
            fill = styles[idx-1001]
            colors = {**colors, "phClr": base}
        else:
            props = bg.find(P+"bgPr")
            if props is None or not len(props):
                continue
            fill = props[0]
        if fill.tag == A+"gradFill":
            stops = sorted((int(gs.get("pos", 0)), tone(gs, colors, base)) for gs in fill.iter(A+"gs"))
            if not stops:
                return result(base, "gradient")
            points = [(0, stops[0][1]), *stops, (100000, stops[-1][1])]
            mean = [0., 0., 0.]
            for (x, first), (y, last) in zip(points, points[1:]):
                for i, (a, b) in enumerate(zip(channels(first), channels(last))):
                    mean[i] += (y-x)*(a+b)/200000
            return result(hex_rgb(mean), "gradient", [c for _, c in stops])
        if fill.tag == A+"blipFill":
            return sample(part, fill.find(A+"blip"))
        if fill.tag == A+"pattFill":
            return result(tone(fill.find(A+"bgClr"), colors, base), "pattern")
        return result(tone(fill, colors, base))
    return result(base)


def luminance(rgb):
    return sum(linear(c) * w for c, w in zip(channels(rgb), (.2126, .7152, .0722)))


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
        start = min(54, max(14, start))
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
        for item in list(prop.iter()):
            if item is not prop and item.tag in BAD_FIT | {A + "noAutofit"}:
                if item.getparent() is not None:
                    item.getparent().remove(item)
        prop.insert(int(prop.find(A + "prstTxWarp") is not None), ET.Element(A + "noAutofit"))
    for item in list(element.iter()):
        if item.tag in BAD_FIT and item.getparent() is not None:
            item.getparent().remove(item)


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
    return exhibits.table_style(table, area, bg, colors, audit, spec, label)


def rule_width(row, count, side):
    if (side == "lnT" and not row) or (side == "lnB" and row == count-1):
        return 19050
    if side == "lnB" and not row:
        return 9525
    return 0


def three_rules(table, surface, colors=None):
    """Native cell edges form a top line, header separator and closing line."""
    rows = table.findall(A + "tr")
    exhibits.clear_style(table)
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
                    cell_bg = tone(prop.find(A+"solidFill"), colors or {}, surface)
                    ET.SubElement(fill, A + "srgbClr", val=ink(cell_bg))
                    ET.SubElement(line, A + "prstDash", val="solid")
                else:
                    ET.SubElement(line, A + "noFill")


def check_rules(table):
    exhibits.check_style(table)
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


def field_chart(slide, area, rows, requested, bg=None, colors=None):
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
    colors = colors or palette(slide.slide_layout)
    exhibits.style_frame(frame, bg or background(slide, colors), colors)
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
    return exhibits.chart_binding(shape)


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


def transfer_chart(slide, source, area, cache, bg=None, colors=None):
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
    colors = colors or palette(slide.slide_layout)
    exhibits.style_frame(frame, bg or background(slide, colors), colors)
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


def slide_objects(slide, first, case_id, flatten=False):
    items = []
    for item in (leaves(slide.shapes) if flatten else slide.shapes):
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


def placements(items, layout, fences, canvas, first, composed=False):
    title = next((i for i, (_, e) in enumerate(items) if kind(e) in TITLE), None)
    if title is None and first:
        title = next((i for i, (_, e) in enumerate(items) if e.tag == P + "sp" and text(e).strip()), None)
    roles = [(s, rect) for s in layout.placeholders if kind(s._element) not in FOOT
             and (rect := box(s)) and inside(rect, canvas)]
    clear = [(s, r) for s, r in roles if not any(intersects(r, z) for z in fences)]
    placements = {}
    w, h = canvas
    if title is not None:
        reserved = next(((s, r) for s, r in clear if kind(s._element) in TITLE), None)
        if not reserved:
            region = largest_clear((18, 12, w-36, h-24), fences)
            try:
                band = largest_clear((18, 12, w-36, h*.16), fences)
            except Hold:
                band = None
            if not band or band[3] < 36 or band[2] < .4*w:
                band = (*region[:3], min(.16*h, region[3]*.28))
            reserved = None, band
        placements[title] = (*reserved, True)
        fences = fences + [reserved[1]]
    rest = [i for i in range(len(items)) if i != title]
    cards = [i for i in rest if composed and items[i][0] is not None and
             re.fullmatch(r"Metric \d+", items[i][0].name)]
    if cards:
        rest = [i for i in rest if i not in cards]
        x, y, width, height = largest_clear((18, 12, w-36, h-24), fences)
        card_height = min(88, height*.30)
        strip = (x, y+height-card_height, width, card_height)
        for i, area in zip(cards, field_sources.card_slots(strip, len(cards))):
            placements[i] = (None, area, False)
        fences = fences + [strip]
    exhibits_at = [i for i in rest if composed and items[i][0] is not None
                   and items[i][0].name.startswith("Exhibit ")]
    if len(exhibits_at) == 2 and len(rest) > 2:
        intro = [i for i in rest if i not in exhibits_at]
        x, y, width, height = largest_clear((18, 12, w-36, h-24), fences)
        strip = (x, y, width, min(height*.32, 84))
        for i, area in zip(intro, slots(strip, len(intro))):
            placements[i] = (None, area, False)
        fences = fences + [strip]
        rest = exhibits_at
    body = []
    for s, area in clear:
        if kind(s._element) in ("obj", "body", "subTitle") and not any(
                intersects(area, r) for r in fences + [p[1] for p in body]):
            body.append((s, area))
    if len(rest) == 2 and len(body) > 2:
        body = sorted(body, key=lambda b: b[1][2]*b[1][3], reverse=True)[:2]
        body.sort(key=lambda b: b[1][0])
    if len(body) >= len(rest):
        for i, (s, area) in zip(rest, body):
            placements[i] = (s, area, False)
    elif rest:
        region = largest_clear((18, 12, w-36, h-24), fences)
        regions = field_sources.card_slots(region, 2) if len(rest) == 2 else slots(region, len(rest))
        for i, area in zip(rest, regions):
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
    record.update(page_plan(original, layout, page, spec))
    require(layout_type(layout) != "section" or record["role"] == "section",
            f"Slide {page} contains results or other non-section content. Choose a content layout.", Hold)
    record["target_title_pt"] = record["title_pt"]
    if layout_type(layout) == "blank":
        record["warnings"].append("Blank/custom layout has no usable placeholders. Using clear canvas regions.")
    if spec.get("draft") is None:
        field_sources.annotate(record, original, spec["pages"][page-1])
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
            if not (decorative(shape, canvas) or backdrop(shape, canvas)) or page_field(shape._element):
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
    bg = background(slide, colors, record, canvas)
    for shape in slide.shapes:
        for field in shape._element.iter(A+"fld"):
            if field.get("type", "").lower() == "slidenum":
                props = field.find(A+"rPr")
                if props is None:
                    props = ET.Element(A+"rPr")
                    field.insert(0, props)
                set_color(props, ink(bg))
    items = slide_objects(original, page == 1, case_id, spec.get("flatten_groups", False))
    extra = [r for r in spec.get("objects", []) if r["slide"] == page]
    offset = len(items)
    items.extend((None, ET.Element(P+"graphicFrame")) for _ in extra)
    assigned = placements(items, layout, fences, canvas, record["role"] == "cover", spec.get("draft") is None)
    record["objects"] = []
    for i, (shape, el) in enumerate(items):
        slot, area, title = assigned[i]
        if shape is None:
            request = extra[i-offset]
            values = field_rows(raw, request)
            if request["type"] == "table":
                target = native_table(slide, area, None, values, None, cache)
                table = target._element.find(".//"+A+"tbl")
                area = table_style(table, area, bg, colors, record, spec, request["file"])
                reshape(target._element, area)
                three_rules(table, bg, colors)
            else:
                target = field_chart(slide, area, values, request.get("chart_type", "column"), bg, colors)
            target.name = f"Field {request['type']} {i-offset+1}"
            record["objects"].append({"shape_id": target.shape_id, "kind": request["type"],
                                      "file": request["file"], "columns": request["columns"],
                                      "source_sha256": digest(local(raw, request["file"]).read_bytes()),
                                      "row_count": len(values)-1, "bounds_pt": list(box(target))})
            if target.has_chart:
                record["objects"][-1]["chart"] = chart_binding(target)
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
            start = record["title_pt"] if title else record["body_pt"]
            fit(body, area, start, spec, surface, record, label, title)
        target = None
        if shape.has_table:
            table = el.find(".//"+A+"tbl")
            area = table_style(table, area, bg, colors, record, spec, label)
            three_rules(table, bg, colors)
            target = native_table(slide, area, table, table_values(table), original.part, cache)
        elif shape.has_chart:
            target = transfer_chart(slide, shape, area, cache, bg, colors)
        if target is None:
            insert(slide, el, original.part, cache)
            target = slide.shapes[-1]
            if shape.has_chart:
                exhibits.style_frame(target, bg, colors)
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
            if slot is not None:
                record["title_slot"] = slot.placeholder_format.idx
    if original.has_notes_slide:
        source_notes = original.notes_slide.notes_text_frame
        if source_notes is not None and source_notes.text:
            target_notes = slide.notes_slide.notes_text_frame
            require(target_notes is not None, "Target has no writable notes body", Hold)
            body = target_notes._txBody
            for paragraph in list(body.findall(A+"p")):
                remove(paragraph)
            for paragraph in source_notes._txBody.findall(A+"p"):
                copied = copy.deepcopy(paragraph)
                mirror_relations(copied, original.notes_slide.part, slide.notes_slide.part, cache)
                body.append(copied)
    no_auto(slide._element)
    return record


def build(raw, spec, case_id):
    template = local(raw, spec["template"]).read_bytes()
    source = compose_source(spec, template, raw) if spec.get("draft") is None else Presentation(io.BytesIO(local(raw, spec["draft"]).read_bytes()))
    target = template_deck(template)
    layouts = layout_list(target)
    indices = effective_layouts(source, target, spec)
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
        if indices[i] != spec["layouts"][i]:
            rec["warnings"].append(f"Section layout replaced by {rec['layout_name']} for {rec['role']} material.")
        records.append(rec)
    return encode_deck(target, archive(template)), records


def baselines(root):
    output = []
    for item in root.iter(A+"t"):
        prop = item.getparent().find(A+"rPr")
        if prop is not None and prop.get("baseline") is not None:
            output.append((item.text, prop.get("baseline")))
    return output


def check_objects(original, slide, records, spec, raw, page, case_id):
    """Verify exact table cells, chart caches and workbook payloads against the original evidence."""
    current = {s.shape_id: s for s in slide.shapes}
    sources = slide_objects(original, page == 1, case_id, spec.get("flatten_groups", False))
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
            require(baselines(element) == baselines(target._element), "Scientific text baseline changed", Hold)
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
                require(chart_binding(target) == item["chart"], "Field chart or workbook changed", Hold)
            added.add(target.shape_id)
        if target.has_table:
            table = target._element.find(".//"+A+"tbl")
            check_rules(table)
            require(table_values(table) == expected, "Table cells differ from source", Hold)
            item["cells"] = expected
            item["cell_boxes"] = exhibits.cell_boxes(table, box(target))
        if target.has_chart:
            item["chart"] = chart_binding(target)
    return added


def _template_autofit_warnings(template_parts):
    flagged = []
    for name, blob in sorted(template_parts.items()):
        if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/")) and name.endswith(".xml"):
            try:
                root = ET.fromstring(blob)
            except Exception:
                continue
            if any(el.tag in BAD_FIT for el in root.iter()):
                flagged.append(name)
    if not flagged:
        return []
    return [f"Frozen template master/layout retains AutoFit ({', '.join(flagged)}); migrated slides remain strictly AutoFit-free."]


def title_hierarchy(records):
    regular = [p for p in records if p["role"] not in ("cover", "section") and p["title_pt"]]
    anomalies = []
    for page in records:
        size = page["title_pt"]
        if size is None or not regular:
            continue
        alerts = page["title_hierarchy_anomalies"]
        peers = [p for p in regular if p["role"] == page["role"]]
        fitted = any(t.get("title") and t["action"] == "reduced" for t in page["fits"])
        if page["role"] == "cover" and size < max(p["title_pt"] for p in regular):
            alerts.append("Cover title is smaller than a content title")
        if peers:
            typical = statistics.median(p["title_pt"] for p in peers)
            baseline = statistics.median(p["title_top_pt"] for p in peers)
            if not fitted and size < max(typical*.78, min(page["target_title_pt"],
                                                         max(20, (page["body_max_pt"] or 0)+4))):
                alerts.append("Content title size collapsed")
            if len(peers) >= 3 and abs(page["title_top_pt"]-baseline) > 48:
                alerts.append("Title top differs from its peers by more than 48 pt")
        anomalies.extend({"page": page["page"], "detail": alert} for alert in alerts)
    return anomalies


def audit(raw, spec, case_id, blob, records):
    target_file = local(raw, spec["template"]).read_bytes()
    source = compose_source(spec, target_file, raw) if spec.get("draft") is None else Presentation(io.BytesIO(local(raw, spec["draft"]).read_bytes()))
    deck = Presentation(io.BytesIO(blob))
    template_parts = archive(target_file)
    protected = locks(template_parts)
    actual = locks(archive(blob))
    require(all(actual.get(k) == v for k, v in protected.items()), "Master, theme or layout drift", Hold)
    template_warnings = _template_autofit_warnings(template_parts)
    require(len(deck.slides) == len(source.slides) == len(records), "Slide count mismatch", Hold)
    canvas = canvas_of(deck)
    for i, (original, slide, log) in enumerate(zip(source.slides, deck.slides, records)):
        root = slide._element
        if spec.get("draft") is None:
            require(log.get("provenance", []) == spec["pages"][i].get("provenance", [])
                    and log.get("figure_sources", []) == original._field_figures, "Source evidence changed", Hold)
        require(log["role"] == role_of(original, i+1, spec) and log["layout_name"] == slide.slide_layout.name,
                "Slide role or layout name changed", Hold)
        require(str(slide.slide_layout.part.partname) == log["layout"], "Wrong slide layout", Hold)
        require(not any(e.tag in BAD_FIT for e in root.iter()), "Autofit still active", Hold)
        require(page_field(root) == log["slide_number"], "Lost native number field", Hold)
        if not i:
            probe = copy.deepcopy(root)
            clean_cover(probe, case_id)
            require(text(probe) == text(root), "Case identifier on cover", Hold)
        saved = numbers(root)
        required = Counter()
        for _, el in slide_objects(original, i == 0, case_id, spec.get("flatten_groups", False)):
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
                require(saved_notes is not None and saved_notes.text == old_notes.text
                        and baselines(saved_notes._txBody) == baselines(old_notes._txBody),
                        "Speaker notes differ", Hold)
        images, native = [], []
        colors = palette(slide.slide_layout)
        under = background(slide, colors, log, canvas)
        by_id = {obj["shape_id"]: obj for obj in log["objects"]}
        log["editable_objects"] = []
        log["frozen_boxes"] = blocked(slide.slide_layout, None, canvas)
        log["title_hierarchy_anomalies"] = []
        log["title_pt"] = log["title_top_pt"] = None
        xml_ratios, body_sizes = [], []
        log["contrast"] = []
        log["picture_error"] = []
        for s in slide.shapes:
            el = s._element
            if s.shape_id == log.get("title_id"):
                props = el.find("./" + P + "txBody/" + A + "bodyPr")
                require(props is not None and props.get("wrap") == "square" and props.get("anchor") == "ctr",
                        "Title wrapping or middle anchor changed", Hold)
                require(all(1400 <= int(r.get("sz", "0")) <= 5400 for r in el.iter(A + "rPr")),
                        "Title size outside 14–54 pt", Hold)
            if kind(el) and el.tag == P + "sp":
                transform = el.find("./" + P + "spPr/" + A + "xfrm")
                require(transform is not None and transform.find(A + "off") is not None
                        and transform.find(A + "ext") is not None, "Missing explicit placeholder geometry", Hold)
            area = box(s)
            if area and (s.shape_id in by_id or not backdrop(s, canvas)):
                editable = by_id.get(s.shape_id, {"shape_id": s.shape_id, "kind": "decoration"})
                editable["bounds_pt"] = list(area)
                log["editable_objects"].append({k: editable[k] for k in ("shape_id", "bounds_pt", "kind", "cell_boxes")
                                                if k in editable})
            if page_field(el) or kind(el) in FOOT:
                continue
            if kind(el) and el.tag == P + "sp":
                require(text(el).strip(), "Empty placeholder", Hold)
                slot = slide.slide_layout.placeholders.get(s.placeholder_format.idx)
                native_area = box(slot) if slot is not None else None
                require(native_area is not None and area is not None and
                        all(abs(x-y) < .02 for x, y in zip(area, native_area)), "Placeholder moved from layout", Hold)
                native.append(s.placeholder_format.idx)
            if s.shape_id not in by_id and backdrop(s, canvas):
                continue
            require(area is not None and inside(area, canvas), f"Slide {i+1} object outside canvas", Hold)
            if not any(all(abs(x-y) < .02 for x, y in zip(area, zone)) for zone in log["keep_out_pt"]):
                require(not any(intersects(area, zone) for zone in log["keep_out_pt"]),
                        f"Slide {i+1} object intrudes on header or footer", Hold)
            if s.shape_id in by_id:
                sizes = [int(pr.get("sz"))/100 for pr in el.iter(A+"rPr") if pr.get("sz")]
                if s.shape_id == log.get("title_id"):
                    log["title_pt"] = min(sizes, default=None)
                    log["title_top_pt"] = area[1]
                else:
                    body_sizes.extend(sizes)
                if s.has_chart:
                    chart_ratio = exhibits.chart_contrast(s.chart._element, colors)
                    require(chart_ratio >= 4.5, "Chart contrast falls below 4.5", Hold)
                    xml_ratios.append(chart_ratio)
                elif s.has_text_frame:
                    surface = tone(el.find("./"+P+"spPr/"+A+"solidFill"), colors, under)
                    for run in el.iter(A+"r"):
                        color = run.find("./"+A+"rPr/"+A+"solidFill")
                        if color is not None:
                            xml_ratios.append(ratio(tone(color, colors, surface), surface))
            if s.has_table:
                for cell in el.iter(A + "tc"):
                    prop = cell.find("./" + A + "tcPr/" + A + "solidFill")
                    surface = tone(prop, colors, under)
                    for r in cell.iter(A + "r"):
                        color = r.find("./" + A + "rPr/" + A + "solidFill")
                        require(color is not None, "Missing table text color", Hold)
                        contrast = ratio(tone(color, colors, surface), surface)
                        xml_ratios.append(contrast)
                        log["contrast"].append({"surface": surface, "ink": tone(color, colors, surface),
                                                "ratio": round(contrast, 3)})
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
        log["body_pt"] = min(body_sizes, default=None)
        log["body_max_pt"] = max(body_sizes, default=None)
        log["xml_min_contrast"] = round(min(xml_ratios), 5) if xml_ratios else None
        require(sorted(native) == sorted(log["inherited"]), "Wrong native slots", Hold)
        require(Counter(images) == Counter(img["sha256"] for img in log["images"]), "Missing picture", Hold)
        for entry in log["fits"]:
            delta = entry["start"] - entry["final"]
            bound = entry["start"] - 14 if entry.get("title") else spec["step_pt"]
            require(0 <= delta <= bound and (not delta or entry["after"] < entry["before"]),
                    "Unjustified type reduction", Hold)
    anomalies = title_hierarchy(records)
    autofit = [k for k in protected if k.startswith(("ppt/slideMasters/", "ppt/slideLayouts/"))
               and k.endswith(".xml") and any(el.tag in BAD_FIT for el in ET.fromstring(template_parts[k]).iter())]
    return {"protected_sha256": protected, "pages": records, "pptx_sha256": digest(blob),
            "title_hierarchy_anomalies": anomalies, "inherited_autofit": autofit,
            "template_warnings": template_warnings}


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
    kit = next((root for root in (cfg.kit_home, Path("/skills/trellis-layout"), Path("."))
                if (root / "engine" / "trellis_layout.py").is_file()), Path("."))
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
    plan = safety.safe_root(work / "adapt_spec.json")
    engine["save"](plan, PLAN)
    for phase in ("init", "build", "verify", "finalize"):
        sys.argv = [str(entry), phase, *options]
        if phase == "init":
            sys.argv.extend(["--plan", str(plan)])
        status = engine["main"]()
        if status:
            return status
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
                       "source_numbers": page["numeric_occurrences"], "objects": page["objects"],
                       "provenance": page.get("provenance", []), "figure_sources": page.get("figure_sources", [])})
    speaker = ("\n".join(markdown) + "\n").encode("utf-8")
    replay = replay_script(spec, inputs)
    evidence = {"case_id": case_id, "draft": spec["draft"], "template": spec["template"],
                "sources": inputs, "deck": spec["deliver"], "deck_sha256": proof["pptx_sha256"],
                "plan_sha256": digest(packed(spec)), "slides": slides,
                "speaker_notes_sha256": digest(speaker), "reproduce_sha256": digest(replay)}
    return {"speaker_notes.md": speaker, "evidence_map.json": packed(evidence), "reproduce.py": replay}


def resolve_spec_file(work, action):
    ctx_name = delivery.plan_file()
    if ctx_name:
        return local(work, ctx_name)
    if action == "init":
        return local(work, "adapt_spec.json")
    preferred = [local(work, n) for n in ("adapt_spec.json", "layout_plan.json") if local(work, n).is_file()]
    if preferred:
        return max(preferred, key=lambda p: p.stat().st_mtime)
    if local(work, "layout.starter.json").is_file():
        return local(work, "layout.starter.json")
    return local(work, "adapt_spec.json")


def repair_pages(blob, problems, attempt, records, spec):
    """Serialize only the affected slide parts and privately owned chart XML."""
    deck = Presentation(io.BytesIO(blob))
    parts = archive(blob)
    owners = Counter(str(s.chart.part.partname) for slide in deck.slides for s in slide.shapes if s.has_chart)
    edited = set()
    for problem in problems:
        page = problem["page"]
        slide, log = deck.slides[page-1], records[page-1]
        colors, bg = palette(slide.slide_layout), log["background"]
        shapes = {s.shape_id: s for s in slide.shapes}
        problems_by_id = {}
        for defect in problem.get("defects", ()):
            for sid in defect["shape_ids"]:
                problems_by_id.setdefault(sid, []).append(defect)
        for sid, defects in problems_by_id.items():
            shape = shapes[sid]
            title = sid == log.get("title_id")
            kinds = {d["kind"] for d in defects}
            element = shape._element
            chart = shape.chart if shape.has_chart else None
            if chart is not None:
                name = str(chart.part.partname)
                require(owners[name] == 1, "Cannot restyle a shared chart part", Hold)
                element = chart._element
            if "low_contrast" in kinds:
                if chart is not None:
                    exhibits.style_chart(element, bg, colors)
                else:
                    cells = {tuple(d["cell"]) for d in defects if "cell" in d}
                    if shape.has_table:
                        regions = [cell for r, row in enumerate(element.iter(A+"tr"))
                                   for c, cell in enumerate(row.findall(A+"tc"))
                                   if not cells or (r, c) in cells]
                    else:
                        regions = [element] if shape.has_text_frame else []
                    for region in regions:
                        prop = node(region, A+"tcPr" if shape.has_table else P+"spPr")
                        exhibits._fill(prop, bg)
                        for run in region.iter(A+"rPr", A+"defRPr", A+"endParaRPr"):
                            set_color(run, ink(bg))
            if "title_hierarchy" in kinds and title:
                size = log["target_title_pt"]
                if log["role"] == "cover":
                    size = max([size]+[p["title_pt"] for p in records if p["title_pt"]])
                if any("Title top" in d.get("detail", "") for d in defects):
                    top = statistics.median(p["title_top_pt"] for p in records if p["role"] == log["role"]
                                            and p.get("title_top_pt") is not None)
                    x, _, w, h = box(shape)
                    region = (x, top, w, h)
                    require(not any(intersects(region, o["bounds_pt"]) for o in log["editable_objects"]
                                    if o["shape_id"] != sid), "No safe title baseline", Hold)
                    erase_tag(element, P+"ph")
                    log["inherited"] = [kind_id for kind_id in log["inherited"]
                                        if kind_id != log.get("title_slot")]
                    reshape(element, region)
                for run in element.iter(A+"rPr", A+"defRPr", A+"endParaRPr"):
                    run.set("sz", str(round(100*size)))
            if kinds.intersection({"overlap", "edge_overflow"}):
                floor = max(14 if title else 10, spec["min_pt"])
                for run in element.iter(A+"rPr", A+"defRPr", A+"endParaRPr"):
                    size = int(run.get("sz", 1200))
                    new = max(floor*100, round(size*(.90 if attempt == 1 else .82)))
                    if new < size:
                        run.set("sz", str(new))
            if chart is not None:
                key = str(chart.part.partname).lstrip("/")
                parts[key] = chart.part.blob
                edited.add(key)
            log.setdefault("repairs", []).append({"round": attempt, "shape_id": sid, "issues": sorted(kinds)})
        if problems_by_id:
            key = str(slide.part.partname).lstrip("/")
            parts[key] = slide.part.blob
            edited.add(key)
    require(edited, "PDF defects could not be assigned to editable shapes", Hold)
    return repack(parts)


def quality_ledger(proof, review, elapsed, notices):
    rendered = review["pages"]
    proof.update(elapsed_seconds=elapsed, rendered=review["rendered"], input_warnings=notices)
    proof["warnings"] = [*notices, *proof["template_warnings"], *review["warnings"],
                         *(f"Page {p['page']} {w}" for p in proof["pages"] for w in p["warnings"])]
    for key in ("render_min_contrast", "inherited_render_warnings", "repair_history", "zero_regression"):
        proof[key] = review.get(key)
    for p in proof["pages"]:
        measurement = rendered[p["page"]-1] if p["page"] <= len(rendered) else {}
        p["render_min_contrast"] = measurement.get("min_contrast")
        for key in ("pixels_sha256", "edge_overflow", "overlapping_lines", "low_contrast_spans",
                    "low_contrast_cells", "inherited_render_warnings"):
            p[key] = measurement.get(key)
    proof["summary"] = {
        "overflow_pages": sum(bool(p["edge_overflow"]) for p in rendered) if rendered else None,
        **{key: sum(p.get(key, 0) for p in rendered) if rendered else None for key in
           ("overlapping_lines", "low_contrast_spans", "low_contrast_cells")},
        "protected_parts": len(proof["protected_sha256"]),
        "inherited_warning_count": len(proof["inherited_render_warnings"] or []),
        "max_picture_error": max((v for p in proof["pages"] for v in p["picture_error"]), default=0),
        "elapsed_seconds": elapsed,
    }


def transfer_report(proof, spec):
    def fmt(value):
        return "—" if value is None else str(value).replace("|", "\\|").replace("\n", " ")

    lines = ["# Research presentation transfer", "", f"Draft — {spec.get('draft') or '(composed from pages)'}",
             f"Template — {spec['template']}", f"Verified deck — {spec['deliver']}",
             f"SHA-256 — {proof['pptx_sha256']}", "", "## Slide measurements", "",
             "| Slide | Role | Layout | Bound slots | Title (pt) | Body / table min (pt) | XML min | PDF min |",
             "|---:|---|---|---|---:|---:|---:|---:|"]
    for p in proof["pages"]:
        row = [p["page"], p["role"], p["layout_name"], ", ".join(map(str, p["inherited"])) or None,
               p["title_pt"], p["body_pt"], p["xml_min_contrast"], p["render_min_contrast"]]
        lines.append("| " + " | ".join(map(fmt, row)) + " |")
    lines.extend(["", "A dash indicates no measurement. Contrast ratios use the WCAG relative luminance formula.",
                  "", "## Deck totals", "", "| Measure | Result |", "|---|---:|"])
    for key, value in proof["summary"].items():
        lines.append(f"| {key} | {fmt(value)} |")
    lines.extend(["", "Frozen AutoFit parts — " + (", ".join(proof["inherited_autofit"]) or "None"),
                  "", "## Targeted repairs", "",
                  "| Round | Pages | Defects before → after | Minimum contrast before → after | Unchanged pixels match |",
                  "|---:|---|---|---|---|"])
    for trial in proof["repair_history"]:
        lines.append(f"| {trial['round']} | {trial['pages']} | {trial['before_defects']} → {trial['after_defects']} "
                     f"| {fmt(trial['before_min_contrast'])} → {fmt(trial['after_min_contrast'])} "
                     f"| {trial['zero_regression']} |")
    if not proof["repair_history"]:
        lines.extend(["", "No render repairs attempted."])
    lines.extend(["", "## Limits and manual review", "",
                  "- Inspect local color changes on gradients and photographs, vector marks and font substitution.",
                  "- Check scientific attribution, units, treatment conditions and uncertainty against the cited sources.",
                  "- PDF checks cover extractable text. Raster labels, outlines and unreported clipping need visual review."])
    if not proof["rendered"]:
        lines.append("- No PDF was measured. Review every slide in the intended presentation software.")
    for warning in proof["input_warnings"] + proof["template_warnings"] + proof["inherited_render_warnings"]:
        lines.append("- " + warning)
    for p in proof["pages"]:
        lines.extend(f"- Slide {p['page']} — {w}" for w in p["warnings"] + p["title_hierarchy_anomalies"])
    return ("\n".join(lines)+"\n").encode("utf-8")


def run(args):
    raw, work, out = (path.resolve() for path in (args.source, args.scratch, args.publish))
    for a, b in ((raw, work), (raw, out), (work, out)):
        require(delivery.disjoint(a, b), "Use disjoint directories")
    started = time.monotonic()
    inputs = survey(raw)
    case, input_warnings = delivery.input_context(raw, inputs)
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
        for filename in files:
            local(out, filename)
        release.sources = inputs
        sheet = resolve_spec_file(work, args.action)
        manifest = local(work, "template_inventory.json")
        stamp = local(work, "migration.json")
        details = local(out, "transfer_audit.json")
        if args.action == "init":
            explicit = delivery.init_plan()
            plan = dict(explicit or {})
            delivery.normalize_paths(plan)
            selection = {**case, **plan}
            draft = selection.get("draft", selection.get("source_pptx"))
            single = not case.get("pages") and len(deck_candidates(inputs)) == 1
            if draft is None and (single or isinstance(plan.get("pages"), list)):
                _, template = select_pair(selection, inputs, allow_compose=True)
                spec, profile = compose_starter(raw, template, inputs, files)
                starter = local(work, "layout.starter.json")
                if not starter.exists():
                    save(starter, spec)
            else:
                spec, profile = choose(raw, case, inputs, files)
            save(manifest, profile)
            save(sheet, spec if explicit is None else explicit)
            release.save()
            print(f"trellis_layout init: case_id={case['case_id']} draft={spec.get('draft')} "
                  f"template={spec.get('template')} slides={len(spec.get('layouts', []))} plan={sheet}")
            return 0
        if delivery.prepare():
            choice = load(sheet) if sheet.exists() else {}
            if choice:
                normalize(choice, case)
            selected = {**case, **{k: choice[k] for k in ("draft", "template") if k in choice}}
            starter, profile = choose(raw, selected, inputs, files, choice=choice)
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
        draft_bytes = local(raw, spec["draft"]).read_bytes() if spec.get("draft") else None
        if verifying:
            saved = load(stamp)
            require(saved["settings"] == digest(packed(spec)), "Changed specification", Hold)
            blob = deliver.read_bytes()
            proof = audit(raw, spec, case["case_id"], blob, saved["pages"])
            require(saved["file"] == digest(blob), "PPTX bytes changed", Hold)
            report.update(visual_review(work, deliver, blob, len(proof["pages"]),
                                        draft_bytes, True, Hold, local, save))
            quality_ledger(proof, load(local(work, "render_review.json")), saved["elapsed_seconds"], input_warnings)
            require(details.read_bytes() == packed(proof), "Audit differs from disk", Hold)
        else:
            blob, pages = build(raw, spec, case["case_id"])
            proof = audit(raw, spec, case["case_id"], blob, pages)

            def repair(candidate, problems, attempt):
                nonlocal blob, pages, proof
                revised_pages = copy.deepcopy(pages)
                revised = repair_pages(candidate, problems, attempt, revised_pages, spec)
                revised_proof = audit(raw, spec, case["case_id"], revised, revised_pages)
                blob, pages, proof = revised, revised_pages, revised_proof
                return revised, revised_pages

            try:
                report.update(visual_review(work, deliver, blob, len(pages),
                                            draft_bytes, False, Hold, local, save, pages, repair))
            except Hold:
                # Preserve the rejected fit measurements without mislabeling the retained file.
                proof["trial_sha256"] = proof.pop("pptx_sha256")
                proof["pptx_sha256"] = digest(deliver.read_bytes()) if deliver.is_file() else None
                proof["rollback"] = True
                if local(work, "render_review.json").is_file():
                    review = load(local(work, "render_review.json"))
                    proof["repair_history"] = review.get("repair_history", [])
                    proof["zero_regression"] = review.get("zero_regression")
                save(details, proof)
                raise
            elapsed = round(time.monotonic()-started, 3)
            quality_ledger(proof, load(local(work, "render_review.json")), elapsed, input_warnings)
            save(deliver, blob)
            save(details, proof)
            save(stamp, {"settings": digest(packed(spec)), "file": digest(blob), "pages": pages,
                         "elapsed_seconds": elapsed})
        evidence = companions(blob, proof, spec, inputs, case["case_id"])
        evidence["transfer_report.md"] = transfer_report(proof, spec)
        if "report.md" in files:
            evidence["report.md"] = evidence["transfer_report.md"]
        if "summary.json" in files:
            evidence["summary.json"] = packed(proof)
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
        report.setdefault("warnings", []).extend(input_warnings)
        report["warnings"].extend(proof.get("template_warnings", []))
        report["warnings"].extend([f"Page {p['page']} {msg}" for p in proof["pages"] for msg in p["warnings"]])
        report["warnings"].extend(f"Page {a['page']} {a['detail']}" for a in proof["title_hierarchy_anomalies"])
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
        print(
            f"trellis_layout {args.action}: case_id={case['case_id']} status={report['status']} "
            f"plan={sheet.name} deck={report['deck']} slides={report['page_count']} "
            f"warnings={len(report.get('warnings') or [])}"
        )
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
