"""Offline task parsing and physical evidence order in a synthetic rice trial."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image
try:
    import pymupdf as fitz
except ImportError:
    import fitz

spec = importlib.util.spec_from_file_location("briefing_engine", Path(__file__).resolve().parents[1] / "engine" / "panicle_talk.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class FieldIntake(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.raw, self.work = root / "raw", root / "work"
        self.raw.mkdir()
        self.work.mkdir()

    def parse(self, task, **fields):
        (self.raw / "task.md").write_text(task, encoding="utf8")
        return engine.read_brief(self.raw, fields, {})

    def inventory(self, task, **fields):
        case = {"case_id": "FIELD-78", **fields}
        (self.raw / "case.json").write_bytes(engine.packed(case))
        (self.raw / "task.md").write_text(task, encoding="utf8")
        before = engine.snapshot(self.raw)
        data = engine.inventory(self.raw, self.work, before)
        self.assertEqual(before, engine.snapshot(self.raw))
        return case, data

    def test_exact_bounds_and_duration_are_independent(self):
        brief = self.parse("面向田间农艺师。每页讲解 30 秒，汇报总时长为 5 分 30 秒。共 8 页，最多 10 页。")
        self.assertEqual((brief["exact_slides"], brief["max_slides"]), (8, 10))
        self.assertEqual((brief["duration_seconds"], brief["audience"], brief["language"]), (330, "田间农艺师", "zh"))
        for task in ("制作 8 页以内的 PPT。", "不超过8页", "Up to 8 slides", "At most 8 slides", "8 slides maximum"):
            with self.subTest(task=task):
                brief = self.parse(task)
                self.assertEqual(brief["max_slides"], 8)
                self.assertNotIn("exact_slides", brief)
        brief = self.parse("Prepare 6–10 slides for a 5-minute talk for an interdisciplinary audience.")
        self.assertEqual((brief["min_slides"], brief["max_slides"], brief["duration_seconds"]), (6, 10, 300))
        self.assertNotIn("exact_slides", brief)
        self.assertEqual(brief["audience"], "interdisciplinary audience")
        self.assertEqual(self.parse("Exactly 8 slides")["exact_slides"], 8)

    def test_task_paths_and_case_variants_do_not_index_metadata(self):
        task = "请使用模板 site.pptx，输出文件名为 “成果/水稻试验.pptx”。预览目录为 “成果/预览/”。"
        brief = self.parse(task)
        self.assertEqual((brief["output_pptx"], brief["preview_dir"]), ("成果/水稻试验.pptx", "成果/预览"))
        case, data = self.inventory("PDF preview: evidence/review.pdf. Include a preview of each slide.",
                                    deck_name="talks/wheat.pptx", constraints={"exact_slides": 4, "duration_minutes": 1.5})
        brief = data["brief_constraints"]
        self.assertEqual(brief["preview_pdf"], "evidence/review.pdf")
        self.assertNotIn("preview_dir", brief)
        self.assertEqual(brief["duration_seconds"], 90)
        self.assertEqual(brief["exact_slides"], 4)
        self.assertEqual(engine.suggest(case, data, set())["deck"], "talks/wheat.pptx")
        self.assertEqual(data["evidence"], {})
        self.assertIn("conflicts", self.parse("共 8 页", max_slides=6))
        self.assertIn("conflicts", self.parse("输出为 ../unsafe.pptx"))

    def test_language_uses_task_then_main_paper_and_allows_override(self):
        paper = self.raw / "paper.txt"
        paper.write_text("A field trial evaluated rice at flowering.\n" * 100, encoding="utf8")
        case, data = self.inventory("请面向评审专家准备一份水稻田间试验学术汇报。")
        self.assertEqual(data["brief_constraints"]["language"], "zh")
        plan = {"pages": [{"kind": "cover", "sources": ["e1"], "title": "水稻研究",
                           "bullets": ["田间试验"], "seconds": 20}]}
        engine.complete_plan(plan, case, data, set())
        self.assertIn("作物", plan["pages"][0]["notes"]["explain"])
        override = {"pages": [], "language": "en"}
        engine.complete_plan(override, case, data, set())
        self.assertEqual(override["language"], "en")
        paper.write_text("水稻田间试验在扬花期测定植株高度。", encoding="utf8")
        self.assertEqual(self.inventory("")[1]["brief_constraints"]["language"], "zh")
        self.assertEqual(self.inventory("Use the field trial in an agronomy seminar.")[1]["brief_constraints"]["language"], "en")
        self.assertEqual(self.inventory("准备中文汇报。", language="en")[1]["brief_constraints"]["language"], "en")

    def test_multiformat_rows_keep_precision_captions_and_locators(self):
        (self.raw / "trial.txt").write_text("水稻在抽穗期取样。\n\n灌溉组为 6.00 t/ha。", encoding="utf8")
        (self.raw / "plots.json").write_text('{"plots":[{"cultivar":"01","yield":5.40,"unit":"t/ha"},'
                                            '{"cultivar":"02","yield":-0.00,"unit":"t/ha"}]}', encoding="utf8")
        (self.raw / "rice.tex").write_text("\n".join([
            r"\section{Field design}", r"Rice was sampled", r"at heading. % 999 t/ha",
            r"\caption{Leaf \textbf{area} increased by 3.40\%.}",
            r"\begin{tabular}{lll}", r"Treatment & Yield & Unit \\", r"Drought & 4.50 & t/ha \\",
            r"\end{tabular}", r"\input{missing}"]), encoding="utf8")
        _, data = self.inventory("Explain wheat.")
        self.assertEqual(data["warnings"], [])
        rows = {(r["file"], r["locator"]): r for r in data["evidence"].values()}
        self.assertEqual(rows["trial.txt", "line 3"]["text"], "灌溉组为 6.00 t/ha。")
        self.assertEqual(rows["plots.json", "$.plots[0]"]["cells"]["yield"], "5.40")
        self.assertEqual(rows["plots.json", "$.plots[1]"]["cells"]["yield"], "-0.00")
        self.assertEqual(rows["rice.tex", "line 1"]["text"], "Field design")
        self.assertEqual(rows["rice.tex", "line 2"]["text"], "Rice was sampled at heading.")
        self.assertEqual(rows["rice.tex", "line 4"]["text"], "Leaf area increased by 3.40%.")
        self.assertEqual(rows["rice.tex", "line 7"]["cells"]["Yield"], "4.50")
        self.assertNotIn("999", str(rows))

    def test_column_order_and_subpanels_are_physical(self):
        stream = io.BytesIO()
        Image.new("RGB", (200, 100), "#087566").save(stream, "PNG")
        with fitz.open() as doc:
            page = doc.new_page(width=540, height=500)
            for x, y, text in ((35, 50, "First left"), (310, 60, "First right"), (35, 120, "Second left"),
                               (310, 125, "Second right")):
                page.insert_text((x, y), text)
            page.insert_image(fitz.Rect(35, 200, 235, 300), stream=stream.getvalue())
            page.insert_text((35, 325), "Fig. 4. (a) Drought (b) Irrigation", fontsize=9)
            page.insert_text((310, 325), "Fig. 5. Other control", fontsize=9)
            doc.save(str(self.raw / "field.pdf"))
        _, data = self.inventory("Read the trial.")
        rows = [row["text"] for row in data["evidence"].values()]
        self.assertEqual(rows[:2], ["First left", "Second left"])
        self.assertLess(rows.index("Second left"), rows.index("First right"))
        self.assertEqual(data["figures"]["f1"]["subpanels"], {"a": "Drought", "b": "Irrigation"})
        self.assertEqual(engine.intake.panels("图2 左图：抽穗；右图：成熟。"), {"左图": "抽穗", "右图": "成熟"})
        self.assertEqual(engine.intake.panels("Fig. 2. A. Rice B. Wheat"), {"a": "Rice", "b": "Wheat"})

    def test_scan_encryption_and_damaged_companions_keep_intact_sources(self):
        with fitz.open() as doc:
            doc.new_page()
            doc.save(str(self.raw / "scan.pdf"))
            doc.save(str(self.raw / "private.pdf"), encryption=fitz.PDF_ENCRYPT_AES_256,
                     user_pw="trial", owner_pw="review")
        for name in ("damaged.png", "records.json", "campus.pptx"):
            (self.raw / name).write_bytes(b"invalid")
        (self.raw / "good.txt").write_text("Rainfed rice was sampled at heading.", encoding="utf8")
        _, data = self.inventory("Read field evidence.", template="campus.pptx")
        warnings = "\n".join(data["warnings"])
        for finding in ("scan.pdf, page 1", "private.pdf, all pages", "encrypted", "damaged.png",
                        "records.json", "campus.pptx", "assigned template unavailable"):
            self.assertIn(finding, warnings)
        self.assertEqual(data["evidence"]["e1"]["file"], "good.txt")

    def test_multi_page_starter_uses_exact_timing_and_source_bound_roles(self):
        (self.raw / "article.txt").write_text(
            "Rice in the field\nWe asked whether irrigation changed yield.\n"
            "The experiment used randomized plots.\nPlants were sampled at heading.\n"
            "Irrigation yielded 6.40 t/ha.\nDrought plots yielded 5.30 t/ha.\n"
            "The comparison used a common moisture basis.\nThe trial covered only one season.", encoding="utf8")
        case, data = self.inventory("Prepare exactly 7 slides, 243 seconds for field agronomists.")
        plan = engine.suggest(case, data, set())
        self.assertEqual(len(plan["pages"]), 7)
        self.assertEqual(sum(p["seconds"] for p in plan["pages"]), 243)
        self.assertEqual([p["story_role"] for p in plan["pages"]],
                         ["cover", "question", "design", "measurement", "result", "comparison", "scope"])
        self.assertLess(plan["pages"][0]["seconds"], plan["pages"][4]["seconds"])
        self.assertIn("only one season", plan["pages"][-1]["bullets"][0])
        engine.validate(plan)
        self.assertEqual(len(engine.discipline(plan, case, data)), 7)
        data["brief_constraints"] = self.parse("Do not exceed 8 slides. At most 8 slides in 243 seconds.")
        self.assertEqual(len(engine.suggest(case, data, set())["pages"]), 5)
        engine.discipline(plan, case, data)
        data["brief_constraints"] = self.parse("Exactly 8 slides.")
        with self.assertRaisesRegex(engine.Review, "Slide count"):
            engine.discipline(plan, case, data)

    def test_conflicting_case_and_task_are_retained_and_stop_publication(self):
        (self.raw / "trial.md").write_text("Rice in the field\n\nYield fell at flowering. One site was observed.", encoding="utf8")
        case, data = self.inventory("请制作共 6 页的演示文稿。", slide_count=2)
        self.assertIn("Conflicting exact_slides", " ".join(data["warnings"]))
        plan = engine.suggest(case, data, set())
        with self.assertRaisesRegex(engine.Review, "Conflicting exact_slides"):
            engine.discipline(plan, case, data)

