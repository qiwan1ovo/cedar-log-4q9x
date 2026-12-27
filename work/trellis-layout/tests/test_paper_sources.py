"""Offline research intake, native composition and source checks without Office startup."""
import contextlib
import io
import json
import runpy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pptx import Presentation

try:
    import pymupdf as fitz
except ImportError:
    import fitz

sys.dont_write_bytecode = True
BASE = Path(__file__).resolve().parents[1]
ENTRY = BASE / "engine" / "trellis_layout.py"
ENGINE = runpy.run_path(str(ENTRY))
A = ENGINE["A"]


def read(path):
    return json.loads(path.read_bytes())


class PaperSources(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="crop_")))
        self.raw, self.work, self.out = [root / n for n in ("input", "work", "output")]
        self.raw.mkdir()
        self.fast = stack.enter_context(patch.object(shutil, "which", return_value=None))
        self.process = stack.enter_context(patch("subprocess.run", side_effect=AssertionError("Unexpected export")))
        self.addCleanup(self.process.assert_not_called)
        (self.raw / "case.json").write_bytes(b'{"case_id":"FIELD-027"}')
        (self.raw / "task.md").write_bytes(b"Prepare the spring trial.")
        (self.raw / "trial.md").write_bytes("# 抽穗期\n图 2 生物量\n增产 12.5%。".encode())
        (self.raw / "trial.txt").write_bytes(b"Nursery results\nTable 3. Samples\n5.8 t/ha")
        (self.raw / "trial.tex").write_bytes(
            br"\section{Water}\input{unavailable}\begin{table}\caption{Irrigation depth}\end{table} 40 mm")
        with fitz.open() as doc:
            doc.new_page(width=320, height=240).insert_text((32, 36), "Heading date", fontsize=20)
            page = doc.new_page(width=320, height=240)
            page.insert_text((20, 24), "Figure 1. Wheat in spring")
            page.insert_text((20, 44), "Mean yield 6.3 t/ha")
            page.draw_rect(fitz.Rect(25, 65, 226, 147), color=(.1, .5, .1), fill=(.5, .85, .4))
            doc.set_toc([[1, "Heading date", 1], [1, "Yield response", 2]])
            doc.save(self.raw / "paper.pdf")
        for suffix, fill in (("png", "#2D533A"), ("bmp", "#C38F3A")):
            Image.new("RGB", (120, 75), fill).save(self.raw / ("plot." + suffix))
        self.template = self.raw / "template.pptx"
        Presentation().save(self.template)
        ENGINE["libraries"]()

    def command(self, verb):
        argv = [ENTRY, verb, "--source", self.raw, "--scratch", self.work, "--publish", self.out]
        log = io.StringIO()
        with patch.object(sys, "argv", list(map(str, argv))), contextlib.redirect_stderr(log):
            status = ENGINE["main"]()
        receipt = self.out / "result.json"
        self.assertEqual(status, 0, (log.getvalue(), read(receipt) if receipt.exists() else None))

    def test_inventory_comparison_metric_cards_and_reproducible_source_evidence(self):
        before = ENGINE["survey"](self.raw)
        self.command("inspect")
        starter = read(self.work / "layout.starter.json")
        docs = starter["document_sources"]
        self.assertFalse(self.out.exists())
        self.assertEqual(docs["paper.pdf"]["pages"], 2)
        self.assertIn({"page": 2, "text": "Yield response"}, docs["paper.pdf"]["headings"])
        self.assertIn({"page": 2, "text": "Figure 1. Wheat in spring"}, docs["paper.pdf"]["captions"])
        self.assertIn({"page": 1, "text": "Irrigation depth"}, docs["trial.tex"]["captions"])
        self.assertEqual(docs["trial.md"]["headings"][0]["text"], "抽穗期")
        self.assertTrue(all(docs[n]["metrics"] for n in ("paper.pdf", "trial.tex", "trial.md", "trial.txt")))
        digest = (self.work / "layout_digest.md").read_text(encoding="utf-8")
        for clue in ("Table 3. Samples", "图 2 生物量", "6.3 t/ha", "40 mm", "12.5%"):
            self.assertIn(clue, digest)
        reference = [{"file": "paper.pdf", "page": 2, "figure": "Figure 1",
                      "conditions": "Irrigated", "uncertainty": "SE 0.3 t/ha"}]
        starter["pages"] = [
            {"title": "Spring wheat", "subtitle": "Station 1\nYear 2025", "notes": "Keep 6.3 ± 0.3 t/ha."},
            {"title": "Yield by treatment", "left": {"image": "/input/plot.bmp"},
             "right": {"table": {"headers": ["Plot", "Yield\n(t/ha)"], "rows": [["A", "6.3"], ["B", ""]]}},
             "metrics": [{"label": "Yield", "value": "6.3", "unit": "t/ha"},
                         {"label": "Response", "value": "12.5", "unit": "%"}],
             "provenance": reference},
            {"title": "Field conditions",
             "exhibits": [{"picture": {"file": "paper.pdf", "page": 2, "box": [16, 54, 236, 154]}},
                          {"image": "plot.png"}]},
            {"title": "Results at heading", "left": {"picture": "plot.png"}, "right": {"text": "6.3 t/ha"}}
        ]
        (self.work / "adapt_spec.json").write_bytes(ENGINE["packed"](starter))
        self.command("build")
        self.command("verify")
        self.assertEqual(ENGINE["survey"](self.raw), before)
        result = read(self.out / "result.json")
        self.assertTrue(any("plot.bmp" in warning and "PNG" in warning for warning in result["warnings"]))
        evidence = read(self.out / "evidence_map.json")
        self.assertEqual(evidence["slides"][1]["provenance"], reference)
        audit = read(self.out / "transfer_audit.json")["pages"]
        self.assertTrue(all(page["role"] == "comparison" for page in audit[1:]))
        self.assertIn(audit[1]["layout_name"], ("Two Content", "Comparison"))
        self.assertEqual(audit[1]["figure_sources"][0]["source_sha256"], before["plot.bmp"])
        self.assertEqual(audit[2]["figure_sources"][0]["box"], [16, 54, 236, 154])
        self.assertEqual(audit[2]["figure_sources"][1]["image_sha256"], before["plot.png"])
        self.assertLessEqual(max(error for page in audit for error in page["picture_error"]), .02)
        deck = Presentation(self.out / result["deck"])
        self.assertTrue(any(s.has_text_frame and s.text == "Station 1\nYear 2025" for s in deck.slides[0].shapes))
        self.assertEqual(deck.slides[0].notes_slide.notes_text_frame.text, "Keep 6.3 ± 0.3 t/ha.")
        table = next(s for s in deck.slides[1].shapes if s.has_table)
        self.assertEqual(table.table.cell(0, 1).text, "Yield\n(t/ha)")
        self.assertEqual(table.table.cell(2, 1).text, "")
        image = next(s for s in deck.slides[1].shapes if s._element.tag == ENGINE["P"]+"pic")
        self.assertLessEqual(image.left + image.width, table.left)
        self.assertEqual(image.image.ext, "png")
        crop = next(s for s in deck.slides[2].shapes if s._element.tag == ENGINE["P"]+"pic")
        self.assertEqual(crop.image.size, (660, 300))
        cards = [s for s in deck.slides[1].shapes if s.name.startswith("Metric ")]
        self.assertEqual(len(cards), 2)
        accent = ENGINE["palette"](deck.slides[1].slide_layout)["accent1"]
        for card in cards:
            self.assertEqual(str(card.fill.fore_color.rgb), accent)
            for run in card._element.iter(A+"r"):
                fg = run.find("./"+A+"rPr/"+A+"solidFill/"+A+"srgbClr").get("val")
                self.assertGreaterEqual(ENGINE["ratio"](fg, accent), 4.5)
        self.assertFalse(ENGINE["intersects"](ENGINE["box"](cards[0]), ENGINE["box"](cards[1])))

    def test_draftless_paper_replay_is_byte_identical(self):
        self.command("init")
        starter = read(self.work / "adapt_spec.json")
        self.assertIsNone(starter["draft"])
        self.assertEqual(starter["pages"], [])
        self.assertTrue(read(self.work / "template_inventory.json")["layouts"])
        starter["pages"] = [{"title": "Spring wheat", "subtitle": "Yield 6.3 t/ha",
                             "provenance": {"file": "paper.pdf", "page": 2}}]
        for mode in ("single", "multiple"):
            with self.subTest(mode=mode):
                if mode == "multiple":
                    Presentation().save(self.raw / "other_template.pptx")
                self.work = self.raw.with_name(mode + "-work")
                self.out = self.raw.with_name(mode + "-out")
                ENGINE["save"](self.work / "adapt_spec.json", starter)
                self.command("build")
                replay = self.out / "reproduce.py"
                scratch = self.raw.with_name(mode + "-scratch")
                publish = self.raw.with_name(mode + "-publish")
                argv = [replay, "--kit-home", BASE, "--source", self.raw,
                        "--scratch", scratch, "--publish", publish]
                with patch.object(sys, "argv", list(map(str, argv))):
                    self.assertEqual(runpy.run_path(str(replay))["main"](), 0)
                self.assertEqual(read(publish / "result.json")["status"], "completed")
                deck = read(self.out / "result.json")["deck"]
                self.assertEqual((publish / deck).read_bytes(), (self.out / deck).read_bytes())

    def test_missing_sources_and_invalid_boxes_are_rejected(self):
        for item in ({"provenance": {"file": "missing.pdf"}},
                     {"provenance": [{"source": "../paper.pdf"}]},
                     {"provenance": {"file": "paper.pdf", "page": 3}},
                     {"picture": {"file": "paper.pdf", "page": 0, "box": [1, 2, 30, 40]}},
                     {"image": {"file": "paper.pdf", "page": 1, "box": [30, 1, 20, 30]}},
                     {"picture": {"file": "paper.pdf", "page": 1, "box": [1, 1, 400, 90]}},
                     {"exhibits": ["a", "b", "c"]}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                ENGINE["compose_source"]({"pages": [item]}, self.template.read_bytes(), self.raw)

    def test_nested_native_charts_and_figures_keep_fingerprints(self):
        (self.raw / "water.csv").write_bytes(b"site,mm\nNorth,40\nSouth,50\n")
        for ext in ("tiff", "gif", "webp", "jpeg"):
            Image.new("RGB", (60, 80), "#3C7652").save(self.raw / ("crop." + ext))
        plan = {"pages": [
            {"title": "Water", "left": {"chart": {"file": "water.csv", "columns": ["site", "mm"]}},
             "right": {"chart": {"categories": ["A", "B"], "series": [{"name": "Dry", "values": [2, -1]}]}}},
            {"figures": ["crop.tiff", "crop.gif"]}, {"figures": ["crop.webp", "crop.jpeg"]}
        ]}
        deck, replay = [ENGINE["compose_source"](plan, self.template.read_bytes(), self.raw) for _ in range(2)]
        def bindings(value):
            return [ENGINE["chart_binding"](s) for s in value.slides[0].shapes if s.has_chart]
        self.assertEqual(len(bindings(deck)), 2)
        self.assertEqual(bindings(deck), bindings(replay))
        pics = [s.image.blob for slide in list(deck.slides)[1:] for s in slide.shapes
                if s._element.tag == ENGINE["P"]+"pic"]
        self.assertEqual(len(pics), 4)
        self.assertTrue(all(data.startswith(b"\x89PNG") for data in pics[:3]))
        self.assertEqual(pics[-1], (self.raw / "crop.jpeg").read_bytes())
