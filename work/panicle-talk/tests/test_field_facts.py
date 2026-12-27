"""Synthetic wheat and rice observations. The first ten tests double as offline probes."""
import copy
import importlib.util
import unittest
from pathlib import Path


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "panicle_talk.py"
SPEC = importlib.util.spec_from_file_location("field_checks", ENTRY)
talk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(talk)


def evidence(*texts):
    return {"evidence": {f"e{i}": {"file": "wheat.pdf", "locator": f"page {i}, block 1", "text": text}
                         for i, text in enumerate(texts, 1)}}


def row(**cells):
    return dict(file="rice.tsv", locator="line 2", cells=cells,
                text=" | ".join(f"{k} = {v}" for k, v in cells.items()))


class FieldAdversaries(unittest.TestCase):
    def setUp(self):
        self.index = evidence("Irrigated wheat at flowering yielded 6.20 t/ha.",
                              "Control wheat yielded 5.00 t/ha.",
                              "Scale-up across seasons was not tested. The yield difference was not significant.")
        self.page = dict(kind="claim", title="Irrigated wheat outyielded control wheat", seconds=50,
                         sources=["e1", "e2", "e3"], bullets=["Irrigated wheat yielded 6.20 t/ha.",
                                                               "Control wheat yielded 5.00 t/ha."],
                         notes={"guide": "Read the treatment labels before comparing yields."})
        self.claims = [dict(subject=label, value=value, metric="yield", source=key, unit="t/ha")
                       for key, label, value in (("e1", "Irrigated", "6.20"), ("e2", "Control", "5.00"))]
        self.gap = dict(name="Yield gap", unit="t/ha", value="1.20", formula="a - b",
                        inputs={key: dict(claim) for key, claim in zip(("a", "b"), self.claims)})

    def inspect(self, **overrides):
        return talk.page_facts(dict(self.page, **overrides), self.index, 2, "WHEAT-195")

    def block(self, pattern, **overrides):
        with self.assertRaisesRegex(talk.Review, pattern):
            self.inspect(**overrides)

    def test_correct_treatment_records(self):
        self.claims[0].update(conditions="at flowering", comparator="Control", quote=self.page["bullets"][0]
                              .replace("wheat", "wheat at flowering"), page=1)
        proof = self.inspect(claims=self.claims)
        self.assertEqual([c["locator"] for c in proof["claims"]], ["page 1, block 1", "page 2, block 1"])
        self.assertEqual([c["token"] for c in proof["grounding"]], ["6.20", "5.00"])
        self.assertTrue(all(c["verified"] for c in proof["claims"]))

    def test_fabricated_quote_or_key(self):
        self.block("Unknown citation", sources=["e1", "e2", "e999"])
        self.block("outside this page", claims=[dict(self.claims[0], source="e999")])
        self.block("quote", claims=[dict(self.claims[0], quote="Wheat was grown in a rain shelter.")])
        self.block("quote", bullets=["The field report stated “Wheat was tested in four provinces.”"])

    def test_wrong_page_or_record(self):
        claim = dict(self.claims[0], quote=self.index["evidence"]["e1"]["text"])
        self.block("wrong physical page", claims=[dict(claim, page=2)])
        self.block("quote", claims=[dict(claim, source="e2")])
        self.block("wrong locator", claims=[dict(claim, locator="page 2, block 1")])
        self.block("outside this page", claims=[claim], sources=["e2", "e3"])

    def test_uncited_body_or_conclusion(self):
        self.block("Missing evidence", sources=[])
        self.block("Missing evidence", sources=[], title="Repeat the trial in other seasons",
                   bullets=["Cross-season validation remains necessary."])
        del self.page["sources"]
        self.block("Missing evidence")

    def test_altered_title_or_body(self):
        self.block("lacks evidence", title="Irrigated wheat yielded 7.20 t/ha")
        self.block("lacks evidence", bullets=["Control wheat yielded 5.0 t/ha."])
        self.block("lacks evidence", notes={"transition": "Compare this with -5.00 t/ha."})
        self.block("lacks evidence", bullets=["Wheat yield was +6.20 t/ha."])

    def test_altered_units(self):
        self.block("lacks evidence", bullets=["Irrigated wheat yielded 6.20 kg/ha."])
        self.index["evidence"]["e3"]["text"] = "Wheat samples were held at 25 °C for 30 min."
        for text in ("Samples were held at 25 K.", "Run the assay for 30 h.", "Run the assay for 30 hrs."):
            with self.subTest(text=text):
                self.block("lacks evidence", notes={"explain": text})

    def test_treatment_swap_without_claims(self):
        self.block("wrong treatment", title="Control wheat yielded 6.20 t/ha")
        self.block("wrong treatment", notes={"guide": "Irrigated wheat yielded 5.00 t/ha."})
        self.page.pop("bullets")
        self.block("wrong treatment", kind="columns", columns=[
            {"heading": "Control", "lines": ["Yield reached 6.20 t/ha."]},
            {"heading": "Irrigated", "lines": ["Yield reached 5.00 t/ha."]}])
        self.page["sources"] = ["e1"]
        for original, reversed_text in (
            ("A achieved 6.20 t/ha compared with 5.00 t/ha for B.",
             "A achieved 5.00 t/ha compared with 6.20 t/ha for B."),
            ("灌溉组产量为 6.20 t/ha，对照组为 5.00 t/ha。", "灌溉组为 5.00 t/ha，对照组为 6.20 t/ha。"),
            ("A 为 6.20 t/ha，B 为 5.00 t/ha。", "A 为 5.00 t/ha，B 为 6.20 t/ha。"),
            ("A 为 6.20，B 为 5.00。", "A 为 5.00，B 为 6.20。"),
            ("A achieved 6.20 compared with 5.00 for B.", "A achieved 5.00 compared with 6.20 for B.")):
            with self.subTest(original=original):
                self.index = evidence(original)
                self.inspect(bullets=[original])
                self.block("wrong treatment", bullets=[reversed_text])
        self.index = {"evidence": {"e1": row(treatment="Irrigated", yield_t="6.20", unit="t/ha"),
                                   "e2": row(treatment="Control", yield_t="5.00", unit="t/ha")}}
        self.block("wrong treatment", sources=["e1", "e2"], bullets=["Control yield was 6.20 t/ha."])

    def test_polarity_significance_and_single_plot(self):
        for sentence in ("We confirmed scale-up across seasons.", "The yield significantly increased.",
                         "The study demonstrated scale-up."):
            with self.subTest(sentence=sentence):
                self.block("reverses", notes={"explain": sentence})
        for negative, positive in (
            ("尚未开展跨季放大验证。", "已完成跨季验证。"), ("差异未达显著。", "产量显著提高。"),
            ("无显著差异。", "差异显著。"), ("尚未推广。", "已证实可以推广。"),
            ("Scale-up remains to be tested.", "Scale-up is verified."),
            ("Cross-season performance was not evaluated.", "Cross-season performance was validated."),
            ("单小区产量为 6.20 t/ha。", "平均产量为 6.20 t/ha。"),
            ("An individual device measured 6.20 t/ha.", "The mean was 6.20 t/ha.")):
            with self.subTest(source=negative):
                self.index["evidence"]["e3"]["text"] = negative
                self.inspect(bullets=[negative])
                self.block("reverses|single observation", bullets=[positive])

    def test_verified_difference_and_relative_gain(self):
        relative = dict(self.gap, name="Relative gain", unit="%", value="24.0", formula="round((a/b-1)*100, 1)")
        proof = self.inspect(derived_metrics=[self.gap, relative], claims=self.claims,
                             title="Irrigated wheat gained 1.20 t/ha",
                             bullets=["The relative gain was 24.0%."],
                             notes={"explain": "Read the difference of 1.20 t/ha against control wheat."})
        self.assertEqual([a["derived_metric"] for a in proof["grounding"]], ["Yield gap", "Yield gap", "Relative gain"])
        self.assertEqual([a["recomputed"] for a in proof["derived_metrics"]], ["1.20", "24.0"])
        for item in proof["derived_metrics"]:
            self.assertTrue(item["verified"])
            self.assertEqual(item["inputs"]["b"]["locator"], "page 2, block 1")
            self.assertEqual(item["inputs"]["a"]["source"], "e1")

    def test_wrong_math_forged_baseline_and_doubling(self):
        self.block("recomputed", derived_metrics=[dict(self.gap, value="1.30")])
        forged = copy.deepcopy(self.gap)
        forged.update(value="2.20")
        forged["inputs"]["b"]["value"] = "4.00"
        self.block("signed measurement", derived_metrics=[forged])
        for sentence in ("Grain yield doubled.", "灌溉组产量翻倍。"):
            with self.subTest(sentence=sentence):
                self.block("exaggerates", derived_metrics=[self.gap], bullets=[sentence])


    def test_claim_conditions_cannot_migrate_from_the_other_arm(self):
        self.block("unsupported condition", claims=[dict(self.claims[1], conditions=["at flowering"])])
        self.index = evidence("Irrigated wheat at flowering yielded 6.20 t/ha. Control wheat yielded 5.00 t/ha.")
        self.page["sources"] = ["e1"]
        self.block("same clause", claims=[dict(self.claims[1], source="e1", value="6.20")])
        self.block("unsupported condition", claims=[dict(self.claims[1], source="e1", conditions="at flowering")])
        self.block("different clauses", claims=[dict(self.claims[0], quote="Control wheat yielded 5.00 t/ha.")])

    def test_scope_metric_and_direction_cannot_be_reassigned(self):
        self.block("wrong metric", claims=[dict(self.claims[0], metric="biomass")])
        self.block("reverses", claims=self.claims, title="Control wheat outyielded irrigated wheat")
        self.index["evidence"]["e1"]["scope"] = "prior"
        self.block("prior work", claims=self.claims)
        self.index["evidence"]["e1"]["scope"] = "schematic"
        self.block("schematic", claims=self.claims)
        self.block("schematic", derived_metrics=[self.gap])

    def test_mixed_aggregations_and_incompatible_units_do_not_pass(self):
        self.index["evidence"]["e1"]["text"] = "Irrigated wheat in a single plot yielded 6.20 t/ha."
        self.index["evidence"]["e2"]["text"] = "Control wheat had mean yield 5.00 t/ha."
        self.block("aggregation", derived_metrics=[self.gap])
        self.block("single observation", bullets=["The irrigated wheat mean was 6.20 t/ha."])
        self.index["evidence"]["e2"]["text"] = "Control wheat yielded 5.00 kg/ha."
        invalid = copy.deepcopy(self.gap)
        invalid["inputs"]["b"]["unit"] = "kg/ha"
        self.block("same input unit", derived_metrics=[invalid])

    def test_safe_arithmetic_rejects_code_constants_and_nonfinite_results(self):
        for formula in ("a**b", "a % b", "a-b.real", "abs(a-b, 0)", "max(a,b)", "__import__('os')",
                        "(a-b)/(b-b)", "a-5.00", "round(a-b, 200)", "a-0*b-5", "a/b//b",
                        "(lambda: a-b)()", "a if a else b", "a-b+1e999"):
            with self.subTest(formula=formula), self.assertRaises(talk.Review):
                self.inspect(derived_metrics=[dict(self.gap, formula=formula)])
        swapped = copy.deepcopy(self.gap)
        swapped["inputs"]["b"]["subject"] = "Irrigated"
        self.block("label absent", derived_metrics=[swapped])

    def test_percentage_points_and_named_array_operands_are_page_local(self):
        self.index = evidence("Irrigated rice survival was 81.20%.", "Control rice survival was 80.00%.")
        self.page.update(sources=["e1", "e2"], title="Irrigated rice showed higher survival",
                         bullets=["Survival rose by 1.20 percentage points."])
        inputs = [{"name": "t", "source": "e1", "label": "Irrigated", "unit": "%", "value": "81.20"},
                  {"name": "c", "source": "e2", "label": "Control", "unit": "%", "value": "80.00"}]
        metric = dict(name="Survival gap", value="1.20", unit="percentage points", formula="abs(c-t)", inputs=inputs)
        talk.validate({"pages": [dict(self.page, derived_metrics=[metric])]})
        report = self.inspect(derived_metrics=[metric])
        self.assertEqual(report["derived_metrics"][0]["recomputed"], "1.20")
        self.block("lacks evidence")
        self.block("lacks evidence", derived_metrics=[metric], bullets=["Survival rose by 1.20%."])

    def test_non_significance_claim_needs_a_real_qualifier(self):
        claim = dict(subject="yield", metric="difference", source="e3", polarity="not_significant")
        self.assertTrue(self.inspect(claims=[claim])["claims"][0]["verified"])
        self.block("unsupported polarity", claims=[dict(claim, subject="Irrigated", source="e1")])
        self.index["evidence"]["e3"]["text"] = "Wheat yield did not increase."
        self.block("negative finding", notes={"guide": "Wheat yield increased."})
