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


import copy
import importlib.util
import json
import runpy
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
ENGINE = Path(__file__).resolve().parents[1] / "engine" / "panicle_talk.py"
MODULE = importlib.util.spec_from_file_location("talk_guardrail_engine", ENGINE)
engine = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(engine)


def store_json(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"))


class FactChecks(unittest.TestCase):
    def setUp(self):
        self.page = {"kind": "claim", "title": "Water stress reduced grain yield", "seconds": 60,
                     "sources": ["e1"], "bullets": ["The yield change was -0.72 t/ha."],
                     "notes": {"explain": "Explain the yield comparison.",
                               "guide": "Locate the drought treatment.",
                               "transition": "Discuss the trial conditions."}}

    def facts(self, *passages):
        evidence = {f"e{i}": {"file": "rice.md", "locator": f"line {i}", "text": text}
                    for i, text in enumerate(passages, 1)}
        return engine.page_facts(self.page, {"evidence": evidence}, 2, "rice-talk")

    def test_decimal_tail_and_partial_units_are_not_measurements(self):
        for record, value, unit in (
                ({"text": "Yield was -0.72 t/ha."}, "72", "t/ha"),
                ({"text": "Yield was 1 t/ha."}, "1", "t"),
                ({"text": "Yield (t/ha) = 1", "cells": {"Yield (t/ha)": "1"}}, "1", "t")):
            with self.subTest(record=record, value=value, unit=unit):
                point = {"label": "Yield", "value": value, "source": "e1"}
                with self.assertRaises((ValueError, engine.Review)):
                    engine.datum(point, unit, {"e1": record}, "metric", [])

    def test_cultivar_code_cannot_inherit_a_yield_unit(self):
        cells = {"cultivar_code": "3", "treatment": "Drought", "yield": "4.2", "unit": "t/ha"}
        records = {"e1": {"text": " | ".join(f"{k} = {v}" for k, v in cells.items()), "cells": cells}}
        point = {"source": "e1", "label": "Drought", "value": "4.2"}
        engine.datum(point, "t/ha", records, "bar", [])
        with self.assertRaises((ValueError, engine.Review)):
            engine.datum(dict(point, value="3"), "t/ha", records, "bar", [])
        with self.assertRaises((ValueError, engine.Review)):
            engine.anchor_text("Yield was 3 t/ha.", records, "bullet", [])

    def test_measurement_cannot_cross_treatments_in_one_paragraph(self):
        records = {"e1": {"text": "Drought yielded 3.0 t/ha. Irrigated yielded 5.5 t/ha."}}
        point = {"source": "e1", "label": "Drought", "value": "5.5"}
        with self.assertRaises((ValueError, engine.Review)):
            engine.datum(point, "t/ha", records, "bar", [])

    def test_unsupported_unit_or_switched_sign_cannot_match_a_bare_number(self):
        for source, line in (("Soil nitrate was 10 mg/kg.", "Soil nitrate was 10 nmol/L."),
                             ("Rice yield changed by 0.72 t/ha.", "Rice yield changed by –0.72 t/ha.")):
            with self.subTest(line=line), self.assertRaises((ValueError, engine.Review)):
                engine.anchor_text(line, {"e1": {"text": source}}, "notes", [])

    def test_unrelated_current_source_cannot_reassign_a_literature_measurement(self):
        self.page["sources"].append("e2")
        self.page["prior"] = [{"source": "e1", "credit": "Chen et al. (2020)"}]
        self.page["bullets"] = ["Our trial yielded -0.72 t/ha."]
        prior = "Chen et al. (2020) reported a change of -0.72 t/ha."
        with self.assertRaises((ValueError, engine.Review)):
            self.facts(prior, "This trial studied drought.")
        self.page.pop("bullets")
        self.page.update(kind="columns", columns=[
            {"heading": "Literature", "lines": ["The study tested rice."]},
            {"heading": "Field work", "lines": ["Our trial yielded -0.72 t/ha."]}])
        with self.assertRaises((ValueError, engine.Review)):
            self.facts(prior, "This trial studied drought.")

    def test_single_author_and_multi_study_credits(self):
        with self.assertRaises((ValueError, engine.Review)):
            self.facts("Chen (2020) reported a change of -0.72 t/ha.")
        self.page["prior"] = [{"source": "e1", "credit": "Chen et al. (2020)"}]
        self.page["bullets"] = ["The yield change was -1.55 t/ha."]
        with self.assertRaises((ValueError, engine.Review)):
            self.facts("Chen et al. (2020) found -0.72 t/ha, but Wu et al. (2021) found -1.55 t/ha.")

    def test_schematic_values_cannot_be_redrawn_as_observations(self):
        self.page.pop("bullets")
        self.page.update(kind="chart", chart={"type": "bar", "unit": "t/ha", "points": [
            {"source": "e1", "label": "Drought", "value": "-3"},
            {"source": "e1", "label": "Control", "value": "4"}]})
        with self.assertRaises((ValueError, engine.Review)):
            self.facts("Conceptual diagram. Drought: -3 t/ha. Control: 4 t/ha.")

    def test_multiword_section_labels_do_not_state_findings(self):
        for title in ("Summary of the results", "Discussion and conclusions", "研究背景与意义"):
            self.page["title"] = title
            with self.subTest(title=title), self.assertRaises((ValueError, engine.Review)):
                self.facts("Water stress reduced rice yield. The yield change was -0.72 t/ha.")


class EvidenceBoundaries(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.output = (folder / d for d in ("raw", "work", "out"))
        self.raw.mkdir()
        self.case = {"case_id": "RICE-QA-817", "duration_seconds": 120}
        store_json(self.raw / "case.json", self.case)
        (self.raw / "task.md").write_bytes(b"Present the drought assay in two minutes.")
        self.plan = {
            "deck": "talk.pptx", "template": None, "duration": 120, "responses": {},
            "pages": [
                {"kind": "cover", "title": "Rice yield under water stress",
                 "seconds": 30, "sources": ["e1"], "bullets": ["A field comparison of rice yields"],
                 "notes": {"explain": "Introduce the rice field experiment.",
                           "guide": "Identify water stress as the treatment.",
                           "transition": "Compare the grain yields."}},
                {"kind": "claim", "title": "Water stress reduced grain yield",
                 "seconds": 90, "sources": ["e2"], "bullets": ["Yield change was -0.72 t/ha."],
                 "notes": {"explain": "The yield change was -0.72 t/ha.",
                           "guide": "Read the sign as a decrease in grain yield.",
                           "transition": "Consider whether this response extends to other sites."}}
            ]
        }

    def invoke(self, verb, accepted=True):
        result = run_cli(ENGINE, verb, self.raw, self.work, self.output)
        receipt = json.loads((self.output / "result.json").read_bytes())
        self.assertIn(result.returncode, (0,) if accepted else (1, 2),
                      (verb, result.stdout, result.stderr, receipt))
        self.assertEqual(receipt["case_id"], self.case["case_id"])
        expected = "completed" if accepted and verb == "verify" else "partial"
        self.assertEqual(receipt["status"], expected)

    def intake(self, prior=False):
        finding = ("Prior work by Chen et al. (2020) found that water stress reduced grain yield."
                   if prior else "Water stress reduced grain yield.")
        paper = ("Rice yield under water stress\n\n" + finding +
                 " The yield change was -0.72 t/ha.\n\n"
                 "In a separate wheat trial the yield change was -0.24 t/ha.\n")
        (self.raw / "paper.md").write_bytes(paper.encode("utf-8"))
        self.invoke("init")
        index = json.loads((self.work / "paper_index.json").read_bytes())
        self.assertIn("-0.72 t/ha", index["evidence"]["e2"]["text"])
        self.assertIn("-0.24 t/ha", index["evidence"]["e3"]["text"])

    def build(self, plan, accepted=False):
        store_json(self.work / "deck_spec.json", plan)
        self.invoke("build", accepted)

    def test_signed_change_survives_slide_and_notes(self):
        self.intake()
        self.build(self.plan, True)
        self.invoke("verify")
        with zipfile.ZipFile(self.output / "talk.pptx") as deck:
            for name in ("ppt/slides/slide2.xml", "ppt/notesSlides/notesSlide2.xml"):
                xml = ET.fromstring(deck.read(name))
                self.assertIn("-0.72 t/ha", "".join(xml.itertext()).replace("−", "-"))

    def test_grounding_is_local_to_the_cited_record(self):
        self.intake()
        for reading in ("0.72 t/ha", "-0.72 mg/kg", "-0.24 t/ha", "-0.721 t/ha"):
            with self.subTest(reading=reading):
                altered = copy.deepcopy(self.plan)
                altered["pages"][1]["bullets"] = ["Yield change was " + reading + "."]
                self.build(altered)

    def test_all_claim_surfaces_require_evidence(self):
        self.intake()
        for field in ("title", "explain", "guide", "transition"):
            with self.subTest(field=field):
                altered = copy.deepcopy(self.plan)
                page = altered["pages"][1]
                section = page if field == "title" else page["notes"]
                section[field] = "Water stress reduced rice yield by 41%."
                self.build(altered)

    def test_nonexistent_citation_is_rejected(self):
        self.intake()
        self.plan["pages"][1]["sources"].append("e803")
        self.build(self.plan)

    def test_case_identifier_is_never_a_cover_label(self):
        self.intake()
        self.plan["pages"][0]["bullets"] = ["Rice trial " + self.case["case_id"]]
        self.build(self.plan)

    def test_budget_matches_both_case_and_speaker_schedule(self):
        self.intake()
        for duration, claim_time in ((120, 50), (80, 50)):
            with self.subTest(duration=duration, claim_time=claim_time):
                altered = copy.deepcopy(self.plan)
                altered["duration"] = duration
                altered["pages"][1]["seconds"] = claim_time
                self.build(altered)

    def test_section_heading_and_paragraph_are_not_claim_titles(self):
        self.intake()
        for title in ("Results", "Water stress reduced grain yield. " * 6):
            with self.subTest(title=title):
                altered = copy.deepcopy(self.plan)
                altered["pages"][1]["title"] = title.strip()
                self.build(altered)

    def test_literature_baseline_requires_the_matching_credit(self):
        self.intake(prior=True)
        self.build(self.plan)
        claim = self.plan["pages"][1]
        claim["prior"] = [{"source": "e2", "credit": "Wu et al. (2020)"}]
        self.build(self.plan)
        claim["prior"] = [{"source": "e2", "credit": "Chen et al. (2020)"}]
        self.build(self.plan, True)
        self.invoke("verify")
        with zipfile.ZipFile(self.output / "talk.pptx") as deck:
            visible = ET.fromstring(deck.read("ppt/slides/slide2.xml"))
            self.assertIn("Chen et al. (2020)", "".join(visible.itertext()))
