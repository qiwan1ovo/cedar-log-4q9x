"""Exercise native OOXML, template geometry, plots and full-width versus split layouts."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from openpyxl import load_workbook
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
from slide_forge import forge, LOCKS
from proof_gate import verify_deck, check_chart, check_table


def page(kind="findings", **fields):
    return dict(dict(kind=kind, title="The treated group retained more material",
                     source="paper.pdf", page=2, quote="A: 3 g. B: 4 g.", seconds=22,
                     notes={"explain": "Start with the measurement.", "guide": "Compare the groups."}),
                **fields)


def chart(kind, n):
    return {"type": kind, "unit": "g", "categories": ["A", "B", "C"],
            "series": [{"name": f"Test {i+1}", "values": [i+1, -i-.5, .25]} for i in range(n)]}


class NativeSlides(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = patch.object(tempfile, "tempdir", str(self.root))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.output = self.root / "output.pptx"
        self.plan = dict(title="Laboratory measurements", cover_seconds=20,
                         subtitle="Research seminar", language="en",
                         cover_notes="Let us start with the comparison.")
        self.warnings = []

    def make(self, *slides, images=None, **extra):
        self.plan.update(slides=slides, **extra)
        self.changes = forge(self.plan, self.root, images or {}, self.output, self.warnings)
        return Presentation(self.output)

    def test_column_bar_line_and_series_workbooks(self):
        specs = [chart(kind, count) for kind in ("column", "bar", "line") for count in (1, 2, 4)]
        specs[0]["series"][0]["values"] = ["6.20", "−5.00", "0.25"]
        deck = self.make(*(page("chart", chart=spec) for spec in specs))
        for i, spec in enumerate(specs, 1):
            with self.subTest(kind=spec["type"], count=len(spec["series"])):
                shape, = [s for s in deck.slides[i].shapes if s.has_chart]
                check_chart(shape, spec)
                c = shape.chart
                if i == 1:
                    self.assertEqual(c.plots[0].data_labels.number_format, "0.00")
                    book = load_workbook(BytesIO(c.part.chart_workbook.xlsx_part.blob))
                    self.assertEqual(book.active["B2"].number_format, "0.00")
                    self.assertEqual(book.active["B3"].value, -5)
                    book.close()
                self.assertLess(c.value_axis.minimum_scale, 0)
                self.assertGreater(c.value_axis.maximum_scale, 0)
                self.assertEqual(c.has_legend, len(spec["series"]) > 1)
                self.assertTrue(c._element.xpath('.//c:catAx/c:tickLblPos[@val="low"]'))
                if spec["type"] == "line":
                    self.assertTrue(c._element.xpath(".//c:lineChart"))
                else:
                    flags = c._element.xpath(".//c:invertIfNegative")
                    self.assertEqual([flag.get("val") for flag in flags], ["0"]*4*len(spec["series"]))
                    self.assertTrue(c._element.xpath('.//c:dLblPos[@val="outEnd"]'))

    def test_wide_and_split_visuals_and_physical_image_ratio(self):
        path = self.root / "panel.png"
        pic = Image.new("RGB", (400, 125), "white")
        ImageDraw.Draw(pic).line((5, 12, 350, 110), fill="black", width=3)
        pic.save(path)
        table = dict(headers=["Sample", "Mass (g)"], rows=[["A", 3], ["B", 4]])
        slides = [page(kind, layout_mode=mode, bullets=["Identify the reference group."], **payload)
                  for kind, payload in (("figure", {}), ("chart", {"chart": chart("bar", 2)}),
                                        ("table", {"table": table}))
                  for mode in ("wide", "split")]
        deck = self.make(*slides, images={2: path, 3: path})
        for i, name in enumerate(("Figure", "Chart", "Table")):
            full, split = [next(s for s in deck.slides[j].shapes if s.name == name)
                           for j in (1+2*i, 2+2*i)]
            self.assertGreater(full.width, split.width)
            point = next(s for s in deck.slides[2+2*i].shapes if s.name == "Point")
            self.assertLess(point.left+point.width, split.left)
            if name == "Figure":
                self.assertAlmostEqual(split.width/split.height, 400/125, places=4)
            if name == "Table":
                check_table(split, table)
                self.assertTrue(split.table.cell(0, 0).text_frame.word_wrap)

    def test_east_asian_fonts_schematic_and_adaptive_text(self):
        deck = self.make(page(title="材料的耐久性为何提高？" * 7, columns=[
            {"title": "A", "bullets": ["Before treatment"]},
            {"title": "B", "bullets": ["After treatment"]}],
            kpis=[{"label": "A", "value": 3, "unit": "g"}, {"label": "B", "value": 4, "unit": "g"}]),
            page("schematic", steps=["Prepare", "Measure", "Compare"]))
        self.assertTrue(any("font_fit" in item for item in self.warnings))
        self.assertEqual(sum(s.name == "Value" for s in deck.slides[1].shapes), 2)
        self.assertEqual(sum(s.name == "Column" for s in deck.slides[1].shapes), 2)
        self.assertIn("[Schematic]", next(s for s in deck.slides[2].shapes if s.name == "Source").text)
        for slide in deck.slides:
            shape = next(s for s in slide.shapes if s.name == "Title")
            self.assertTrue(shape.text_frame.word_wrap)
            self.assertEqual(shape.text_frame.auto_size, MSO_AUTO_SIZE.NONE)
            self.assertTrue(shape._element.xpath('.//a:ea[@typeface="Microsoft YaHei"]'))
            self.assertTrue(slide.notes_slide.notes_text_frame.text.strip())

    def template(self):
        deck = Presentation()
        sample = deck.slides.add_slide(deck.slide_layouts[0])
        sample.shapes.title.text = "REMOVE SAMPLE"
        sample.notes_slide.notes_text_frame.text = "SAMPLE NOTES"
        for owner, rect in ((deck.slide_master, (0, 0, 720, 40)), (deck.slide_layouts[1], (650, 0, 70, 540))):
            stripe = sample.shapes.add_shape(MSO_SHAPE.RECTANGLE, *map(Pt, rect))
            node = deepcopy(stripe._element)
            node.xpath("./p:nvSpPr/p:cNvPr")[0].set("id", "100")
            owner.shapes._spTree.append(node)
        next(s for s in deck.slide_layouts[1].placeholders if s.placeholder_format.idx == 11).top = Pt(454)
        path = self.root / "theme.pptx"
        deck.save(path)
        return path

    def test_template_byte_locks_footer_and_real_potx(self):
        path = self.template()
        potx = path.with_suffix(".potx")
        with ZipFile(path) as src, ZipFile(potx, "w", ZIP_DEFLATED) as dst:
            for name in src.namelist():
                blob = src.read(name)
                if name == "[Content_Types].xml":
                    blob = blob.replace(b"presentationml.presentation.main", b"presentationml.template.main")
                dst.writestr(name, blob)
        for source in (path, potx):
            with self.subTest(ext=source.suffix):
                deck = self.make(page(bullets=["Focus on the control."]), template=source.name)
                with ZipFile(source) as old, ZipFile(self.output) as new:
                    for key in old.namelist():
                        if key.startswith(LOCKS):
                            self.assertEqual(old.read(key), new.read(key))
                for i, slide in enumerate(deck.slides):
                    self.assertNotIn("REMOVE SAMPLE", slide._element.xml)
                    self.assertNotIn("SAMPLE NOTES", slide.notes_slide.notes_text_frame.text)
                    self.assertEqual(slide.slide_layout.name, deck.slide_layouts[i].name)
                    for s in slide.shapes:
                        self.assertGreaterEqual(s.top.pt, 45.99)
                        if i:
                            self.assertLessEqual((s.left+s.width)/12700, 644.01)
                            self.assertLessEqual((s.top+s.height)/12700, 448.01)
                report = verify_deck(self.output, self.plan, {}, self.root, self.warnings, [])
                self.assertGreaterEqual(report["min_contrast"], 4.5)
                self.assertTrue(report["template_locked"])

    def test_seed_preserves_ids_layout_size_and_reports_added_pages(self):
        seed = Presentation()
        seed.slide_width, seed.slide_height = Pt(1040), Pt(570)
        before = [seed.slides.add_slide(seed.slide_layouts[j]) for j in (5, 3)]
        for slide in before:
            slide.shapes.title.text = "Old title"
        seed.save(self.root / "seed.pptx")
        deck = self.make(page(), page(), seed_deck="seed.pptx")
        self.assertEqual(deck.slide_width, seed.slide_width)
        self.assertEqual(deck.slide_height, seed.slide_height)
        self.assertEqual([c["action"] for c in self.changes], ["rewritten", "rewritten", "added"])
        for i, original in enumerate(before):
            self.assertEqual(deck.slides[i].slide_id, original.slide_id)
            self.assertEqual(deck.slides[i].slide_layout.name, original.slide_layout.name)
            self.assertNotIn("Old title", deck.slides[i]._element.xml)

    def test_dark_template_and_nonfinite_or_formula_data(self):
        deck = Presentation()
        fill = deck.slide_master.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor.from_string("193746")
        deck.save(self.root / "dark.pptx")
        spec = chart("line", 2)
        for series in spec["series"]:
            series["unit"] = spec["unit"]
        spec.pop("unit")
        deck = self.make(page(), page("chart", chart=spec), template="dark.pptx")
        self.assertEqual(next(s.text for s in deck.slides[2].shapes if s.name == "Measure"), "g")
        self.assertTrue(next(s.chart for s in deck.slides[2].shapes if s.has_chart).has_legend)
        audit = verify_deck(self.output, self.plan, {}, self.root, self.warnings, [])
        self.assertGreaterEqual(audit["min_contrast"], 4.5)
        spec["series"][1]["unit"] = "mg"
        with self.assertRaisesRegex(ValueError, "common unit"):
            self.make(page("chart", chart=spec))
        for field, value in (("name", "=1+2"), ("values", [1, 2, float("nan")])):
            spec = chart("column", 1)
            spec["series"][0][field] = value
            with self.assertRaises(ValueError):
                self.make(page("chart", chart=spec))


if __name__ == "__main__":
    unittest.main()

