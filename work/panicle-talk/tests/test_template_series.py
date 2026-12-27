"""Native template and comparative-chart checks using only synthetic field data."""
import copy
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Pt

from tests.test_native import talk


def treatment_chart(kind, count=2):
    columns = []
    for j, treatment in enumerate(("Irrigated", "Drought", "Recovery", "Rainfed")[:count]):
        points = [{"label": stage, "value": f"{i-j+.25:.2f}", "source": f"e{3*j+i+1}"}
                  for i, stage in enumerate(("Tillering", "Heading", "Flowering"))]
        columns.append({"name": treatment, "points": points})
    return {"type": kind, "unit": "t/ha", "series": columns}


def reopen_chart(chart):
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    talk.draw_chart(slide, (32, 90, 650, 310), chart)
    stream = io.BytesIO()
    deck.save(stream)
    return Presentation(stream).slides[0].shapes[0]


class ComparativeSeries(unittest.TestCase):
    def test_treatment_series_reopen_as_independent_workbook_columns(self):
        for kind in ("column", "bar", "line"):
            for n in (2, 4):
                with self.subTest(kind=kind, count=n):
                    spec = treatment_chart(kind, n)
                    shape = reopen_chart(spec)
                    proof = talk.inspect_chart(shape, spec)
                    self.assertTrue(proof["workbook_matches"])
                    self.assertEqual([s["workbook_column"] for s in proof["series"]], list("BCDE"[:n]))
                    self.assertEqual(proof["series"][1]["values"], ["-0.75", "0.25", "1.25"])
                    self.assertTrue(proof["axis"][0] < 0 < proof["axis"][1])
                    self.assertGreaterEqual(talk.inspect_contrast(shape.part.slide)["minimum_ratio"], 4.5)
                    if kind == "line":
                        self.assertTrue(shape.chart._element.xpath(".//c:lineChart"))
                        self.assertFalse(shape.chart._element.xpath(".//c:invertIfNegative"))
                    else:
                        self.assertFalse(any(s.invert_if_negative for s in shape.chart.series))

    def test_chart_plan_binds_both_series_and_stage_to_each_source(self):
        chart = treatment_chart("line")
        evidence = {}
        for series in chart["series"]:
            for point in series["points"]:
                cells = {"treatment": series["name"], "stage": point["label"],
                         "change": point["value"], "unit": "t/ha"}
                evidence[point["source"]] = {"file": "plots.csv", "locator": point["source"],
                                             "cells": cells, "text": ", ".join(cells.values())}
        page = {"kind": "chart", "title": "Yield changes differed by stage", "seconds": 30,
                "sources": list(evidence), "chart": chart}
        talk.validate({"pages": [page], "cover_layout": 1, "content_layout": 2})
        audit = talk.page_facts(page, {"evidence": evidence}, 2, "trial")
        self.assertEqual(len(audit["grounding"]), 6)
        wrong = chart["series"][1]["points"][1]
        self.assertEqual(wrong["value"], chart["series"][0]["points"][0]["value"])
        wrong["source"] = "e1"  # The number is real but belongs to another arm and stage.
        with self.assertRaises(talk.Review):
            talk.page_facts(page, {"evidence": evidence}, 2, "trial")

    def test_single_line_and_unsynchronized_or_unsafe_series(self):
        spec = treatment_chart("line")
        points = spec["series"][0]["points"]
        short = {"type": "line", "unit": spec["unit"], "points": points}
        self.assertEqual(talk.inspect_chart(reopen_chart(short), short)["values"], ["0.25", "1.25", "2.25"])
        for update in ({"name": "=A1"}, {"name": "Irrigated"}, {"unit": "kg/ha"},
                       {"points": list(reversed(points))}):
            invalid = copy.deepcopy(spec)
            invalid["series"][1].update(update)
            with self.subTest(change=update), self.assertRaises(ValueError):
                reopen_chart(invalid)

    def test_second_column_drift_independent_of_chart_cache(self):
        spec = treatment_chart("line")
        shape = reopen_chart(spec)
        part = talk._plot_book_part(shape.chart)
        dest = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(part.blob)) as src, zipfile.ZipFile(dest, "w") as out:
            for name in src.namelist():
                data = src.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    data = data.replace(b"<v>-0.75</v>", b"<v>0.75</v>")
                out.writestr(name, data)
        part.blob = dest.getvalue()
        with self.assertRaisesRegex(ValueError, "Workbook value differs at C2"):
            talk.inspect_chart(shape, spec)

    def test_second_series_format_and_legend_tampering(self):
        for kind, xpath in (("bar", ".//c:ser[2]/c:dPt/c:invertIfNegative"),
                            ("line", ".//c:ser[2]/c:spPr/a:ln/a:solidFill/a:srgbClr")):
            spec = treatment_chart(kind)
            shape = reopen_chart(spec)
            shape.chart._element.xpath(xpath)[0].set("val", "1" if kind == "bar" else "FFFFFF")
            with self.assertRaises((ValueError, talk.Review)):
                talk.inspect_chart(shape, spec)
        saved = reopen_chart(treatment_chart("column"))
        saved.chart._element.xpath(".//c:legend/c:txPr//a:srgbClr")[0].set("val", "FFFFFF")
        with self.assertRaisesRegex(talk.Review, "WCAG"):
            talk.inspect_contrast(saved.part.slide)


class TemplateSafety(unittest.TestCase):
    def setUp(self):
        talk.office()
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "field-station.pptx"
        base = Presentation()
        sample = base.slides.add_slide(base.slide_layouts[0])
        sample.shapes.title.text = "REMOVE THIS SAMPLE"
        # Add a real master band and a layout-side badge, then reserve a taller footer.
        for i, (owner, bounds) in enumerate(((base.slide_master, (0, 0, 720, 36)),
                                              (base.slide_layouts[1], (641, 0, 79, 540)))):
            glyph = sample.shapes.add_shape(MSO_SHAPE.RECTANGLE, *(Pt(v) for v in bounds))
            glyph.name = "Station artwork"
            node = copy.deepcopy(glyph._element)
            node.xpath("./p:nvSpPr/p:cNvPr")[0].set("id", str(104+i))
            owner.shapes._spTree.append(node)
        layout = base.slide_layouts[1]
        next(p for p in layout.placeholders if p.placeholder_format.idx == 11).top = Pt(460)
        layout.placeholders[0].text_frame.paragraphs[0].runs[0].font.name = "Georgia"
        base.save(self.file)
        self.profile = talk.profile_template(self.file)
        self.index = {"templates": {self.file.name: self.profile}, "files": {}, "warnings": []}
        self.plan = {"template": self.file.name, "duration": 60, "pages": [
            {"kind": kind, "seconds": 30, "sources": ["e1"], "title": title,
             "bullets": ["Water supply at flowering."], "notes": {"explain": "Explain the field treatment.",
              "guide": "Follow the irrigation schedule.", "transition": "Check the trial conditions."}}
            for kind, title in (("cover", "Rice trial"), ("claim", "Water supply differed between plots"))]}
        self.facts = [{"prior": {}, "citations": {"e1": {"file": "rice.txt", "locator": "line 1"}}}]*2

    def make(self):
        result, specs, canvas = talk.compile_talk(self.root, self.root, self.plan, self.index, self.facts)
        audit = talk.inspect_deck(result, self.plan, self.index, self.facts, specs, canvas, "case-x")
        return result, audit

    def test_master_bytes_slots_font_and_footer_are_preserved(self):
        self.assertEqual((self.profile["cover_layout"], self.profile["content_layout"]), (1, 2))
        layout = self.profile["layouts"][1]
        for key in ("title", "body", "footer"):
            self.assertTrue(layout["placeholder_map"][key])
        self.assertEqual({s["origin"] for s in layout["decorations"]}, {"master", "layout"})
        result, audit = self.make()
        with zipfile.ZipFile(io.BytesIO(result)) as saved:
            locked = talk.template_members(self.root, self.plan)
            for name, source in locked.items():
                self.assertEqual(saved.read(name), source, name)
        deck = Presentation(io.BytesIO(result))
        for page, slide in zip(audit["pages"], deck.slides):
            self.assertTrue(page["template_safe"] and page["template_locked"])
            self.assertEqual(page["layout_name"], slide.slide_layout.name)
            self.assertNotIn("art/ground", [s.name for s in slide.shapes])
            self.assertNotIn("REMOVE THIS SAMPLE", slide._element.xml)
            self.assertGreaterEqual(page["contrast"]["minimum_ratio"], 4.5)
            for box in page["wireframe"]:
                x, y, w, h = box["bounds_pt"]
                self.assertGreaterEqual(y, 40)
                if page["page"] == 2:
                    self.assertLessEqual(y+h, 456.01)
                    self.assertLessEqual(x+w, 637.01)
        title = next(s for s in deck.slides[1].shapes if s.name == "text/title")
        self.assertEqual(title.text_frame.paragraphs[0].runs[0].font.name, "Georgia")

    def test_legacy_role_and_page_layout_selection_and_missing_slots(self):
        self.plan["layout"] = 7
        _, audit = self.make()
        self.assertEqual([p["layout_number"] for p in audit["pages"]], [7, 7])
        self.assertTrue(any("field-station.pptx Page 2" in msg for msg in audit["warnings"]))
        self.assertEqual(self.index["warnings"], [])
        self.plan.update(cover_layout=1, content_layout=2)
        self.plan["pages"][1]["layout"] = 4
        _, audit = self.make()
        self.assertEqual([p["layout_number"] for p in audit["pages"]], [1, 4])

    def test_unusable_canvas_identifies_affected_page(self):
        self.profile["layouts"][1]["usable"] = False
        with self.assertRaisesRegex(talk.Review, "Page 2") as failure:
            self.make()
        self.assertEqual(failure.exception.page, 2)


if __name__ == "__main__":
    unittest.main()
