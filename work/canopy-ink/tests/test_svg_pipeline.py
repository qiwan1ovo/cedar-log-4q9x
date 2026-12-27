"""In-memory probes for placeholder geometry, scientific safety and CSS isolation."""
import importlib.util
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "canopy_ink.py"
LOADER = importlib.util.spec_from_file_location("svg_cli", ENTRY)
ink = importlib.util.module_from_spec(LOADER)
LOADER.loader.exec_module(ink)
NS = ink.PortableCanvas.ns


def drawing(body):
    return {"xml": f'<svg xmlns="{NS[1:-1]}" viewBox="0 0 400 200">{body}</svg>'}


class StaticPipeline(unittest.TestCase):
    def setUp(self):
        self.canvas = ink.PortableCanvas()
        self.spec = {"ink": dict(ink.SWATCHES), "library": {"barley": "ear.svg"}, "lexicon": {}}
        symbol = self.canvas.motif(drawing('<ellipse cx="150" cy="70" rx="50" ry="25"/>'), "ear")
        self.symbols = {"ear.svg": {"id": "ear", "xml": symbol}}

    def test_placeholder_shapes_keep_their_local_bounds(self):
        for shape, expected in (
                ('<path d="M20 30h40v35H20Z"/>', (20, 30, 40, 35)),
                ('<path d="M10 10C10 110 110 110 110 10Z"/>', (10, 10, 100, 75)),
                ('<polygon points="15,20 70,50 35,10"/>', (15, 10, 55, 40)),
                ('<ellipse cx="40" cy="50" rx="20" ry="15"/>', (20, 35, 40, 30)),
                ('<circle cx="80" cy="60" r="12"/>', (68, 48, 24, 24)),
                ('<use x="18" y="16" href="#prior"/>', (18, 16, 28, 48))):
            with self.subTest(shape=shape):
                source = drawing('<defs><symbol id="prior" viewBox="0 0 28 48"><circle r="10"/></symbol></defs>'
                                 '<g class="node barley planted" transform="translate(5 5)">'
                                 + shape + '<text x="120" y="150">SPAD 25</text></g>')
                result = self.canvas.press(source, self.spec, self.symbols)
                self.assertEqual(result["errors"], [])
                root = ET.fromstring(result["xml"])
                use = root.find(NS + "g/" + NS + "use")
                self.assertEqual(tuple(float(use.get(k)) for k in ("x", "y", "width", "height")), expected)
                self.assertEqual(root.find(NS + "g").get("transform"), "translate(5 5)")
                self.assertEqual(ink.scientific_fingerprint(source, self.spec),
                                 ink.scientific_fingerprint({"xml": result["xml"]}))

    def test_pure_placeholder_group_is_one_instance(self):
        source = drawing('<g aria-label="barley"><rect x="15" y="10" width="30" height="20"/>'
                         '<circle cx="50" cy="45" r="15"/></g>')
        root = ET.fromstring(self.canvas.press(source, self.spec, self.symbols)["xml"])
        use = root.find(NS + "use")
        self.assertEqual([use.get(k) for k in ("x", "y", "width", "height")], ["15", "10", "50", "50"])

    def test_explicit_text_alias_overrides_a_literal_group_key(self):
        self.spec["library"]["panicle"] = "missing.svg"
        self.spec["labels"] = {"Spring barley": "barley"}
        source = drawing('<g id="panicle"><rect x="10" y="10" width="30" height="45"/>'
                         '<line x1="45" y1="22" x2="80" y2="22" stroke="black"/>'
                         '<text x="10" y="80">Spring <tspan>barley</tspan></text>'
                         '<g><text x="15" y="140">15 g</text></g></g>')
        root = ET.fromstring(self.canvas.press(source, self.spec, self.symbols)["xml"])
        self.assertEqual(root.find(".//" + NS + "use").get("data-asset"), "barley")
        self.assertEqual(len(list(root.iter(NS + "text"))), 2)
        self.assertEqual(root.find(".//" + NS + "line").get("x2"), "80")

    def test_empty_hidden_non_symbol_and_broken_instances_are_rejected(self):
        for content in ('<symbol id="s"/>', '<symbol id="s"><defs><circle r="3"/></defs></symbol>',
                        '<symbol id="s"><g opacity="0%"><circle r="3"/></g></symbol>',
                        '<symbol id="s"><rect width="10" height="10" fill="none"/></symbol>',
                        '<symbol id="s"><path d="M0 0"/></symbol>',
                        '<g id="s"><circle r="3"/></g>', ''):
            with self.subTest(content=content), self.assertRaises(ValueError):
                ink.validate_uses(drawing(f'<defs>{content}</defs><use href="#s"/>')["xml"])

    def test_light_touches_container_labels_and_hidden_branches_are_safe(self):
        source = drawing('<text x="20" y="40">SPAD</text><text x="20" y="54">31</text>'
                         '<g role="img"><rect x="150" y="20" width="100" height="50"/>'
                         '<text x="160" y="50">Yield</text></g>'
                         '<g style="display:none"><text x="398" y="25">Hidden</text></g>'
                         '<text x="50%" y="70%">Trial</text><text><tspan x="40" y="180">Plot</tspan></text>')
        self.canvas.geometry(self.canvas.mount(source))
        self.assertEqual(self.canvas.errors, [])
        overlap = drawing('<text x="25" y="40">SPAD 32</text><text x="26" y="42">SPAD 40</text>')
        self.canvas.geometry(self.canvas.mount(overlap))
        self.assertIn("Overlap:", str(self.canvas.errors))

    def test_sibling_selector_and_nested_css_fallback_preserve_the_cascade(self):
        source = drawing('<style>:root{--p:var(--missing, rgb(12, 34, 56))}'
                         'g[data-plot~="wet"] rect + text.note {fill:var(--p) !important;'
                         'font:italic bold 14px/1.2 Arial, sans-serif}</style>'
                         '<g data-plot="wet rice"><rect/><text id="t" style="fill:green" class="note">'
                         'SPAD 30</text></g>')
        self.canvas.mount(source)
        style = self.canvas.styles[self.canvas.ids["t"]]
        self.assertEqual(self.canvas.paint(style["fill"]), ("#0c2238", 1))
        self.assertEqual((style["font-size"], style["font-style"], style["font-weight"]),
                         ("14px", "italic", "bold"))

    def test_static_input_rejects_active_or_remote_content_before_editing(self):
        for body in ('<g xml:base="https://example.org/"/>', '<style>@import "field.css";</style>',
                     '<rect style="fill:u/**/rl(other.svg#ink)"/>', '<animate attributeName="x"/>',
                     '<use href="//example.org/asset.svg"/>'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.canvas.mount(drawing(body))
