"""Build two editions from the same fictional rice trial. No stored slide or preview assets."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

try:
    import pymupdf as fitz
except ImportError:
    import fitz
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Pt

KIT = Path(__file__).resolve().parents[1]
PAPER = [
    "Rice response to water supply at flowering",
    "The field trial compared irrigated and rainfed plots at flowering.",
    "Irrigated rice at heading measured 42.0 SPAD.",
    "Irrigated rice at flowering measured 40.0 SPAD.",
    "Rainfed rice at heading measured 41.0 SPAD.",
    "Rainfed rice at flowering measured 35.0 SPAD.",
    "Irrigated rice yielded 6.20 t/ha.",
    "Rainfed rice yielded 5.00 t/ha.",
    "The trial covered one field season. Cross-season transfer was not tested."
]
# Independent gold references to physical PDF pages, separate from the plan's eN keys.
EXPECTED = [(1,), (2,), (3, 4, 5, 6), (7, 8), (9,)]


def write(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode("utf8"))


def setup(raw):
    raw.mkdir()
    write(raw / "case.json", {"case_id": "RICE-SYNTH", "slide_count": 5, "duration_seconds": 120})
    (raw / "task.md").write_text("Present the rice field trial to field agronomists. "
                                 "Save the deck as field/rice.pptx.", encoding="utf8")
    with fitz.open() as doc:
        for text in PAPER:
            doc.new_page(width=680, height=360).insert_text((40, 56), text, fontsize=12)
        doc.save(raw / "trial.pdf")
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[0])
    slide.shapes.title.text = "Station sample slide"
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(0), Pt(0), deck.slide_width, Pt(22))
    band.name = "Station header"
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor.from_string("087566")
    band.line.fill.background()
    element = copy.deepcopy(band._element)
    element.xpath("./p:nvSpPr/p:cNvPr")[0].set("id", "204")
    deck.slide_master.shapes._spTree.append(element)
    deck.save(raw / "station.pptx")


def plan(reviewed):
    def page(title, seconds, keys, bullets, explanation, guide, transition, kind="claim", **more):
        notes = {"explain": explanation if reviewed else " ".join([title, *bullets]),
                 "guide": guide, "transition": transition}
        return {"kind": kind, "title": title, "seconds": seconds, "sources": keys,
                "bullets": bullets, "notes": notes, **more}

    points = [{"label": arm, "value": value, "source": key}
              for arm, value, key in (("Irrigated", "6.20", "e7"), ("Rainfed", "5.00", "e8"))]
    series = [{"name": arm, "points": [
        {"label": label, "source": f"e{first+i}", "value": values[i]}
        for i, label in enumerate(("Heading", "Flowering"))]}
        for arm, first, values in (("Irrigated", 3, ["42.0", "40.0"]), ("Rainfed", 5, ["41.0", "35.0"]))]
    pages = [
        page("Rice response to water supply", 15, ["e1"], ["A field comparison at flowering"],
             "Consider which observations might inform a local irrigation decision.",
             "Locate the crop stage in the paper title.", "Start with the design.", "cover"),
        page("The trial asked whether water supply mattered", 25, ["e2"],
             ["The field design compared irrigated and rainfed plots at flowering."],
             "The plot is the unit of comparison. Keep the recorded treatments separate when reading the data.",
             "Identify each treatment by its water supply.", "Follow leaf readings across growth stages."),
        page("SPAD readings fell from heading to flowering", 30, ["e3", "e4", "e5", "e6"],
             ["The decline was larger in rainfed rice."],
             "The lines connect the sampled stages. They do not describe what happened between visits.",
             "Read each series from left to right, then compare their endpoints.", "Now look at the harvest.",
             "chart", chart={"type": "line", "unit": "SPAD", "series": series}),
        page("Irrigated plots yielded more grain", 30, ["e7", "e8"],
             ["The yield difference was 1.20 t/ha." if reviewed else "Irrigated and rainfed yields differed."],
             "Subtract the rainfed observation from the irrigated observation. Preserve the precision of both.",
             "Read the treatment names below the columns and use the same yield unit.",
             "Check which seasons the trial covers.", "chart", chart={"type": "column", "unit": "t/ha", "points": points}),
        page("The result applies to one field season", 20, ["e9"],
             ["Cross-season transfer was not tested."],
             "A local result cannot establish the response in a different year.",
             "Find the time boundary in the last passage.", "Repeat the comparison before recommending broader use.")
    ]
    if reviewed:
        inputs = {k: dict(v, unit="t/ha") for k, v in zip(("water", "rain"), points)}
        pages[3]["claims"] = [dict(subject=p["label"], value=p["value"], metric="yield",
                                    unit="t/ha", source=p["source"]) for p in points]
        pages[3]["derived_metrics"] = [{"name": "Yield difference", "value": "1.20", "unit": "t/ha",
                                         "formula": "water - rain", "inputs": inputs}]
    return {"template": "station.pptx" if reviewed else None, "pages": pages}


def evaluate(root, raw, reviewed, native_only):
    folder = root / ("reviewed" if reviewed else "draft")
    folder.mkdir()
    spec, work, out = folder / "spec.json", folder / "work", folder / "out"
    write(spec, plan(reviewed))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
    if native_only:
        env["PATH"] = ""
    started = time.perf_counter()
    subprocess.run([sys.executable, "-B", KIT / "engine" / "panicle_talk.py", "build", "--spec", spec,
                    "--input", raw, "--work", work, "--output", out], check=True, env=env)
    elapsed = time.perf_counter() - started
    receipt, audit, trace = [json.loads((out / name).read_bytes())
                             for name in ("result.json", "slide_audit.json", "evidence_map.json")]
    if receipt["status"] != "completed" or not receipt["contract_valid"]:
        raise RuntimeError(receipt)
    if len(trace["slides"]) != len(EXPECTED):
        raise RuntimeError("Unexpected slide count")
    wrong_page = wrong_citation = 0
    for links, expected in zip(trace["slides"], EXPECTED):
        sources = links["sources"]
        physical = [int(re.match(r"page (\d+),", s["locator"])[1]) for s in sources]
        wrong_page += int(physical != list(expected))
        gold = [hashlib.sha256(PAPER[n-1].encode("utf8")).hexdigest() for n in expected]
        wrong_citation += int([s["text_sha256"] for s in sources] != gold or
                              any(s["file"] != "trial.pdf" for s in sources))
    if wrong_page or wrong_citation:
        raise RuntimeError("A citation or physical page differs from the reference paper")
    pages = audit["pages"]
    rework = sorted({r["page"] for r in audit["repair_plan"] if r["page"] and
                     r["category"] in {"pacing", "notes_overlap", "text_overlap", "geometry", "blank", "edge_overflow"}})
    safe = sum(p["template_safe"] and p["template_locked"] for p in pages)
    if reviewed and (safe != len(pages) or not pages[3]["derived_metrics"][0]["verified"]):
        raise RuntimeError("Template protection or derived verification is missing")
    return {"wrong_physical_pages": wrong_page, "wrong_citations": wrong_citation,
            "template_safe_pages": safe, "body_notes_overlap": [p["notes_overlap"] for p in pages[1:]],
            "rework_pages": rework, "rework_count": len(rework), "elapsed_seconds": round(elapsed, 3),
            "rendered": receipt["rendered"], "preview_count": len(receipt["preview_sha256"]),
            "minimum_contrast": audit["minimum_contrast"],
            "render_findings": [r["category"] for r in audit["repair_plan"] if r["object"] == "PDF"],
            "verified_derived": sum(len(p["derived_metrics"]) for p in pages),
            "sources": receipt["sources"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-only", action="store_true", help="Exclude Office conversion from both timed runs.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="field_compare_", dir=KIT) as tmp:
        root = Path(tmp)
        raw = root / "input"
        setup(raw)
        draft, reviewed = [evaluate(root, raw, flag, args.native_only) for flag in (False, True)]
        if draft.pop("sources") != reviewed.pop("sources"):
            raise RuntimeError("Inputs drifted during comparison")
        print(json.dumps({"same_input": True, "slides": len(EXPECTED), "draft": draft,
                          "reviewed": reviewed}, ensure_ascii=False, indent=2))
        if reviewed["rework_count"] >= draft["rework_count"]:
            raise RuntimeError("Review the page-level repairs before accepting this example")


if __name__ == "__main__":
    main()
