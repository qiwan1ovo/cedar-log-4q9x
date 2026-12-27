"""Fast DrawingML and selection checks. No Office processes."""
import copy
import io
import runpy
import unittest
from pathlib import Path

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
from pptx.util import Pt

E = runpy.run_path(str(Path(__file__).resolve().parents[1]/"engine"/"trellis_layout.py"))
A, P = E["A"], E["P"]


class ThemeRoles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        E["libraries"]()

    def test_ordered_transforms_and_theme_families(self):
        palette = E["palette"](Presentation().slide_layouts[1])
        for key in ["dk1", "lt1", "dk2", "lt2", "majorFont", "minorFont", "majorFontEA", "minorFontEA",
                    *["accent"+str(i) for i in range(1, 7)]]:
            self.assertTrue(palette[key], key)
        fill = ET.Element(A+"solidFill")
        color = ET.SubElement(fill, A+"schemeClr", val="accent2")
        palette["accent2"] = "FF0000"
        for name, value in (("lumMod", 50000), ("lumOff", 25000), ("satMod", 0)):
            ET.SubElement(color, A+name, val=str(value))
        self.assertEqual(E["tone"](fill, palette, "FFFFFF"), "808080")
        ET.SubElement(color, A+"shade", val="0")
        self.assertEqual(E["tone"](fill, palette, "FFFFFF"), "000000")
        ET.SubElement(color, A+"tint", val="0")
        ET.SubElement(color, A+"alpha", val="50000")
        self.assertEqual(E["tone"](fill, palette, "000000"), "808080")

    def test_pattern_and_full_canvas_picture_are_surfaces(self):
        deck = Presentation()
        s = deck.slides.add_slide(deck.slide_layouts[6])
        body = s._element.find(P+"cSld")
        bg = ET.Element(P+"bg")
        body.insert(0, bg)
        patt = ET.SubElement(ET.SubElement(bg, P+"bgPr"), A+"pattFill", prst="pct10")
        ET.SubElement(ET.SubElement(patt, A+"bgClr"), A+"srgbClr", val="132839")
        log = {}
        canvas = E["canvas_of"](deck)
        self.assertEqual(E["background"](s, {}, log, canvas), "132839")
        self.assertEqual(log["background_type"], "pattern")
        self.assertTrue(log["warnings"])
        data = io.BytesIO()
        Image.new("RGB", (90, 60), "#356417").save(data, "PNG")
        pic = s.shapes.add_picture(data, 0, 0, deck.slide_width, deck.slide_height)
        self.assertFalse(E["decorative"](pic, canvas))
        self.assertEqual(E["background"](s, {}, log, canvas), "356417")
        self.assertEqual(log["background_type"], "image")

    def test_group_and_wide_banner_are_single_obstacles(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        band = slide.shapes.add_textbox(0, 0, Pt(720), Pt(96))
        band.text = "Institute"
        group = slide.shapes.add_group_shape()
        for x in (100, 145):
            group.shapes.add_textbox(Pt(x), Pt(160), Pt(42), Pt(30)).text = "Mark"
        layout = deck.slide_layouts[1]
        for shape in (band, group):
            layout.shapes._spTree.append(copy.deepcopy(shape._element))
        canvas = E["canvas_of"](deck)
        obstacles = E["blocked"](layout, None, canvas)
        self.assertEqual(obstacles.count(E["box"](band)), 1)
        self.assertEqual(obstacles.count(E["box"](group)), 1)
        self.assertFalse(any(E["box"](s) in obstacles for s in group.shapes))
        title = [(None, layout.shapes[0]._element)]
        region = E["placements"](title, layout, obstacles, canvas, False)[0][1]
        self.assertGreaterEqual(region[1], 99)

    def test_section_excludes_units_results_and_body(self):
        deck = Presentation()
        for heading in ("Wheat", "Methods", "Yield increased", "产量显著增加", "SPAD", "Results at 8 kg/ha",
                        "Treatment effects"):
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = heading
        slide.placeholders[1].text = "Leaves\nRoots"
        mapping = E["match_layouts"](deck, Presentation())
        self.assertEqual(mapping, [1, 3, 2, 2, 2, 2, 2])
        stale = {"layouts": mapping, "objects": [{"slide": 2, "type": "table"}]}
        self.assertEqual(E["effective_layouts"](deck, Presentation(), stale)[1], 2)
        self.assertEqual(stale["layouts"][1], 3)
        native = deck.slide_layouts[0]
        style = native.shapes[0]._element.find(P+"txBody/"+A+"lstStyle")
        ET.SubElement(ET.SubElement(style, A+"lvl1pPr"), A+"defRPr", sz="6000")
        settings = {"title_pt": 28, "body_pt": 18}
        self.assertEqual(E["page_plan"](deck.slides[0], native, 1, settings)["title_pt"], 54)
        settings["title_pt"] = 24
        self.assertEqual(E["page_plan"](deck.slides[0], native, 1, settings)["title_pt"], 24)

    def test_title_and_overlap_repairs_respect_the_native_floor(self):
        pages = [{"page": i+1, "role": "cover" if not i else "content", "title_pt": size,
                  "target_title_pt": 44 if not i else 36, "body_max_pt": 18, "fits": [],
                  "title_top_pt": 140 if i == 3 else 22, "title_hierarchy_anomalies": []}
                 for i, size in enumerate([29, 36, 36, 15])]
        alerts = E["title_hierarchy"](pages)
        self.assertEqual([a["page"] for a in alerts], [1, 4, 4])
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = "Wheat"
        body = slide.placeholders[1]
        body.text = "Yield"
        body.text_frame.paragraphs[0].runs[0].font.size = Pt(15)
        pages[0].update(title_id=slide.shapes.title.shape_id, background="FFFFFF")
        slide.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(29)
        buf = io.BytesIO()
        deck.save(buf)
        issues = [{"page": 1, "defects": [{"kind": "title_hierarchy", "shape_ids": [pages[0]["title_id"]]},
                                         {"kind": "overlap", "shape_ids": [body.shape_id]}]}]
        revised = E["repair_pages"](buf.getvalue(), issues, 1, pages, {"min_pt": 14})
        shapes = Presentation(io.BytesIO(revised)).slides[0].placeholders
        self.assertEqual([s.text_frame.paragraphs[0].runs[0].font.size.pt for s in shapes], [44, 14])
