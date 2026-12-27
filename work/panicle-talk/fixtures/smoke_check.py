"""An invented two-page field experiment, built and discarded locally."""
import contextlib
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from pptx import Presentation

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf as pdf
    except ImportError:
        try:
            import fitz as pdf
        except ImportError as exc:
            raise RuntimeError("The smoke check requires PyMuPDF (pymupdf or fitz).") from exc

BASE = Path(__file__).resolve().parents[1]
RESULT = "Irrigated plots yielded 6.20 t/ha. Rainfed plots yielded 5.00 t/ha."
PRIOR = "Lin et al. (2021) and Diaz et al. (2023) described differences in water supply."
LIMIT = "The trial covered one season. Larger field sites were not tested."


def example(source):
    source.mkdir()
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=500)
        page.insert_text((40, 42), "Water supply and grain yield in paired plots", fontsize=18)
        for i, text in enumerate((PRIOR, RESULT)):
            page.insert_text((40, 85 + 22*i), text, fontsize=11)
        page.draw_line((95, 340), (480, 340), width=1.5)
        for i, (name, val, color) in enumerate([("Irrigated", 6.2, (.03, .46, .4)),
                                                ("Rainfed", 5, (.68, .29, .18))]):
            x = 148 + 183*i
            page.draw_rect((x, 340 - 26*val, x + 92, 340), color=color, fill=color)
            page.insert_text((x + 12, 330 - 26*val), f"{val:.2f} t/ha")
            page.insert_text((x + 14, 357), name)
        page.insert_text((91, 385), "Fig. 1. Grain yield in the paired plots.")
        doc.new_page().insert_text((30, 65), LIMIT)
        doc.save(source / "trial.pdf")
    (source / "task.md").write_bytes(b"Prepare exactly 4 slides in English for a 2 minute briefing.")
    return {
        "title": "Water supply and grain yield in paired plots", "subtitle": "Field methods seminar",
        "cover_notes": "We compare two water regimes in a fictional paired experiment.",
        "slides": [
            dict(kind="figure", title="The irrigated plots produced more grain", page=1,
                 quote=PRIOR + " " + RESULT, locator="Fig. 1", layout_mode="split",
                 bullets=["Irrigated plots yielded 6.20 t/ha.", "Rainfed plots yielded 5.00 t/ha."],
                 figure=dict(crop_box=[83, 150, 492, 365], caption_anchor="Fig. 1"),
                 notes=dict(guide="Start at the common baseline and read each bar label.",
                            explain="Both plots were observed during the same season.")),
            dict(kind="chart", title="The observed gap was 1.20 t/ha", page=1, quote=RESULT,
                 chart=dict(type="column", name="Yield", categories=["Irrigated", "Rainfed"],
                            unit="t/ha", values=["6.20", "5.00"]),
                 calculations=[dict(name="Gap", value="1.20", unit="t/ha", formula="a-b",
                                    operands=dict(a=dict(value="6.20", unit="t/ha"),
                                                  b=dict(value="5.00", unit="t/ha")))],
                 notes="Subtract the rainfed reading from the irrigated reading to obtain the observed gap."),
            dict(kind="findings", role="limitation", title="A single season limits extrapolation",
                 page=2, quote=LIMIT, bullets=["Larger field sites were not tested."],
                 notes="Replication across sites and seasons would clarify whether the difference persists.")
        ]}


def main():
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        root = Path(folder)
        source, work, out = (root / k for k in ("source", "work", "publish"))
        plan = example(source)
        for verb in ("inspect", "build", "verify"):
            args = [sys.executable, "-B", str(BASE / "engine/panicle_talk.py"), verb,
                    "--input", str(source), "--work", str(work), "--output", str(out)]
            run = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if run.returncode:
                raise RuntimeError(run.stdout + run.stderr)
            report = json.loads(run.stdout.splitlines()[-1])
            print(f"{verb}: {report['status']}")
            if verb == "inspect":
                index = json.loads((work / "paper_pages.json").read_bytes())
                assert any(f["kind"] == "vector" for f in index["figures"])
                (work / "deck_plan.json").write_bytes(json.dumps(plan).encode())
            else:
                assert report["status"] == "completed" and report["contract_valid"] is True
        deck = Presentation(out / "talk.pptx")
        assert len(deck.slides) == 4 and any(sh.has_chart for sh in deck.slides[2].shapes)
        assert all(slide.notes_slide.notes_text_frame.text for slide in deck.slides)
        assert (out / "speaker_notes.md").stat().st_size > 100
        evidence = json.loads((out / "evidence_map.json").read_bytes())["slides"]
        crop = (work / "crops/slide-002.png").read_bytes()
        assert hashlib.sha256(crop).hexdigest() == evidence[0]["figure"]["sha256"]
        assert evidence[0]["figure"]["dpi"] == 300 and evidence[1]["calculations"][0]["verified"]
        assert json.loads((out / "result.json").read_bytes())["contract_valid"] is True
        mode = json.loads((out / "slide_audit.json").read_bytes())["render_mode"]
        assert all((out / f"previews/slide-{i:03d}.png").is_file() for i in range(1, 5))
        print(f"SMOKE OK: 4 slides, 300 dpi vector crop, native chart, {mode}, contract_valid=true")


if __name__ == "__main__":
    main()
