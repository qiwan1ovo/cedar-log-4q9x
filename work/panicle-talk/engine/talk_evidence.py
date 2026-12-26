import sys
sys.dont_write_bytecode = True

import hashlib
import json


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _serialize(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def reproduce(plan_bytes, source_hashes):
    """Keep the reviewed plan and source fingerprints in a runnable, path-independent file."""
    preamble = '''import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import runpy
from pathlib import Path

'''
    settings = (f"EXPECTED_SOURCES = {dict(sorted(source_hashes.items()))!r}\n"
                f"PLAN_SHA256 = {_digest(plan_bytes)!r}\n"
                f"APPROVED_PLAN = {plan_bytes!r}\n")
    replay = '''

def main():
    parser = argparse.ArgumentParser(description="Rebuild and independently verify the approved crop briefing.")
    parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--finalize-values", type=Path, help="Optional supplemental contract answers.")
    args = parser.parse_args()
    home = args.kit_home
    if home == Path("/skills/weekly-skill") and not (home / "engine").is_dir():
        home = Path.cwd()
    entry = home / "engine" / "panicle_talk.py"
    if not entry.is_file():
        parser.error("Set --kit-home to the directory containing the Panicle Talk engine.")
    program = runpy.run_path(str(entry))
    delivery = program["delivery"]
    raw, work, out = map(delivery.safe_root, (args.source, args.scratch, args.publish))
    if delivery.file_map(raw) != EXPECTED_SOURCES:
        parser.error("Source files changed since the crop briefing was approved.")
    if hashlib.sha256(APPROVED_PLAN).hexdigest() != PLAN_SHA256:
        parser.error("The archived slide plan was edited.")
    flags = ["--source", str(raw), "--scratch", str(work), "--publish", str(out)]
    if args.finalize_values is not None:
        flags.extend(["--finalize-values", str(delivery.safe_root(args.finalize_values))])
    for stage in ("init", "build", "verify"):
        previous = sys.argv
        try:
            sys.argv = [str(entry), stage, *flags]
            code = program["main"]()
        finally:
            sys.argv = previous
        if code:
            return code
        if stage == "init":
            if delivery.file_map(raw) != EXPECTED_SOURCES:
                parser.error("A source changed during intake.")
            delivery.atomic_write(program["local"](work, "deck_spec.json"), APPROVED_PLAN)
    print("PASS: crop briefing regenerated and verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''
    return (preamble + settings + replay).encode("utf-8")


def products(case_id, plan, index, audit, specs):
    """Export the exact slide notes and the citations checked against the reopened deck."""
    chinese = plan.get("language") == "zh"
    title = "田间试验报告讲稿" if chinese else "Field trial speaker notes"
    duration = "总时长" if chinese else "Total speaking time"
    lines = ["# " + title, "", f"{duration} — {plan['duration']} s", ""]
    slides = []
    for page, proof, spec in zip(plan["pages"], audit["pages"], specs):
        number, notes = proof["page"], spec["notes"]
        if _digest(notes.encode("utf-8")) != proof["notes_sha256"]:
            raise ValueError(f"Slide {number} has a different speaker transcript")
        start = f"第 {number} 页" if chinese else f"Slide {number}"
        lines.extend([f"## {start} · {page['title']}", "", notes, ""])
        sources = []
        for key, link in proof["citations"].items():
            record = index["evidence"][key]
            sources.append({"id": key, "file": link["file"], "locator": link["locator"],
                            "sha256": index["files"][link["file"]],
                            "text_sha256": _digest(record["text"].encode("utf-8"))})
        slide = {"slide": number, "kind": page["kind"], "title": page["title"],
                 "seconds": proof["seconds"], "sources": sources, "grounding": proof["grounding"],
                 "prior": proof["prior"], "notes_sha256": proof["notes_sha256"]}
        for key in ("table", "chart"):
            if key in proof:
                slide[key] = proof[key]
        if "figure" in proof:
            figure = {k: v for k, v in proof["figure"].items() if k != "path"}
            figure.update(id=page["figure"]["id"], source_sha256=index["files"][figure["file"]])
            slide["figure"] = figure
        slides.append(slide)
    if not slides or len(slides) != len(plan["pages"]) or sum(p["seconds"] for p in slides) != plan["duration"]:
        raise ValueError("Incomplete speaker evidence or duration mismatch")
    script = "\n".join(lines).encode("utf-8")
    encoded_plan = _serialize(plan)
    trace = {"case_id": case_id, "deck": plan["deck"], "slide_count": len(slides),
             "duration_seconds": plan["duration"], "source_sha256": index["files"],
             "pptx_sha256": audit["pptx_sha256"], "plan_sha256": _digest(encoded_plan),
             "speaker_notes_sha256": _digest(script), "slides": slides}
    return {"speaker_notes.md": script, "evidence_map.json": _serialize(trace),
            "reproduce.py": reproduce(encoded_plan, index["files"])}
