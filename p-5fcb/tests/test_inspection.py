import sys
sys.dont_write_bytecode = True

import csv
import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "furrow_cells.py"


class FieldInspection(unittest.TestCase):
    """Exercise read-only discovery with no case file, task brief or prior plan."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.raw, self.work, self.out = (root / s for s in ("field", "desk", "edition"))
        self.raw.mkdir()

    def inspect(self):
        before = {p.name: p.read_bytes() for p in self.raw.iterdir()}
        run = subprocess.run([sys.executable, "-B", ENGINE, "inspect", "--input", self.raw,
                              "--work", self.work, "--output", self.out], capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.raw.iterdir()})
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))
        self.assertTrue((self.work / "ledger_digest.md").read_bytes())
        return json.loads((self.work / "ledger.starter.json").read_bytes())

    def test_empty_study_has_no_synthetic_dataset(self):
        plan = self.inspect()
        self.assertIsNone(plan.get("dataset"))
        self.assertFalse(plan.get("candidates"))
        self.assertFalse(plan.get("measures"))

    def test_tsv_units_and_identifier_spelling(self):
        text = "plot_id\tleaf (mg/kg)\tarea [m²]\tlight\n0007\t13.2\t0.4\t1.20×10⁻³ mW\n"
        for encoding in ("utf-8", "utf-16", "utf-16-be", "utf-16-le"):
            with self.subTest(encoding=encoding):
                (self.raw / "leaf.tsv").write_bytes(text.encode(encoding))
                plan = self.inspect()
                self.assertEqual(plan["dataset"], "leaf.tsv")
                self.assertEqual(plan["encoding"], encoding)
                self.assertEqual(plan["separator"], "\t")
                self.assertEqual(plan["columns"], text.splitlines()[0].split("\t"))
                self.assertNotIn("plot_id", plan["measures"])
                self.assertEqual({c: r["from_unit"] for c, r in plan["measures"].items()},
                                 {"leaf (mg/kg)": "mg/kg", "area [m²]": "m²", "light": "mW"})

    def test_chinese_long_readings_and_observed_unit_variants(self):
        text = "样方,指标,测定值,单位\n001,氮,1,mg/kg\n002,氮,0.02,g/kg\n001,温度,15,°C\n"
        (self.raw / "抽穗.csv").write_bytes(text.encode("gb18030"))
        plan = self.inspect()
        self.assertEqual((plan["dataset"], plan["encoding"]), ("抽穗.csv", "gb18030"))
        self.assertEqual((plan["mode"], plan["analyte"], plan["value"], plan["unit_column"]),
                         ("long", "指标", "测定值", "单位"))
        self.assertEqual(plan["units"]["温度"], "°C")
        self.assertEqual(plan["candidates"][0]["observed_units"]["氮"], ["g/kg", "mg/kg"])

    def test_reviewed_long_plan_builds_across_two_station_encodings(self):
        north = "样方,指标,测定值,单位\n001,氮,2000,mg/kg\n001,温度,25 ± 0.5,°C\n"
        south = "样方\t指标\t测定值\t单位\n002\t氮\t1.20×10⁻³\tg/kg\n002\t温度\t273.15\tK\n"
        (self.raw / "北.csv").write_bytes(north.encode("gb18030"))
        (self.raw / "南.tsv").write_bytes(south.encode("utf-16"))
        plan = self.inspect()
        self.assertEqual(plan["mode"], "long")
        self.assertEqual({s["encoding"] for s in plan["sources"]}, {"gb18030", "utf-16"})
        plan.update(key=["样方"], units={"氮": "g/kg", "温度": "K"})
        path = self.work / "approved.json"
        path.write_bytes(json.dumps(plan, ensure_ascii=False).encode())
        for verb in ("build", "verify"):
            run = subprocess.run([sys.executable, "-B", ENGINE, verb, "--source", self.raw,
                                  "--scratch", self.work, "--publish", self.out, "--plan", path],
                                 capture_output=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
        with (self.out / "cleaned.csv").open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["样方"], r["指标"], Decimal(r["测定值"]), r["单位"]) for r in rows], [
            ("001", "氮", Decimal("2"), "g/kg"), ("001", "温度", Decimal("298.15"), "K"),
            ("002", "氮", Decimal("0.00120"), "g/kg"), ("002", "温度", Decimal("273.15"), "K")])
        self.assertEqual(rows[1]["测定值_spread"], "0.5")
        with (self.out / "cell_audit.csv").open(encoding="utf8", newline="") as f:
            coordinates = [(r["dataset"], r["row"], r["column"]) for r in csv.DictReader(f)]
        self.assertEqual(len(coordinates), 16)
        self.assertEqual(len(set(coordinates)), 16)

    def test_aggregate_grain_and_count_column(self):
        (self.raw / "means.csv").write_bytes(b"treatment,n,mean_yield,sd\nA,15,2.3,0.1\n")
        plan = self.inspect()
        self.assertEqual(plan["mode"], "aggregate")
        self.assertEqual(set(plan["measures"]), {"mean_yield", "sd"})
        self.assertEqual(plan["candidates"][0]["row_count"], 1)
        self.assertFalse(plan["key"])

    def test_database_relation_and_alternative_sources(self):
        with closing(sqlite3.connect(self.raw / "field.db")) as db:
            db.execute('CREATE TABLE "leaf ""A""" (plot_id TEXT, "dry mass (g)" TEXT)')
            db.execute('INSERT INTO "leaf ""A""" VALUES (?, ?)', ("001", "12.4"))
            db.commit()
        plan = self.inspect()
        self.assertEqual((plan["dataset"], plan["relation"]), ("field.db", 'leaf "A"'))
        self.assertEqual(plan["measures"]["dry mass (g)"]["from_unit"], "g")
        (self.raw / "codes.csv").write_bytes(b"code,label\n01,dry\n")
        plans = self.inspect()
        self.assertFalse(plans.get("sources"))
        self.assertIsNone(plans["dataset"])
        self.assertEqual({(p["dataset"], p["relation"]) for p in plans["candidates"]},
                         {("field.db", 'leaf "A"'), ("codes.csv", None)})

    def test_matching_repaired_headers_and_mixed_encodings(self):
        (self.raw / "north.csv").write_bytes("plot_id,,soil,soil,soil__2\n001,A,1,2,3\n".encode("utf-16"))
        (self.raw / "south.tsv").write_bytes(" plot_id \t\tsoil\tｓｏｉｌ\tsoil__2\n002\tB\t4\t5\t6\n".encode())
        plan = self.inspect()
        self.assertEqual(plan["columns"], ["plot_id", "column_2", "soil", "soil__3", "soil__2"])
        self.assertEqual([(s["dataset"], s["encoding"], s["separator"]) for s in plan["sources"]],
                         [("north.csv", "utf-16", ","), ("south.tsv", "utf-8", "\t")])
