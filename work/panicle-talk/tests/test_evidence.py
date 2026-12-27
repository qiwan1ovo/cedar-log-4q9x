import sys
sys.dont_write_bytecode = True

import contextlib
import hashlib
import io
import json
import runpy
import secrets
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from pptx import Presentation
except ImportError as exc:
    raise RuntimeError("Install python-pptx for the briefing evidence tests.") from exc


KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "panicle_talk.py"
run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]


@contextlib.contextmanager
def field_workspace():
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.exists() or folder.is_symlink():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf8"))


def read(path):
    return json.loads(path.read_bytes())


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RiceBriefingEvidence(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(field_workspace())
        self.raw, self.work, self.out = [self.root / name for name in ("field", "study", "briefing")]
        self.raw.mkdir()
        self.case = {"case_id": "RICE-W07", "slide_count": 2, "duration_seconds": 90}
        (self.raw / "task.md").write_bytes(b"Explain drought responses at rice flowering.")
        (self.raw / "article.md").write_bytes(
            b"Water stress in rice\n\nWater stress reduced grain yield. Grain yield fell by 0.72 t/ha.\n")

    def stage(self, action, expected=0):
        status = run_cli(ENTRY, action, self.raw, self.work, self.out)
        self.assertEqual(status.returncode, expected, status.stderr)

    def build(self):
        write(self.raw / "case.json", self.case)
        self.stage("init")
        spec = self.work / "deck_spec.json"
        plan = read(spec)
        plan["pages"][1]["notes"]["transition"] = "Compare the flowering and grain filling phases."
        write(spec, plan)
        self.stage("build")

    def test_notes_and_source_anchors_match_the_native_deck(self):
        self.case["output_contract"] = {"required_files": ["speaker_notes.md", "evidence_map.json", "reproduce.py"],
                                        "required_fields": ["speaker_notes", "evidence_map", "reproduce"]}
        self.build()
        self.stage("verify")
        self.stage("finalize")
        receipt = read(self.out / "result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue(receipt["contract_valid"])
        for key, name in (("speaker_notes", "speaker_notes.md"), ("evidence_map", "evidence_map.json"),
                          ("reproduce", "reproduce.py")):
            self.assertEqual(receipt[key], name)
            self.assertEqual(receipt["artifacts"][name], checksum(self.out / name))
        trace = read(self.out / "evidence_map.json")
        self.assertEqual(trace["case_id"], "RICE-W07")
        self.assertEqual(trace["pptx_sha256"], checksum(self.out / "talk.pptx"))
        self.assertEqual(trace["source_sha256"], receipt["sources"])
        self.assertEqual(trace["speaker_notes_sha256"], checksum(self.out / "speaker_notes.md"))
        notes = (self.out / "speaker_notes.md").read_text(encoding="utf8")
        deck = Presentation(self.out / "talk.pptx")
        self.assertEqual(len(trace["slides"]), len(deck.slides))
        for page, slide in zip(trace["slides"], deck.slides):
            words = slide.notes_slide.notes_text_frame.text
            self.assertIn(words, notes)
            self.assertEqual(page["notes_sha256"], hashlib.sha256(words.encode()).hexdigest())
            for ref in page["sources"]:
                self.assertEqual(ref["sha256"], checksum(self.raw / ref["file"]))
                self.assertTrue(ref["locator"].startswith("line "))
        self.assertEqual(sum(p["seconds"] for p in trace["slides"]), 90)
        observation = trace["slides"][1]["grounding"][0]
        self.assertEqual((observation["token"], observation["unit"]), ("0.72", "t/ha"))
        self.assertEqual(observation["sources"], ["e2"])

    def test_evidence_is_regenerated_instead_of_trusting_published_text(self):
        self.build()
        for name in ("speaker_notes.md", "evidence_map.json", "reproduce.py"):
            with self.subTest(name=name):
                path = self.out / name
                original = path.read_bytes()
                if name == "speaker_notes.md":
                    path.write_bytes(original.replace(b"grain filling", b"germination"))
                elif name == "evidence_map.json":
                    path.write_bytes(original.replace(b"0.72", b"1.24"))
                else:
                    path.write_bytes(original + b"# altered\n")
                self.assertNotEqual(original, path.read_bytes())
                self.stage("verify", 1)
                self.assertIn(name, str(read(self.out / "result.json")["issues"]))
                self.stage("build")
        self.stage("verify")

    def test_replay_recovers_the_approved_notes_and_rejects_changed_inputs(self):
        self.build()
        self.stage("verify")
        replay = self.out / "reproduce.py"
        work, out = self.root / "other-work", self.root / "other-output"
        argv = [str(replay), "--kit-home", str(KIT), "--source", str(self.raw),
                "--scratch", str(work), "--publish", str(out)]
        with patch.object(shutil, "which", return_value=None), patch.object(sys, "argv", argv):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as done:
                runpy.run_path(str(replay), run_name="__main__")
            self.assertEqual(done.exception.code, 0)
            self.assertEqual(read(out / "result.json")["status"], "completed")
            self.assertEqual((out / "speaker_notes.md").read_bytes(), (self.out / "speaker_notes.md").read_bytes())
            self.assertEqual(read(work / "deck_spec.json"), read(self.work / "deck_spec.json"))
            prior = checksum(out / "talk.pptx")
            (self.raw / "article.md").write_bytes(b"Different grain yield trial.")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failed:
                runpy.run_path(str(replay), run_name="__main__")
            self.assertNotEqual(failed.exception.code, 0)
            self.assertEqual(checksum(out / "talk.pptx"), prior)

    def test_explicit_allowlist_keeps_private_evidence_in_scratch(self):
        selected = {"talk.pptx", "speaker_notes.md", "result.json"}
        self.case["output_contract"] = {"allowed_files": sorted(selected)}
        self.build()
        self.stage("verify")
        self.assertEqual({f.name for f in self.out.iterdir()}, selected)
        data = read(self.out / "result.json")
        self.assertEqual(set(data["artifacts"]), selected - {"result.json"})
        self.assertTrue(data["contract_valid"])
        for name in ("evidence_map.json", "reproduce.py"):
            self.assertTrue((self.work / "publication_evidence" / name).is_file())
