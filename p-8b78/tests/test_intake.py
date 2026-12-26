"""Independent input-policy checks. All fixtures live under this skill."""

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image

from engine.intake import discover, normalize_label


class IntakeTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(scratch.cleanup)
        self.src = Path(scratch.name)

    def write(self, name, value):
        path = self.src / name
        path.parent.mkdir(exist_ok=True)
        data = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        path.write_text(data, encoding="utf-8")

    def test_machine_language_fields_and_explicit_scope_priority(self):
        self.write("task.md", "请将说明翻译成中文。")
        for filename in ("case.json", "capability_scope.json"):
            for key in ("requested_language_mode", "language_mode", "output_language",
                        "target_language", "edition", "allowed_languages", "language_order", "bilingual_order"):
                with self.subTest(filename=filename, key=key):
                    self.write(filename, {key: ["en"] if key.endswith(("languages", "order")) else "English-only"})
                    _, plan, _ = discover(self.src)
                    self.assertEqual(plan["target_language"], "en")
                    self.assertTrue(plan["language_locked"])
                    (self.src / filename).unlink()
        self.write("case.json", {"target_language": "en"})
        self.write("capability_scope.json", {"requested_language_mode": "zh", "allowed_languages": ["en", "zh"]})
        self.assertEqual(discover(self.src)[1]["target_language"], "zh")

    def test_bilingual_order_and_explicit_actions(self):
        self.write("case.json", {"edition": "bilingual", "language_order": ["en", "zh"]})
        self.write("terms.json", {"labels": {"leaf": {"original": "Leef", "translations": {"en": "Leaf", "zh": "叶片"}}}})
        _, plan, _ = discover(self.src)
        self.assertEqual(plan["target_language"], "bilingual")
        self.assertEqual(plan["labels"][0]["expected_text"], "Leaf\n叶片")
        row = {"anchor": "leaf", "en": "Leaf", "zh": "叶片", "bilingual_order": "zh-en"}
        self.assertEqual(normalize_label(row, "bilingual", ["en", "zh"], 1)["expected_text"], "叶片\nLeaf")
        self.assertFalse(normalize_label({}, "en", ["en"], 1)["delete"])
        self.assertTrue(normalize_label({"action": "delete"}, "en", ["en"], 1)["delete"])

    def test_named_sections_nested_metadata_and_protections(self):
        self.write("terms.json", {
            "confirmed_translations": {"Wheat": "小麦", "ABA": "错误"},
            "chapters": [{"mapping": [{"source": "Rice", "target": "水稻"}]},
                         {"entries": [{"en": "Stem", "zh": "茎"}], "preserve_english": ["ET"]}],
            "metadata": {"glossary": {"terms": [["Ear", "穗"]]}, "do_not_translate": {"LAI": True}},
            "glossary_map": {"Root": {"zh": "根"}},
            "translations": [{"from": "Leaf", "to": "叶"}],
            "labels": [{"old": "Yield", "new": "产量"}],
            "keep_as_english": ["ABA", "ET"], "protected_terms": [{"term": "VPD"}],
        })
        self.write("case.json", {"output_contract": {"properties": {"labels": {"type": "array"}}}})
        _, plan, brief = discover(self.src)
        self.assertEqual({r["source_text"]: r["expected_text"] for r in plan["labels"]},
                         {"Wheat": "小麦", "Rice": "水稻", "Stem": "茎", "Ear": "穗",
                          "Root": "根", "Leaf": "叶", "Yield": "产量"})
        self.assertCountEqual(plan["protected_terms"], ["ABA", "ET", "VPD", "LAI"])
        self.assertIn("protected_terms", brief)
        self.assertNotIn("错误", brief)

    def test_csv_utf8_bom_and_read_only_source_selection(self):
        self.write("terms.csv", '\ufeffSource,Target,Anchor\n"panicle, dry","穗，干重",weight\n')
        Image.new("RGB", (179, 100)).save(self.src / "plot.png")
        Image.new("RGB", (180, 100)).save(self.src / "original.png")
        snapshot = {p.name: p.read_bytes() for p in self.src.iterdir()}
        _, plan, _ = discover(self.src)
        self.assertTrue(plan["wide_banner"])
        self.assertEqual(plan["labels"][0]["source_text"], "panicle, dry")
        self.assertEqual(plan["labels"][0]["expected_text"], "穗，干重")
        self.assertEqual(plan["labels"][0]["label_id"], "weight")
        self.assertFalse(discover(self.src, "plot.png")[1]["wide_banner"])
        self.assertEqual(snapshot, {p.name: p.read_bytes() for p in self.src.iterdir()})

    def test_tool_hints_without_literal_keys_even_when_yaml_is_absent(self):
        self.write("environment/resources.yaml", """
tools:
  - {name: canopy-vision, type: VISION, token: secret-123456, api_key_env: SCI_API_KEY}
  - model: canopy-editor
    type: EDIT
    endpoint: https://farm.invalid/edit?api_key=literal-key-1
    token_var: EDIT_TOKEN
    auth_name: default-editor
    api_key: "${RUNTIME_KEY}"
    password: 1234abcd
    access_key: SESSION_KEY
""")
        for unavailable in (False, True):
            with self.subTest(no_yaml=unavailable), patch.dict(sys.modules, {"yaml": None} if unavailable else {}):
                brief = discover(self.src)[2]
                for hint in ("VISION", "EDIT", "canopy-vision", "canopy-editor", "SCI_API_KEY", "EDIT_TOKEN",
                             "default-editor", "${RUNTIME_KEY}", "SESSION_KEY", "https://farm.invalid/edit"):
                    self.assertIn(hint, brief)
                for secret in ("secret-123456", "1234abcd", "literal-key-1"):
                    self.assertNotIn(secret, brief)

    def test_malformed_optional_file_and_editable_svg(self):
        self.write("original.svg", '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 300"/>')
        self.write("terms.json", "{")
        _, plan, _ = discover(self.src)
        self.assertEqual(plan["size"], [900, 300])
        self.assertTrue(plan["warnings"])


if __name__ == "__main__":
    unittest.main()
