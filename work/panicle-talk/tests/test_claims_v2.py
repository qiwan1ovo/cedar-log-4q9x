"""Offline cross-discipline adversaries for the physical-page fact gate."""
import csv
import unittest

from engine.claim_audit import audit, is_schematic, notes_text


class Claims(unittest.TestCase):
    def setUp(self):
        self.quote = ("Control yielded 5.00 t/ha, Treatment yielded 6.20 t/ha. "
                      "Both dried for 45 min. Change was −2.0%. "
                      "Smith et al. (2024), Li (2021) and Wu (2010) reported similar findings.")
        self.slide = dict(kind="findings", title="Treatment increased the response",
                          notes={"guide": "Compare the groups before inferring a mechanism.",
                                 "caveat": "We have limited information on replication."},
                          page=1, quote=self.quote)
        self.plan = dict(title="From measurements to interpretation", case_id="SYN-1",
                         cover_notes="I will discuss the evidence behind this experiment.",
                         paper="trial.pdf", slides=[self.slide])
        self.index = dict(pages=[dict(source="trial.pdf", page=1, text=self.quote)])

    def source(self, text):
        self.index["pages"][0]["text"] = self.slide["quote"] = text

    def run_audit(self, **overrides):
        plan = dict(self.plan, slides=[dict(self.slide, **overrides)])
        return audit(plan, self.index, [])[0]

    def reject(self, error, **overrides):
        with self.assertRaisesRegex(ValueError, error):
            self.run_audit(**overrides)

    def test_contiguous_quote_preserves_precision_and_superscripts(self):
        self.source("The efﬁciency of the poly-\nmer was 6.20 m², re\u00adsult −2.0%.")
        self.run_audit(quote="efficiency of the polymer was 6.20 m², result −2.0%")
        for q in ("polymer was 6.2 m²", "polymer was 6.20 m2", "result 2.0%",
                  "The efficiency result", ""):
            self.reject("quote", quote=q)
        for page in (0, True, 2):
            self.reject("physical page", page=page)
        self.reject("physical page", source="other.pdf")

    def test_multi_author_prior_and_non_measurement_numbers(self):
        self.run_audit(role="prior", attribution=["Smith et al.", "Li", "Wu"],
                       title="Why does the result persist? A new reading of 2024",
                       bullets=["Slide 2, Step 4, Fig. 3A, Table 1 and Panel 7"],
                       notes="这里分 3 个方面，与图 7、表 8 和第 5 页一同对照。")
        self.reject("prior", role="prior")
        self.reject("prior", role="prior", attribution=["Smith", "Unknown"])
        self.reject("section label", title="研究背景：")
        self.run_audit(title="该方法如何改变材料的响应？" * 5)

    def test_cover_notes_and_schematic_rules(self):
        self.reject("notes", notes="")
        self.reject("notes", notes=self.slide["title"])
        self.assertEqual(notes_text({"explain": "one", "guide": "two"}), "one\ntwo")
        self.assertTrue(is_schematic(dict(kind="figure", figure={"is_schematic": True})))
        self.reject("schematic", kind="chart", is_schematic=True)
        self.reject("schematic", kind="chart", title="材料器件结构示意图")
        self.plan["subtitle"] = "Demo SYN-1"
        self.reject("case_id")

    def test_exact_signed_amounts_and_units(self):
        self.run_audit(title="Treatment yielded 6.20 t/ha", bullets=["Drying took 45 min", "Change: -2.0%"])
        for altered in ("7.20 t/ha", "6.20 kg/ha", "6.2 t/ha", "45 h",
                        "+2.0%", "2.0%", "+45", "−6.20 t/ha"):
            with self.subTest(altered=altered):
                self.reject("unsupported", summary=altered)
        self.reject("unsupported", kpis=[dict(label="Drying time", value=45, unit="s")])
        self.reject("unsupported", kind="table", table=dict(headers=["Arm", "Time (h)"], rows=[["Both", 45]]))
        self.reject("unsupported", kind="chart", chart=dict(categories=["Control"], unit="t/ha", values=[5.1]))

    def test_precise_swaps_and_ambiguous_groups(self):
        self.run_audit(bullets=["Compare Treatment and Control at 5.00 t/ha."])
        self.reject("swap", title="Control yielded 6.20 t/ha")
        self.reject("swap", kind="chart", chart=dict(categories=["Control", "Treatment"],
                    series=[dict(name="Metric", values=[6.2, 5])], unit="t/ha"))
        self.reject("swap", kind="table", table=dict(headers=["Arm", "Yield (t/ha)"],
                    rows=[["Control", 6.2], ["Treatment", 5]]))
        self.source("试验组为 6.20 t/ha，对照组为 5.00 t/ha。")
        self.reject("swap", title="对照组为 6.20 t/ha")
        self.source("One device reached 2.0 V and later 3.0 V.")
        self.run_audit(title="One device reached 3.0 V")

    def test_csv_and_tsv_rows_bind_explicit_units(self):
        for ext, sep in (("csv", ","), ("tsv", "\t")):
            self.plan["paper"] = "data." + ext
            self.source("Arm,Time (min)\nAlpha,45\nBeta,60".replace(",", sep))
            p = self.index["pages"][0]
            p.update(source=self.plan["paper"], rows=list(csv.reader(p["text"].splitlines(), delimiter=sep)))
            self.run_audit(title="Alpha took 45 min")
            self.reject("swap", title="Alpha took 60 min")
            self.reject("unsupported", title="Alpha took 45 h")

    def test_boundaries_are_local_and_require_topic_overlap(self):
        for original, valid, invalid in (
            ("本方法显著提升性能，但超过 50 mL 放大尚未测试。", "本方法显著提升性能", "放大已完成验证"),
            ("材料更稳定，但更大规模放大尚未测试。", "材料稳定性已验证", "更大规模放大已完成验证"),
            ("Tensile strength improved, but scale-up was not evaluated.",
             "Tensile strength was verified", "Scale-up was verified"),
            ("A single device reached 2 V.", "A single device reached 2 V", "The mean device response was 2 V"),
            ("单样本响应时间为 45 min。", "响应时间为 45 min", "平均响应时间为 45 min"),
            ("Voltage showed no significant difference.", "Power rose significantly", "Voltage rose significantly"),
        ):
            with self.subTest(original=original):
                self.source(original)
                self.run_audit(title=valid)
                self.reject("limitation", title=invalid)
        self.source("Not tested.")
        self.run_audit(title="Conductivity has been verified")

    def calculation(self):
        return dict(name="gap", formula="a-b", value="1.20", unit="t/ha",
                    operands=dict(a=dict(value="6.20", unit="t/ha"), b=dict(value="5.00", unit="t/ha")))

    def test_recompute_across_physical_pages(self):
        self.index["pages"].append(dict(source="trial.pdf", page=2, text="Baseline was 5.00 t/ha."))
        c = self.calculation()
        c["operands"]["b"].update(page=2, quote="Baseline was 5.00 t/ha.")
        pct = dict(c, name="gain", formula="round((a/b-1)*100, 1)", value="24.0", unit="%")
        row = self.run_audit(calculations=[c, pct], title="Gap: 1.20 t/ha", bullets=["Gain: 24.0%"])
        self.assertEqual([c["recomputed"] for c in row["calculations"]], ["1.20", "24.0"])
        self.assertEqual(row["calculations"][0]["operands"]["b"]["page"], 2)
        c["operands"]["b"].update(quote="Baseline was 4.00 t/ha.")
        self.reject("quote", calculations=[c])

    def test_arithmetic_is_closed_and_requires_real_operands(self):
        c = self.calculation()
        self.reject("recomputed", calculations=[dict(c, value="1.30")])
        self.reject("doubling", calculations=[c], summary="The response doubled")
        for formula in ("a ** b", "eval('a-b')", "(a-b).real", "(a-b) / (a-a)",
                        "a-5", "round(a-b, 90)", "max(a,b)", "abs(a-b, 2)"):
            with self.subTest(formula=formula), self.assertRaises(ValueError):
                self.run_audit(calculations=[dict(c, formula=formula)])
        c["operands"]["b"]["value"] = "4.00"
        self.reject("unsupported", calculations=[dict(c, value="2.20")])
        c["operands"]["b"].update(value=45, unit="min")
        self.reject("matching units", calculations=[c])
        c = self.calculation()
        c["operands"]["b"].update(statistic="mean")
        c["operands"]["a"].update(statistic="single")
        self.reject("single/mean", calculations=[c])


    def test_identifier_author_and_measurement_boundaries(self):
        self.plan.update(case_id=1037, title="Report 1037")
        self.reject("case_id")
        self.plan.update(title="Report 10371")
        self.source("The clinical response was -5.00 mS. Chen and Walker reported it in 2024.")
        self.reject("unmatched prior", role="prior", attribution="Li")
        self.run_audit(role="prior", attribution=["Chen", "Walker"])
        self.reject("quote", quote="5.00 mS")
        self.reject("unsupported", title="The response was -5.00 mA")
        self.source("Alpha reported 2021. Beta reported 2022.")
        self.run_audit(title="Alpha reported 2022", bullets=["Beta in 2021 discussed 3 个方面"])
        self.source("Alpha held 8 mg. Beta held 12 mg.")
        self.run_audit(title="Alpha findings cover 12 个方面", notes="For Alpha, see Slide 12 and Table 12.")
        self.reject("unsupported", kind="chart", chart=dict(categories=["Alpha", "Beta"],
                    series=[dict(name="Mass (kg)", values=[8, 12])]))

    def test_single_observation_does_not_imply_an_unrelated_mean(self):
        self.source("A single device reached 4.20 mS. Recovery was 60%.")
        self.run_audit(title="A mean recovery of 60% was recorded")
        self.reject("limitation", title="A mean device output of 4.20 mS was recorded")
        self.source("A single sample reached 6.20 t/ha. Mean response was 5.00 t/ha.")
        self.reject("single/mean", calculations=[self.calculation()])

