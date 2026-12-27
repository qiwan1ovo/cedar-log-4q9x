import sys
sys.dont_write_bytecode = True

import importlib.util
import io
import json
import unittest
import zipfile
from pathlib import Path

try:
    from lxml import etree as ET
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Pt
except ImportError as exc:
    raise RuntimeError("The inline editing fixtures require lxml and python-pptx") from exc


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "scion_revision.py"
SPEC = importlib.util.spec_from_file_location("scion_inline_checks", ENGINE)
editor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(editor)
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def slide_xml(deck):
    data = io.BytesIO()
    deck.save(data)
    with zipfile.ZipFile(data) as container:
        return ET.fromstring(container.read("ppt/slides/slide1.xml"))


def add_text(paragraph, value, bold, face):
    run = paragraph.add_run()
    run.text = value
    run.font.bold = bold
    run.font.color.rgb = RGBColor.from_string("1F6855" if bold else "22415A")
    props = run._r.get_or_add_rPr()
    ET.SubElement(props, A + "ea", typeface=face)
    return run


def styles(root):
    return [ET.tostring(prop) for prop in root.iter(A + "rPr")]


class InlineLabelling(unittest.TestCase):
    def setUp(self):
        self.deck = Presentation()
        slide = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        group = slide.shapes.add_group_shape()
        box = group.shapes.add_textbox(Pt(50), Pt(70), Pt(530), Pt(80))
        self.shape = box.shape_id
        self.frame = box.text_frame
        self.para = self.frame.paragraphs[0]
        self.action = {"op": "words", "slide": 1, "shape": self.shape, "count": 1}

    def test_split_label_preserves_mapping_face_color_link_and_flanks(self):
        add_text(self.para, "Wheat · ri", True, "SimHei").hyperlink.address = "https://example.org/plot"
        add_text(self.para, "ce · 25 °C", False, "SimSun")
        root = slide_xml(self.deck)
        original = styles(root)
        report = editor.edit_words(root, dict(self.action, before="rice", after="millet"))
        self.assertEqual(report["before"], "Wheat · rice · 25 °C")
        self.assertEqual(report["after"], "Wheat · millet · 25 °C")
        self.assertEqual(report["count"], 1)
        self.assertEqual([n.text for n in root.iter(A + "t")], ["Wheat · mil", "let · 25 °C"])
        self.assertEqual(original, styles(root))
        self.assertEqual(len(list(root.iter(A + "hlinkClick"))), 1)
        json.dumps(report, allow_nan=False)

    def test_native_field_is_opaque_and_not_a_bridge(self):
        self.para.add_run().text = "SPAD "
        field = ET.SubElement(self.para._p, A + "fld", type="slidenum",
                              id="{46310193-8CBD-47A9-8BFB-7FA38DB71C90}")
        ET.SubElement(field, A + "t").text = "8"
        self.para.add_run().text = " plants, n = 8"
        root = slide_xml(self.deck)
        protected = ET.tostring(next(root.iter(A + "fld")))
        for token in ("SPAD  plants", "SPAD 8 plants"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                editor.edit_words(root, dict(self.action, before=token, after="SPAD"))
        result = editor.edit_words(root, dict(self.action, before="8", after="12"))
        self.assertEqual(result["after"], "SPAD 8 plants, n = 12")
        self.assertEqual(ET.tostring(next(root.iter(A + "fld"))), protected)

    def test_mismatched_count_and_invalid_characters_leave_xml_unchanged(self):
        self.para.add_run().text = "001,001 001"
        root = slide_xml(self.deck)
        before = ET.tostring(root)
        for patch in ({"count": 2}, {"count": 4}, {"count": 0}, {"after": "2\n3"},
                      {"after": "2\x003"}, {"after": "\u2028"}, {"before": ""}, {"after": "001"}):
            change = dict(self.action, before="001", after="002", count=3)
            change.update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                editor.edit_words(root, change)
            self.assertEqual(ET.tostring(root), before)
        result = editor.edit_words(root, dict(self.action, before="001", after="001A", count=3))
        self.assertEqual(result["after"], "001A,001A 001A")

    def test_does_not_match_across_break_paragraph_or_tab(self):
        self.para.add_run().text = "Root"
        self.para.add_line_break()
        self.para.add_run().text = "length"
        self.frame.add_paragraph().add_run().text = "cm\tper plant"
        root = slide_xml(self.deck)
        for token in ("Rootlength", "lengthcm", "cmper", "cm\tper", "Root\nlength"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                editor.edit_words(root, dict(self.action, before=token, after="Growth"))

    def test_shortening_across_three_runs_keeps_whitespace_and_units(self):
        for i, token in enumerate(("Leaf ", "chlor", "ophyll", " (SPAD)")):
            add_text(self.para, token, bool(i % 2), "SimSun")
        root = slide_xml(self.deck)
        old = styles(root)
        out = editor.edit_words(root, dict(self.action, before="chlorophyll", after="N"))
        self.assertEqual(out["after"], "Leaf N (SPAD)")
        out = editor.edit_words(root, dict(self.action, before="N", after=""))
        self.assertEqual(out["after"], "Leaf  (SPAD)")
        self.assertEqual(styles(root), old)
        self.assertEqual(len(list(root.iter(A + "r"))), 4)

    def test_ambiguous_or_absent_shape_id_cannot_change_a_group(self):
        self.para.add_run().text = "Cultivar 003"
        root = slide_xml(self.deck)
        for shape in (0, 555, -1):
            with self.subTest(shape=shape), self.assertRaises(ValueError):
                editor.edit_words(root, dict(self.action, shape=shape, before="003", after="004"))
        first = next(root.iter(P + "cNvPr"))
        first.set("id", str(self.shape))
        with self.assertRaises(ValueError):
            editor.edit_words(root, dict(self.action, before="003", after="004"))


class FieldTableChanges(unittest.TestCase):
    def setUp(self):
        self.deck = Presentation()
        slide = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        frame = slide.shapes.add_table(3, 2, Pt(30), Pt(100), Pt(600), Pt(230))
        self.table = frame.table
        self.table.cell(0, 0).text = "Plot"
        self.table.cell(0, 1).text = "Soil nitrate"
        self.table.cell(1, 0).text = "001"
        value = self.table.cell(1, 1).text_frame.paragraphs[0]
        add_text(value, "4.2", True, "SimHei")
        add_text(value, " mg/kg", False, "SimSun")
        self.action = {"op": "cell", "slide": 1, "shape": frame.shape_id, "row": 2,
                       "column": 2, "before": "4.2 mg/kg", "after": "4.25 mg/kg"}

    def test_value_expansion_does_not_restyle_the_unit(self):
        root = slide_xml(self.deck)
        original = styles(root)
        result = editor.edit_cell(root, self.action)
        self.assertEqual(result, {"before": "4.2 mg/kg", "after": "4.25 mg/kg", "count": 1})
        self.assertEqual(editor.cell_text(root, self.action), "4.25 mg/kg")
        self.assertEqual(editor.cell_text(root, dict(self.action, column=1)), "001")
        self.assertIn("4.25", [t.text for t in root.iter(A + "t")])
        self.assertEqual(original, styles(root))
        with self.assertRaises(ValueError):
            editor.edit_cell(root, self.action)

    def test_empty_cell_round_trip_keeps_a_text_run_and_paragraph_end(self):
        para = self.table.cell(2, 1).text_frame.paragraphs[0]
        end = ET.SubElement(para._p, A + "endParaRPr", b="1")
        ET.SubElement(end, A + "ea", typeface="SimHei")
        root = slide_xml(self.deck)
        action = dict(self.action, row=3, before="", after=" ND ")
        editor.edit_cell(root, action)
        self.assertEqual(editor.cell_text(root, action), " ND ")
        literal = next(n for n in root.iter(A + "t") if n.text == " ND ")
        self.assertEqual(literal.get("{http://www.w3.org/XML/1998/namespace}space"), "preserve")
        props = literal.getparent().find(A + "rPr")
        self.assertEqual(props.get("b"), "1")
        self.assertEqual(props.find(A + "ea").get("typeface"), "SimHei")
        self.assertEqual(literal.getparent().getnext().tag, A + "endParaRPr")
        editor.edit_cell(root, dict(action, before=" ND ", after=""))
        self.assertEqual(editor.cell_text(root, action), "")

    def test_cell_boundaries_merged_continuation_and_field_lock(self):
        self.table.cell(2, 0).merge(self.table.cell(2, 1))
        para = self.table.cell(1, 1).text_frame.paragraphs[0]._p
        field = ET.SubElement(para, A + "fld", type="slidenum",
                              id="{A89AC993-6142-4D4A-BAD9-60D55FD22076}")
        ET.SubElement(field, A + "t").text = "8"
        root = slide_xml(self.deck)
        old = ET.tostring(root)
        for patch in ({"row": 0}, {"column": 3}, {"row": 3, "before": ""},
                      {"before": "4.2 mg/kg8"}, {"before": "4.2 mg/kg8", "after": "6\n7"}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                editor.edit_cell(root, dict(self.action, **patch))
            self.assertEqual(ET.tostring(root), old)
