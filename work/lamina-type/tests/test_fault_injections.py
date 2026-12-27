"""End-to-end fault injections against one crop diagram and its blind readings."""
import hashlib
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from engine import lamina_type as cli


# All coordinates, including those in the expected drift reports, are half-open.
ENZYME = [48, 54, 127, 90]
SOIL = [242, 54, 307, 90]
ABA = [416, 54, 492, 90]
DUPLICATE = [48, 117, 127, 157]
GAS = [145, 117, 210, 157]
DOSE = [237, 117, 300, 157]
LIMIT = [340, 115, 468, 166]
SECOND_ABA = [540, 54, 604, 90]


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lettering(image, box, text):
    """Use the built-in ASCII font, positioning scientific indices by hand."""
    image.paste("white", box)
    draw = ImageDraw.Draw(image)
    x, y = box[0] + 10, box[1] + 13
    if text in ("PRXs", "PODs"):
        # Use the same 2× lettering at both occurrences so the changed letter
        # has strokes large enough to survive the ±2 px registration window.
        mask = Image.new("L", (30, 13))
        ImageDraw.Draw(mask).text((0, 0), text, fill=255)
        mask = mask.resize((60, 26), getattr(Image, "Resampling", Image).NEAREST)
        image.paste("black", (x, box[1] + 4, x + 60, box[1] + 30), mask)
    elif text == "土":
        for line in [(x+4, y, x+20, y), (x+12, y-7, x+12, y+12), (x, y+12, x+24, y+12)]:
            draw.line(line, "black", width=2)
    elif text in ("10⁻³", "10³"):
        draw.text((x, y), "10", fill="black")
        draw.text((x+13, y-7), "-3" if text == "10⁻³" else "3", fill="black")
    elif text == "CO₂":
        draw.text((x, y), "CO", fill="black")
        draw.text((x+15, y+5), "2", fill="black")
    else:
        draw.text((x, y), text, fill="black")


def arrowhead(image, y):
    ImageDraw.Draw(image).polygon([(191, y-8), (201, y), (191, y+8)], fill="black")


def panel():
    image = Image.new("RGB", (640, 260), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 631, 251), outline="#306550", width=3)
    draw.text((32, 20), "Wheat canopy response", fill="black")
    for x in (32, 220, 400):
        draw.rectangle((x, 42, x+118, 104), outline="#215939", width=3)
    draw.line((150, 73, 190, 73), fill="black", width=2)
    draw.line((190, 51, 190, 99), fill="black")
    arrowhead(image, 65)
    draw.line((338, 73, 398, 73), fill="black", width=2)
    draw.polygon([(388, 67), (398, 73), (388, 79)], fill="black")
    for x in range(36, 598, 32):
        draw.rectangle((x, 181 + x % 34, x+18, 233), fill="#306550")
    draw.line((30, 234, 610, 234), fill="black", width=2)
    for box, text in ((ENZYME, "PRXs"), (DUPLICATE, "PRXs"), (SOIL, "Soil"),
                      (ABA, "ABA"), (SECOND_ABA, "ABA"), (GAS, "C02"), (DOSE, "10^-3"),
                      (LIMIT, "Threshold < 12")):
        lettering(image, box, text)
    draw.line((325, 150, 493, 150), fill="black", width=2)
    return image


class FaultInjections(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.src, self.work, self.out = [Path(temp.name) / key for key in ("input", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        self.original = panel()
        self.original.save(self.src / "original.png")
        write(self.src / "case.json", {"case_id": "wheat", "scenario": "glossary_translate",
                                       "target_language": "zh", "protected_terms": ["ABA"]})
        self.labels = [
            dict(label_id="enzyme", source_text="PRXs", expected_text="PODs", box=ENZYME),
            dict(label_id="soil", source_text="Soil", expected_text="土", box=SOIL),
            dict(label_id="aba", source_text="ABA", action="retain", box=ABA),
            dict(label_id="gas", source_text="C02", expected_text="CO₂", box=GAS),
            dict(label_id="dose", source_text="10^-3", expected_text="10⁻³", box=DOSE),
            dict(label_id="limit", source_text="Threshold < 12", expected_text="", action="delete", box=LIMIT),
            dict(label_id="loam", source_text="Loam", expected_text="壤土", not_in_figure=True),
        ]
        self.readings = {"enzyme": "PODs", "soil": "土", "aba": "ABA", "gas": "CO₂",
                         "dose": "10⁻³", "limit": {"erased": True}}
        self.edited = self.original.copy()
        for box, text in ((ENZYME, "PODs"), (SOIL, "土"), (GAS, "CO₂"), (DOSE, "10⁻³")):
            lettering(self.edited, box, text)
        # The connector through the lower part of LIMIT must survive the erasure.
        self.edited.paste("white", (340, 115, 468, 148))

    def invoke(self, command, *args):
        write(self.work / "labels_plan.json", {"labels": self.labels})
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            code = cli.main([command, "--input", str(self.src), "--work", str(self.work),
                             "--output", str(self.out), *args])
        self.assertEqual(code, 0, log.getvalue())

    def deliver(self, *, readback=True):
        path = self.work / "edited.png"
        self.edited.save(path)
        if readback:
            write(self.work / "readback.json",
                  {"figure_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "rows": self.readings})
        self.invoke("deliver", "--candidate", path.name)
        self.result = read(self.out / "result.json")
        self.check = read(self.out / "labels_check.json")
        self.rows = {r["label_id"]: r for r in self.check["checks"]}
        self.audit = read(self.work / "figure_audit.json")
        self.assertTrue(self.result["contract_valid"])
        self.assertEqual(self.check["figure_sha256"], hashlib.sha256((self.out / "figure.png").read_bytes()).hexdigest())

    def assert_blocked(self, *defects):
        for report in (self.result, self.check):
            self.assertFalse(report["all_verified"])
            self.assertFalse(report["visual_verified"])
        self.assertEqual(self.result["status"], "needs_review")
        self.assertTrue(self.result["warnings"])
        self.assertTrue(self.result["uncertainty"])
        actual = {(d["code"], d.get("label_id")) for d in self.audit["blocking_defects"]}
        for defect in defects:
            self.assertIn(defect, actual)

    def assert_clean(self):
        self.assertEqual(self.audit["blocking_defects"], [])
        self.assertEqual(self.result["warnings"], [])
        self.assertEqual(self.result["uncertainty"], [])
        self.assertTrue(self.result["all_verified"])
        self.assertTrue(self.result["visual_verified"])
        self.assertEqual(self.result["status"], "completed")

    def test_wrong_occurrence_edited(self):
        self.edited.paste(self.original.crop(ENZYME), ENZYME)
        lettering(self.edited, DUPLICATE, "PODs")
        self.deliver()
        self.assert_blocked(("target_unchanged", "enzyme"), ("outside_drift_detected", None))
        self.assertFalse(self.rows["enzyme"]["match"])

    def test_missed_chinese_node(self):
        self.edited.paste(self.original.crop(SOIL), SOIL)
        self.deliver()
        self.assert_blocked(("target_unchanged", "soil"))

    def test_hallucinated_absent_term(self):
        ImageDraw.Draw(self.edited).text((535, 130), "Loam", fill="black")
        self.deliver()
        self.assert_blocked(("outside_drift_detected", None))

    def test_protected_acronym_changed(self):
        lettering(self.edited, ABA, "ABC")
        self.deliver()
        self.assert_blocked(("retain_box_mutated", "aba"))
        self.assertFalse(self.rows["aba"]["match"])

    def test_protected_acronym_readback_differs(self):
        self.readings["aba"] = "ABa"
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.rows["aba"]["status"], "mismatch")

    def wrong_formula(self, key, box, text):
        lettering(self.edited, box, text)
        self.readings[key] = text
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.audit["blocking_defects"], [])
        self.assertEqual(self.rows[key]["status"], "mismatch")

    def test_negative_sign_lost(self):
        self.wrong_formula("dose", DOSE, "10³")

    def test_exponent_flattened(self):
        self.wrong_formula("dose", DOSE, "10-3")

    def test_subscript_flattened(self):
        self.wrong_formula("gas", GAS, "CO2")

    def test_missing_readback(self):
        self.deliver(readback=False)
        self.assert_blocked()
        self.assertEqual(self.audit["blocking_defects"], [])
        self.assertEqual(self.result["verification_basis"], "unread")
        for row in self.rows.values():
            self.assertFalse(row["match"])
            self.assertEqual(row["status"], "unverified")
            self.assertEqual(row["verification_basis"], "unread")
            self.assertIsNone(row["actual_text"])
        # An unmodified original copy must still be blocked even without readback.json
        self.edited = self.original.copy()
        self.deliver(readback=False)
        self.assert_blocked(("target_unchanged", "enzyme"), ("target_unchanged", "soil"),
                            ("target_unchanged", "gas"), ("target_unchanged", "dose"),
                            ("target_unchanged", "limit"))

    def test_residual_threshold_ink(self):
        fragment = (350, 125, 381, 145)
        self.edited.paste(self.original.crop(fragment), fragment)
        self.deliver()
        self.assert_blocked(("residual_delete_ink", "limit"))
        self.assertFalse(self.rows["limit"]["match"])

    def test_white_patch_severs_connector(self):
        self.edited.paste("white", LIMIT)
        self.deliver()
        self.assert_blocked(("delete_cut_crossing_line", "limit"))
        self.assertFalse(self.rows["limit"]["match"])

    def test_negative_erasure_readback(self):
        self.readings["limit"] = {"erased": False}
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.rows["limit"]["status"], "mismatch")

    def test_deleted_false_overrides_a_blank_transcription(self):
        self.readings["limit"] = {"observed_text": "", "deleted": False}
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.rows["limit"]["status"], "mismatch")

    def test_retain_requires_verbatim_reading(self):
        self.readings["aba"] = " ABA "
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.rows["aba"]["status"], "mismatch")

    def test_nonempty_deletion_readback(self):
        self.readings["limit"] = {"deleted": True, "observed_text": "< 12"}
        self.deliver()
        self.assert_blocked()
        self.assertEqual(self.rows["limit"]["status"], "mismatch")

    def test_shifted_arrow_endpoint_despite_high_correlation(self):
        # Move the arrow down one head height. Both triangles touch at column 191.
        self.edited.paste("white", (191, 57, 202, 74))
        arrowhead(self.edited, 82)
        self.deliver()
        self.assert_blocked(("outside_drift_detected", None))
        self.assertGreater(self.audit["grid_corr"], 0.99)
        # The shared shaft and the matched rims leave separate old and new tips.
        expected = [([192, 59, 202, 72], 70), ([192, 76, 202, 89], 70)]
        for collection in (self.audit["outside_drift_clusters"], self.audit["blocking_defects"]):
            self.assertCountEqual(expected, [(d["bbox"], d["changed_pixels"]) for d in collection])

    def test_clean_hash_bound_control(self):
        self.deliver()
        self.assert_clean()
        self.assertEqual(self.check["total_labels"], 6)
        self.assertEqual(self.rows["limit"]["expected_text"], "")
        self.assertEqual(self.rows["limit"]["action"], "delete")
        self.assertEqual(self.rows["aba"]["action"], "retain")
        self.assertEqual(self.rows["soil"]["action"], "edit")
        absent = self.check.get("absent_terms", []) + self.check["checks"]
        self.assertTrue(any(r.get("action") == "absent_skip" and r.get("source_text") == "Loam" for r in absent))
        self.assertIn("aba", {s["label_id"] for s in self.audit["strips"]})
        self.assertEqual({s["margin"] for s in self.audit["strips"] if "margin" in s}, {"left", "right"})

    def test_scoped_acronym_override_keeps_other_occurrences(self):
        self.labels.append(dict(label_id="aba2", source_text="ABA", expected_text="ABC",
                                action="edit", override_protected=True, box=SECOND_ABA))
        self.readings["aba2"] = "ABC"
        lettering(self.edited, SECOND_ABA, "ABC")
        self.invoke("prompt")
        for name in ("edit_prompt.md", "erase_prompt.md"):
            prompt = (self.work / name).read_text(encoding="utf-8")
            self.assertNotIn("Loam", prompt)
            self.assertNotIn("壤土", prompt)
            self.assertNotIn("[aba]", prompt)
            self.assertIn("[aba2]", prompt)
            self.assertIn(str(SECOND_ABA), prompt)
            self.assertIn("except", prompt.lower())
            self.assertIn("other occurrences", prompt.lower())
        self.deliver()
        self.assert_clean()
        self.assertTrue(self.rows["aba2"]["match"])
        with Image.open(self.out / "figure.png") as final:
            self.assertEqual(final.crop(ABA).tobytes(), self.original.crop(ABA).tobytes())


if __name__ == "__main__":
    unittest.main()
