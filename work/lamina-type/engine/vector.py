"""Edit selected UTF-8 SVG text ranges while copying unrelated XML verbatim."""
import re
from difflib import SequenceMatcher
from xml.dom import Node, minidom
from xml.parsers import expat
from xml.sax.saxutils import escape, quoteattr


def _parse(data):
    if re.search(br"<!ENTITY\b", data, re.I):
        raise ValueError("Expand custom XML entities before editing SVG text.")
    doc = minidom.parseString(data)
    if doc.documentElement.localName != "svg":
        raise ValueError("Expected an SVG root element.")
    return [n for n in doc.getElementsByTagName("*") if n.localName in ("text", "tspan")]


def _ranges(data):
    """Expat byte offsets locate a node even when another node has identical content."""
    parser, spans, active = expat.ParserCreate(), [], []

    def start(tag, attrs):
        if tag.split(":")[-1] in ("text", "tspan"):
            pos = parser.CurrentByteIndex
            end = re.compile(br"""(?:[^'">]|"[^"]*"|'[^']*')*>""").match(data, pos).end()
            active.append(len(spans))
            spans.append([end, end])

    def stop(tag):
        if tag.split(":")[-1] in ("text", "tspan"):
            spans[active.pop()][1] = parser.CurrentByteIndex

    parser.StartElementHandler, parser.EndElementHandler = start, stop
    parser.Parse(data, True)
    return spans


def _leaves(node):
    for part in node.childNodes:
        if part.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
            yield part
        elif part.nodeType == Node.ELEMENT_NODE and part.localName in ("tspan", "a", "textPath"):
            yield from _leaves(part)


def _text(node):
    return "".join(leaf.data for leaf in _leaves(node))


def _locate(nodes, row):
    key = row.get("node_id") or row.get("svg_id") or row.get("element_id") or row["label_id"]
    hits = [i for i, node in enumerate(nodes) if node.getAttribute("id") == str(key).lstrip("#")]
    if not hits and row["source_text"]:
        hits = [i for i, n in enumerate(nodes) if _text(n) == row["source_text"]]
        if len(hits) > 1:
            hits = [i for i in hits if nodes[i].localName == "text"]
    if len(hits) != 1:
        raise ValueError(f"Supply a unique SVG node_id for {key}.")
    return hits[0]


def _replacement(node, goal):
    if "\n" in goal:
        # Make the line break visible in SVG viewers and in extracted XML text.
        tag = (node.prefix + ":" if node.prefix else "") + "tspan"
        x = quoteattr(node.getAttribute("x") or node.parentNode.getAttribute("x") or "0")
        return "\n".join(f'<{tag} x={x} dy="{"1.2em" if i else "0"}">{escape(line)}</{tag}>'
                         for i, line in enumerate(goal.split("\n")))
    leaves = list(_leaves(node))
    if not leaves:
        return escape(goal)
    # Preserve the style and position of unchanged runs, e.g. the exponent in a unit.
    original = "".join(leaf.data for leaf in leaves)
    owners = [i for i, leaf in enumerate(leaves) for _ in leaf.data]
    parts = [""] * len(leaves)
    for op, left, right, start, end in SequenceMatcher(None, original, goal, autojunk=False).get_opcodes():
        if op == "equal":
            for k in range(left, right):
                parts[owners[k]] += original[k]
        elif op != "delete":
            anchor = min(left, len(owners) - 1)
            if op == "insert" and left and (left == len(original) or original[left].isspace()):
                anchor = left - 1
            parts[owners[anchor] if owners else 0] += goal[start:end]
    for leaf, text in zip(leaves, parts):
        if leaf.data != text:
            leaf.parentNode.replaceChild(node.ownerDocument.createTextNode(text), leaf)
    return "".join(child.toxml() for child in node.childNodes)


def edit(data, labels):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError("Save the editable SVG as UTF-8 before replacing byte ranges.")
    nodes, spans = _parse(data), _ranges(data)
    changes = []
    for row in labels:
        index = _locate(nodes, row)
        start, end = spans[index]
        if data[start-2:start] == b"/>":
            raise ValueError("Choose a nonempty text element as the SVG anchor.")
        # Count untouched preceding nodes for ID-free matching after inserting line spans.
        children = nodes[index].getElementsByTagName("*")
        changes.append((start, end, index, {**row, "_old_spans": sum(n.localName == "tspan" for n in children)}))
    changes.sort(key=lambda item: item[0])
    if any(a[1] > b[0] or a[0] == b[0] for a, b in zip(changes, changes[1:])):
        raise ValueError("Select each SVG text range once. Parent and child edits overlap.")
    for start, end, index, row in reversed(changes):
        content = _replacement(nodes[index], row["expected_text"]).encode()
        data = data[:start] + content + data[end:]
    return data, verify(data, labels, changes)


def verify(data, labels, changes=None):
    nodes = _parse(data)
    readings = {}
    if changes is None:
        for row in labels:
            try:
                i = _locate(nodes, row)
            except ValueError:
                i = _locate(nodes, {**row, "source_text": row["expected_text"]})
            readings[row["label_id"]] = _text(nodes[i])
    else:
        delta = 0
        for _, _, index, row in changes:
            node = nodes[index + delta]
            value = _text(node)
            if value != row["expected_text"]:
                raise ValueError(f"SVG character mismatch for {row['label_id']}")
            readings[row["label_id"]] = value
            delta += sum(n.localName == "tspan" for n in node.getElementsByTagName("*")) - row["_old_spans"]
    return readings
