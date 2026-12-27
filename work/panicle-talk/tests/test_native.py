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


import importlib.util
import io
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

try:
    from pptx import Presentation
except ImportError as exc:
    raise RuntimeError("Install python-pptx to exercise native charts") from exc


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "panicle_talk.py"
MODULE = importlib.util.spec_from_file_location("panicle_chart_checks", ENTRY)
talk = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(talk)


def assay(values, kind="bar"):
    names = ("Drought", "Heat", "Irrigated", "Low nitrate")
    return {"type": kind, "unit": "t/ha", "points": [
        {"label": names[i], "value": token, "source": f"e{i+1}"} for i, token in enumerate(values)
    ]}


class NativeCropCharts(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(crop_workspace()))
        self.path = directory / "grain-yield.pptx"

    def reopen(self, chart):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        talk.draw_chart(slide, (30, 112, 660, 290), chart)
        deck.save(self.path)
        return Presentation(self.path).slides[0].shapes[0]

    def test_negative_positive_and_zero_yield_changes(self):
        for kind in ("column", "bar"):
            for tokens in (("−2.40", "0", "0.75"), ("-1.2", "-4.5"), ("0", "0"), ("4.1", "5.3")):
                with self.subTest(kind=kind, readings=tokens):
                    spec = assay(tokens, kind)
                    saved = self.reopen(spec)
                    audit = talk.inspect_chart(saved, spec)
                    expected = [Decimal(token.replace("−", "-")) for token in tokens]
                    self.assertEqual(list(map(Decimal, audit["values"])), expected)
                    self.assertTrue(audit["workbook_matches"])
                    self.assertLessEqual(audit["axis"][0], min(0, *expected))
                    self.assertGreaterEqual(audit["axis"][1], max(0, *expected))
                    self.assertFalse(saved.chart.series[0].invert_if_negative)
                    flags = saved.chart._element.xpath(".//c:invertIfNegative")
                    self.assertEqual([flag.get("val") for flag in flags], ["0"] * (1 + len(tokens)))

    def test_negative_labels_need_a_real_gutter_and_outer_category_text(self):
        spec = assay(("-4.8", "1.2"))
        saved = self.reopen(spec)
        offsets = saved.chart._element.xpath(".//c:catAx/c:lblOffset")
        self.assertGreaterEqual(int(offsets[0].get("val")), 150)
        offsets[0].set("val", "0")
        with self.assertRaisesRegex((talk.Review, ValueError), "margin"):
            talk.inspect_chart(saved, spec)

    def test_unfit_small_text_rolls_back_without_inserting_a_shape(self):
        talk.office()
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        talk.place_text(slide, "trial", "Wheat yield", (20, 30, 240, 60), 20)
        snapshot = slide._element.xml
        with self.assertRaisesRegex(talk.Review, "10 pt"):
            talk.place_text(slide, "new", "Flowering", (20, 100, 40, 10), 14, minimum=3)
        self.assertEqual(slide._element.xml, snapshot)

    def test_small_gas_exchange_rates_have_distinct_scientific_ticks(self):
        spec = assay(("1.20E-5", "-3.12E-6"), "column")
        spec["unit"] = "mol CO₂ m⁻² s⁻¹"
        spec["points"][0]["label"] = "水稻 001"
        saved = self.reopen(spec)
        audit = talk.inspect_chart(saved, spec)
        self.assertEqual(audit["unit"], spec["unit"])
        self.assertEqual(audit["labels"][0], "水稻 001")
        self.assertEqual(Decimal(audit["values"][1]), Decimal("-3.12E-6"))
        self.assertIn("0.0E+00", saved.chart.value_axis.tick_labels.number_format)

    def test_chart_cache_and_cell_link_are_audited_separately(self):
        spec = assay(("-0.25", "1.50"))
        for xpath, attr, token in (
            (".//c:ser/c:val/c:numRef/c:numCache/c:pt/c:v", None, "0.25"),
            (".//c:ser/c:cat/c:strRef/c:strCache/c:pt/c:v", None, "Irrigated"),
            (".//c:ser/c:val/c:numRef/c:f", None, "Sheet1!$C$2:$C$3"),
            (".//c:ser/c:invertIfNegative", "val", "1"),
            (".//c:dPt/c:invertIfNegative", "val", "1"),
            (".//c:valAx/c:scaling/c:min", "val", "0"),
            (".//c:dLbls/c:numFmt", "formatCode", "0;0;0"),
        ):
            with self.subTest(element=xpath):
                shape = self.reopen(spec)
                element = shape.chart._element.xpath(xpath)[0]
                if attr:
                    element.set(attr, token)
                else:
                    element.text = token
                with self.assertRaises(ValueError):
                    talk.inspect_chart(shape, spec)

    def test_signed_workbook_edit_fails_even_with_unchanged_chart_cache(self):
        spec = assay(("-0.25", "1.50"))
        self.reopen(spec)
        with zipfile.ZipFile(self.path) as deck:
            outer = {key: deck.read(key) for key in deck.namelist()}
        embedded, = [key for key in outer if key.endswith(".xlsx")]
        revised = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(outer[embedded])) as workbook, zipfile.ZipFile(revised, "w") as dest:
            for name in workbook.namelist():
                data = workbook.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    self.assertIn(b"<v>-0.25</v>", data)
                    data = data.replace(b"<v>-0.25</v>", b"<v>0.25</v>")
                dest.writestr(name, data)
        outer[embedded] = revised.getvalue()
        with zipfile.ZipFile(self.path, "w") as dest:
            for name, data in outer.items():
                dest.writestr(name, data)
        shape = Presentation(self.path).slides[0].shapes[0]
        self.assertEqual(shape.chart.series[0].values, (-.25, 1.5))
        with self.assertRaisesRegex(ValueError, "Workbook value differs at B2"):
            talk.inspect_chart(shape, spec)

    def test_precision_loss_and_formula_categories_block_creation(self):
        for token in ("-1.1234567890123456", "1e999", "NA", "NaN", "1,20"):
            with self.subTest(token=token), self.assertRaises(ValueError):
                self.reopen(assay((token, "4.12")))
        spec = assay(("0", "2"))
        spec["points"][1]["label"] = "=A2"
        with self.assertRaises(ValueError):
            self.reopen(spec)

    def test_saved_color_pairs_and_border_tampering_are_measured(self):
        talk.office()
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        talk.block(slide, "ground", (0, 0, 720, 540), "FFFFFF")
        talk.block(slide, "panel0", (20, 60, 590, 120), "193746")
        talk.place_text(slide, "flag", "Wheat at heading", (40, 70, 460, 60), 20, "FFFFFF")
        plan = {"headers": ["Cultivar", "SPAD"], "rows": [["001", 32], ["002", 41]]}
        talk.draw_table(slide, (30, 200, 580, 225), plan)
        deck.save(self.path)
        slide = Presentation(self.path).slides[0]
        self.assertGreaterEqual(talk.inspect_contrast(slide)["minimum_ratio"], 4.5)
        run = slide.shapes[2].text_frame.paragraphs[0].runs[0]
        run.font.color.rgb = talk.RGBColor.from_string("223B43")
        with self.assertRaisesRegex(talk.Review, "WCAG"):
            talk.inspect_contrast(slide)
        run.font.color.rgb = talk.RGBColor.from_string("FFFFFF")
        frame = slide.shapes[3]
        frame.table.cell(1, 1).text_frame.paragraphs[0].runs[0].font.color.rgb = talk.RGBColor.from_string("999999")
        with self.assertRaisesRegex(talk.Review, "WCAG"):
            talk.inspect_contrast(slide)
        frame.table.cell(1, 1)._tc.xpath("./a:tcPr/a:lnR")[0].set("w", "12700")
        with self.assertRaisesRegex(talk.Review, "rule"):
            talk.inspect_table(frame, plan)

    def test_wcag_threshold_uses_unrounded_srgb_and_chart_label_fills(self):
        self.assertAlmostEqual(talk.contrast_ratio("000000", "FFFFFF"), 21)
        self.assertGreater(talk.contrast_ratio("767676", "FFFFFF"), 4.5)
        self.assertLess(talk.contrast_ratio("777777", "FFFFFF"), 4.5)
        saved = self.reopen(assay(("-3.2", "0.7")))
        slide = saved.part.slide
        self.assertEqual(len(talk.inspect_contrast(slide)["checks"]), 3)
        saved.chart._element.xpath(".//c:dLbls/c:txPr//a:srgbClr")[0].set("val", "A2B396")
        with self.assertRaisesRegex(talk.Review, "WCAG"):
            talk.inspect_contrast(slide)


if __name__ == "__main__":
    unittest.main()
