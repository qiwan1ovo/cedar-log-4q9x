import sys
sys.dont_write_bytecode = True

import json
import os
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


def run(base, native_only=False):
    raw, work, out = [base / name for name in ("input", "work", "output")]
    raw.mkdir()
    entry = KIT / "engine" / "trellis_layout.py"
    options = ["--source", raw, "--scratch", work, "--publish", out]

    def command(stage):
        # Keep this standalone smoke path native. The render suite owns the three real exports.
        env = dict(os.environ, PATH="") if native_only else None
        subprocess.run([sys.executable, "-B", entry, stage, *options], check=True, env=env)

    case = {"case_id": "WHT-912"}
    write(raw / "case.json", case)
    (raw / "task.md").write_bytes(b"Transfer the wheat maturity trial to the faculty master.")
    draft = Presentation()
    slide = draft.slides.add_slide(draft.slide_layouts[0])
    slide.shapes.title.text = "Irrigated wheat at maturity"
    slide.placeholders[1].text = "Grain yield 6.3 t/ha"
    draft.save(raw / "source.pptx")
    Presentation().save(raw / "faculty_master.pptx")
    for phase in ("init", "build", "verify"):
        command(phase)
    saved = Presentation(out / "adapted.pptx")
    title = saved.slides[0].shapes.title
    if not title.text_frame.word_wrap or "6.3" not in saved.slides[0]._element.xml:
        raise RuntimeError("The transferred heading or the original yield is inconsistent")
    if not title._element.xpath("./p:spPr/a:xfrm/a:ext"):
        raise RuntimeError("The filled title lacks explicit dimensions")

    result = json.loads((out / "result.json").read_bytes())
    evidence = json.loads((out / "evidence_map.json").read_bytes())
    if evidence["slides"][0]["draft_slide"] != 1 or "6.3 t/ha" not in (out / "speaker_notes.md").read_text(encoding="utf8"):
        raise RuntimeError("The field evidence or speaker copy lost the wheat yield")
    if not (out / "reproduce.py").is_file():
        raise RuntimeError("Missing migration replay")
    if result["status"] != "completed" or result["case_id"] != case["case_id"]:
        raise RuntimeError("The field presentation was not verified")


if __name__ == "__main__":
    root = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        run(root.resolve(), native_only=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("PASS: trellis-layout offline field presentation verified")
