import sys
sys.dont_write_bytecode = True

import importlib.util
import io
import json
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

try:
    from lxml import etree as ET
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
except ImportError as exc:
    raise RuntimeError("Install python-pptx and lxml for the chart workbook tests") from exc


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "scion_revision.py"
SPEC = importlib.util.spec_from_file_location("scion_workbook_checks", ENTRY)
revision = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(revision)
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def read_members(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def archive(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as book:
        for name, content in members.items():
            book.writestr(name, content)
    return buffer.getvalue()


class IrrigationWorkbook(unittest.TestCase):
    def setUp(self):
        deck = Presentation()
        page = deck.slides.add_slide(deck.slide_layouts[6])
        data = CategoryChartData()
        data.categories = ["Drought", "Irrigation", "Heat"]
        data.add_series("SPAD change", (-1.2, 3.14, 8.6))
        data.add_series("SPAD reference", (14, 15, 19))
        page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(35), Pt(80), Pt(600), Pt(310), data)
        stream = io.BytesIO()
        deck.save(stream)
        self.parts = read_members(stream.getvalue())
        self.chart = "ppt/charts/chart1.xml"
        self.book = next(name for name in self.parts if name.endswith(".xlsx"))
        self.sheet = "xl/worksheets/sheet1.xml"
        self.edit = {"series": 1, "point": 2, "before": "3.140", "after": "−0.72"}

    def patch(self):
        return revision.change_point(self.parts, self.chart, self.edit)

    def inspect(self):
        return revision.audit_point(self.parts, self.chart, self.edit)

    def modify_cell(self, decoy):
        workbook = read_members(self.parts[self.book])
        sheet = ET.fromstring(workbook[self.sheet])
        cell = sheet.find(".//" + X + "c[@r='B3']")
        decoy(cell)
        workbook[self.sheet] = ET.tostring(sheet)
        self.parts[self.book] = archive(workbook)

    def test_percent_encoded_internal_workbook_path(self):
        owner = "ppt/charts/chart1.xml"
        self.assertEqual(revision.resolve_target(owner, "../embeddings/Leaf%20%CE%BCg.xlsx"),
                         "ppt/embeddings/Leaf μg.xlsx")
        for path in ("../../%2E%2E/escape", "%5Csheet", "%GG", "drive%3Awork"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                revision.resolve_target(owner, path)

    def test_signed_edit_keeps_chart_styling_and_other_workbook_members(self):
        original = dict(self.parts)
        original_book = read_members(original[self.book])
        evidence = self.patch()
        self.assertEqual(evidence["cell"], "B3")
        self.assertEqual(evidence, json.loads(json.dumps(self.inspect())))
        self.assertEqual({n for n in self.parts if original[n] != self.parts[n]}, {self.chart, self.book})
        final_book = read_members(self.parts[self.book])
        self.assertEqual({n for n in final_book if original_book[n] != final_book[n]}, {self.sheet})
        for before, after in ((original_book[self.sheet], final_book[self.sheet]),
                              (original[self.chart], self.parts[self.chart])):
            expected = ET.fromstring(before.replace(b">3.14<", b">-0.72<", 1))
            self.assertEqual(ET.tostring(ET.fromstring(after), method="c14n"), ET.tostring(expected, method="c14n"))
        charts = Presentation(io.BytesIO(archive(self.parts))).slides[0].shapes[0].chart
        self.assertEqual(list(charts.series[0].values), [-1.2, -.72, 8.6])
        self.assertEqual(list(charts.series[1].values), [14, 15, 19])

    def test_separate_series_and_scientific_values(self):
        self.patch()
        first = self.edit
        self.edit = {"series": 2, "point": 3, "before": "19", "after": "1.005e-5"}
        self.assertEqual(self.patch()["cell"], "C4")
        self.assertEqual(Decimal(self.inspect()["after"]), Decimal("0.00001005"))
        self.edit = first
        self.assertEqual(self.inspect()["cell"], "B3")

    def test_quoted_sheet_horizontal_range_and_nonstandard_sheet_path(self):
        workbook = read_members(self.parts[self.book])
        workbook["xl/workbook.xml"] = workbook["xl/workbook.xml"].replace(b'Sheet1', b"Rice's Trial")
        refs = "xl/_rels/workbook.xml.rels"
        workbook[refs] = workbook[refs].replace(b"worksheets/sheet1.xml", b"worksheets/leaf.xml")
        sheet = ET.fromstring(workbook.pop(self.sheet))
        data = sheet.find(X + "sheetData")
        row = ET.SubElement(data, X + "row", r="9")
        for col, value in zip(("Z", "AA", "AB"), ("-1.2", "3.14", "8.6")):
            field = ET.SubElement(row, X + "c", r=col+"9", t="n")
            ET.SubElement(field, X + "v").text = value
        workbook["xl/worksheets/leaf.xml"] = ET.tostring(sheet)
        self.parts[self.book] = archive(workbook)
        self.parts[self.chart] = self.parts[self.chart].replace(b"Sheet1!", b"'Rice''s Trial'!").replace(
            b"$B$2:$B$4", b"$Z$9:$AB$9")
        record = self.patch()
        self.assertEqual(record, self.inspect())
        self.assertEqual((record["worksheet"], record["cell"]), ("Rice's Trial", "AA9"))
        self.assertEqual(record["worksheet_part"], "xl/worksheets/leaf.xml")
        final = read_members(self.parts[self.book])
        self.assertIn(b">-0.72<", final[record["worksheet_part"]])

    def test_changed_chart_and_workbook_are_checked_separately(self):
        self.patch()
        correct = dict(self.parts)
        self.parts[self.chart] = correct[self.chart].replace(b">-0.72<", b">0.72<")
        with self.assertRaises(ValueError):
            self.inspect()
        self.parts = dict(correct)
        self.modify_cell(lambda cell: setattr(cell.find(X + "v"), "text", "0.72"))
        with self.assertRaises(ValueError):
            self.inspect()

    def test_precondition_and_formula_do_not_partially_update_the_chart(self):
        pristine = dict(self.parts)
        for change in (lambda cell: ET.SubElement(cell, X + "f", t="normal"),
                       lambda cell: cell.set("t", "s"),
                       lambda cell: setattr(cell.find(X + "v"), "text", "3.15")):
            self.parts = dict(pristine)
            self.modify_cell(change)
            before = dict(self.parts)
            with self.assertRaises(ValueError):
                self.patch()
            self.assertEqual(before, self.parts)
        self.parts = dict(pristine)
        self.edit["before"] = "3.1"
        with self.assertRaises(ValueError):
            self.patch()
        self.assertEqual(pristine, self.parts)

    def test_ambiguous_ranges_external_targets_and_unsafe_precision(self):
        pristine = dict(self.parts)
        for address in (b"Sheet1!$B$2:$C$4", b"Sheet1!$B$2:$B$3", b"Sheet1!$C$2:$C$4",
                        b"'[Other.xlsx]Sheet1'!B2:B4", b"SUM(Sheet1!B2:B4)"):
            with self.subTest(formula=address):
                self.parts = dict(pristine)
                self.parts[self.chart] = pristine[self.chart].replace(b"Sheet1!$B$2:$B$4", address)
                with self.assertRaises(ValueError):
                    self.patch()
        rel = "ppt/charts/_rels/chart1.xml.rels"
        self.parts = dict(pristine)
        self.parts[rel] = pristine[rel].replace(b'Target="', b'TargetMode="External" Target="')
        with self.assertRaises(ValueError):
            self.patch()
        self.parts = dict(pristine)
        for amount in ("2.718281828459045", "NaN", "=A1+3", "1e-500", "1,25", "3.14"):
            with self.subTest(amount=amount):
                self.edit["after"] = amount
                with self.assertRaises(ValueError):
                    self.patch()
                self.assertEqual(self.parts, pristine)

    def test_array_formula_applies_to_every_cell_in_its_range(self):
        book = read_members(self.parts[self.book])
        sheet = ET.fromstring(book[self.sheet])
        grid = sheet.find(X + "sheetData")
        base = next(cell for cell in grid.iter(X+"c") if cell.get("r") == "B2")
        ET.SubElement(base, X+"f", t="array", ref="B2:B4").text = "A2:A4*2"
        book[self.sheet] = ET.tostring(sheet)
        self.parts[self.book] = archive(book)
        before = dict(self.parts)
        with self.assertRaisesRegex(ValueError, "array formula"):
            self.patch()
        self.assertEqual(before, self.parts)
