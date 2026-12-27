import sys
sys.dont_write_bytecode = True

import contextlib
import io
import json
import runpy
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
ENTRY = BASE / "engine" / "scion_revision.py"
ENGINE = runpy.run_path(str(ENTRY))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def read_json(path):
    return json.loads(path.read_bytes())


class CrossDomainClaimVerification(unittest.TestCase):
    def run_plan(self, add_pages, checks, *, files=None, expect_ok=True):
        with ENGINE["delivery"].crop_workspace() as root:
            raw, work, out = (Path(root) / n for n in ("input", "work", "output"))
            raw.mkdir()
            write_json(raw / "case.json", {
                "case_id": "CLAIM-AUDIT-77",
                "output_contract": [
                    "case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"
                ],
            })
            (raw / "task.md").write_text("Verify quantitative claims against source evidence.", encoding="utf-8")
            for rel, content in (files or {}).items():
                target = raw / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    target.write_bytes(content)
                else:
                    target.write_text(content, encoding="utf-8")
            write_json(work / "patch_spec.json", {
                "draft": None,
                "deliver": "presentation.pptx",
                "add": add_pages,
                "evidence_checks": checks,
            })
            args = [str(ENTRY), "build", "--input", str(raw), "--work", str(work), "--output", str(out)]
            lookup = shutil.which
            with patch.object(sys, "argv", args), \
                    patch.object(shutil, "which", lambda n, *a, **kw: None if n in ("soffice", "libreoffice") else lookup(n, *a, **kw)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = ENGINE["main"]()
            self.assertEqual(rc == 0, expect_ok, (rc, read_json(out / "result.json")))
            return (
                read_json(out / "result.json"),
                (work / "claim_audit_failure.json").is_file(),
                (out / "presentation.pptx").is_file(),
            )

    def test_english_number_first_and_co_located_metric_swap_blocked(self):
        src = "# Benchmark\nEncoder-V2 reached 94.2% precision and 81.5% recall on Panel C (n=150).\n"
        good_claim = {
            "slide": 1, "measure": "precision", "entity": "Encoder-V2", "window": "Panel C",
            "figure": 94.2, "unit": "%", "basis": "n=150",
            "origin": "benchmark.md", "anchor": "L2",
            "excerpt": "Encoder-V2 reached 94.2% precision and 81.5% recall on Panel C (n=150).",
        }
        res, _, _ = self.run_plan(
            [{"title": "Encoder-V2 reaches 94.2% precision on Panel C (n=150)", "lines": ["Recall stays at 81.5%."]}],
            [good_claim],
            files={"benchmark.md": src},
            expect_ok=True,
        )
        self.assertEqual(res["factual_status"], "verified")
        self.assertTrue(res["file_integrity_passed"])
        self.assertFalse(res["review_required"])

        # Swap 81.5% (recall) into precision claim -> must block as measure_conflict
        swapped = dict(good_claim, figure=81.5)
        bad, has_failure_report, _ = self.run_plan(
            [{"title": "Encoder-V2 reaches 81.5% precision on Panel C (n=150)", "lines": ["Evaluated cleanly."]}],
            [swapped],
            files={"benchmark.md": src},
            expect_ok=False,
        )
        self.assertEqual(bad["factual_status"], "conflict_detected")
        self.assertEqual(bad["claims"][0]["reason"], "measure_conflict")
        self.assertTrue(has_failure_report)

    def test_unverified_value_keeps_verified_edits_and_flags_review(self):
        src = "# Results\nEncoder-V2 reached 94.2% precision and 81.5% recall on Panel C.\n"
        c_ok = {
            "slide": 1, "measure": "precision", "entity": "Encoder-V2",
            "figure": 94.2, "unit": "%", "origin": "results.md", "anchor": "L2",
            "excerpt": "Encoder-V2 reached 94.2% precision",
        }
        c_missing = {
            "slide": 1, "measure": "precision", "entity": "Encoder-V3",
            "figure": 97.8, "unit": "%", "origin": "results.md", "anchor": "L2",
            "excerpt": "Encoder-V2 reached 94.2% precision",
        }
        res, _, has_deck = self.run_plan(
            [{"title": "Encoder-V2 precision 94.2%", "lines": ["Encoder-V3 precision 97.8% reported informally."]}],
            [c_ok, c_missing],
            files={"results.md": src},
            expect_ok=True,
        )
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["file_integrity_passed"])
        self.assertEqual(res["factual_status"], "review_required")
        self.assertTrue(res["review_required"])
        self.assertEqual(res["claims"][0]["status"], "verified")
        self.assertEqual(len(res["unverified_claims"]), 1)
        self.assertEqual(res["unverified_claims"][0]["reason"], "source_not_verified")
        self.assertTrue(has_deck)

    def test_chinese_semantic_variants_and_direction_reversal_blocked(self):
        src = "# 小麦试验\n小麦品系M4灌浆期氮素利用效率 ≥ 62.4%，籽粒蛋白含量 14.8%（样本量n=36）。\n"
        base = {
            "slide": 1, "measure": "氮素利用效率", "entity": "M4", "window": "灌浆期",
            "figure": 62.4, "unit": "%", "relation": ">=", "basis": "n=36",
            "origin": "wheat.md", "anchor": "L2",
            "excerpt": "小麦品系M4灌浆期氮素利用效率 ≥ 62.4%，籽粒蛋白含量 14.8%（样本量n=36）。",
        }
        # Baseline valid check
        ok, _, _ = self.run_plan(
            [{"title": "M4灌浆期氮素利用效率 ≥ 62.4%（n=36）", "lines": ["蛋白含量 14.8%。"]}],
            [base], files={"wheat.md": src}, expect_ok=True,
        )
        self.assertEqual(ok["factual_status"], "verified")

        cases = [
            ("entity", "M5", "M5灌浆期氮素利用效率 ≥ 62.4%（n=36）", "entity_conflict"),
            ("window", "抽穗期", "M4抽穗期氮素利用效率 ≥ 62.4%（n=36）", "window_conflict"),
            ("basis", "n=18", "M4灌浆期氮素利用效率 ≥ 62.4%（n=18）", "basis_conflict"),
            ("unit", "pp", "M4灌浆期氮素利用效率 ≥ 62.4 个百分点（n=36）", "unit_conflict"),
            ("relation", "<", "M4灌浆期氮素利用效率 < 62.4%（n=36）", "relation_conflict"),
        ]
        for field, bad_val, slide_title, expected_reason in cases:
            with self.subTest(field=field):
                mutated = dict(base, **{field: bad_val})
                res, _, _ = self.run_plan(
                    [{"title": slide_title, "lines": ["数据复核。"]}],
                    [mutated], files={"wheat.md": src}, expect_ok=False,
                )
                self.assertEqual(res["claims"][0]["reason"], expected_reason)

    def test_dimensionless_pdf_json_and_csv_sources(self):
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
        pdf_buf = io.BytesIO()
        with fitz.open() as doc:
            doc.new_page().insert_text((72, 72), "Model-K achieved 0.94 AUROC on Split-B.")
            doc.save(pdf_buf)
        files = {
            "study.pdf": pdf_buf.getvalue(),
            "metrics.json": json.dumps({"records": [{"entity": "Model-K", "measure": "latency", "value": 12.5, "unit": "ms"}]}),
            "table.csv": "model,throughput (req/s)\nModel-K,420\n",
        }
        pages = [
            {"title": "Model-K reached 0.94 AUROC on Split-B", "lines": ["Model-K latency 12.5 ms."]},
            {"title": "Throughput comparison", "table": {"headers": ["model", "throughput (req/s)"], "rows": [["Model-K", "420"]]}},
        ]
        checks = [
            {"slide": 1, "measure": "AUROC", "entity": "Model-K", "window": "Split-B", "figure": 0.94, "unit": "",
             "origin": "study.pdf", "anchor": "P1", "excerpt": "Model-K achieved 0.94 AUROC on Split-B."},
            {"slide": 1, "measure": "latency", "entity": "Model-K", "figure": 12.5, "unit": "ms",
             "origin": "metrics.json", "anchor": "$.records[0]", "excerpt": '"value": 12.5'},
            {"slide": 2, "measure": "throughput", "entity": "Model-K", "figure": 420, "unit": "req/s",
             "origin": "table.csv", "anchor": "R2C2", "excerpt": "Model-K,420"},
        ]
        res, _, _ = self.run_plan(pages, checks, files=files, expect_ok=True)
        self.assertEqual(res["factual_status"], "verified")
        self.assertEqual([c["status"] for c in res["claims"]], ["verified", "verified", "verified"])


if __name__ == "__main__":
    unittest.main()
