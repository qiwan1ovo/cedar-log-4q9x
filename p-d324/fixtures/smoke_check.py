import sys
sys.dont_write_bytecode = True

import json
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    from pptx import Presentation
except ImportError as exc:
    raise SystemExit("Install python-pptx for the offline field presentation demo.") from exc

KIT = Path(__file__).resolve().parents[1]


def write(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def run(base):
    raw, work, out = [base / name for name in ("input", "work", "output")]
    raw.mkdir()
    entry = KIT / "engine" / "scion_revision.py"
    options = ["--source", raw, "--scratch", work, "--publish", out]

    def command(stage):
        subprocess.run([sys.executable, "-B", entry, stage, *options], check=True)

    case = {"case_id": "RICE-608", "draft": "field.pptx"}
    write(raw / "case.json", case)
    (raw / "task.md").write_bytes(b"Correct the leaf chlorophyll label and keep the measurement intact.")
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Leaf SPDA"
    slide.placeholders[1].text = "Cultivar 001 at flowering: 41.2"
    deck.save(raw / "field.pptx")
    command("init")
    path = work / "patch_spec.json"
    plan = json.loads(path.read_bytes())
    plan["edits"] = [{"slide": 1, "shape": slide.shapes.title.shape_id, "op": "words",
                      "before": "SPDA", "after": "SPAD"}]
    plan["add"] = [{"title": "Field follow-up", "lines": ["Repeat at heading."],
                    "notes": "Retain the original cultivar identifiers."}]
    write(path, plan)
    command("build")
    command("verify")
    saved = Presentation(out / "revised.pptx")
    if saved.slides[0].shapes.title.text != "Leaf SPAD" or "41.2" not in saved.slides[0]._element.xml:
        raise RuntimeError("The leaf label or its reading is inconsistent")
    if not saved.slides[1].has_notes_slide or "identifiers" not in saved.slides[1].notes_slide.notes_text_frame.text:
        raise RuntimeError("The new source notes are missing")

    result = json.loads((out / "result.json").read_bytes())
    if result["status"] != "completed" or result["case_id"] != case["case_id"]:
        raise RuntimeError("The field presentation was not verified")


if __name__ == "__main__":
    root = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        run(root.resolve())
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("PASS: scion-revision offline field presentation verified")
