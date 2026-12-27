"""Three actual, serialized Impress exports across two four-slide research decks."""
import contextlib
import copy
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from lxml import etree as ET
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Pt

ENTRY = Path(__file__).resolve().parents[1] / "engine" / "trellis_layout.py"
E = runpy.run_path(str(ENTRY))
A, P, C, R = (E[k] for k in ("A", "P", "C", "R"))


def read(path):
    return json.loads(path.read_bytes())


def clear_bg(owner):
    base = owner._element.find(P+"cSld")
    for bg in base.findall(P+"bg"):
        base.remove(bg)
    return base


def fill(owner, tag):
    body = clear_bg(owner)
    bg = ET.Element(P+"bg")
    body.insert(0, bg)
    return ET.SubElement(ET.SubElement(bg, P+"bgPr"), A+tag)


class InstitutionRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Both first passes are real Impress inputs in a single serial batch. The
        # CLI must reproduce each input byte-for-byte to consume its matching PDF.
        E["libraries"]()
        cls.proof = E["helper"]("deck_proof")
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        root = stack.enter_context(E["delivery"].crop_workspace())
        cls.profile = root / "profile"
        cls.scenarios = {}
        initial = []
        for name in ("dark", "band"):
            trial = cls()
            trial.prepare(root / name)
            plan = getattr(trial, "prepare_" + name)() or {}
            trial.template.save(trial.raw / "template.pptx")
            trial.source.save(trial.raw / "source.pptx")
            if plan:
                trial.work.mkdir()
                (trial.work/"adapt_spec.json").write_bytes(json.dumps(plan).encode())
            inputs = E["survey"](trial.raw)
            case, _ = E["delivery"].input_context(trial.raw, inputs)
            spec, _ = E["choose"](trial.raw, case, inputs, set(), choice=plan)
            blob, pages = E["build"](trial.raw, spec, case["case_id"])
            E["audit"](trial.raw, spec, case["case_id"], blob, pages)
            initial.append(blob)
            cls.scenarios[name] = trial
        cls.first_pass = cls.proof.export_pdfs(initial, root, cls.profile)
        if len(cls.first_pass) != 2:
            raise AssertionError("Expected two distinct Office exports")

    def prepare(self, folder):
        folder.mkdir()
        self.raw, self.work, self.out = (folder/name for name in ("input", "work", "output"))
        self.raw.mkdir()
        self.source, self.template = Presentation(), Presentation()
        self.source.slide_width = Pt(960)
        self.pages = []
        for i, heading in enumerate(("Wheat at heading", "Yield rose by 12% at 40 kg/ha",
                                     "Cultivar response", "Change in grain yield")):
            slide = self.source.slides.add_slide(self.source.slide_layouts[0 if not i else 1])
            self.pages.append(slide)
            slide.shapes.title.text = heading
        self.pages[0].placeholders[1].text = "Crop science institute"
        self.pages[1].placeholders[1].text = "Irrigated plots reached 6.8 t/ha."

    def migrate(self, scenario, expected):
        trial = self.scenarios[scenario]
        self.raw, self.work, self.out = trial.raw, trial.work, trial.out
        args = [str(ENTRY), "run", "--input", str(self.raw), "--work", str(self.work), "--output", str(self.out)]
        stderr, exports = io.StringIO(), []
        office = self.proof.export_pdfs

        def batch(blobs, work):
            blob, = blobs
            exports.append(blob)
            if len(exports) == 1:
                key = self.proof.sha(blob)
                self.assertIn(key, self.first_pass, "CLI input differed from the real Office batch")
                return {key: self.first_pass[key]}
            return office(blobs, work, self.profile)

        with patch.object(sys, "argv", args), patch.object(self.proof, "export_pdfs", batch), \
                patch.dict(E["visual_review"].__globals__, deck_proof=self.proof), \
                contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            status = E["main"]()
        review = read(self.work/"render_review.json") if (self.work/"render_review.json").exists() else {}
        summary = (stderr.getvalue(), review.get("warnings"), [p["defects"] for p in review.get("pages", [])],
                   review.get("repair_history"))
        self.assertEqual(status, 0, summary)
        self.assertTrue(review["rendered"], summary)
        self.assertEqual(len(exports), expected, summary)
        self.assertTrue((self.out/"slides.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertEqual(read(self.out/"result.json")["status"], "completed")
        audit = read(self.out/"transfer_audit.json")
        self.assertEqual(audit["repair_history"], review["repair_history"])
        self.assertGreaterEqual(audit["render_min_contrast"], 4.5)
        self.assertEqual(audit["summary"]["low_contrast_cells"], 0)
        self.assertEqual(audit["summary"]["low_contrast_spans"], 0)
        self.assertEqual(audit["summary"]["overlapping_lines"], 0)
        self.assertIn("PDF min", (self.out/"transfer_report.md").read_text(encoding="utf-8"))
        original = E["archive"]((self.raw/"template.pptx").read_bytes())
        output = E["archive"](exports[-1])
        for key in E["locks"](original):
            self.assertEqual(original[key], output[key], key)
        return exports, audit, review

    def prepare_dark(self):
        master = self.template.slide_master
        ET.SubElement(fill(master, "solidFill"), A+"srgbClr", val="122739")
        donor = Presentation()
        label = donor.slides.add_slide(donor.slide_layouts[6]).shapes.add_textbox(Pt(0), Pt(0), Pt(720), Pt(20))
        label.text = "Faculty of crop science"
        label.text_frame.margin_top = Pt(0)
        label.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
        label.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string("394955")
        label._element.find(".//"+P+"cNvPr").set("id", "800")
        master.shapes._spTree.append(copy.deepcopy(label._element))
        table = self.pages[2].shapes.add_table(3, 2, Pt(30), Pt(130), Pt(660), Pt(380)).table
        for j, row in enumerate((("Cultivar", "Yield (t/ha)"), ("Spring", "6.8"), ("Winter", "5.7"))):
            for i, val in enumerate(row):
                table.cell(j, i).text = val
        self.assertIsNotNone(table._tbl.find(".//"+A+"tableStyleId"))
        data = CategoryChartData()
        data.categories = ["Spring", "Winter"]
        data.add_series("Yield (t/ha)", [6.8, -1.1])
        original = self.pages[3].shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(80), Pt(160),
                                                 Pt(620), Pt(280), data)
        original.chart.has_legend = True
        original.chart.has_title = True
        original.chart.chart_title.text_frame.text = "Yield by cultivar"
        original.chart.font.color.rgb = RGBColor(0, 0, 0)
        panel = ET.SubElement(original.chart._element, C+"spPr")
        ET.SubElement(ET.SubElement(panel, A+"solidFill"), A+"srgbClr", val="FFFFFF")
        self.original = original

    def test_dark_four_by_three_with_frozen_low_contrast_banner(self):
        original = self.scenarios["dark"].original
        decks, audit, review = self.migrate("dark", 1)
        pages = audit["pages"]
        self.assertEqual([p["layout_name"] for p in pages], ["Title Slide"] + ["Title and Content"]*3)
        self.assertEqual([p["role"] for p in pages], ["cover", "content", "table", "chart"])
        self.assertGreaterEqual(pages[0]["title_pt"], 36)
        self.assertGreater(pages[0]["title_pt"], pages[1]["title_pt"])
        self.assertTrue(any("Faculty" in w for w in review["inherited_render_warnings"]))
        self.assertTrue(any("Faculty" in w for w in read(self.out/"result.json")["warnings"]))
        result = Presentation(io.BytesIO(decks[-1]))
        self.assertAlmostEqual(result.slide_width / result.slide_height, 4/3)
        frame = next(s for s in result.slides[2].shapes if s.has_table)
        E["check_rules"](frame.table._tbl)
        self.assertLess(frame.height.pt, 160)
        self.assertTrue(all(34 <= row.height.pt <= 52 for row in frame.table.rows))
        self.assertIsNone(frame.table._tbl.find(".//"+A+"tableStyleId"))
        chart = next(s for s in result.slides[3].shapes if s.has_chart)
        self.assertEqual(E["chart_binding"](original), E["chart_binding"](chart))
        self.assertEqual(original.chart.part.chart_workbook.xlsx_part.blob,
                         chart.chart.part.chart_workbook.xlsx_part.blob)
        cells = [s for s in review["pages"][2]["spans"] if "cell" in s]
        self.assertEqual(len({tuple(s["cell"]) for s in cells}), 6)
        labels = [s for s in review["pages"][3]["spans"] if chart.shape_id in s["shape_ids"]]
        self.assertTrue(any("Spring" in s["text"] for s in labels))
        self.assertTrue(all(s["contrast"] >= 4.5 for s in labels+cells))

    def prepare_band(self):
        self.pages[2].placeholders[1].text = "Plot area 20 m2"
        self.pages[3].placeholders[1].text = "Yield increased after irrigation."
        clear_bg(self.template.slide_master)
        first, second, _, fourth = [self.template.slide_layouts[i] for i in (0, 1, 5, 3)]
        gradient = fill(first, "gradFill")
        stops = ET.SubElement(gradient, A+"gsLst")
        for pos, color in ((0, "102438"), (45000, "25465A"), (100000, "16303D")):
            ET.SubElement(ET.SubElement(stops, A+"gs", pos=str(pos)), A+"srgbClr", val=color)
        ET.SubElement(gradient, A+"lin", ang="5400000", scaled="1")
        scheme = ET.SubElement(fill(second, "solidFill"), A+"schemeClr", val="accent1")
        ET.SubElement(scheme, A+"lumMod", val="75000")
        ET.SubElement(scheme, A+"tint", val="20000")
        image = Image.new("RGB", (1440, 1080), "#14273B")
        ImageDraw.Draw(image).rectangle((0, 0, 1439, 230), fill="#D0D8E7")
        stream = io.BytesIO()
        image.save(stream, "PNG")
        stream.seek(0)
        _, rid = fourth.part.get_or_add_image_part(stream)
        photo = fill(fourth, "blipFill")
        ET.SubElement(photo, A+"blip").set(R+"embed", rid)
        ET.SubElement(ET.SubElement(photo, A+"stretch"), A+"fillRect")
        return {"layouts": [1, 2, 6, 4]}

    def test_local_band_repairs_only_fourth_slide(self):
        decks, audit, review = self.migrate("band", 2)
        self.assertEqual([p["background_type"] for p in audit["pages"]], ["gradient", "solid", "solid", "image"])
        self.assertEqual(audit["pages"][2]["background"], "FFFFFF")
        self.assertEqual(len(audit["pages"][0]["background_luminance_range"]), 2)
        trial, = review["repair_history"]
        self.assertEqual(trial["pages"], [4])
        self.assertTrue(trial["zero_regression"] and review["zero_regression"] and trial["accepted"])
        self.assertLess(trial["before_min_contrast"], 4.5)
        self.assertEqual(trial["after_defects"], 0)
        self.assertGreaterEqual(trial["after_min_contrast"], 4.5)
        for n in ("1", "2", "3"):
            self.assertEqual(trial["before_pixels_sha256"][n], trial["after_pixels_sha256"][n])
        before, after = map(E["archive"], decks)
        self.assertEqual({k for k in before if before[k] != after[k]}, {"ppt/slides/slide4.xml"})
        for i, deck in enumerate(decks):
            title = Presentation(io.BytesIO(deck)).slides[3].shapes.title
            self.assertEqual(title._element.find(P+"spPr/"+A+"solidFill") is not None, i == 1)
