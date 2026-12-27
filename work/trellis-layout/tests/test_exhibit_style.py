"""Fast, in-memory checks on the XML and embedded scientific data."""
import importlib.util
import io
import unittest
from pathlib import Path

from pptx import Presentation
from pptx.util import Pt

ENTRY = Path(__file__).resolve().parents[1] / "engine" / "trellis_layout.py"
spec = importlib.util.spec_from_file_location("trellis_exhibit_tests", ENTRY)
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)
A, C = engine.A, engine.C


class ExhibitStyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine.libraries()

    def setUp(self):
        self.deck = Presentation()
        self.slide = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        self.colors = {"accent1": "101010", "accent2": "FFDD55", "majorFont": "Cambria",
                       "minorFont": "Calibri", "majorFontEA": "SimSun", "minorFontEA": "SimHei"}
        self.dark = "142237"

    def test_compact_rows_merged_cells_and_explicit_fills(self):
        frame = self.slide.shapes.add_table(4, 3, Pt(20), Pt(40), Pt(570), Pt(360))
        table = frame.table
        table.cell(0, 0).merge(table.cell(0, 1))
        table.cell(1, 0).merge(table.cell(2, 0))
        table.cell(0, 0).text = "Grain yield\n(kg/ha)"
        table.cell(0, 2).text = "SE"
        table.cell(1, 0).text = "Cultivar 1"
        table.cell(1, 1).text = "3240"
        table.cell(2, 1).text = "3030"
        table.cell(3, 1).text = ""
        root = frame._element.find(".//" + A + "tbl")
        original = engine.table_values(root)
        options = {"body_pt": 18, "min_pt": 12, "step_pt": 2,
                   "table_style": {"body_fill": "transparent", "header_fill": "accent2",
                                   "stripe_fill": "#D0D8E7"}}
        log = {"warnings": [], "contrast": [], "fits": []}
        area = engine.table_style(root, (20, 40, 570, 360), self.dark, self.colors, log, options, "trial")
        engine.reshape(frame._element, area)
        engine.three_rules(root, self.dark)
        engine.check_rules(root)
        self.assertEqual(engine.table_values(root), original)
        self.assertAlmostEqual(sum(row.height.pt for row in table.rows), area[3], places=3)
        self.assertAlmostEqual(area[1] + area[3] / 2, 220)
        self.assertLess(area[3], 210)
        self.assertGreater(table.rows[0].height, table.rows[1].height)
        self.assertTrue(all(tc.get("anchor") == "ctr" for tc in root.iter(A + "tcPr")))
        self.assertTrue(all(r.get("b") == "1" for r in root.find(A + "tr").iter(A + "rPr")))
        self.assertFalse(list(root.iter(A + "tableStyleId")))
        self.assertEqual({entry["surface"] for entry in log["contrast"]}, {"FFDD55", self.dark, "D0D8E7"})
        self.assertGreaterEqual(min(entry["ratio"] for entry in log["contrast"]), 4.5)
        boxes = engine.exhibits.cell_boxes(root, area)
        self.assertEqual(len(boxes), 10)
        self.assertAlmostEqual(boxes[0]["bounds_pt"][2], 380)
        self.assertAlmostEqual(boxes[2]["bounds_pt"][3], table.rows[1].height.pt + table.rows[2].height.pt)
        root.find(A + "tblPr").set("firstRow", "1")
        with self.assertRaisesRegex(engine.Hold, "Table style"):
            engine.check_rules(root)

    def test_theme_chart_preserves_formula_references_titles_units_and_workbook(self):
        rows = [["Trial", "Yield", "Control"], ["001", "-2.5", "3.2"], ["002", "0", "2.1"]]
        area = (22, 50, 570, 340)
        frame = engine.field_chart(self.slide, area, rows, "column")
        axis = frame.chart.value_axis
        axis.has_title = True
        axis.axis_title.text_frame.text = "Yield (t/ha)"
        axis.major_unit = 2.5
        original = engine.chart_binding(frame)
        target = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        moved = engine.transfer_chart(target, frame, area, {})
        engine.exhibits.style_frame(moved, self.dark, self.colors)
        out = io.BytesIO()
        self.deck.save(out)
        readback = Presentation(io.BytesIO(out.getvalue())).slides[1].shapes[0]
        self.assertEqual(original, engine.chart_binding(readback))
        self.assertEqual(frame.chart.part.chart_workbook.xlsx_part.blob,
                         readback.chart.part.chart_workbook.xlsx_part.blob)
        root = readback.chart._element
        self.assertGreaterEqual(engine.exhibits.chart_contrast(root, self.colors), 4.5)
        for owner in (root, next(root.iter(C + "plotArea"))):
            self.assertEqual(owner.find("./" + C + "spPr/" + A + "solidFill/" + A + "srgbClr").get("val"),
                             self.dark)
        for series in root.iter(C + "ser"):
            self.assertEqual(series.find(C + "invertIfNegative").get("val"), "0")
            self.assertEqual(series.find("./" + C + "spPr/" + A + "solidFill/" + A + "srgbClr").get("val"),
                             "FFDD55")
        category = next(root.iter(C + "catAx"))
        self.assertEqual(category.find(C + "tickLblPos").get("val"), "low")
        self.assertEqual(next(category.iter(A + "ea")).get("typeface"), "SimHei")
        self.assertEqual(next(next(root.iter(C + "title")).iter(A + "latin")).get("typeface"), "Cambria")
        for tag, attr in ((C + "f", None), (C + "pt", "idx"), (C + "v", None), (C + "majorUnit", "val"),
                          (A + "t", None)):
            with self.subTest(tag=tag):
                element = next(root.iter(tag))
                previous = element.get(attr) if attr else element.text
                if attr:
                    element.set(attr, "987")
                else:
                    element.text = "different"
                self.assertNotEqual(original, engine.chart_binding(readback))
                if attr:
                    element.set(attr, previous)
                else:
                    element.text = previous
        self.assertEqual(original, engine.chart_binding(readback))

    def test_light_line_chart_has_readable_ticks_and_detects_a_missing_color(self):
        frame = engine.field_chart(self.slide, (30, 50, 580, 340), [["Site", "Yield"], ["001", "4"]], "line")
        chart = frame.chart._element
        binding = engine.chart_binding(frame)
        engine.exhibits.style_chart(chart, "FFFFFF", self.colors)
        self.assertEqual(binding, engine.chart_binding(frame))
        self.assertGreaterEqual(engine.exhibits.chart_contrast(chart, self.colors), 4.5)
        ticks = next(chart.iter(C + "catAx")).find(C + "txPr")
        fill = next(ticks.iter(A + "solidFill"))
        fill.getparent().remove(fill)
        with self.assertRaisesRegex(engine.Hold, "Missing explicit chart color"):
            engine.exhibits.chart_contrast(chart, self.colors)

