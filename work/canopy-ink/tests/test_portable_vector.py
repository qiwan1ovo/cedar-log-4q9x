import sys
sys.dont_write_bytecode = True

import importlib.util
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


FILE = Path(__file__).resolve().parents[1] / "engine" / "canopy_ink.py"
MODULE = importlib.util.spec_from_file_location("canopy_portable", FILE)
ink = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(ink)
SVG = "{h\x74tp://www.w3.org/2000/svg}"


def drawing(body, css=""):
    return {"xml": '<svg xmlns="h\x74tp://www.w3.org/2000/svg" id="trial" viewBox="0 0 360 100">'
                   + body + "</svg>", "css": css}


class PortableCropFigures(unittest.TestCase):
    def setUp(self):
        self.canvas = ink.PortableCanvas()
        self.spec = {"ink": dict(ink.SWATCHES, size=12), "library": {},
                     "lexicon": {"Rice": "Barley", "Rice leaf": "Wheat leaf", "Wheat leaf": "SPAD"}}

    def test_browser_free_scoped_styles_terms_and_edge_semantics(self):
        figure = drawing(
            '<defs><marker id="limit"><path stroke="red" d="M4 0V7"/></marker></defs>'
            '<g class="roots"><rect x="8" y="12" width="25" height="45"/></g>'
            '<path d="M40 30H75" marker-end="url(#limit)" stroke="black"/>'
            '<text x="90" y="35">Rice <tspan>leaf</tspan> · Rice · n = 8</text>',
            '#trial {--cool:hsl(210,100%,40%)} #trial .roots > rect {fill:var(--cool)}')
        palette = self.canvas.probe(figure, ink.SWATCHES, {})
        self.assertEqual(palette["fill"], "#0066cc")
        proof = self.canvas.press(figure, self.spec, {})
        self.assertEqual(proof["errors"], [])
        root = ET.fromstring(proof["xml"])
        self.assertEqual("".join(root.find(SVG+"text").itertext()), "Wheat leaf · Barley · n = 8")
        self.assertEqual(root.find(SVG+"path").get("marker-end"), "url(#limit)")
        self.assertEqual(root.find(".//"+SVG+"marker/"+SVG+"path").get("stroke"), "red")
        self.assertEqual(root.find(".//"+SVG+"rect").get("fill"), self.spec["ink"]["fill"])

    def test_reusable_symbols_keep_independent_paint_and_report_overlap(self):
        asset = drawing('<defs><linearGradient id="sap"><stop stop-color="green"/></linearGradient></defs>'
                        '<rect width="30" height="30" fill="url(#sap)"/>')
        frozen = self.canvas.motif(asset, "wheat")
        self.spec["library"]["blade"] = "leaf.svg"
        figure = drawing('<rect data-asset="blade" x="20" y="8" width="35" height="30"/>'
                         '<rect data-asset="blade" x="95" y="8" width="35" height="30"/>'
                         '<text x="24" y="24">SPAD</text>')
        proof = self.canvas.press(figure, self.spec, {"leaf.svg": {"id": "wheat", "xml": frozen}})
        self.assertIn("Overlap", str(proof["errors"]))
        self.assertEqual(proof["used"], ["leaf.svg"])
        root = ET.fromstring(proof["xml"])
        self.assertEqual(len(root.findall(".//"+SVG+"symbol")), 1)
        self.assertEqual([node.get("href") for node in root.findall(SVG+"use")], ["#wheat", "#wheat"])
        gradient = root.find(".//"+SVG+"linearGradient").get("id")
        self.assertNotEqual(gradient, "sap")
        self.assertEqual(root.find(".//"+SVG+"rect").get("fill"), "url(#" + gradient + ")")

    def test_css_named_colors_do_not_depend_on_pillow(self):
        self.assertEqual(len(ink.CSS_COLORS), 148)
        self.assertEqual(self.canvas.paint("LightGoldenrodYellow"), ("#fafad2", 1))
        self.assertEqual(self.canvas.paint("REBECCAPURPLE"), ("#663399", 1))
        for color, value in ink.CSS_COLORS.items():
            self.assertEqual(self.canvas.paint(color), ("#" + value, 1))
        self.assertIsNone(self.canvas.paint("ungerminated"))
        self.assertEqual(self.canvas.paint("transparent")[1], 0)

    def test_channel_alpha_multiplies_group_opacity_once(self):
        self.canvas.mount(drawing('<g opacity="0.5" fill-opacity="80%"><g opacity="40%">'
                                  '<rect id="grain" fill="rgba(0,120,15,.25)" fill-opacity="0.6"/>'
                                  '<rect id="awn" fill="#fff8"/></g></g>'))
        alpha = ink.layered_alpha(self.canvas, self.canvas.ids["grain"], "fill")
        self.assertAlmostEqual(alpha, .5*.4*.6*.25)
        alpha = ink.layered_alpha(self.canvas, self.canvas.ids["awn"], "fill")
        self.assertAlmostEqual(alpha, .5*.4*.8*136/255)

    def test_active_marker_only_and_zero_width_stays_hidden(self):
        xml = drawing('<defs><marker id="up"><path fill="red" d="M0 1L3 0L0 0Z"/></marker>'
                      '<symbol id="leaf"><path fill="gold" d="M1 1L3 4"/></symbol>'
                      '<marker id="unused"><path fill="brown" d="M1 1L3 4"/></marker></defs>'
                      '<path id="water" d="M0 1H90" stroke="teal" stroke-width="0" marker-end="url(#up)"/>'
                      '<path id="nitrate" d="M0 2H80" stroke="teal" stroke-width="5"/>')["xml"]
        output, audit = ink.series_style(xml, dict(ink.SWATCHES, stroke_width=2))
        root = ET.fromstring(output)
        self.assertEqual(audit["arrow_markers"], ["up"])
        self.assertEqual(root.find(".//*[@id='leaf']/"+SVG+"path").get("fill"), "gold")
        self.assertEqual(root.find(".//*[@id='unused']/"+SVG+"path").get("fill"), "brown")
        self.assertEqual(root.find(".//*[@id='water']").get("stroke-width"), "0")
        self.assertEqual(root.find(".//*[@id='nitrate']").get("stroke-width"), "2")

    def test_unsafe_drawing_cannot_become_a_fallback_preview(self):
        for body in ('<script/>', '<g onload="bad()"/>', '<use href="fields.svg#soil"/>',
                     '<image href="data:image/png;base64,AA=="/>', '<foreignObject/>',
                     '<text xmlns="urn:other">SPAD</text>', '<path fill="url(&#x68;ttps://example.org/x)"/>',
                     '<style>path {fill:u/**/rl(remote.svg#x)}</style>'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.canvas.probe(drawing(body), ink.SWATCHES, {})

    def test_uncertain_geometry_is_flagged_without_discarding_the_edit(self):
        figure = drawing('<text x="80" y="30" transform="rotate(16)">Rice leaf</text>')
        proof = self.canvas.press(figure, self.spec, {})
        self.assertTrue(any("transformed bounds" in err for err in proof["errors"]))
        self.assertIn("Wheat leaf", proof["xml"])
