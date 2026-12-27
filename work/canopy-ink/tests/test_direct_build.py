import sys
sys.dont_write_bytecode = True

import hashlib
import json
import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "canopy_ink.py"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, allow_nan=False)
    path.write_bytes(data.encode("utf-8"))


class DirectBuild(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()) / ("series_" + secrets.token_hex(10))
        root.mkdir()
        self.addCleanup(shutil.rmtree, root)
        self.raw, self.work, self.out = [root / name for name in ("input", "work", "output")]
        self.raw.mkdir()
        self.receipt = self.out / "result.json"
        self.panel = "observations/buckwheat.svg"
        self.plan = self.work / "spec.json"

    def command(self, verb, *extra, rc=0):
        result = subprocess.run([sys.executable, "-B", ENGINE, verb, "--input", self.raw,
                                 "--work", self.work, "--output", self.out, *extra],
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, rc, (result.stderr, self.receipt.read_bytes()
                                                  if self.receipt.is_file() else None))
        self.assertNotIn(b"Traceback", result.stderr)
        if self.receipt.exists():
            data = json.loads(self.receipt.read_bytes())
            if not rc:
                self.assertEqual(data["status"], "completed")
                self.assertIs(data["contract_valid"], True)
                self.assertFalse(data["output_contract_check"]["needs_agent_mapping"])
            return data

    def trial(self, contract, alias):
        write(self.raw / "case.json", {"case_id": "B-038", "output_contract": contract})
        write(self.raw / "task.md", "Correct the leaf nitrogen label. Retain the units and value.")
        write(self.raw / self.panel, '<svg xmlns="h\x74tp://www.w3.org/2000/svg" width="360" height="120" '
              'viewBox="0 0 360 120"><text x="25" y="36">Leef nitrogen 32 mg/kg</text>'
              '<rect x="30" y="64" width="236" height="22" fill="#555"/></svg>')
        self.command("inspect")
        starter = json.loads((self.work / "series.starter.json").read_bytes())
        self.assertEqual(starter["sheets"], [self.panel])
        plan = {alias: self.panel, "case_id": "B-038", "description": "Buckwheat leaf assay",
                "notes": ["Preserve mg/kg"], "comments": {"unit": "dry mass"},
                "terms": {"Leef": "Leaf"}, "style": {"font_size": "15px", "node_fill": "#488"}}
        write(self.plan, plan)
        return plan

    def test_schema_auto_binding_rerun_and_digest_check(self):
        keys = {"status": {"const": "completed"}, "contract_valid": {"const": True},
                "figure": {"type": "string"}, "figure_png": {"type": "string", "const": "proof/plot.png"},
                "report_md": {"type": "string"}, "summary_json": {"type": "string"}}
        plan = self.trial({"type": "object", "properties": keys, "required": list(keys)}, "file")
        receipt = self.command("build", "--finalize-values", self.work / "absent.json")
        self.assertEqual(receipt["figure"], self.panel)
        self.assertEqual(receipt["report_md"], "report.md")
        self.assertEqual(receipt["figure_png"], "proof/plot.png")
        self.assertEqual(receipt["summary_json"], "figure_details.json")
        doc = self.out / self.panel
        self.assertIn("Leaf nitrogen 32 mg/kg", "".join(ET.parse(doc).getroot().itertext()))
        before = doc.read_bytes()
        plan["style"]["node_fill"] = "#702030"
        write(self.plan, plan)
        rebuilt = self.command("build")
        self.assertNotEqual(before, doc.read_bytes())
        self.assertEqual(self.command("verify"), rebuilt)
        write(doc, "<svg/>")
        self.assertIn(self.panel, str(self.command("verify", rc=1)["problems"]))

    def test_nested_descriptors_and_closed_file_list(self):
        names = {"figure_svg": "release/leaf.svg", "caption_md": "words/leaf.md",
                 "report": "review.md", "results": "audit/summary.json"}
        contract = {k: {"type": "string", "required": True, "value": name} for k, name in names.items()}
        contract["allowed_files"] = ["result.json", *names.values()]
        contract["reviewer"] = {"required": False, "type": "string"}
        self.trial(contract, "source")
        receipt = self.command("run")
        self.assertEqual(set(receipt["artifacts"]), set(names.values()))
        for key, name in names.items():
            self.assertEqual(receipt[key], name)
            self.assertEqual(receipt["artifacts"][name], hashlib.sha256((self.out / name).read_bytes()).hexdigest())
        self.assertIn("32 mg/kg", (self.out / names["caption_md"]).read_text(encoding="utf-8"))
        self.assertEqual(receipt, self.command("finalize", "--finalize-values", self.work / "absent.json"))

    def test_flat_named_deliverables_and_print_proof(self):
        names = {"figure": "published/plot.svg", "figure_png": "published/plot.png",
                 "figure_pdf": "print/plot.pdf", "caption": "treatment.md", "report_md": "field.md"}
        self.trial(names, "data")
        receipt = self.command("build")
        self.assertEqual({key: receipt[key] for key in names}, names)
        self.assertTrue((self.out / names["figure_pdf"]).read_bytes().startswith(b"%PDF-"))
        self.assertEqual((self.out / names["figure"]).read_bytes(), (self.out / self.panel).read_bytes())
        self.assertEqual(receipt, self.command("verify"))

    def test_absent_overlay_is_only_optional_for_resolved_fields(self):
        self.command("inspect")
        self.assertEqual(json.loads((self.work / "series.starter.json").read_bytes())["sheets"], [])
        plan = self.trial({"required": ["station"], "properties": {"station": {"type": "string"}}}, "feed")
        plan["panels"] = [{"source": plan.pop("feed"), "description": "First collection"}]
        write(self.plan, plan)
        answers = self.work / "answers.json"
        receipt = self.command("build", "--finalize-values", answers, rc=1)
        self.assertEqual(receipt["output_contract_check"]["needs_agent_mapping"], ["station"])
        write(answers, {"station": "Field 7"})
        receipt = self.command("finalize", "--finalize-values", answers)
        self.assertEqual(receipt["station"], "Field 7")
        self.assertEqual(receipt, self.command("verify"))

    def test_no_renaming_an_existing_treatment_to_satisfy_new_artwork(self):
        self.trial({"figure_svg": {"type": "string", "required": True},
                    "required_figures": ["new/saline.svg"]}, "source")
        receipt = self.command("build", rc=1)
        self.assertEqual(receipt["figure_svg"], self.panel)
        self.assertIn("new/saline.svg", receipt["missing_files"])
        self.assertFalse((self.out / "new/saline.svg").exists())
        queue = json.loads((self.work / "drawing_tasks.json").read_bytes())
        self.assertEqual([job["destination"] for job in queue], ["new/saline.svg"])
