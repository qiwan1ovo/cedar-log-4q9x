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
    entry = KIT / "engine" / "panicle_talk.py"
    options = ["--source", raw, "--scratch", work, "--publish", out]

    def command(stage):
        subprocess.run([sys.executable, "-B", entry, stage, *options], check=True)

    case = {"case_id": "RICE-203", "duration_seconds": 90, "slide_count": 2}
    write(raw / "case.json", case)
    (raw / "task.md").write_bytes(b"Present the drought trial to the rice breeding team.")
    (raw / "article.md").write_bytes(
        b"Water stress in rice\n\nWater stress reduced grain yield. Grain yield fell by 0.72 t/ha.\n")
    for phase in ("init", "build", "verify"):
        command(phase)
    deck = Presentation(out / "talk.pptx")
    if len(deck.slides) != 2 or not all(p.has_notes_slide for p in deck.slides):
        raise RuntimeError("The rice briefing lost a page or speaker notes")
    if "0.72" not in deck.slides[1]._element.xml:
        raise RuntimeError("The measured yield change is absent")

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
    print("PASS: panicle-talk offline field presentation verified")
