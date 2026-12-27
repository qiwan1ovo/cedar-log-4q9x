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


import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


BASE = Path(__file__).resolve().parents[1]
LOADER = importlib.util.spec_from_file_location("field_receipt", BASE / "engine" / "delivery.py")
release = importlib.util.module_from_spec(LOADER)
LOADER.loader.exec_module(release)


class DeliveryContract(unittest.TestCase):
    def test_multilingual_field_names_and_byte_order_marks(self):
        header = "品种编号,叶氮 (mg/kg),plot #7\n００１,0,雨养\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-32", "gb18030"):
            with self.subTest(encoding=encoding):
                self.assertEqual(release.decode(header.encode(encoding)), header)

    def test_required_artifacts_and_nested_result_fields(self):
        fields, names = release.requirements({
            "result.json": {"required": ["case_id", {"key": "科研限定语"}]},
            "required_artifacts": [{"path": "/app/output/水稻/叶氮.csv"}, {"filename": "图.svg"},
                                   {"filename": "草稿.md", "optional": True}],
            "deliverables": {"report": "田间报告.md", "optional": {"path": "notes.txt", "required": False}}})
        self.assertEqual(fields, {"case_id", "科研限定语"})
        self.assertEqual(names, {"水稻/叶氮.csv", "图.svg", "田间报告.md"})

    def test_presence_is_recomputed_for_empty_and_removed_outputs(self):
        with crop_workspace() as d:
            folder = Path(d)
            report = folder / "产量.csv"
            data = {"case_id": "001苗", "status": "partial", "issues": []}
            def save(path, payload):
                path.write_bytes(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf8"))
            ticket = release.Receipt(folder / "result.json", data, [report.name, "result.json"], save)
            ticket.save()
            self.assertFalse(data["all_present"])
            report.write_bytes(b"")
            self.assertEqual(ticket.save(final=True), 1)
            data["issues"].clear()
            report.write_bytes(b"plot,yield\n1,0\n")
            ticket.expected.add(report.name)
            self.assertEqual(ticket.save(final=True), 0)
            self.assertTrue(data["all_present"])
            report.unlink()
            data["status"] = "completed"
            self.assertEqual(ticket.save(final=True), 1)
            self.assertEqual(data["missing_files"], [report.name])
            self.assertEqual(data["status"], "partial")
            self.assertTrue(data["uncertainty"])

    def test_no_user_override_or_path_escape_even_if_destination_is_read_only(self):
        for field in ("provenance", "all_present", "missing_files"):
            with self.assertRaises(ValueError):
                release.protect({field: True})
        with crop_workspace() as d:
            root = Path(d)
            for name in ("../rice.csv", "/input/case.json", "trial/../../soil.csv", "p\\leaf.png", ""):
                self.assertFalse(release.present(root, name))
            with patch.object(Path, "stat", side_effect=PermissionError("read-only trial archive")):
                self.assertFalse(release.present(root, "叶片.csv"))

    def test_bundled_schema_with_no_optional_validator(self):
        schema = json.loads(next((BASE / "schemas").glob("*.json")).read_bytes())
        with patch.dict(sys.modules, {"jsonschema": None}):
            validator = release.LocalValidator(schema)
            for example in schema["examples"]:
                self.assertEqual(list(validator.iter_errors(example)), [])
                damaged = dict(example)
                del damaged[schema["required"][0]]
                self.assertTrue(list(validator.iter_errors(damaged)))
                annotated = dict(example, case_id="Rice-007", reviewer_note="Compare plots at heading.")
                annotated.pop("responses", None)
                self.assertEqual(list(validator.iter_errors(annotated)), [])
            for malformed in (None, [], "", 0):
                self.assertTrue(list(validator.iter_errors(malformed)))

    def test_optional_fields_and_stale_prints_do_not_mask_missing_evidence(self):
        rules = {"files": {"required": ["canopy.png"], "optional": ["notes.md"]},
                 "result_schema": {"properties": {"season": {}, "details": {}}, "required": ["season"]}}
        fields, names = release.requirements(rules)
        self.assertEqual(names, {"canopy.png"})
        with crop_workspace() as d:
            folder = Path(d)
            data = dict.fromkeys(fields | {"issues", "warnings"})
            data.update(status="partial", problems=[], season="秋")
            ticket = release.Receipt(folder / "result.json", data, names,
                                     lambda p, v: p.write_text(json.dumps(v, allow_nan=False), encoding="utf8"), rules)
            self.assertEqual(ticket.optional, {"details"})
            self.assertEqual(data["warnings"], [])
            (folder / "canopy.png").write_bytes(b"previous review")
            data["warnings"] = "Recheck font"
            ticket.unavailable.add("canopy.png")
            self.assertEqual(ticket.save(final=True), 1)
            self.assertEqual(data["missing_files"], ["canopy.png"])
            self.assertEqual(data["issues"], data["problems"])
            self.assertNotIn("Recheck font", data["uncertainty"])
            self.assertEqual(data["warnings"], "Recheck font")
            self.assertEqual((folder / "canopy.png").read_bytes(), b"previous review")

    def test_atomic_write_preserves_prior_file_and_leaves_no_staging_file(self):
        with crop_workspace() as d:
            folder = Path(d)
            target = folder / "稻株.csv"
            target.write_bytes(b"sample,SPAD\n001,32\n")
            with patch.object(Path, "replace", side_effect=PermissionError("read-only directory")):
                with self.assertRaises(PermissionError):
                    release.atomic_write(target, b"new reading")
            self.assertEqual(list(folder.iterdir()), [target])
            self.assertEqual(target.read_bytes(), b"sample,SPAD\n001,32\n")

    def test_receipt_metadata_and_nested_agronomy_schema(self):
        with crop_workspace() as folder:
            out = Path(folder)
            (out / "wheat.csv").write_bytes(b"plot,yield\nR1,4.2\n")
            schema = {"type": "object", "required": ["contract_valid", "output_contract_check", "harvest"],
                      "properties": {"contract_valid": {"const": True},
                                     "output_contract_check": {"type": "object", "required": ["needs_agent_mapping"]},
                                     "harvest": {"type": "object", "required": ["yield"],
                                                 "properties": {"yield": {"type": "number", "minimum": 0}}}}}
            case = {"case_id": "WHEAT-04", "required_files": ["wheat.csv"],
                    "required_fields": ["station"], "output_contract": schema}
            ctx = {"case": case, "source": out, "publish": out, "allowed": None, "sources": {},
                   "values": {"harvest": {"yield": 4.2}, "station": "North plot"}}
            good = release.apply_contract({"status": "completed"}, ctx)
            self.assertTrue(good["contract_valid"], good)
            self.assertEqual(good["output_contract_check"]["needs_agent_mapping"], [])
            ctx["values"] = {"harvest": {"yield": -1}}
            bad = release.apply_contract({"status": "completed"}, ctx)
            self.assertEqual(bad["status"], "partial")
            self.assertEqual(bad["output_contract_check"]["needs_agent_mapping"], ["harvest", "station"])

    def test_whitelist_and_optional_trial_fields(self):
        with crop_workspace() as folder:
            out = Path(folder)
            (out / "grain.csv").write_bytes(b"plot,moisture\nR1,0.21\n")
            case = {"case_id": "M-4", "output_contract": {
                "grain_table": {"required": True, "type": "csv", "value": "grain.csv"},
                "required_fields": [{"key": "soil_comment", "type": "string", "required": False}]}}
            ctx = {"case": case, "source": out, "publish": out, "allowed": {"grain.csv", "result.json"},
                   "sources": {}, "values": {}, "seal": out / "seal.json"}
            self.assertTrue(release.apply_contract({"status": "completed"}, ctx)["contract_valid"])
            (out / "unapproved.csv").write_bytes(b"draft")
            with self.assertRaisesRegex(ValueError, "allowed_files"):
                release.standalone(ctx, out / "result.json")
            self.assertFalse((out / "result.json").exists())

    def test_closed_result_preserves_private_evidence_and_rejects_drift(self):
        with crop_workspace() as folder:
            work, out = Path(folder) / "work", Path(folder) / "output"
            out.mkdir()
            (out / "tiller.csv").write_bytes(b"plot,count\nA,7\n")
            entry = next(path.stem for path in (BASE / "engine").glob("*.py")
                         if path.stem in release.TOOLS)
            schema = {"type": "object", "additionalProperties": False,
                      "properties": {"case_id": {"type": "string"}, "tillers": {"type": "integer"},
                                     "station": {"type": "string"}},
                      "required": ["case_id", "tillers"]}
            context = {"entry": entry, "verb": "finalize", "work": work, "publish": out,
                       "source": Path(folder) / "input", "seal": work / "delivery_record.json",
                       "sources": {"plots.csv": "c" * 64}, "allowed": None,
                       "values": {"tillers": 7}, "case": {"case_id": "Wheat-7"}}
            path = out / "result.json"
            for spec in (schema, {"result_schema": schema}):
                context["case"]["output_contract"] = spec
                with patch.object(release, "_CONTEXT", context):
                    native = {"status": "completed", "issues": [], "station": None}
                    report = release.write_receipt(path, native, {"tiller.csv"})
                    self.assertTrue(report["contract_valid"])
                    self.assertIn("tiller.csv", report["artifacts"])
                    public = release.read_object(path)
                    self.assertEqual(public, {"case_id": "Wheat-7", "tillers": 7})
                    self.assertEqual(release.original(public), native)
                    with self.assertRaises(ValueError):
                        release.original(dict(public, stray=True))
                    self.assertEqual(release.standalone(context, path), 0)
                    self.assertEqual(release.read_object(path), public)
            context["values"] = {"tillers": "7"}
            self.assertFalse(release.apply_contract(native, context)["contract_valid"])
            context["values"] = {"tillers": 7}
            (out / "tiller.csv").write_bytes(b"plot,count\nA,0\n")
            with self.assertRaisesRegex(ValueError, "Artifact changed"):
                release.standalone(context, path)
