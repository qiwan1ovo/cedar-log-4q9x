import sys
sys.dont_write_bytecode = True

import importlib.util
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path


ENTRY = Path(__file__).resolve().parents[1] / "engine" / "furrow_cells.py"
LOADER = importlib.util.spec_from_file_location("field_arithmetic", ENTRY)
cells = importlib.util.module_from_spec(LOADER)
LOADER.loader.exec_module(cells)


def reading(token, source=None, target=None, **rule):
    if source:
        rule.update(from_unit=source, to_unit=target)
    scale = (cells.conversion(rule), Decimal("-Infinity"), Decimal("Infinity"))
    return cells.transform(token, rule, scale)


class ArithmeticChecks(unittest.TestCase):
    def test_power_notation_and_case_sensitive_prefixes(self):
        cases = (
            ("1.20×10⁻³ mW", "mW", "W", "0.00000120"),
            ("1.20×10⁻³ MW", "MW", "W", "1200"),
            ("25.00 g m⁻²", "g m⁻²", "kg/ha", "250.0"),
            ("1520", "kg ha⁻¹", "t/ha", "1.52"),
            ("1", "cm⁻²", "m⁻²", "10000"),
            ("1", "cm²", "m²", "0.0001"),
            ("12.00", "µg/L", "mg/L", "0.01200"),
        )
        for token, source, target, expected in cases:
            with self.subTest(token=token, source=source):
                self.assertEqual(reading(token, source, target)[0]["value"], expected)
        for source, target in (("m²", "m⁻²"), ("kg/ha", "kg/L"), ("mW", "K"), ("mg/L", "mmol/L")):
            with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                reading("1", source, target)
        self.assertEqual(reading("2 mm", "m", "cm")[0]["flag"], "corrupt")

    def test_temperature_center_endpoints_and_dispersion(self):
        center, _ = reading("68 ± 3.6 °F", "°F", "°C")
        self.assertEqual((center["value"], center["spread_value"]), ("20", "2"))
        reverse, _ = reading("20 ± 2 °C", "°C", "°F")
        self.assertEqual((reverse["value"], reverse["spread_value"]), ("68", "3.6"))
        for token, expected in (("(32, 212]", "(0, 100]"), ("[32, 68]", "[0, 20]"),
                                ("(14, 32)", "(-10, 0)")):
            self.assertEqual(reading(token, "°F", "°C")[0]["value"], expected)
        bad, _ = reading("20 ± -0.01", "°C", "K")
        self.assertEqual((bad["value"], bad["spread_flag"], bad["spread_value"]),
                         ("293.15", "corrupt", ""))
        for role in ("spread", "SD", "SE", "sem"):
            negative, _ = reading("-2", role=role)
            self.assertEqual((negative["flag"], negative["value"]), ("corrupt", ""))
        self.assertEqual(reading("-2", scale_only=True)[0]["value"], "-2")

    def test_interval_order_precedes_display_rounding(self):
        valid, _ = reading("(1.20×10⁻³, 2.00×10⁻³]", "mg", "g")
        self.assertEqual(valid["value"], "(0.00000120, 0.00000200]")
        invalid, _ = reading("[5.002, 5.001]", places=2)
        self.assertEqual((invalid["flag"], invalid["value"]), ("reversed_interval", ""))
        missing, _ = reading("[<LOD, 2.0]", lod="0.5")
        self.assertEqual((missing["flag"], missing["value"]), ("incomplete_interval", ""))
        self.assertNotIn("bound", missing)

    def test_censor_limits_are_analytically_distinct(self):
        for token, op, expected in (("<LOD", "<", "0.001"), ("<LOQ", "<", "0.005"),
                                    (">ULOQ", ">", "0.1"), ("<2×10⁻³", "<", "0.000002"),
                                    ("ND", "", "")):
            with self.subTest(token=token):
                trace, _ = reading(token, "mg/L", "g/L", lod=1, loq=5, uloq=100)
                self.assertEqual((trace["value"], trace.get("bound_direction", ""), trace.get("bound", "")),
                                 ("", op, expected))
        limit, _ = reading("<LOQ", lod="0.1")
        self.assertEqual(limit.get("bound", ""), "")
        self.assertEqual(reading("<-4", "°C", "K")[0]["bound"], "269.15")

    def test_zero_requires_explicit_permission_and_a_missing_code(self):
        for token in ("0", "0.0", "0.00"):
            self.assertEqual(reading(token, sentinels=[0])[0]["value"], token)
            self.assertEqual(reading(token, allow_zero_as_missing=True)[0]["value"], token)
            masked, _ = reading(token, sentinels=["0.0"], allow_zero_as_missing=True)
            self.assertEqual((masked["flag"], masked["value"]), ("sentinel", ""))

    def test_compared_readings_use_exact_ratios_across_units(self):
        mg = reading("1000", "mg", "g")[1]
        grams = reading("1", "g", "g")[1]
        self.assertEqual(mg, grams)
        first, one = reading("1.245", places=2)
        second, two = reading("1.241", places=2)
        self.assertEqual((first["value"], second["value"]), ("1.24", "1.24"))
        self.assertNotEqual(one, two)
        third, signature = reading("1", "mg/L", "mmol/L", molar_mass=3)
        self.assertEqual(third["rounding"], "inexact_division")
        self.assertEqual(signature, (("numeric", Fraction(1, 3)),))
        self.assertLess(abs(Fraction(third["value"]) - Fraction(1, 3)), Fraction(1, 10**90))


if __name__ == "__main__":
    unittest.main()
