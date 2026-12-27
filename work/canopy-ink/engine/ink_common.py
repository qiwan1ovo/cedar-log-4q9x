"""Shared, renderer-independent primitives for the canopy series engine."""
import hashlib
import json
import posixpath
import re
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

import delivery

SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "panel-lock.schema.json"
SWATCHES = {"fill": "#87b69a", "stroke": "#234139", "text": "#172621",
            "family": "sans-serif", "size": 14}
QUEUE = "image_model_requests.json"

# CSS named colors in sRGB, including all gray/grey spellings and both cyan and aqua.
_CSS_PAIRS = """
aliceblue f0f8ff antiquewhite faebd7 aqua 00ffff aquamarine 7fffd4 azure f0ffff
beige f5f5dc bisque ffe4c4 black 000000 blanchedalmond ffebcd blue 0000ff
blueviolet 8a2be2 brown a52a2a burlywood deb887 cadetblue 5f9ea0 chartreuse 7fff00
chocolate d2691e coral ff7f50 cornflowerblue 6495ed cornsilk fff8dc crimson dc143c cyan 00ffff
darkblue 00008b darkcyan 008b8b darkgoldenrod b8860b darkgray a9a9a9 darkgreen 006400
darkgrey a9a9a9 darkkhaki bdb76b darkmagenta 8b008b darkolivegreen 556b2f darkorange ff8c00
darkorchid 9932cc darkred 8b0000 darksalmon e9967a darkseagreen 8fbc8f darkslateblue 483d8b
darkslategray 2f4f4f darkslategrey 2f4f4f darkturquoise 00ced1 darkviolet 9400d3 deeppink ff1493
deepskyblue 00bfff dimgray 696969 dimgrey 696969 dodgerblue 1e90ff firebrick b22222
floralwhite fffaf0 forestgreen 228b22 fuchsia ff00ff gainsboro dcdcdc ghostwhite f8f8ff
gold ffd700 goldenrod daa520 gray 808080 green 008000 greenyellow adff2f grey 808080
honeydew f0fff0 hotpink ff69b4 indianred cd5c5c indigo 4b0082 ivory fffff0 khaki f0e68c
lavender e6e6fa lavenderblush fff0f5 lawngreen 7cfc00 lemonchiffon fffacd lightblue add8e6
lightcoral f08080 lightcyan e0ffff lightgoldenrodyellow fafad2 lightgray d3d3d3 lightgreen 90ee90
lightgrey d3d3d3 lightpink ffb6c1 lightsalmon ffa07a lightseagreen 20b2aa lightskyblue 87cefa
lightslategray 778899 lightslategrey 778899 lightsteelblue b0c4de lightyellow ffffe0 lime 00ff00
limegreen 32cd32 linen faf0e6 magenta ff00ff maroon 800000 mediumaquamarine 66cdaa
mediumblue 0000cd mediumorchid ba55d3 mediumpurple 9370db mediumseagreen 3cb371
mediumslateblue 7b68ee mediumspringgreen 00fa9a mediumturquoise 48d1cc mediumvioletred c71585
midnightblue 191970 mintcream f5fffa mistyrose ffe4e1 moccasin ffe4b5 navajowhite ffdead
navy 000080 oldlace fdf5e6 olive 808000 olivedrab 6b8e23 orange ffa500 orangered ff4500
orchid da70d6 palegoldenrod eee8aa palegreen 98fb98 paleturquoise afeeee palevioletred db7093
papayawhip ffefd5 peachpuff ffdab9 peru cd853f pink ffc0cb plum dda0dd powderblue b0e0e6
purple 800080 rebeccapurple 663399 red ff0000 rosybrown bc8f8f royalblue 4169e1
saddlebrown 8b4513 salmon fa8072 sandybrown f4a460 seagreen 2e8b57 seashell fff5ee
sienna a0522d silver c0c0c0 skyblue 87ceeb slateblue 6a5acd slategray 708090 slategrey 708090
snow fffafa springgreen 00ff7f steelblue 4682b4 tan d2b48c teal 008080 thistle d8bfd8
tomato ff6347 turquoise 40e0d0 violet ee82ee wheat f5deb3 white ffffff whitesmoke f5f5f5
yellow ffff00 yellowgreen 9acd32
""".split()
CSS_COLORS = dict(zip(_CSS_PAIRS[::2], _CSS_PAIRS[1::2]))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def load(path):
    return json.loads(delivery.read_text(path))


def save(path, data):
    delivery.atomic_write(path, data if isinstance(data, bytes) else encode(data))


def local(base, name):
    require(isinstance(name, str) and name and not re.search(r"[:\\\x00-\x1f]", name)
            and all(p not in ("", ".", "..") and not p.endswith((" ", "."))
                    for p in name.split("/")), "Expected a relative path: " + str(name))
    p = base
    for part in name.split("/"):
        p = p / part
        require(not p.is_symlink() and p.resolve().is_relative_to(base), "Path escapes its root")
    return p


def inventory(base):
    files = {}
    for p in sorted(base.rglob("*")):
        require(not p.is_symlink(), "Linked input is not supported")
        if p.is_file():
            name = p.relative_to(base).as_posix()
            files[name] = digest(local(base, name).read_bytes())
    return files


def contract(case):
    rules = case.get("output_contract", {})
    fields, _ = delivery.requirements(rules)
    _, files = delivery.requirements(rules, case.get("required_figures"), mandatory_only=True)
    keys, paths = delivery.requirements({k: case[k] for k in ("required_files", "required_fields") if k in case})
    return fields | keys, files | paths


def svg_source(base, name, styles):
    raw = delivery.read_text(local(base, name))
    require(not re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I), "DTD in " + name)
    root = ET.fromstring(raw)
    require(root.tag == "{http://www.w3.org/2000/svg}svg", "Expected SVG in " + name)
    css = []
    folder = PurePosixPath(name).parent
    for tag in re.findall(r"<\?xml-stylesheet\b([^?]*)\?>", raw):
        match = re.search(r"""\bhref\s*=\s*['"]([^'"]+)['"]""", tag)
        require(match, "Missing CSS link target")
        sheet = posixpath.normpath((folder / match[1]).as_posix())
        require(sheet in styles, "Missing stylesheet " + sheet)
        css.append(sheet)
    if not css:
        css = [p for p in styles if PurePosixPath(p).parent == folder
               and PurePosixPath(p).stem in ("style", PurePosixPath(name).stem)]
    source = "\n".join(styles[p] for p in css)
    require(not re.search(r"@import\b|@keyframes\b|@font-face\b|"
                          r"""url\(\s*['"]?(?!#|['"]#)[^'"\s)]""", raw + "\n" + source, re.I),
            "Use only local fragments and static CSS in " + name)
    return {"xml": raw, "css": source}
