"""Offline workflow regressions. Fixtures are synthetic and local to each test."""
import hashlib
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageDraw

from engine import lamina_type as cli
from engine.evidence import folded


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    data = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    path.write_bytes(data.encode())


def loaded(path):
    with Image.open(path) as image:
        return image.copy()


def field(width=440, height=250):
    im = Image.new("RGB", (width, height), (238, 242, 234))
    draw = ImageDraw.Draw(im)
    draw.rectangle((7, 7, width - 8, height - 8), outline="#3e6847", width=2)
    for x in range(55, width - 60, 55):
        draw.rectangle((x, height - 43 - (x % 37), x + 19, height - 27), "#38795f")
    draw.line((40, height - 26, width - 35, height - 26), "#152725", width=2)
    return im


class Workflow(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.src, self.work, self.out = [Path(folder.name) / n for n in ("input", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()

    def run_cli(self, *args, ok=True, aliases=False):
        options = ("--source", "--scratch", "--publish") if aliases else ("--input", "--work", "--output")
        argv = list(args)
        for flag, path in zip(options, [self.src, self.work, self.out]):
            argv.extend((flag, str(path)))
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            code = cli.main(argv)
        self.assertEqual(code, 0 if ok else 1, log.getvalue())
        return log.getvalue()

    def test_empty_inspect_never_changes_the_plan_or_publishes(self):
        write(self.work / "labels.plan.json", {"notes": "reserved"})
        self.run_cli("inspect", aliases=True)
        self.assertEqual(read(self.work / "labels.plan.json"), {"notes": "reserved"})
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.src.iterdir()))
        self.assertEqual(read(self.work / "labels.starter.json")["labels"], [])

    def test_G04_R01_one_typo_locked_english(self):
        orig = field()
        ImageDraw.Draw(orig).text((70, 49), "MAPs", fill="black")
        orig.save(self.src / "original.png")
        write(self.src / "task.md", "请将图中 MAPs 改为 MMPs，保留其余内容和标注。")
        write(self.src / "case.json", {"case_id": "G04-R01", "edition": "en",
              "corrections": [{"id": "enzyme", "from": "MAPs", "to": "MMPs", "box": [60, 38, 158, 78]}]})
        self.run_cli("inspect")
        self.run_cli("grid", "--step", "25")
        plan = read(self.work / "labels.starter.json")
        self.assertEqual((plan["scenario"], plan["target_language"]), ("targeted_typo", "en"))
        self.assertNotEqual(loaded(self.work / "grid.png").convert("RGB").tobytes(), orig.tobytes())
        plan["target_language"] = "zh"
        write(self.work / "labels.plan.json", plan)
        self.run_cli("prompt")
        self.assertIn("Language lock: en", (self.work / "edit_prompt.md").read_text("utf-8"))
        self.run_cli("render", "--uniform-bg")
        self.run_cli("audit", "--candidate", "rendered.png")
        self.assertFalse(self.out.exists())
        write(self.work / "readback.json", [{"label_id": "enzyme", "observed_text": "MAPs"}])
        self.run_cli("deliver", "--candidate", "rendered.png")
        report = read(self.out / "labels_check.json")
        self.assertEqual(report["verified_count"], 0)
        self.assertEqual(report["checks"][0]["status"], "mismatch")
        self.assertEqual(report["target_language"], "en")
        self.assertEqual(report["outside_changed_pixels"], 0)
        self.assertEqual(read(self.out / "result.json")["status"], "completed")
        write(self.work / "readback.json", {"rows": {"enzyme": "MMPs"}})
        self.run_cli("finalize")
        report = read(self.out / "labels_check.json")
        self.assertTrue(report["visual_verified"])
        self.assertTrue(report["all_verified"])
        self.assertEqual(report["candidate_sha256"], hashlib.sha256((self.work / "rendered.png").read_bytes()).hexdigest())
        self.assertEqual({f.name for f in self.out.iterdir()}, {"result.json", "labels_check.json", "figure.png"})
        self.assertEqual(loaded(self.src / "original.png").tobytes(), orig.tobytes())
        self.assertNotEqual(loaded(self.out / "figure.png").tobytes(), orig.tobytes())

    def test_G04_R02_chinese_flowchart_and_protected_acronyms(self):
        write(self.src / "case.json", {"case_id": "G04-R02", "target_language": "en"})
        write(self.src / "capability_scope.json", {"requested_language_mode": "zh"})
        write(self.src / "task.md", "按术语表翻译流程图，保留英文缩写。")
        write(self.src / "terms.json", {"confirmed_translations": {"Soil": "土"},
              "metadata": {"mapping": {"Hill": "山"}, "keep_as_english": ["NDVI", "ABA"]},
              "entries": [{"from": "Stem", "to": "茎", "not_in_figure": True}]})
        write(self.src / "environment/resources.yaml",
              "model: leaf-reader\ntype: VISION\napi_key_env: FIELD_KEY\napi_key: secret-value-9\n")
        base = field()
        d = ImageDraw.Draw(base)
        for x in [40, 250]:
            d.rectangle((x, 40, x+100, 110), outline="black", width=3)
        d.line((140, 75, 250, 75), fill="black", width=2)
        d.text((155, 54), "NDVI ABA", fill="black")
        original = base.copy()
        ImageDraw.Draw(original).text((75, 63), "Soil", fill="black")
        ImageDraw.Draw(original).text((285, 63), "Hill", fill="black")
        original.save(self.src / "original.png")
        self.run_cli("inspect")
        starter = read(self.work / "labels.starter.json")
        self.assertEqual((starter["scenario"], starter["target_language"]), ("glossary_translate", "zh"))
        self.assertEqual(starter["protected_terms"], ["NDVI", "ABA"])
        brief = (self.work / "case_brief.md").read_text("utf-8")
        for word in ("FIELD_KEY", "leaf-reader", "NDVI", "ABA", "VISION"):
            self.assertIn(word, brief)
        self.assertNotIn("secret-value-9", brief)
        for row, x in zip(starter["labels"], [65, 275]):
            row["box"] = [x, 51, x + 50, 97]
        write(self.work / "labels.plan.json", starter)
        self.run_cli("prompt")
        for name in ("edit_prompt.md", "erase_prompt.md"):
            text = (self.work / name).read_text("utf-8")
            self.assertIn("keep_as_english", text)
            self.assertIn("NDVI", text)
            self.assertIn("ABA", text)
            self.assertNotIn("Stem", text)
        for line in ((80, 67, 100, 67), (90, 57, 90, 86), (75, 86, 105, 86),
                     (287, 68, 287, 86, 313, 86, 313, 68), (300, 57, 300, 86)):
            d.line(line, fill="black", width=3)
        base.save(self.work / "edited.png")
        write(self.work / "readback.json", {"labels": [{"text": "土"}, {"text": "山"}]})
        self.run_cli("deliver", "--candidate", "edited.png")
        report = read(self.out / "labels_check.json")
        self.assertTrue(report["visual_verified"])
        self.assertEqual(report["total_labels"], 2)
        self.assertEqual(report["protected_terms"], ["NDVI", "ABA"])
        self.assertEqual(len(report["not_in_figure"]), 1)
        self.assertEqual(report["pixel_audit"]["composition"]["mode"], "full")
        self.assertEqual(loaded(self.out / "figure.png").tobytes(), base.tobytes())
        self.assertEqual(len(list((self.work / "audit_tiles").glob("*.png"))), 4)
        self.assertEqual(loaded(self.work / "audit_strips/001.png").size, (198, 372))
        self.assertTrue((self.work / "diff_heatmap.png").is_file())

    def test_G04_R03_exact_unicode_wide_banner_and_nested_contract(self):
        image = field(960, 200)
        labels = []
        for i, (old, new) in enumerate([("CO2", "CO₂"), ("10-3", "10⁻³"), ("10 um", "10 μm")]):
            x = 50 + i * 310
            ImageDraw.Draw(image).text((x, 55), old, fill="black")
            labels.append(dict(label_id=str(i), source_text=old, expected_text=new,
                               erase=[x-8, 30, x+222, 112], box=[x, 38, x+210, 102]))
        image.save(self.src / "original.png")
        write(self.src / "case.json", {"case_id": "G04-R03", "labels": labels, "output_language": "en",
              "output_contract": {"figure": {"type": "path", "required": True, "value": "art/banner.png"},
                                  "labels_check": {"type": "path", "required": True, "value": "qa.json"},
                                  "station": {"type": "string", "required": True}}})
        write(self.src / "font_rules.json", {"font_size": 32})
        self.run_cli("inspect")
        starter = read(self.work / "labels.starter.json")
        self.assertEqual(starter["scenario"], "formula_fix")
        self.assertTrue(starter["wide_banner"])
        self.run_cli("prompt")
        for name in ("edit_prompt.md", "erase_prompt.md"):
            body = (self.work / name).read_text("utf-8")
            for atom in ("CO₂", "10⁻³", "µ", "μ", "−", "±", "≤", "°C"):
                self.assertIn(atom, body)
        self.assertIn("ZERO new text", (self.work / "erase_prompt.md").read_text("utf-8"))
        Image.new("RGB", (480, 100), "white").save(self.work / "clean.png")
        self.run_cli("render", "--clean", str(self.work / "clean.png"))
        layout = read(self.work / "typesetting.json")
        self.assertTrue(all(r["font_size"] == 32 and r["fonts"] for r in layout["labels"]))
        self.assertEqual([r["lines"][0] for r in layout["labels"]], ["CO₂", "10⁻³", "10 μm"])
        write(self.work / "contract_values.json", {"station": "field 7", "verified_count": 92})
        write(self.work / "readback.json", {"checks": ["CO₂", "10⁻³", "10 µm"]})
        self.run_cli("finalize", "--candidate", "rendered.png", "--finalize-values", "contract_values.json")
        check, result = read(self.out / "qa.json"), read(self.out / "result.json")
        self.assertEqual(check["verified_count"], 2)
        self.assertEqual(result["verified_count"], 2)
        self.assertEqual(result["station"], "field 7")
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(check["outside_changed_pixels"], 0)
        output = loaded(self.out / "art/banner.png")
        self.assertEqual(output.size, image.size)
        self.assertEqual(output.getpixel((46, 33)), image.getpixel((46, 33)))
        delta = ImageChops.difference(output, image)
        for row in labels:
            self.assertIsNotNone(delta.crop(row["box"]).getbbox())
            delta.paste((0, 0, 0), row["erase"])
        self.assertIsNone(delta.getbbox())
        self.assertEqual(check["checks"], check["labels"])
        self.assertEqual(result["sources"][0]["sha256"], hashlib.sha256((self.src / "original.png").read_bytes()).hexdigest())
        self.assertEqual({p.relative_to(self.out).as_posix() for p in self.out.rglob("*") if p.is_file()},
                         {"art/banner.png", "qa.json", "result.json"})

    def test_G04_R04_title_wrap_deletion_and_native_recovery(self):
        base = field(800, 340)
        title = "Technical roadmap for wheat canopy responses to water deficit at 10 μm (n = 6)"
        old = base.copy()
        draw = ImageDraw.Draw(old)
        draw.text((80, 40), "Roadmap", fill="black")
        draw.text((150, 155), "threshold < 12", fill="black")
        old.save(self.src / "original.png")
        write(self.src / "task.md", "Change the technical roadmap title and remove the threshold.")
        write(self.src / "case.json", {"case_id": "G04-R04", "edits": [
            {"id": "title", "original": "Roadmap", "replacement": title, "box": [24, 24, 776, 126]},
            {"id": "limit", "source": "threshold < 12", "delete": True, "box": [135, 138, 280, 190]}]})
        self.run_cli("inspect")
        self.assertEqual(read(self.work / "labels.starter.json")["scenario"], "long_title_and_delete")
        self.run_cli("render", "--uniform-bg")
        lines = read(self.work / "typesetting.json")["labels"][0]["lines"]
        self.assertEqual(len(lines), 2)
        self.assertEqual(" ".join(lines), title)
        self.assertTrue(any("10 μm" in line and "(n = 6)" in line for line in lines))
        self.assertLess(abs(len(lines[0]) - len(lines[1])), 24)
        target = loaded(self.work / "rendered.png")
        self.assertEqual(target.crop((135, 138, 280, 190)).tobytes(), base.crop((135, 138, 280, 190)).tobytes())
        shifted = ImageChops.offset(target.point(lambda v: v + 6), 3, -2)
        shifted.save(self.work / "edited.png")
        self.run_cli("audit", "--candidate", "edited.png")
        composition = read(self.work / "figure_audit.json")["composition"]
        self.assertEqual(composition["mode"], "localized")
        self.assertEqual(composition["shift"], [-3, 2])
        self.assertIn([-6, -6, -6], composition["tone_offsets"])
        write(self.work / "readback.json", {"rows": {"title": "\n".join(lines), "limit": {"erased": True}}})
        self.run_cli("deliver", "--candidate", "edited.png")
        report = read(self.out / "labels_check.json")
        self.assertTrue(report["visual_verified"])
        self.assertEqual(report["outside_changed_pixels"], 0)
        self.assertEqual(loaded(self.out / "figure.png").crop((135, 138, 280, 190)).tobytes(),
                         base.crop((135, 138, 280, 190)).tobytes())

    def test_stale_hash_warns_and_unread_native_text_is_unknown(self):
        image = field()
        image.save(self.src / "original.png")
        image.save(self.work / "edited.png")
        write(self.src / "case.json", {"labels": [{"id": "tip", "old": "Leef", "new": "Leaf"}]})
        self.run_cli("deliver")
        report = read(self.out / "labels_check.json")
        self.assertIsNone(report["checks"][0]["actual_text"])
        self.assertFalse(report["visual_verified"])
        for key in ("candidate_sha256", "zoom_sha256"):
            write(self.work / "readback.json", {key: "f"*64, "rows": {"tip": "Leaf"}})
            self.run_cli("deliver")
            report = read(self.out / "labels_check.json")
            self.assertFalse(report["all_verified"])
            self.assertEqual(report["checks"][0]["verification_basis"], "stale_readback")
        zoom = report["pixel_audit"]["strips"][0]["sha256"]
        write(self.work / "readback.json", {"zoom_sha256": zoom, "rows": {"tip": "Leaf"}})
        self.run_cli("deliver")
        self.assertTrue(read(self.out / "labels_check.json")["visual_verified"])

    def test_svg_text_tspan_reparse_and_preserve_unrelated_bytes(self):
        untouched = "<!-- field -->\n  <path d='M 0 2 L 5 7' stroke='red'/>"
        write(self.src / "original.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="500" height="140">'
              + untouched + '<text id="a" x="20">Canpy</text><text x="30">Δ <tspan id="b" dy="-2">CO2</tspan>'
              '</text><text id="c">threshold</text></svg>')
        write(self.src / "case.json", {"edition": "bilingual", "language_order": ["en", "zh"],
              "labels": [{"id": "a", "en": "Canopy & leaf", "zh": "冠层与叶片"},
                         {"id": "b", "expected_text": "CO₂"}, {"id": "c", "delete": True}]})
        self.run_cli("svg")
        text = (self.work / "edited.svg").read_text("utf-8")
        self.assertIn(untouched, text)
        targets = {n.get("id"): "".join(n.itertext()) for n in ET.fromstring(text).iter() if n.get("id")}
        self.assertEqual(targets, {"a": "Canopy & leaf\n冠层与叶片", "b": "CO₂", "c": ""})
        self.run_cli("deliver", "--candidate", "edited.svg")
        report = read(self.out / "labels_check.json")
        self.assertTrue(report["all_verified"])
        self.assertFalse(report["visual_verified"])
        self.assertEqual((self.out / "figure.svg").read_text("utf-8"), text)

    def test_contract_schema_flat_and_missing_required_file(self):
        image = field()
        image.save(self.src / "original.png")
        image.save(self.work / "edited.png")
        write(self.src / "case.json", {"output_contract": {"required": ["figure", "labels_check", "crop"],
              "properties": {"figure": {"type": "string", "const": "wheat.png"},
                             "labels_check": {"type": "string", "default": "read.json"},
                             "crop": {"type": "string"}}, "required_files": ["notes.md"]}})
        self.assertIn("notes.md", self.run_cli("deliver", ok=False))
        self.assertFalse(self.out.exists())
        write(self.work / "notes.md", "Plant height")
        write(self.work / "values.json", {"crop": "wheat"})
        self.run_cli("deliver", "--finalize-values", "values.json")
        result = read(self.out / "result.json")
        self.assertEqual((result["figure"], result["labels_check"], result["crop"]), ("wheat.png", "read.json", "wheat"))
        self.assertTrue(result["contract_valid"])
        self.assertTrue((self.out / "notes.md").is_file())
        write(self.src / "case.json", {"output_contract": {"figure": "plot.png", "labels_check": "proof.json"}})
        self.run_cli("deliver")
        self.assertTrue((self.out / "plot.png").is_file() and (self.out / "proof.json").is_file())

    def test_plan_only_title_detection_and_exact_embedded_acronym(self):
        field().save(self.src / "original.png")
        write(self.src / "terms.json", {"preserve_english": ["ABA"]})
        write(self.work / "labels.plan.json", {"labels": [
            {"id": "title", "new": "Wheat drought tolerance and changes in ABA content", "box": [14, 20, 410, 90]},
            {"id": "cut", "old": "threshold", "delete": True, "box": [22, 95, 100, 125]}]})
        self.run_cli("render", "--uniform-bg")
        self.assertEqual(len(read(self.work / "typesetting.json")["labels"][0]["lines"]), 2)
        write(self.work / "labels.plan.json", {"target_language": "zh", "labels": [
            {"source": "ABA content", "target": "脱落酸含量"}]})
        self.assertIn("ABA", self.run_cli("prompt", ok=False))
        write(self.work / "labels.plan.json", {"target_language": "zh", "labels": [
            {"source": "ABA content", "target": "ABA 含量"}]})
        self.run_cli("prompt")
        self.assertIn("ABA 含量", (self.work / "edit_prompt.md").read_text(encoding="utf-8"))

    def test_svg_preserves_styled_suffix_and_prefix_namespaces(self):
        svg = ('<s:svg xmlns:s="http://www.w3.org/2000/svg" viewBox="0 0 80 48">'
               '<s:text id="gas" x="3" y="12">C0<s:tspan id="sub" baseline-shift="sub">2</s:tspan></s:text>'
               '<s:text id="temp" x="3" y="36">-3 °C</s:text></s:svg>')
        write(self.src / "original.svg", svg)
        write(self.work / "labels.plan.json", {"labels": [{"id": "gas", "expected_text": "CO2"},
                                                          {"id": "temp", "expected_text": "−3 °C"}]})
        self.run_cli("svg")
        edited = (self.work / "edited.svg").read_text("utf-8")
        self.assertEqual(edited, svg.replace("C0", "CO").replace("-3", "−3"))

    def test_optional_ocr_unavailable_and_broken_readback_are_advisory(self):
        from unittest.mock import patch
        import sys
        im = field()
        im.save(self.src / "original.png")
        im.save(self.work / "edited.png")
        write(self.work / "labels.plan.json", [{"id": "root", "old": "Rot", "new": "Root", "box": [10, 10, 50, 40]}])
        write(self.work / "readback.json", "{")
        with patch.dict(sys.modules, {"pytesseract": None}):
            self.run_cli("deliver", "--ocr")
        result = read(self.out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(any("OCR unavailable" in msg for msg in result["warnings"]))
        self.assertFalse(result["all_verified"] or result["visual_verified"])

    def test_required_custom_answer_does_not_override_measured_count(self):
        field().save(self.src / "original.png")
        field().save(self.work / "edited.png")
        write(self.src / "output_contract.json", {"required": ["station", "result"],
              "properties": {"station": {"type": "string"}, "result": {"const": "receipt.json"}}})
        self.run_cli("deliver")
        record = read(self.out / "receipt.json")
        self.assertFalse(record["contract_valid"])
        self.assertEqual(record["output_contract_check"]["missing_fields"], ["station"])
        write(self.work / "answers.json", {"station": "Plot 8", "status": "forged", "all_verified": True})
        self.run_cli("finalize", "--finalize-values", "answers.json")
        record = read(self.out / "receipt.json")
        self.assertTrue(record["contract_valid"])
        self.assertEqual(record["status"], "completed")
        self.assertFalse(record["all_verified"])
        self.assertEqual(record["station"], "Plot 8")

    def test_scientific_comparison_keeps_nonlayout_codepoints(self):
        for a, b in [("µ", "μ"), ("-", "−"), ("CO₂", "CO2"), ("MAPs", "MMPs"), ("10⁻³", "10-3"),
                     ("℃", "°C"), ("A\u00a0B", "A B"), ("Δ", "∆")]:
            self.assertNotEqual(folded(a), folded(b))
        self.assertEqual(folded("  Leaf\t\n area  "), "Leaf area")
        self.assertEqual(folded("叶\n面积"), "叶面积")


if __name__ == "__main__":
    unittest.main()
