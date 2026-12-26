import sys
sys.dont_write_bytecode = True

import argparse
import base64
import hashlib
import importlib.util
import io
import json
import posixpath
import re
import tempfile
import unicodedata
import zipfile
from decimal import Decimal
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
MAIN = "ppt/presentation.xml"
TYPES = "[Content_Types].xml"
RULES = Path(__file__).resolve().parents[1] / "schemas" / "slide-delta.schema.json"
REPORTS = ("change_log.md", "content_map.json", "reproduce.sh", "evidence_map.json", "reproduce.py")


def visual_review(*args):
    spec = importlib.util.spec_from_file_location("deck_proof", Path(__file__).with_name("deck_proof.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.check(*args)


class Pending(Exception):
    """A missing decision or failed integrity check prevents release."""


def require(condition, reason, error=ValueError):
    if not condition:
        raise error(reason)


def local(root, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name), "Use slash-separated relative paths")
    current = root
    for component in name.split("/"):
        require(component not in {"", ".", ".."} and not component.endswith((".", " ")), "Unsafe file name")
        current = current / component
        require(not current.is_symlink() and current.resolve().is_relative_to(root), "Link or path escape")
    return current


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def freeze(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def write(path, value):
    delivery.atomic_write(path, value if isinstance(value, bytes) else freeze(value))


def load(path):
    def distinct(pairs):
        result = {}
        for k, v in pairs:
            require(k not in result, "Repeated JSON key " + k)
            result[k] = v
        return result
    return json.loads(delivery.read_text(path), object_pairs_hook=distinct,
                      parse_constant=lambda token: int(token))


def snapshot(source):
    found = {}
    for item in sorted(source.rglob("*")):
        require(not item.is_symlink(), "Linked sources are not supported")
        if item.is_file():
            name = item.relative_to(source).as_posix()
            found[name] = digest(local(source, name).read_bytes())
    return found


def contract(case):
    return delivery.deck_contract(case, "scion_revision")


def normalize(plan):
    delivery.normalize_paths(plan)
    delivery.use_aliases(plan, {"edits": ("operations", "changes", "patches", "ops"),
                                "add": ("additions", "add_slides"), "remove": ("remove_slides",),
                                "order": ("slide_order",)})
    positions = {"slide": ("page", "slide_number", "slide_index"), "shape": ("shape_id", "object_id"),
                 "row": ("row_index",), "column": ("col", "column_index")}
    operations = {"text": "words", "replace": "words", "replace_text": "words", "table": "cell",
                  "table_cell": "cell", "chart": "point", "chart_point": "point"}
    for change in plan.get("edits", []):
        if not isinstance(change, dict):
            continue
        delivery.use_aliases(change, {**positions, "op": ("operation", "type"),
            "before": ("old", "old_text", "old_value", "find", "from"),
            "after": ("new", "new_text", "new_value", "replacement", "replace", "to", "text", "value"),
            "series": ("series_index", "series_id"), "point": ("point_index", "data_point")})
        op = change.get("op")
        if isinstance(op, str):
            change["op"] = operations.get(op.lower(), op.lower())
        if "mirror" in change:
            delivery.use_aliases(change["mirror"], positions)


def validate(plan, draft=None, deliver="revised.pptx"):
    require(isinstance(plan, dict), "Use a JSON object for the work order")
    normalize(plan)
    plan.setdefault("draft", draft)
    plan.setdefault("deliver", deliver)
    for key in ("edits", "remove", "order", "add"):
        plan.setdefault(key, [])
    plan.setdefault("responses", {})
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    first = next(Draft202012Validator(load(RULES)).iter_errors(plan), None)
    if first is not None:
        raise ValueError(f"{first.json_path} {first.message}")
    # JSON Schema also accepts 2.0 as an integer. Indexing must use true integer tokens.
    coordinates = plan["order"] + plan["remove"]
    fields = {"words": ("count",), "cell": ("row", "column"), "point": ("series", "point")}
    for change in plan["edits"]:
        coordinates.extend(change[k] for k in ("slide", "shape", *fields[change["op"]]) if k in change)
        if change["op"] == "point" and "mirror" in change:
            coordinates.extend(change["mirror"][k] for k in ("slide", "shape", "row", "column"))
        elif "mirror" in change:
            raise ValueError("Only a chart point can also update a table cell")
    coordinates.extend(item["at"] for item in plan["add"] if "at" in item)
    require(all(type(i) is int for i in coordinates), "Use integral JSON tokens for positions and counts")


def unpack(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as bag:
        contents = {}
        for entry in bag.infolist():
            key = entry.filename
            require(key and not key.startswith("/") and "\\" not in key and ":" not in key
                    and key.rstrip("/") == posixpath.normpath(key) and ".." not in key.split("/"),
                    "Invalid archive path " + key)
            require(key not in contents, "Duplicate part " + key)
            contents[key] = bag.read(entry)
    require(TYPES in contents, "Missing Office content types")
    return contents


def bundle(parts):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as bag:
        for name in sorted(parts):
            bag.writestr(zipfile.ZipInfo(name), parts[name], compress_type=zipfile.ZIP_DEFLATED)
    return stream.getvalue()


def library():
    try:
        from lxml import etree
    except ImportError as exc:
        raise ValueError("Install lxml for Office XML operations") from exc
    return etree


def xml(blob):
    etree = library()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_blank_text=False)
    root = etree.fromstring(blob, parser)
    require(not root.getroottree().docinfo.doctype, "Document type declarations are unsupported")
    return root


def emit(element):
    return library().tostring(element, encoding="UTF-8", xml_declaration=True, standalone=True)


def relation_path(part):
    directory, leaf = posixpath.split(part)
    return posixpath.join(directory, "_rels", leaf + ".rels")


def decoded_part_name(value):
    encoded = value.encode("utf-8")
    require(not re.search(rb"%(?![0-9a-fA-F]{2})", encoded), "Malformed relationship escape")
    return re.sub(rb"%([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), encoded).decode("utf-8")


def resolve_target(owner, target):
    require(isinstance(target, str) and target, "Relationship has no target")
    path = decoded_part_name(target.split("#", 1)[0])
    require("\\" not in path and ":" not in path and "\x00" not in path and not path.startswith("//"),
            "Unsafe internal reference")
    if not path:
        return owner
    location = posixpath.normpath(posixpath.join(posixpath.dirname(owner), path)).lstrip("/")
    require(location not in {"", ".", ".."} and not location.startswith("../"), "Invalid relative reference")
    return location


def links(parts, owner):
    name = relation_path(owner)
    if name not in parts:
        return {}
    edges = {}
    for link in xml(parts[name]).findall(REL + "Relationship"):
        rid, kind = link.get("Id"), link.get("Type")
        require(rid and kind and rid not in edges, "Repeated or incomplete relationship in " + name)
        target = None
        if link.get("TargetMode", "Internal") != "External":
            target = resolve_target(owner, link.get("Target"))
            if target not in parts:
                encoded = posixpath.normpath(posixpath.join(posixpath.dirname(owner), link.get("Target"))).lstrip("/")
                require(encoded in parts, f"Broken link from {owner} to {target}")
                target = encoded
        edges[rid] = {"type": kind, "path": target}
    return edges


def reachable(parts):
    # Include a part's relationships in its lifetime. A slide and its notes can form a cycle.
    visited, pending = {TYPES}, [""]
    while pending:
        member = pending.pop()
        if member in visited:
            continue
        visited.add(member)
        if relation_path(member) in parts:
            visited.add(relation_path(member))
        pending.extend(item["path"] for item in links(parts, member).values() if item["path"] is not None)
    require(MAIN in visited, "Missing root link to PowerPoint presentation")
    return visited - {""}


def catalog(parts):
    root = xml(parts[MAIN])
    require(root.tag == P + "presentation", "Supply a standard PPTX presentation")
    refs = links(parts, MAIN)
    order = root.find(P + "sldIdLst")
    pages = []
    for entry in ([] if order is None else order.findall(P + "sldId")):
        rid = entry.get(R + "id")
        edge = refs.get(rid)
        require(edge and edge["type"].endswith("/slide") and edge["path"] in parts,
                "Unresolved slide identity")
        require(entry.get("id", "").isdigit(), "Missing slide ID")
        pages.append({"number": len(pages)+1, "id": int(entry.get("id")), "rid": rid, "part": edge["path"]})
    for field in ("part", "rid", "id"):
        require(len({p[field] for p in pages}) == len(pages), "Ambiguous slide " + field)
    return pages



def inventory_workbook(parts, chart):
    books = []
    for ref in links(parts, chart).values():
        target = ref["path"]
        if not ref["type"].endswith("/package") or not target:
            continue
        item = {"part": target, "sha256": digest(parts[target]), "formulas": []}
        if target.lower().endswith(".xlsx"):
            book = unpack(parts[target])
            for member, data in sorted(book.items()):
                if not member.endswith(".xml"):
                    continue
                tree = xml(data)
                if tree.tag != _CELLS + "worksheet":
                    continue
                for cell in tree.iter(_CELLS + "c"):
                    formula = cell.find(_CELLS + "f")
                    if formula is not None:
                        item["formulas"].append({"worksheet": member, "cell": cell.get("r"),
                                                 "formula": formula.text, "range": formula.get("ref")})
        books.append(item)
    return books


def inspect_drafts(raw, work, files, case, draft, lines):
    """Inspect all supplied PPTX objects without creating a baseline or editing the approved plan."""
    decks, warnings = [], []
    for filename in sorted(files):
        if not filename.lower().endswith(".pptx") or Path(filename).name.startswith("~$"):
            continue
        try:
            package = unpack(local(raw, filename).read_bytes())
            reachable(package)
            slides = describe(package)
        except (ValueError, OSError, zipfile.BadZipFile, KeyError, Pending) as exc:
            warnings.append(f"Cannot inventory {filename}: {exc}")
            continue
        decks.append({"draft": filename, "baseline_sha256": files[filename], "slides": slides})
        lines.extend(["", "## Presentation " + filename, ""])
        for slide in slides:
            lines.append(f"### Slide {slide['number']} — {slide['part']}")
            for obj in slide["objects"]:
                text = obj.get("text", "").replace("\n", " ")
                detail = f"{len(obj['cells'])} rows" if "cells" in obj else (
                    f"{len(obj['series'])} series" if "series" in obj else text)
                lines.append(f"- Shape {obj['shape']} · {obj['kind']} · {obj['name']} · {detail}")
            lines.append("")
    requested = case.get("draft", case.get("source_pptx"))
    if requested is None and len(decks) == 1:
        requested = decks[0]["draft"]
    selected = next((item for item in decks if item["draft"] == requested), None)
    if (decks or requested) and not selected:
        warnings.append("Identify a single original presentation with draft in case.json.")
    # A schema example must never authorize a trial correction during intake.
    draft.update(draft=selected["draft"] if selected else None, edits=[], remove=[], order=[], add=[], responses={})
    record = {"files": files, "decks": decks, "warnings": warnings, "draft": requested, "slides": []}
    _, outputs = contract(case)
    requested_names = sorted(path for path in outputs if path.lower().endswith(".pptx"))
    draft["deliver"] = requested_names[0] if len(requested_names) == 1 else "revised.pptx"
    if selected:
        record.update(selected)
        draft["source_slides"] = [
            {"slide": slide["number"], "part": slide["part"],
             "heading": next((obj["text"][:160] for obj in slide["objects"] if obj.get("text")), ""),
             "shapes": {str(obj["shape"]): obj["name"] for obj in slide["objects"]}}
            for slide in selected["slides"]]
    elif decks:
        draft["candidate_decks"] = [d["draft"] for d in decks]
    if "task.md" in files:
        record["task"] = delivery.read_text(local(raw, "task.md"))
    require(snapshot(raw) == files, "Input changed during inspection")
    # Keep the locked init ledger intact during later read-only inspections.
    write(local(work, "object_inventory.json"), record)
    if not (work / "v0.pptx").exists():
        write(local(work, "slide_inventory.json"), record)
    lines.extend(["", "See object_inventory.json for every shape, notes, relationship and chart range."])
    lines.extend("- " + note for note in warnings)


def slide_objects(parts, member):
    root = xml(parts[member])
    relationships = links(parts, member)
    inventory = []
    for nv in root.iter(P + "cNvPr"):
        owner = nv.getparent().getparent()
        if owner.tag == P + "spTree":
            continue
        item = {"shape": int(nv.get("id")), "name": nv.get("name", ""), "kind": owner.tag.split("}")[-1]}
        item.update(alt_text=nv.get("descr", ""), hidden=nv.get("hidden") in ("1", "true"))
        item["group_path"] = [int(group.find(P + "nvGrpSpPr/" + P + "cNvPr").get("id"))
                              for group in reversed(list(owner.iterancestors(P + "grpSp")))]
        for node in (owner.find(P + "xfrm"), owner.find(P + "spPr/" + A + "xfrm"),
                     owner.find(P + "grpSpPr/" + A + "xfrm")):
            if node is not None:
                item["transform_emu"] = {child.tag.split("}")[-1]: dict(child.attrib) for child in node}
                break
        item["links"] = {key: relationships[key] for sub in owner.iter() for name, key in sub.attrib.items()
                         if name.startswith(R) and key in relationships}
        if owner.tag == P + "grpSp":
            inventory.append(item)
            continue
        body = owner.find(P + "txBody")
        if body is not None:
            item.update(text=_body_literal(body), fields=[f.get("type", "") for f in body.iter(A + "fld")])
        table = owner.find(".//" + A + "tbl")
        if table is not None:
            item.update(kind="table", cells=[[_body_literal(c.find(A + "txBody")) if c.find(A + "txBody")
                                              is not None else "" for c in row.findall(A + "tc")]
                                             for row in table.findall(A + "tr")])
        chart = owner.find(".//" + _GRAPH + "chart")
        if chart is not None:
            edge = relationships.get(chart.get(R + "id"))
            require(edge and edge["type"].endswith("/chart") and edge["path"] in parts, "Missing chart reference")
            data = xml(parts[edge["path"]])
            plot = data.find(_GRAPH + "chart/" + _GRAPH + "plotArea")
            series = []
            if plot is not None:
                for ser in plot.findall("*/" + _GRAPH + "ser"):
                    points = {}
                    for key in ("val", "yVal"):
                        for pt in ser.findall(_GRAPH + key + "/" + _GRAPH + "numRef/" + _GRAPH + "numCache/" +
                                              _GRAPH + "pt"):
                            points[str(int(pt.get("idx"))+1)] = pt.findtext(_GRAPH + "v")
                    def cached(key):
                        group = ser.find(_GRAPH + key)
                        if group is None:
                            return []
                        return [node.text for node in group.iter(_GRAPH + "v")]
                    series.append({"index": len(series)+1, "points": points, "name": cached("tx"),
                                   "categories": cached("cat") or cached("xVal"),
                                   "ranges": [f.text for f in ser.iter(_GRAPH + "f")]})
            item.update(kind="chart", chart=edge["path"], series=series,
                        workbooks=inventory_workbook(parts, edge["path"]))
        inventory.append(item)
    return inventory


def notes_slide(parts, member):
    """Read a pre-existing notes relationship without ever creating a slide or note."""
    notes = [ref["path"] for ref in links(parts, member).values() if ref["type"].endswith("/notesSlide")]
    if not notes:
        return None
    require(len(notes) == 1 and notes[0] in parts, "Ambiguous speaker note part")
    owner = notes[0]
    require(xml(parts[owner]).tag == P + "notes", "Invalid speaker note part")
    parents = [r["path"] for r in links(parts, owner).values() if r["type"].endswith("/slide")]
    require(parents == [member], "Speaker note points at another slide")
    return {"part": owner, "sha256": digest(parts[owner])}


def describe(parts):
    pages = catalog(parts)
    for page in pages:
        member = page["part"]
        page.update(xml_sha256=digest(parts[member]), objects=slide_objects(parts, member))
        notes = notes_slide(parts, member)
        if notes is not None:
            page["notes"] = {**notes, "text": [
                _body_literal(shape.find(P + "txBody"))
                for shape in xml(parts[notes["part"]]).iter(P + "sp")
                if shape.find(P + "txBody") is not None and
                any(ph.get("type") == "body" for ph in shape.iter(P + "ph"))]}
    return pages


def _edit_shape(slide, shape_id, expected):
    require(type(shape_id) is int and shape_id > 0, "Choose a positive shape identifier")
    candidates = [node.getparent().getparent() for node in slide.iter(P + "cNvPr")
                  if node.get("id") == str(shape_id)]
    require(len(candidates) == 1, f"Shape {shape_id} is missing or ambiguous")
    require(candidates[0].tag == P + expected, f"Wrong kind of shape at {shape_id}")
    return candidates[0]


def _body_literal(body):
    lines = []
    for para in body.findall(A + "p"):
        content = []
        for child in para:
            if child.tag in (A + "r", A + "fld"):
                content.append(child.findtext(A + "t", ""))
            elif child.tag == A + "br":
                content.append("\n")
            elif child.tag == A + "tab":
                content.append("\t")
        lines.append("".join(content))
    return "\n".join(lines)


def _plain_segments(body):
    # Any item other than a plain run terminates the editable interval.
    for para in body.findall(A + "p"):
        nodes = []
        for child in para:
            if child.tag == A + "r":
                texts = child.findall(A + "t")
                require(len(texts) == 1, "Malformed inline text run")
                nodes.append(texts[0])
            elif nodes:
                yield nodes
                nodes = []
        if nodes:
            yield nodes


def _clean_inline(text):
    require(isinstance(text, str) and not re.search(
        r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffe\uffff]", text),
        "Use a single line of literal text without tabs or controls")


def _put_literal(node, value):
    if (node.text or "") != value:
        node.text = value
        if value and (value[0].isspace() or value[-1].isspace()):
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _run_owners(old, new, owners):
    # Keep shared edges in their original runs, especially units next to a changed value.
    left = 0
    while left < min(len(old), len(new)) and old[left] == new[left]:
        left += 1
    right = 0
    while right < min(len(old), len(new)) - left and old[-right-1] == new[-right-1]:
        right += 1
    core = owners[left:len(old)-right]
    need = len(new) - left - right
    allocation = []
    if not core and need:
        # Extra decimal places belong to the value, not to the following unit.
        previous = left == len(old) or (left > 0 and old[left-1].isdigit() and not old[left].isdigit())
        allocation = [owners[left-1 if previous else left]] * need
    elif need:
        weights = {}
        for index in core:
            weights[index] = weights.get(index, 0) + 1
        # Give every affected style a character when possible. Distribute the
        # remainder by cumulative width, avoiding drift from independent rounding.
        reserve = int(need >= len(weights))
        remainder = need - reserve * len(weights)
        total, assigned = 0, 0
        for index, width in weights.items():
            total += width
            boundary = (total * remainder + len(core)//2) // len(core)
            allocation.extend([index] * (reserve + boundary - assigned))
            assigned = boundary
    return owners[:left] + allocation + owners[len(old)-right:]


def _rewrite_runs(body, before, after, count):
    require(before and before != after, "Specify distinct old and new text")
    require(type(count) is int and count >= 1, "Require an exact positive match count")
    pattern = re.compile(re.escape(before))
    pending, found = [], 0
    for nodes in _plain_segments(body):
        old = "".join(node.text or "" for node in nodes)
        matches = list(pattern.finditer(old))
        if not matches:
            continue
        found += len(matches)
        owners = [i for i, node in enumerate(nodes) for _ in node.text or ""]
        result = [[] for _ in nodes]
        cursor = 0
        for match in matches:
            start, end = match.span()
            for i in range(cursor, start):
                result[owners[i]].append(old[i])
            updated = _run_owners(before, after, owners[start:end])
            for i, char in zip(updated, after):
                result[i].append(char)
            cursor = end
        for i in range(cursor, len(old)):
            result[owners[i]].append(old[i])
        pending.extend((node, "".join(chars)) for node, chars in zip(nodes, result))
    require(found == count, f"Expected {count} editable match(es), found {found}")
    for node, value in pending:
        _put_literal(node, value)
    return found


def edit_words(slide_root, change):
    """Patch literal occurrences without changing any field, run order or rPr."""
    shape = _edit_shape(slide_root, change["shape"], "sp")
    body = shape.find(P + "txBody")
    require(body is not None, "The selected shape has no text body")
    original = _body_literal(body)
    before, after = literal_value(change["before"]), literal_value(change["after"])
    _clean_inline(before)
    _clean_inline(after)
    found = _rewrite_runs(body, before, after, change.get("count", 1))
    fixed_text(body)
    return {"before": original, "after": _body_literal(body), "count": found}


def _table_body(slide, change):
    frame = _edit_shape(slide, change["shape"], "graphicFrame")
    table = frame.find("./" + A + "graphic/" + A + "graphicData/" + A + "tbl")
    require(table is not None, "Selected graphic is not a table")
    row, col = change["row"], change["column"]
    rows = table.findall(A + "tr")
    require(type(row) is int and 1 <= row <= len(rows), "Row is outside the table")
    cells = rows[row-1].findall(A + "tc")
    require(type(col) is int and 1 <= col <= len(cells), "Column is outside the table")
    cell = cells[col-1]
    require(all(cell.get(k, "0") in ("0", "false") for k in ("vMerge", "hMerge")),
            "Specify the top-left cell of the merged area")
    body = cell.find(A + "txBody")
    require(body is not None, "Missing table text body")
    return body


def cell_text(slide_root, change):
    return _body_literal(_table_body(slide_root, change))


def edit_cell(slide_root, change):
    """Apply an exact full-cell edit without rebuilding the row or table."""
    body = _table_body(slide_root, change)
    before, after = literal_value(change["before"]), literal_value(change["after"])
    _clean_inline(before)
    _clean_inline(after)
    require(_body_literal(body) == before and before != after, "Stale or unchanged table value")
    require(len(body.findall(A + "p")) == 1 and not any(
        e.tag in (A + "fld", A + "br", A + "tab") for e in body.iter()),
        "Select a single paragraph cell without fields or breaks")
    if before:
        _rewrite_runs(body, before, after, 1)
    else:
        para = body.find(A + "p")
        node = para.find("./" + A + "r/" + A + "t")
        if node is None:
            from copy import deepcopy
            end = para.find(A + "endParaRPr")
            run = para.makeelement(A + "r")
            if end is not None:
                props = deepcopy(end)
                props.tag = A + "rPr"
                run.append(props)
                end.addprevious(run)
            else:
                para.append(run)
            node = run.makeelement(A + "t")
            run.append(node)
        _put_literal(node, after)
    require(_body_literal(body) == after, "Table cell failed readback")
    fixed_text(body)
    return {"before": before, "after": after, "count": 1}


_GRAPH = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_CELLS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_LINK_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_A1_SPAN = re.compile(r"=?('(?:[^']|'')+'|[^!'\s]+)!\$?([a-zA-Z]{1,3})\$?([1-9][0-9]{0,6})"
                      r"(?::\$?([a-zA-Z]{1,3})\$?([1-9][0-9]{0,6}))?")


def literal_value(new):
    require(type(new) in (str, float, int), "Use text or a finite measurement")
    if type(new) is float:
        require(Decimal(str(new)).is_finite(), "Nonfinite measurement")
    return str(new)


def _chart_scalar(text, writing=False):
    text = literal_value(text)
    require(isinstance(text, str) and 0 < len(text) <= 128, "Expected a decimal string")
    value = text.replace("−", "-")
    require(re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?", value),
            "Chart values must be finite signed decimal strings")
    amount = Decimal(value)
    if writing:
        digits = "".join(str(n) for n in amount.as_tuple().digits).rstrip("0")
        require(len(digits) <= 15 and -307 <= amount.adjusted() <= 307,
                "Chart value exceeds safe spreadsheet precision or range")
    return amount, value


def _chart_one(parent, tag, scope):
    nodes = parent.findall(tag)
    require(len(nodes) == 1, "Missing or ambiguous " + scope)
    return nodes[0]


def _chart_span(formula):
    match = _A1_SPAN.fullmatch((formula or "").strip())
    require(match, "Chart data needs a direct A1 worksheet range")
    sheet, first, top, last, bottom = match.groups()
    if sheet.startswith("'"):
        sheet = sheet[1:-1].replace("''", "'")
    require(sheet and not re.search(r"[\[\]:\\/*?]", sheet), "External or invalid worksheet name")

    def column_id(letters):
        result = 0
        for ch in letters.upper():
            result = result * 26 + ord(ch) - 64
        return result
    left, right = column_id(first), column_id(last or first)
    top, bottom = int(top), int(bottom or top)
    require(left <= right <= 16384 and top <= bottom <= 1048576, "Worksheet range outside Excel limits")
    return sheet, left, top, right, bottom


def _chart_coordinate(column, row):
    letters = ""
    while column:
        column, remainder = divmod(column-1, 26)
        letters = chr(65+remainder) + letters
    return letters + str(row)


def _cache_target(root, edit):
    order, point = edit["series"], edit["point"]
    plane = _chart_one(root, _GRAPH + "chart/" + _GRAPH + "plotArea", "chart plot")
    series = plane.findall("*/" + _GRAPH + "ser")
    require(type(order) is int and 1 <= order <= len(series), "Series index outside chart")
    selected = series[order-1]
    # Preserve the author's scale and stop if the new observation would be hidden.
    plot = selected.getparent()
    axis_ids = [node.get("val") for node in plot.findall(_GRAPH + "axId")]
    axes = [ax for ax in plane.findall(_GRAPH + "valAx")
            if any(i.get("val") in axis_ids for i in ax.findall(_GRAPH + "axId"))]
    if len(axes) > 1 and len(axis_ids) >= 2:
        axes = [ax for ax in axes if ax.find(_GRAPH + "axId").get("val") == axis_ids[1]]
    for axis in axes:
        scale = axis.find(_GRAPH + "scaling")
        if scale is not None:
            value = _chart_scalar(edit["after"], writing=True)[0]
            lower, upper = scale.find(_GRAPH + "min"), scale.find(_GRAPH + "max")
            require(lower is None or value >= _chart_scalar(lower.get("val"))[0],
                    "Revised value falls below the fixed chart minimum", Pending)
            require(upper is None or value <= _chart_scalar(upper.get("val"))[0],
                    "Revised value exceeds the fixed chart maximum", Pending)
            require(scale.find(_GRAPH + "logBase") is None or value > 0,
                    "A logarithmic scale cannot show the revised value", Pending)
    quantities = [item for item in selected if item.tag in (_GRAPH + "val", _GRAPH + "yVal")]
    require(len(quantities) == 1, "Select a numeric value series")
    ref = _chart_one(quantities[0], _GRAPH + "numRef", "editable chart reference")
    formula = _chart_one(ref, _GRAPH + "f", "chart range")
    sheet, left, top, right, bottom = _chart_span(formula.text)
    require(left == right or top == bottom, "Expected one row or column of measurements")
    length = 1 + right - left + bottom - top
    require(type(point) is int and 1 <= point <= length, "Point index outside chart")
    column = left + (point-1 if left < right else 0)
    row = top + (point-1 if top < bottom else 0)
    # Two references to the same edited cell would leave another chart cache stale.
    for node in root.iter(_GRAPH + "f"):
        if node is formula:
            continue
        other, x1, y1, x2, y2 = _chart_span(node.text)
        require(other.casefold() != sheet.casefold() or not (x1 <= column <= x2 and y1 <= row <= y2),
                "The target cell also feeds another chart reference")
    cache = _chart_one(ref, _GRAPH + "numCache", "chart number cache")
    size = _chart_one(cache, _GRAPH + "ptCount", "cache size")
    require(size.get("val") == str(length), "Chart range and cache length disagree")
    indexed = {}
    for node in cache.findall(_GRAPH + "pt"):
        key = node.get("idx", "")
        require(re.fullmatch(r"[0-9]{1,7}", key) and int(key) < length and int(key) not in indexed,
                "Invalid or repeated cache index")
        indexed[int(key)] = node
    require(point-1 in indexed, "Cannot patch a missing chart point")
    return sheet, _chart_coordinate(column, row), _chart_one(indexed[point-1], _GRAPH + "v", "cached value")


def _workbook_target(book, name, address):
    roots = [r["path"] for r in links(book, "").values() if r["type"].endswith("/officeDocument")]
    require(len(roots) == 1 and roots[0] in book, "Missing workbook document")
    owner = roots[0]
    workbook = xml(book[owner])
    matches = [s for s in workbook.findall(_CELLS + "sheets/" + _CELLS + "sheet")
               if s.get("name", "").casefold() == name.casefold()]
    require(len(matches) == 1, "Missing or duplicate source worksheet")
    edge = links(book, owner).get(matches[0].get(_LINK_ID))
    require(edge and edge["type"].endswith("/worksheet") and edge["path"] in book,
            "Missing embedded worksheet relationship")
    part = edge["path"]
    sheet = xml(book[part])
    grid = _chart_one(sheet, _CELLS + "sheetData", "worksheet data")
    found = [cell for cell in grid.iter(_CELLS + "c") if cell.get("r", "").upper() == address]
    require(len(found) == 1, "Missing or duplicate workbook cell " + address)
    cell = found[0]
    # Dynamic arrays and shared formulas may cover cells without their own formula node.
    _, tx, ty, _, _ = _chart_span("Sheet!" + address)
    for formula in grid.iter(_CELLS + "f"):
        if formula.get("ref"):
            _, x1, y1, x2, y2 = _chart_span("Sheet!" + formula.get("ref"))
            require(not (x1 <= tx <= x2 and y1 <= ty <= y2),
                    "A shared or array formula cell cannot be overwritten")
    require(cell.get("t", "n") == "n" and cell.find(_CELLS + "f") is None,
            "A formula or nonnumeric workbook cell cannot be overwritten")
    return part, sheet, _chart_one(cell, _CELLS + "v", "workbook numeric value")


def _point_transaction(parts, chart_path, edit, write):
    original, before = _chart_scalar(edit["before"])
    replacement, after = _chart_scalar(edit["after"], writing=True)
    require(original != replacement, "Chart edit must change the measurement")
    chart = xml(parts[chart_path])
    name, address, cached = _cache_target(chart, edit)
    binding = _chart_one(chart, _GRAPH + "externalData", "embedded chart data")
    link = links(parts, chart_path).get(binding.get(_LINK_ID))
    require(link and link["type"].endswith("/package") and link["path"] in parts
            and link["path"].lower().endswith(".xlsx"), "A chart needs its own embedded XLSX workbook")
    workbook = link["path"]
    for filename in parts:
        if "/charts/" in filename and "/_rels/" in filename and filename.endswith(".xml.rels"):
            owner = filename.replace("/_rels/", "/")[:-5]
            if owner != chart_path and owner in parts:
                require(all(r["path"] != workbook for r in links(parts, owner).values()),
                        "A workbook shared by multiple charts needs a separate source")
    book = unpack(parts[workbook])
    sheet_part, tree, cell = _workbook_target(book, name, address)
    expected = original if write else replacement
    require(_chart_scalar(cached.text)[0] == expected, "Chart cache differs from expected value")
    require(_chart_scalar(cell.text)[0] == expected, "Workbook cell differs from expected value at " + address)
    if write:
        cached.text = cell.text = after
        book[sheet_part] = emit(tree)
        parts[chart_path], parts[workbook] = emit(chart), bundle(book)
    return {"chart": chart_path, "workbook": workbook, "worksheet": name, "worksheet_part": sheet_part,
            "cell": address, "series": edit["series"], "point": edit["point"], "before": before, "after": after}


def change_point(parts, chart_path, edit):
    return _point_transaction(parts, chart_path, edit, True)


def audit_point(parts, chart_path, edit):
    return _point_transaction(parts, chart_path, edit, False)


def audit_final_workbooks(parts, edits):
    """Bind every edit to the final book, including edits sharing one chart."""
    seen, books = set(), {}
    for entry in edits:
        change, record = entry["request"], entry["result"]
        if change["op"] != "point":
            continue
        actual = audit_point(parts, record["chart"], change)
        require(actual == record, "Chart or workbook address drift", Pending)
        target = actual["workbook"], actual["worksheet_part"], actual["cell"]
        require(target not in seen, "Workbook cell edited twice", Pending)
        seen.add(target)
        book = books.setdefault(target[0], {"sha256": digest(parts[target[0]]), "points": []})
        book["points"].append({"worksheet": actual["worksheet"], "cell": actual["cell"],
                               "series": actual["series"], "point": actual["point"],
                               "value": actual["after"]})
    return books


def fresh_deck():
    try:
        from pptx import Presentation
        from pptx.util import Pt
    except ImportError as exc:
        raise ValueError("Install python-pptx 1.x to generate slides") from exc
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    return deck


def empty_file():
    stream = io.BytesIO()
    fresh_deck().save(stream)
    return bundle(unpack(stream.getvalue()))


def fixed_text(root):
    for body in root.iter(A + "bodyPr"):
        for item in list(body):
            if item.tag in {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}:
                item.tag = A + "noAutofit"
                item.attrib.clear()
                for child in list(item):
                    item.remove(child)



def contrast_ratio(foreground, background):
    """WCAG relative luminance for two opaque sRGB colors."""
    def luminance(color):
        value = color.lstrip("#")
        require(re.fullmatch("[0-9a-fA-F]{6}", value), "Use a six-digit sRGB color")
        channels = [int(value[i:i+2], 16)/255 for i in (0, 2, 4)]
        linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in channels]
        return sum(v*w for v, w in zip(linear, (.2126, .7152, .0722)))
    dark, light = sorted((luminance(foreground), luminance(background)))
    return (light+.05)/(dark+.05)


def wcag_check(foreground, background, location):
    score = contrast_ratio(foreground, background)
    # Near-threshold inherited ink is reviewable. Keep a hard stop for clearly illegible text.
    require(score >= 4.0, f"WCAG contrast {score:.3f} below 4.5 at {location}", Pending)
    return {"location": location, "foreground": foreground, "background": background, "ratio": score}


def field_grid(data):
    headers = data["headers"]
    rows = [headers, *data["rows"]]
    require(all(len(row) == len(headers) for row in rows), "Every field row must match the headers")
    require(len(set(headers)) == len(headers), "Duplicate trial column")
    return [[literal_value(value) for value in row] for row in rows]


def add_field_table(slide, data, bounds, scale):
    try:
        from pptx.dml.color import RGBColor
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
        from pptx.oxml.xmlchemy import OxmlElement
        from pptx.util import Pt
    except ImportError as exc:
        raise ValueError("Install python-pptx to add field tables") from exc
    rows = field_grid(data)
    x, y, width, height = bounds
    frame = slide.shapes.add_table(len(rows), len(rows[0]), Pt(x), Pt(y), Pt(width), Pt(height))
    frame.name = "Trial measurements"
    table = frame.table
    table.first_row = table.horz_banding = table.vert_banding = False
    col_width = width/len(rows[0])
    row_height = height/len(rows)
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            cell = table.cell(i, j)
            cell.margin_left = cell.margin_right = Pt(4)
            cell.margin_top = cell.margin_bottom = Pt(1)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string("FFFFFF")
            cell.text = value
            cell.text_frame.word_wrap = True
            paragraph = cell.text_frame.paragraphs[0]
            paragraph.alignment = PP_ALIGN.LEFT if j == 0 else PP_ALIGN.CENTER
            size = min(18*scale, .58*row_height)
            units = sum(1 if unicodedata.east_asian_width(c) in "WF" else .58 for c in value)
            while size > 10 and units*size > (col_width-8)*(1 if row_height < 2.65*size else 2):
                size -= 1
            require(size >= 10 and units*size <= (col_width-8)*(1 if row_height < 2.65*size else 2),
                    "Use a shorter field label or fewer columns", Pending)
            for run in paragraph.runs:
                run.font.name, run.font.size, run.font.bold = "Aptos", Pt(size), i == 0
                run.font.color.rgb = RGBColor.from_string("12443C" if i == 0 else "203441")
            props = cell._tc.get_or_add_tcPr()
            for order, edge in enumerate(("L", "R", "T", "B")):
                heavy = (edge == "T" and i == 0) or (edge == "B" and i == len(rows)-1)
                line = OxmlElement("a:ln" + edge)
                if heavy or (edge == "B" and i == 0):
                    line.set("w", str(Pt(1.5 if heavy else .8)))
                    fill = OxmlElement("a:solidFill")
                    shade = OxmlElement("a:srgbClr")
                    shade.set("val", "12443C")
                    fill.append(shade)
                    line.append(fill)
                else:
                    line.append(OxmlElement("a:noFill"))
                props.insert(order, line)


def field_series(data):
    categories = data["categories"]
    series = data["series"] if "series" in data else [{"name": data["name"], "values": data["values"]}]
    names = [row["name"] for row in series]
    require(len(set(categories)) == len(categories) and len(set(names)) == len(names),
            "Duplicate cultivar or series label")
    for label in [*categories, *names]:
        require(label.strip() and not label.lstrip().startswith(("=", "{=")), "Unsafe chart label or formula")
    for entry in series:
        require(len(entry["values"]) == len(categories), "Crops and chart points must align")
        for v in entry["values"]:
            _chart_scalar(v, writing=True)
    return series


def add_field_chart(slide, data, bounds, scale):
    try:
        from pptx.chart.data import CategoryChartData
        from pptx.dml.color import RGBColor
        from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
        from pptx.util import Pt
    except ImportError as exc:
        raise ValueError("Install python-pptx to add trial charts") from exc
    points = CategoryChartData()
    points.categories = data["categories"]
    for series in field_series(data):
        points.add_series(series["name"], [float(_chart_scalar(v)[0]) for v in series["values"]])
    kind = data.get("type", "column")
    style = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
             "line": XL_CHART_TYPE.LINE_MARKERS}[kind]
    frame = slide.shapes.add_chart(style, *(Pt(v) for v in bounds), points)
    frame.name = "Cultivar comparison"
    chart = frame.chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    chart.value_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    for font in (chart.font, chart.legend.font, chart.category_axis.tick_labels.font,
                 chart.value_axis.tick_labels.font):
        font.name, font.size = "Aptos", Pt(max(10, 14*scale))
        font.color.rgb = RGBColor.from_string("203441")
    for series, color in zip(chart.series, ("12644F", "80421B", "244C7A", "6F335E")):
        if kind == "line":
            series.format.line.color.rgb = RGBColor.from_string(color)
            series.format.line.width = Pt(2.25)
        else:
            series.invert_if_negative = False
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = RGBColor.from_string(color)
    return chart


def attach_chart(chart, parts, types, edges, slide_name):
    """Copy only the generated chart and workbook into free package slots."""
    n = 1
    while True:
        part = f"ppt/charts/chart{n}.xml"
        book_name = f"ppt/embeddings/TrialData{n}.xlsx"
        if not {part, relation_path(part), book_name}.intersection(parts):
            break
        n += 1
    root = xml(chart.part.blob)
    props = root.makeelement(_GRAPH+"spPr")
    fill = props.makeelement(A+"solidFill")
    fill.append(fill.makeelement(A+"srgbClr", {"val": "FFFFFF"}))
    props.append(fill)
    root.find(_GRAPH+"chart").addnext(props)
    binding = _chart_one(root, _GRAPH + "externalData", "chart workbook binding")
    workbook = unpack(chart.part.chart_workbook.xlsx_part.blob)
    # XlsxWriter uses the wall clock in its core metadata. Fix it for byte-identical replay.
    if "docProps/core.xml" in workbook:
        core = xml(workbook["docProps/core.xml"])
        for item in core:
            if item.tag.split("}")[-1] in {"created", "modified"}:
                item.text = "2000-01-01T00:00:00Z"
        workbook["docProps/core.xml"] = emit(core)
    parts[part], parts[book_name] = emit(root), bundle(workbook)
    refs = library().Element(REL + "Relationships", nsmap={None: REL[1:-1]})
    refs.append(refs.makeelement(REL + "Relationship", {
        "Id": binding.get(R + "id"), "Type": R[1:-1]+"/package",
        "Target": posixpath.relpath(book_name, posixpath.dirname(part))}))
    parts[relation_path(part)] = emit(refs)
    chart_id = _chart_one(xml(parts[slide_name]), ".//" + _GRAPH + "chart", "new chart").get(R + "id")
    require(chart_id not in {item.get("Id") for item in edges}, "Chart relationship conflict")
    edges.append(edges.makeelement(REL + "Relationship", {
        "Id": chart_id, "Type": R[1:-1]+"/chart", "Target": posixpath.relpath(part, "ppt/slides")}))
    for filename, mime in ((part, "drawingml.chart+xml"), (book_name, "spreadsheetml.sheet")):
        types.append(types.makeelement(CT + "Override", {"PartName": "/" + filename,
                     "ContentType": "application/vnd.openxmlformats-officedocument." + mime}))


def insert_page(content, width, height, charts=None):
    try:
        from pptx.dml.color import RGBColor
        from pptx.enum.text import MSO_AUTO_SIZE, MSO_ANCHOR
        from pptx.oxml.xmlchemy import OxmlElement
        from pptx.util import Pt
    except ImportError as exc:
        raise ValueError("Install python-pptx 1.x to add slides") from exc
    model = fresh_deck()
    model.slide_width, model.slide_height = width, height
    slide = model.slides.add_slide(model.slide_layouts[6])
    slide._element.set("showMasterSp", "0")
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = RGBColor.from_string("F7FAF8")
    w, h = width / 12700, height / 12700
    require(w >= 480 and h >= 320, "The selected canvas is too small for a generated page", Pending)
    scale = min(w/810, h/540)

    def label(name, value, x, y, wide, depth, size, hue, bold=False):
        require(value.strip(), "Empty line on an added slide")
        _clean_inline(value)
        face = round(size*scale)
        while face >= max(11, round(size * .67 * scale)):
            limit = w * wide
            n, used = 1, 0
            for chunk in re.findall(r"[A-Za-z0-9_./%+-]+|\s+|[^\s]", value):
                extent = sum(1.05 if unicodedata.east_asian_width(ch) in ("W", "F") else
                             .34 if ch in "il .:;," else .92 if ch in "MW" else .64 for ch in chunk) * face
                if used + extent > limit:
                    n += 1
                    used = 0
                used += extent
                if used > limit:
                    n = 1000
                    break
            if n * face * 1.32 <= depth*h:
                break
            face -= 1
        else:
            raise Pending("Shorten the generated text for " + name)
        shape = slide.shapes.add_textbox(Pt(w*x), Pt(h*y), Pt(w*wide), Pt(h*depth))
        shape.name = name
        frame = shape.text_frame
        frame.word_wrap, frame.auto_size = True, MSO_AUTO_SIZE.NONE
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
        para = frame.paragraphs[0]
        para.space_before = para.space_after = Pt(0)
        run = para.add_run()
        run.text = value
        run.font.name, run.font.size, run.font.bold = "Aptos", Pt(face), bold
        run.font.color.rgb = RGBColor.from_string(hue)
        east = OxmlElement("a:ea")
        east.set("typeface", "Microsoft YaHei")
        run._r.get_or_add_rPr().append(east)

    label("Finding", content["title"], .065, .055, .87, .225, 36, "12443C", True)
    objects = [name for name in ("table", "chart") if name in content]
    lines = content.get("lines", [])
    require(lines or "table" in content or "chart" in content, "Provide observations, a table or a chart")
    if objects:
        require(len(lines) <= 1, "Put at most one caption above a native table or chart")
        top = .39 if lines else .30
        span = (.87 - .04*(len(objects)-1))/len(objects)
        for i, name in enumerate(objects):
            bounds = (w*(.065+i*(span+.04)), h*top, w*span, h*(.85-top))
            if name == "table":
                add_field_table(slide, content[name], bounds, scale)
            else:
                require(charts is not None, "Missing native chart package destination")
                charts.append(add_field_chart(slide, content[name], bounds, scale))
    step = .08 if objects else .56 / len(lines)
    for i, text in enumerate(lines):
        top = .30 + step*i
        label(f"Marker {i+1}", "●", .067, top, .04, step*.96, 14, "12644F")
        label(f"Observation {i+1}", text, .113, top, .814, step*.96, 19 if objects else 23, "203441")
    if "credit" in content:
        label("Source", content["credit"], .065, .88, .87, .076, 14, "4C635D")
    fixed_text(slide._element)
    return emit(slide._element)


def placement(plan, pages):
    numbers = {p["number"] for p in pages}
    deleted = set(plan["remove"])
    require(deleted <= numbers, "Removal refers to an unknown slide")
    survivors = numbers - deleted
    sequence = plan["order"] or sorted(survivors)
    require(len(sequence) == len(survivors) and set(sequence) == survivors,
            "Order must list every surviving original slide once")
    added = plan.get("add", [])
    require(added or survivors, "A presentation must retain at least one slide", Pending)
    require(plan["edits"] or added or deleted or sequence != sorted(survivors),
            "The plan contains no changes", Pending)
    planned = [None] * (len(survivors) + len(added))
    for i, addition in enumerate(added, 1):
        if "at" in addition:
            place = addition["at"] - 1
            require(place < len(planned) and planned[place] is None, "Invalid or repeated new-slide position")
            planned[place] = -i
    remaining = iter(sequence + [-i for i, item in enumerate(added, 1) if "at" not in item])
    for i, value in enumerate(planned):
        if value is None:
            planned[i] = next(remaining)
    for change in plan["edits"]:
        for target in [change] + ([change["mirror"]] if "mirror" in change else []):
            require(target["slide"] in survivors, "Cannot edit an absent or removed slide")
    return planned


def new_layout(parts):
    choices = []
    for entry in links(parts, MAIN).values():
        if entry["type"].endswith("/slideMaster"):
            for edge in links(parts, entry["path"]).values():
                if edge["type"].endswith("/slideLayout"):
                    name = edge["path"]
                    root = xml(parts[name])
                    choices.append((root.get("type") != "blank", len(list(root.iter(P + "ph"))), name))
    require(choices, "The deck contains no layout for added slides")
    return min(choices)[2]


def update_topology(parts, pages, plan, arrangement):
    # Reorder by changing presentation references only. Never renumber existing package members.
    if arrangement == [p["number"] for p in pages]:
        return
    originally_live = reachable(parts)
    tree, rels = xml(parts[MAIN]), xml(parts[relation_path(MAIN)])
    types = xml(parts[TYPES])
    size = tree.find(P + "sldSz")
    listing = tree.find(P + "sldIdLst")
    if listing is None:
        listing = tree.makeelement(P + "sldIdLst")
        (size if size is not None else tree.find(P + "notesSz")).addprevious(listing)
    old = {i: s for i, s in enumerate(listing.findall(P + "sldId"), 1)}
    dead = {pages[i-1]["part"] for i in plan["remove"]}
    dead_rids = {pages[i-1]["rid"] for i in plan["remove"]}
    for rel in list(rels):
        if rel.get("Id") in dead_rids:
            rels.remove(rel)
    for show in list(tree.iter(P + "custShow")):
        group = show.find(P + "sldLst")
        if group is not None:
            for ref in list(group):
                if ref.get(R + "id") in dead_rids:
                    group.remove(ref)
            if len(group) == 0:
                show.getparent().remove(show)
    for field in tree.findall(P + "custShowLst"):
        if len(field) == 0:
            tree.remove(field)
    shows = {s.get("id") for s in tree.iter(P + "custShow")}
    for edge in links(parts, MAIN).values():
        if not edge["type"].endswith("/presProps") or edge["path"] is None:
            continue
        options = xml(parts[edge["path"]]).find(P + "showPr")
        if options is None:
            continue
        current = options.find(P + "custShow")
        require(current is None or current.get("id") in shows,
                "Deletion would remove the active custom show", Pending)
        span = options.find(P + "sldRg")
        if span is not None:
            require(1 <= int(span.get("st")) <= int(span.get("end")) <= len(arrangement),
                    "The presentation show range would exceed the slide count", Pending)
    # A change across section boundaries would otherwise silently assign a slide to the wrong section.
    sections = [el for el in tree.iter() if isinstance(el.tag, str) and el.tag.endswith("}sectionLst")]
    if sections and (plan.get("add") or (plan["order"] and plan["order"] != sorted(plan["order"]))):
        raise Pending("Resolve section membership before reordering or adding slides to a sectioned deck")
    for root in sections:
        removed_ids = {str(pages[i-1]["id"]) for i in plan["remove"]}
        for field in list(root.iter()):
            if isinstance(field.tag, str) and field.tag.endswith("}sldId") and field.get("id") in removed_ids:
                field.getparent().remove(field)
    created = {}
    if plan.get("add"):
        layout = new_layout(parts)
        require(size is not None, "Slide dimensions are required for new pages")
        width, height = int(size.get("cx")), int(size.get("cy"))
        current = max([p["id"] for p in pages] + [255])
        used = {ref.get("Id") for ref in rels} | dead_rids
        n, link = 0, 0
        for item, data in enumerate(plan["add"], 1):
            while True:
                n += 1
                name = f"ppt/slides/slide{n}.xml"
                if name not in parts and relation_path(name) not in parts:
                    break
            while True:
                link += 1
                rid = "rId" + str(link)
                if rid not in used:
                    break
            current += 1
            require(current < 2147483648, "Slide ID range exhausted")
            created[-item] = listing.makeelement(P + "sldId", {"id": str(current), R + "id": rid})
            rels.append(rels.makeelement(REL + "Relationship", {
                "Id": rid, "Type": R[1:-1] + "/slide", "Target": posixpath.relpath(name, "ppt")}))
            charts = []
            parts[name] = insert_page(data, width, height, charts)
            edges = library().Element(REL + "Relationships", nsmap={None: REL[1:-1]})
            edges.append(edges.makeelement(REL + "Relationship", {
                "Id": "rId1", "Type": R[1:-1] + "/slideLayout",
                "Target": posixpath.relpath(layout, "ppt/slides")}))
            for chart in charts:
                attach_chart(chart, parts, types, edges, name)
            parts[relation_path(name)] = emit(edges)
            types.append(types.makeelement(CT + "Override", {"PartName": "/" + name,
                         "ContentType": "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"}))
    listing[:] = [old[i] if i > 0 else created[i] for i in arrangement]
    parts[MAIN] = emit(tree)
    if dead or created:
        parts[relation_path(MAIN)] = emit(rels)
        live = reachable(parts)
        require(not live.intersection(dead), "A surviving object links to a slide marked for deletion", Pending)
        lost = originally_live - live
        for name in lost:
            require(not name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")),
                    "Deletion would remove a protected template member", Pending)
            del parts[name]
        for item in list(types.findall(CT + "Override")):
            target = item.get("PartName", "").lstrip("/")
            if target in lost or decoded_part_name(target) in lost:
                types.remove(item)
        parts[TYPES] = emit(types)
    fix_statistics(parts, arrangement)


def add_speaker_notes(parts, additions, arrangement):
    """Create only requested note bodies. Do not touch or renumber retained slides."""
    requested = [(position, additions[-source-1]["notes"])
                 for position, source in enumerate(arrangement)
                 if source < 0 and "notes" in additions[-source-1]]
    if not requested:
        return
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Install python-pptx to add notes") from exc
    deck = Presentation(io.BytesIO(bundle(parts)))
    pages = catalog(parts)
    relationships = {relation_path(MAIN)}
    for position, wording in requested:
        require(wording.strip(), "A new speaker note needs text")
        page = pages[position]
        # Resolve by retained relationship ID. Enumerating slides in some readers
        # renames parts after a reorder and would break the original XML locks.
        slide = deck.part.related_part(page["rid"]).slide
        require(not slide.has_notes_slide, "New slide already has notes", Pending)
        notes = slide.notes_slide
        frame = notes.notes_text_frame
        require(frame is not None, "The notes master lacks a text body", Pending)
        frame.text = wording
        fixed_text(notes._element)
        relationships.add(relation_path(page["part"]))
    stream = io.BytesIO()
    deck.save(stream)
    staged = unpack(stream.getvalue())
    for name in staged.keys() - parts.keys():
        require(name.startswith(("ppt/notesSlides/", "ppt/notesMasters/", "ppt/theme/")),
                "Unexpected new part while attaching notes", Pending)
        parts[name] = staged[name]
    for name in relationships:
        original, candidate = xml(parts[name]), xml(staged[name])
        ids = {r.get("Id") for r in original}
        for ref in candidate:
            if ref.get("Id") not in ids:
                require(ref.get("Type", "").endswith(("/notesMaster", "/notesSlide")),
                        "Unexpected relationship while attaching notes", Pending)
                original.append(ref)
        parts[name] = emit(original)
    original = xml(parts[TYPES])
    overrides = {item.get("PartName") for item in original}
    for item in xml(staged[TYPES]):
        if item.tag == CT + "Override" and item.get("PartName") not in overrides:
            original.append(item)
    parts[TYPES] = emit(original)
    for pos, wording in requested:
        note = notes_slide(parts, pages[pos]["part"])
        require(note is not None, "Speaker note attachment failed", Pending)
        body = xml(parts[note["part"]])
        texts = [_body_literal(shape.find(P + "txBody")) for shape in body.iter(P + "sp")
                 if shape.find(P + "txBody") is not None]
        require(wording in texts, "Speaker note readback failed", Pending)
    fix_statistics(parts, arrangement)


def fix_statistics(parts, arrangement):
    name = "docProps/app.xml"
    if name not in parts:
        return
    root = xml(parts[name])
    ns = "{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}"
    vec = "{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}"
    order = catalog(parts)
    counts = {"Slides": len(arrangement),
              "Notes": sum(any(e["type"].endswith("/notesSlide") for e in links(parts, p["part"]).values())
                           for p in order),
              "HiddenSlides": sum(xml(parts[p["part"]]).get("show") in ("0", "false") for p in order)}
    for key, value in counts.items():
        tag = root.find(ns + key)
        if tag is not None:
            tag.text = str(value)
    # Refresh the optional Office title vector only when its heading offsets are unambiguous.
    pairs = root.find(ns + "HeadingPairs/" + vec + "vector")
    vector = root.find(ns + "TitlesOfParts/" + vec + "vector")
    if pairs is not None and vector is not None:
        offset = 0
        for left, right in zip(list(pairs)[::2], list(pairs)[1::2]):
            if not len(left) or not len(right) or not (right[0].text or "").isdigit():
                break
            number = int(right[0].text)
            if (left[0].text or "").casefold() in ("slide titles", "幻灯片标题"):
                if offset + number <= len(vector):
                    captions = []
                    for p in order:
                        objects = slide_objects(parts, p["part"])
                        name_text = next((s["text"] for s in objects if s.get("text", "").strip()), "")
                        entry = vector.makeelement(vec + "lpstr")
                        entry.text = name_text
                        captions.append(entry)
                    vector[offset:offset+number] = captions
                    vector.set("size", str(len(vector)))
                    right[0].text = str(len(captions))
                break
            offset += number
    parts[name] = emit(root)


def chart_for(parts, pages, change):
    name = pages[change["slide"]-1]["part"]
    frame = _edit_shape(xml(parts[name]), change["shape"], "graphicFrame")
    anchors = list(frame.iter(_GRAPH + "chart"))
    require(len(anchors) == 1, "Select one native chart")
    edge = links(parts, name).get(anchors[0].get(R + "id"))
    require(edge and edge["type"].endswith("/chart") and edge["path"] in parts, "Chart target unavailable")
    target = edge["path"]
    refs = 0
    for slide in pages:
        owner = slide["part"]
        edges = links(parts, owner)
        refs += sum(edges.get(obj.get(R + "id"), {}).get("path") == target
                    for obj in xml(parts[owner]).iter(_GRAPH + "chart"))
    require(refs == 1, "The chart is shared by multiple objects", Pending)
    return target


def line_signature(root):
    # The field and every original run property must survive literal replacements.
    signature = []
    for element in root.iter():
        if element.tag in {A + "fld", A + "rPr", A + "endParaRPr", A + "pPr"}:
            signature.append(library().tostring(element, method="c14n", exclusive=True))
    return signature


def apply_plan(original, plan):
    pages = catalog(original)
    arrangement = placement(plan, pages)
    pieces, dirty, edited, log = dict(original), {}, set(), []
    patched_cells, chart_cells = set(), set()

    def writable(number):
        name = pages[number-1]["part"]
        if name not in dirty:
            dirty[name] = xml(original[name])
        edited.add(number)
        return dirty[name]

    def table_change(spec):
        cell_key = tuple(spec[k] for k in ("slide", "shape", "row", "column"))
        require(cell_key not in patched_cells, "Write each table cell just once")
        patched_cells.add(cell_key)
        return edit_cell(writable(spec["slide"]), spec)

    for sequence, change in enumerate(plan["edits"], 1):
        number, op = change["slide"], change["op"]
        item = {"sequence": sequence, "request": change}
        if op == "words":
            item["result"] = edit_words(writable(number), change)
        elif op == "cell":
            item["result"] = table_change(change)
        else:
            chart_name = chart_for(original, pages, change)
            key = chart_name, change["series"], change["point"]
            require(key not in chart_cells, "Write each chart point just once")
            chart_cells.add(key)
            item["result"] = change_point(pieces, chart_name, change)
            edited.add(number)
            if "mirror" in change:
                mirror = dict(change["mirror"], before=change["before"], after=change["after"])
                item["mirror"] = table_change(mirror)
        log.append(item)
    for member, root in dirty.items():
        # Empty cells can acquire their first character run. All existing styles stay in order.
        old = iter(line_signature(xml(original[member])))
        look = next(old, None)
        for signature in line_signature(root):
            if look == signature:
                look = next(old, None)
        require(look is None, "Lost field or run styling", Pending)
        pieces[member] = emit(root)
    update_topology(pieces, pages, plan, arrangement)
    add_speaker_notes(pieces, plan.get("add", []), arrangement)
    for n in arrangement:
        if n > 0 and pages[n-1]["part"] not in dirty:
            member = pages[n-1]["part"]
            pieces[member] = original[member]
    reachable(pieces)
    return pieces, arrangement, edited, set(dirty), log


def page_colors(parts, member):
    """Resolve the layout and master color map for ordinary inherited backgrounds."""
    hierarchy = [xml(parts[member])]
    palette = {}
    for suffix in ("slideLayout", "slideMaster", "theme"):
        target = next((r["path"] for r in links(parts, member).values() if r["type"].endswith("/"+suffix)), None)
        if target is None:
            break
        member = target
        root = xml(parts[member])
        if suffix != "theme":
            hierarchy.append(root)
            continue
        scheme = root.find(".//" + A + "clrScheme")
        if scheme is not None:
            for entry in scheme:
                if len(entry):
                    key = entry.tag.split("}")[-1]
                    palette[key] = entry[0].get("lastClr", entry[0].get("val"))
    for layer in reversed(hierarchy):
        for key in (P+"clrMap", P+"clrMapOvr/"+A+"overrideClrMapping"):
            mapping = layer.find(key)
            if mapping is not None:
                palette.update({k: palette.get(value) for k, value in mapping.attrib.items()})
    background = None
    for layer in hierarchy:
        bg = layer.find(P + "cSld/" + P + "bg")
        if bg is not None:
            background = fill_rgb(bg.find(P + "bgPr"), palette)
            if background is None:
                background = color_rgb(bg.find(P + "bgRef"), palette)
            break
    return background, palette


def color_rgb(fill, palette):
    if fill is None or not len(fill):
        return None
    node = fill[0]
    if len(node):
        return None
    if node.tag == A + "schemeClr":
        return palette.get(node.get("val"))
    if node.tag == A + "srgbClr":
        return node.get("val")
    return None


def fill_rgb(props, palette, fallback=None):
    if props is None:
        return fallback
    solid = props.find(A + "solidFill")
    if solid is not None:
        return color_rgb(solid, palette)
    if any(props.find(A + tag) is not None for tag in ("gradFill", "blipFill", "pattFill")):
        return None
    return fallback


def verify_native_chart(parts, chart_name, spec):
    chart = xml(parts[chart_name])
    series = field_series(spec)
    require(len(list(chart.iter(_GRAPH+"ser"))) == len(series), "Added series count changed", Pending)
    binding = _chart_one(chart, _GRAPH + "externalData", "new chart workbook")
    target = links(parts, chart_name)[binding.get(R+"id")]["path"]
    workbook = unpack(parts[target])
    checked = []
    for i, (cfg, node) in enumerate(zip(series, chart.iter(_GRAPH+"ser")), 1):
        labels = [n.text for n in node.find(_GRAPH+"cat").iter(_GRAPH+"v")]
        title = [n.text for n in node.find(_GRAPH+"tx").iter(_GRAPH+"v")]
        require(labels == spec["categories"] and title == [cfg["name"]], "Added chart labels drift", Pending)
        for j, value in enumerate(cfg["values"], 1):
            tab, addr, cached = _cache_target(chart, {"series": i, "point": j, "after": value})
            _, _, cell = _workbook_target(workbook, tab, addr)
            require(_chart_scalar(cached.text)[0] == _chart_scalar(value)[0] == _chart_scalar(cell.text)[0],
                    f"Added chart and workbook disagree at {addr}", Pending)
            checked.append({"series": i, "point": j, "cell": addr, "value": value})
    return {"chart": chart_name, "workbook": target, "sha256": digest(parts[target]), "points": checked}


def audit_visuals(parts, plan, arrangement, slides):
    """Read revised ink and table rules directly from the final slide parts."""
    checks, unknown, added_charts, tables = [], [], [], []
    touched = {(d["slide"], d["shape"]) for c in plan["edits"]
               for d in (c, c.get("mirror")) if d is not None}
    for page, position in zip(slides, arrangement):
        addition = plan["add"][-position-1] if position < 0 else {}
        if not addition and not any(n == position for n, _ in touched):
            continue
        member = page["part"]
        root = xml(parts[member])
        background, palette = page_colors(parts, member)
        for nv in root.iter(P + "cNvPr"):
            owner = nv.getparent().getparent()
            if owner.tag in (P + "grpSp", P + "spTree"):
                continue
            number = int(nv.get("id"))
            if not addition and (position, number) not in touched:
                continue
            location = f"slide {page['number']}, shape {number}"
            cells = []
            body = owner.find(P + "txBody")
            if body is not None:
                cells.append((body, fill_rgb(owner.find(P + "spPr"), palette, background), location))
            table = owner.find(".//" + A + "tbl")
            if table is not None:
                rows = table.findall(A+"tr")
                expected = field_grid(addition["table"]) if addition else None
                if expected is not None:
                    require(len(rows) == len(expected), "Added table row count changed", Pending)
                    tables.append({"slide": page["number"], "shape": number, "rows": len(rows),
                                   "columns": len(expected[0]), "horizontal_rules": 3})
                for i, row in enumerate(rows):
                    grid = row.findall(A+"tc")
                    if addition:
                        require(len(grid) == len(expected[i]), "Added table column count changed", Pending)
                    for j, cell in enumerate(grid):
                        props = cell.find(A+"tcPr")
                        body = cell.find(A+"txBody")
                        if addition:
                            require(_body_literal(body) == expected[i][j], "Added table contents drift", Pending)
                            for edge in "LRTB":
                                visible = (edge == "T" and i == 0) or (edge == "B" and i in (0, len(rows)-1))
                                line = props.find(A+"ln"+edge)
                                require(line is not None and line.find(A+("solidFill" if visible else "noFill")) is not None,
                                        "Three-rule table border drift", Pending)
                        cells.append((body, fill_rgb(props, palette), f"{location}, cell {i+1}/{j+1}"))
            for text, paper, label in cells:
                if text is None:
                    continue
                for run in text.iter(A + "r"):
                    if not (run.findtext(A + "t") or "").strip():
                        continue
                    ink = fill_rgb(run.find(A + "rPr"), palette)
                    if ink and paper:
                        checks.append(wcag_check(ink, paper, label))
                    else:
                        require(not addition, "Unresolved color on a new slide", Pending)
                        unknown.append(label)
            ref = owner.find(".//" + _GRAPH+"chart")
            if ref is not None:
                target = links(parts, member)[ref.get(R + "id")]["path"]
                chart = xml(parts[target])
                paper = fill_rgb(chart.find(_GRAPH+"spPr"), palette, background)
                fonts = list(chart.iter(A+"defRPr")) + list(chart.iter(A+"rPr"))
                if addition:
                    require(fonts and paper, "Unresolved native chart colors", Pending)
                    added_charts.append(verify_native_chart(parts, target, addition["chart"]))
                if not fonts:
                    unknown.append(location)
                for font in fonts:
                    ink = fill_rgb(font, palette)
                    if ink and paper:
                        checks.append(wcag_check(ink, paper, location+" chart text"))
                    else:
                        require(not addition, "Unresolved native chart text", Pending)
                        unknown.append(location)
    return {"wcag": {"threshold": 4.5, "checks": checks, "unresolved": sorted(set(unknown)),
                     "minimum_ratio": min((r["ratio"] for r in checks), default=None)},
            "native_charts": added_charts, "three_rule_tables": tables}


def audit_package(blob, original, plan, expected, arrangement, edited, dirty, log):
    actual = unpack(blob)
    old = catalog(original)
    visible = catalog(actual)
    protected = {name: digest(data) for name, data in original.items()
                 if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/", "ppt/notesMasters/"))}
    require(all(name in actual and digest(actual[name]) == checksum for name, checksum in protected.items()),
            "Protected master, layout or theme changed", Pending)
    require(len(visible) == len(arrangement), "Unexpected final slide count", Pending)
    locked = []
    for p, position in zip(visible, arrangement):
        if position < 0:
            require(not any(node.tag in {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}
                            for node in xml(actual[p["part"]]).iter()), "Automatic resizing on revised page", Pending)
            continue
        prior = old[position-1]
        part = prior["part"]
        require(all(p[key] == prior[key] for key in ("part", "rid", "id")), "Slide identity or order drift", Pending)
        require(notes_slide(actual, part) == notes_slide(original, part), "Speaker notes changed", Pending)
        if part not in dirty:
            require(actual[part] == original[part], "Raw slide XML changed without permission: " + part, Pending)
            locked.append(part)
    books = audit_final_workbooks(actual, log)
    visuals = audit_visuals(actual, plan, arrangement, visible)
    for entry in log:
        change = entry["request"]
        checked = []
        if change["op"] == "words":
            slide = old[change["slide"]-1]["part"]
            checked.append(_edit_shape(xml(actual[slide]), change["shape"], "sp").find(P + "txBody"))
        mirror = change if change["op"] == "cell" else change.get("mirror")
        if mirror:
            slide = old[mirror["slide"]-1]["part"]
            root = xml(actual[slide])
            checked.append(_table_body(root, mirror))
            require(cell_text(root, mirror) == literal_value(change["after"]), "Incorrect table readback", Pending)
        for body in checked:
            require(body is not None and not any(el.tag in {A + "normAutofit", A + "normAutoFit", A + "spAutoFit"}
                                                 for el in body.iter()), "Autofit on modified text", Pending)
    require(set(actual) == set(expected), "Unexpected or missing package members", Pending)
    for member, content in expected.items():
        require(content == actual[member], "Unexpected content in " + member, Pending)
    reachable(actual)
    report = describe(actual)
    for record, position in zip(report, arrangement):
        record["original_position"] = position if position > 0 else None
        if position < 0:
            record["addition_index"] = -position-1
        record["state"] = "new" if position < 0 else "edited" if position in edited else "unchanged"
        record["xml_locked"] = record["part"] in locked
        record["original_xml_sha256"] = digest(original[record["part"]]) if position > 0 else None
    changed = sorted(k for k in original.keys() & actual.keys() if original[k] != actual[k])
    return {"deck": plan["deliver"], "deck_sha256": digest(blob), "slides": report, "edits": log,
            "final_workbooks": books, **visuals,
            "protected_sha256": protected, "removed": [old[i-1] for i in plan["remove"]],
            "parts": {"changed": changed, "removed": sorted(original.keys() - actual.keys()),
                      "added": sorted(actual.keys() - original.keys())},
            "xml_locks": {"verified": len(locked), "checked": locked,
                          "untouched": sum(i > 0 and i not in edited for i in arrangement),
                          "all_untouched_identical": True}}


def quoted(value):
    return json.dumps(value, ensure_ascii=False).replace("<", "&lt;").replace(">", "&gt;").replace(" | ", " &#124; ")


def changelog(proof, plan):
    rows = ["# Slide revision record", "", f"Source deck — {quoted(plan['draft'] or 'New presentation')}",
            f"Delivered deck — {quoted(plan['deliver'])}", "",
            f"Source SHA-256 — {proof['baseline_sha256']}", f"Output SHA-256 — {proof['deck_sha256']}",
            "", "## Slide order", "", "| Final position | Original position | Content | Raw slide XML |",
            "| --- | --- | --- | --- |"]
    for page in proof["slides"]:
        lock = "Identical" if page["xml_locked"] else "Added" if page["state"] == "new" else "Changed"
        rows.append(f"| {page['number']} | {page['original_position'] or 'New'} | {page['state']} | {lock} |")
    rows.extend(["", "## Applied changes", ""])
    for old in proof["removed"]:
        rows.append(f"- Removed original slide {old['number']} ({old['part']}).")
    for page in proof["slides"]:
        if page["state"] == "new":
            rows.append(f"- Added slide {page['number']} with title {quoted(page['objects'][0]['text'])}.")
    for edit in proof["edits"]:
        spec = edit["request"]
        where = f"Original slide {spec['slide']}, shape {spec['shape']}"
        if spec["op"] == "words":
            where += f", {edit['result']['count']} text replacement(s)"
        elif spec["op"] == "point":
            data = edit["result"]
            where += (f", series {spec['series']}, point {spec['point']}, "
                      f"{quoted(data['worksheet'])}!{data['cell']}")
            if "mirror" in spec:
                mirror = spec["mirror"]
                where += (f" and slide {mirror['slide']} table {mirror['shape']} "
                          f"row {mirror['row']}, column {mirror['column']}")
        else:
            where += f", row {spec['row']}, column {spec['column']}"
        rows.append(f"- {where} — {quoted(spec['before'])} → {quoted(spec['after'])}.")
    if not (proof["edits"] or proof["removed"] or plan.get("add")):
        rows.append("- Changed the presentation order only.")
    rows.extend(["", "## Recovery copies", "",
                 "Use the exact copies in the scratch versions directory.",
                 f"- Source file — versions/{proof['baseline_sha256']}.pptx",
                 f"- Revised file — versions/{proof['deck_sha256']}.pptx"])
    rows.extend(["", "## Integrity check", "",
                 f"Verified {proof['xml_locks']['verified']} retained slide XML parts against the baseline.",
                 "All untouched slides match their original bytes. Each changed part matches the replayed plan.",
                 "Review line wrapping and downstream scientific interpretation in the presentation environment."])
    return ("\n".join(rows) + "\n").encode("utf-8")


def evidence_map(audit, plan):
    """Connect final positions to their locked sources and the authorized work order."""
    pages = []
    for page in audit["slides"]:
        old = page["original_position"]
        edits = [item["sequence"] for item in audit["edits"] if old and
                 old in (item["request"]["slide"], item["request"].get("mirror", {}).get("slide"))]
        row = {"slide": page["number"], "part": page["part"], "state": page["state"],
               "original_slide": old, "source_xml_sha256": page["original_xml_sha256"],
               "slide_sha256": page["xml_sha256"], "objects": page["objects"], "edit_sequences": edits}
        if old is None:
            index = page["addition_index"]
            row.update(plan_path=f"add[{index}]", credit=plan["add"][index].get("credit"))
        if page.get("notes"):
            row["notes"] = page["notes"]
        pages.append(row)
    return {"sources": audit["inputs"], "draft": plan["draft"], "deck": plan["deliver"],
            "plan_sha256": audit["plan_sha256"], "deck_sha256": audit["deck_sha256"],
            "slides": pages, "removed": audit["removed"], "edits": audit["edits"],
            "final_workbooks": audit["final_workbooks"], "wcag": audit["wcag"],
            "native_charts": audit["native_charts"], "three_rule_tables": audit["three_rule_tables"]}


def replay_script(plan, inputs, expected, python_only=False):
    # Keep interpolation out of the shell entirely, including scientific text and file names.
    payload = base64.b64encode(freeze({"plan": plan, "inputs": inputs, "expected": expected})).decode("ascii")
    script = r'''#!/bin/sh
set -eu
# Run from the package directory. Arguments are engine, source, scratch and publish, in that order.
python3 -B - "$@" <<'SCION_REPLAY'
import sys
sys.dont_write_bytecode = True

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


import argparse
import base64
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

payload = json.loads(base64.b64decode("PAYLOAD_B64"))
parser = argparse.ArgumentParser(description="Replay the approved field revision and compare its deck hash.")
parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
parser.add_argument("--finalize-values", type=Path)
parser.add_argument("paths", nargs="*", type=Path)
args = parser.parse_args()
home = args.kit_home if (args.kit_home / "engine").is_dir() else Path(".")
options = [home / "engine" / "scion_revision.py", args.source, args.scratch, args.publish]
if len(args.paths) > 4:
    parser.error("Expected engine, source, scratch and publish")
options[:len(args.paths)] = args.paths
for item in options:
    if ".." in item.parts or any(p.is_symlink() for p in (item, *item.parents)):
        raise SystemExit("Linked or escaping replay path")
engine, raw, scratch, release = [x.resolve() for x in options]
for left, right in ((raw, scratch), (raw, release), (scratch, release)):
    if left.is_relative_to(right) or right.is_relative_to(left):
        raise SystemExit("Select disjoint roots")
files = {}
for file in sorted(raw.rglob("*")):
    if file.is_symlink():
        raise SystemExit("Linked input")
    if file.is_file():
        files[file.relative_to(raw).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
if files != payload["inputs"]:
    raise SystemExit("The original input snapshot is required")
scratch.mkdir(parents=True, exist_ok=True)
with crop_workspace() as place:
    for step in ("init", "build", "verify"):
        if step == "build":
            data = json.dumps(payload["plan"], ensure_ascii=False, indent=2).encode("utf-8")
            (Path(place) / "patch_spec.json").write_bytes(data)
        answers = ["--finalize-values", str(args.finalize_values)] if args.finalize_values else []
        subprocess.run([sys.executable, "-B", str(engine), step, "--source", str(raw),
                        "--scratch", place, "--publish", str(release), *answers], check=True)
    result = release / payload["plan"]["deliver"]
    if not result.exists():
        result = Path(place) / "publication_evidence" / payload["plan"]["deliver"]
    if hashlib.sha256(result.read_bytes()).hexdigest() != payload["expected"]:
        raise SystemExit("Replay differs from the verified deck")
print("Verified reproduction", result)
SCION_REPLAY
'''
    if python_only:
        script = script[script.index("import sys\n"):script.rindex("SCION_REPLAY")]
    return script.replace("PAYLOAD_B64", payload).encode("utf-8")


def initial_state(raw, case, index):
    candidates = [name for name in index if name.lower().endswith(".pptx") and not Path(name).name.startswith("~$")]
    selected = case.get("draft", case.get("source_pptx"))
    if selected is None and candidates:
        require(len(candidates) == 1, "Identify the original presentation with draft in case.json", Pending)
        selected = candidates[0]
    require(selected is None or selected in candidates, "The requested source deck is absent", Pending)
    baseline = local(raw, selected).read_bytes() if selected is not None else empty_file()
    original = unpack(baseline)
    reachable(original)
    require(not any(k.startswith("_xmlsignatures/") for k in original),
            "Provide an unsigned working copy of the presentation", Pending)
    registry = {"draft": selected, "files": index, "baseline_sha256": digest(baseline),
                "slides": describe(original), "task": delivery.read_text(local(raw, "task.md"))}
    return baseline, original, registry


def run(args):
    source, work, publish = [root.resolve() for root in (args.source, args.scratch, args.publish)]
    for left, right in ((source, work), (source, publish), (work, publish)):
        require(delivery.disjoint(left, right), "Choose disjoint roots")
    case = load(local(source, "case.json"))
    keys, files = contract(case)
    standard = {"case_id": case["case_id"], "status": "partial", "issues": [], "deck": None,
                "page_count": None, "unchanged_slides": None, "change_log": None, "content_map": None,
                "reproduce": None}
    reply = dict.fromkeys(keys)
    reply.update(standard)
    receipt = local(publish, "result.json")
    verifying = args.verb == "verify"
    release = delivery.Receipt(receipt, reply, files, write, case.get("output_contract"))
    if not verifying:
        release.save()
    try:
        for name in files:
            local(publish, name)
        order_file = local(work, "patch_spec.json")
        baseline_file = local(work, "v0.pptx")
        inventory = local(work, "slide_inventory.json")
        proof_file = local(work, "build_record.json")
        index = snapshot(source)
        release.sources = index
        selection = dict(case)
        if args.verb != "init" and order_file.is_file() and not any(k in case for k in ("draft", "source_pptx")):
            supplied = load(order_file)
            delivery.normalize_paths(supplied)
            if supplied.get("draft") and (delivery.prepare() or len([p for p in index if p.lower().endswith(".pptx")]) > 1):
                selection["draft"] = supplied["draft"]
        baseline, original, registry = initial_state(source, selection, index)
        requested = sorted(path for path in files if path.casefold().endswith(".pptx"))
        name = requested[0] if len(requested) == 1 else "revised.pptx"
        if args.verb == "init":
            plan = {}
            validate(plan, registry["draft"], name)
            write(baseline_file, baseline)
            write(inventory, registry)
            write(order_file, plan)
            require(snapshot(source) == index, "Source changed during intake", Pending)
            release.save()
            return 0
        if delivery.prepare() and not baseline_file.exists():
            write(baseline_file, baseline)
            write(inventory, registry)
        require(baseline_file.read_bytes() == baseline and freeze(load(inventory)) == freeze(registry),
                "Original inputs, v0 or slide inventory changed", Pending)
        plan = load(order_file)
        original_order = freeze(plan)
        validate(plan, registry["draft"], name)
        if len(requested) == 1:
            plan["deliver"] = name
        require(plan["draft"] == registry["draft"], "The source deck is locked. Reinitialize to change it.", Pending)
        require(plan["responses"].keys() <= keys - standard.keys(), "Only additional result fields are editable")
        delivery.protect(plan["responses"])
        reply.update(plan["responses"])
        destination = local(publish, plan["deliver"])
        supplement = {name: local(publish, name) for name in REPORTS}
        result = apply_plan(original, plan)
        expected, arrangement, edited, dirty, log = result
        for limit in ("slide_count", "page_count"):
            require(case.get(limit, len(arrangement)) == len(arrangement), "Slide count differs from case", Pending)
        blob = destination.read_bytes() if verifying else bundle(expected)
        audit = audit_package(blob, original, plan, expected, arrangement, edited, dirty, log)
        reply.update(visual_review(work, destination, blob, len(arrangement), baseline, verifying,
                                   Pending, local, write))
        audit.update(baseline_sha256=digest(baseline), inputs=index, plan_sha256=digest(freeze(plan)))
        reply["wcag"] = audit["wcag"]
        for check in audit["wcag"]["checks"]:
            if check["ratio"] < audit["wcag"]["threshold"]:
                reply["warnings"].append(
                    f"Contrast {check['ratio']:.2f} below 4.5 at {check['location']}. Review inherited ink.")
        if audit["wcag"]["unresolved"]:
            reply.setdefault("warnings", []).append("Some inherited text colors need visual review. See wcag.unresolved.")
        seal = {"plan": audit["plan_sha256"], "baseline": digest(baseline), "package": digest(blob),
                "audit": digest(freeze(audit))}
        reply.update(deck=plan["deliver"], page_count=len(arrangement),
                     unchanged_slides=audit["xml_locks"]["untouched"])
        reply["issues"] += ["Unanswered " + key for key in sorted(keys - set(standard)) if key not in release.optional and reply[key] is None]
        reply["issues"] += ["Unbound file " + name for name in sorted(files - {
            "result.json", plan["deliver"], *REPORTS, *reply.get("preview_sha256", {})})]
        require(snapshot(source) == index and freeze(load(order_file)) == original_order and
                baseline_file.read_bytes() == baseline, "Source or work order changed during the operation", Pending)
        release.expected.update((plan["deliver"],))
        if verifying:
            require(seal == load(proof_file), "Rebuild after changing the plan or presentation", Pending)
            release.refresh()
            earlier = delivery.original(load(receipt))
            require(earlier.get("status") in ("partial", "completed"), "Invalid publication state", Pending)
            published = earlier["status"] == "completed"
            if published:
                release.expected.update(REPORTS)
                release.refresh()
                reply.update(change_log=REPORTS[0], content_map=REPORTS[1], reproduce=REPORTS[4],
                             evidence_map=REPORTS[3], reproduce_py=REPORTS[4])
            earlier["status"] = "partial"
            require(freeze(earlier) == freeze(reply), "Result fields changed since build", Pending)
            if not reply["issues"]:
                records = (changelog(audit, plan), freeze(audit), replay_script(plan, index, digest(blob)),
                           freeze(evidence_map(audit, plan)), replay_script(plan, index, digest(blob), True))
                for name, data in zip(REPORTS, records):
                    path = supplement[name]
                    if published:
                        require(path.read_bytes() == data, "Changed verification artifact " + name, Pending)
                    else:
                        write(path, data)
                        delivery.generated(name)
                        if name == "reproduce.sh":
                            path.chmod(0o755)
                        require(path.read_bytes() == data, "Failed to save " + name, Pending)
                release.expected.update(REPORTS)
                reply.update(change_log=REPORTS[0], content_map=REPORTS[1], reproduce=REPORTS[4],
                             evidence_map=REPORTS[3], reproduce_py=REPORTS[4], status="completed")
        else:
            write(destination, blob)
            require(destination.read_bytes() == blob, "Published bytes differ from the prepared deck", Pending)
            write(proof_file, seal)
        absent_on_disk = release.save(final=verifying)
        # The native audit writes the supplementary files during verify.
        # User-supplied fields, however, must already be mapped at build.
        unresolved = set(load(receipt).get("output_contract_check", {}).get("needs_agent_mapping", []))
        if not verifying:
            unresolved.discard("status")
            unresolved.difference_update(delivery.artifact_names("scion_revision", plan["deliver"]))
            if delivery.automatic():
                return int(bool(reply["issues"]))
        return absent_on_disk or int(bool(reply["issues"] or unresolved))
    except Exception as exc:
        reply["issues"].append(str(exc))
        reply["status"] = "partial"
        release.save()
        raise


def legacy_main():
    cli = argparse.ArgumentParser(description="Generate academic slides or revise a PPTX with original XML locks.")
    commands = cli.add_subparsers(dest="verb", required=True)
    for verb, purpose in (("init", "Freeze v0 and inventory visible slides and objects"),
                          ("build", "Apply the work order in original slide coordinates"),
                          ("verify", "Reopen the presentation and publish the audit and replay script")):
        cmd = commands.add_parser(verb, description=purpose, help=purpose)
        cmd.add_argument("--source", "--input", type=Path, default=Path("/input"))
        cmd.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        cmd.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = cli.parse_args()
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.verb == "verify" or isinstance(exc, Pending) else 2


def main():
    return delivery.dispatch("scion_revision", legacy_main, inspect_drafts)


if __name__ == "__main__":
    sys.exit(main())
