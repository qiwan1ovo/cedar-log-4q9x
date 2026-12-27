"""panicle-talk v2: inspect physical pages, build a grounded talk, then reopen."""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

import delivery as d
from source_reader import crop_figure, digest, normalize, read_sources

BASE = Path(__file__).resolve().parents[1]


def language(config, index):
    if config.get("language"):
        return config["language"]
    text = config["task"] or " ".join(p["text"][:1000] for p in index["pages"][:4])
    return "zh" if len(re.findall(r"[\u3400-\u9fff]", text)) > .1 * len(text) else "en"


def index_input(root, work, config, save):
    index = read_sources(root)
    index["constraints"] = config
    if config.get("paper"):
        index["paper"] = config["paper"]
    if save:
        d.atomic_write(work / "paper_pages.json", d.packed(index))
        d.atomic_write(work / "talk_digest.md", digest(index).encode())
        p = next((p for p in index["pages"] if p["text"].strip()
                  and p["source"] == index["paper"]), None)
        starter = dict(title="", cover_notes="", deck=config["deck"], language=language(config, index),
                       slides=[dict(kind="findings", title="", page=p["page"] if p else 1,
                                    quote=normalize(p["text"])[:180] if p else "", notes="")])
        if index["paper"]:
            starter["paper"] = index["paper"]
        for k in ("template", "seed_deck", "duration_seconds"):
            if k in config:
                starter[k] = config[k]
        d.atomic_write(work / "talk.starter.json", d.packed(starter))
    return index


def schedule(plan, config):
    body = plan["slides"]
    budget = plan.get("duration_seconds") or config.get("duration_seconds")
    if config.get("duration_seconds") and budget != config["duration_seconds"]:
        raise ValueError("Duration conflicts with task")
    free = [s for s in body if "seconds" not in s]
    if budget is None:
        budget = plan.get("cover_seconds", 12 if free else 0) + sum(s.get("seconds", 40) for s in body)
    left = budget - sum(s.get("seconds", 0) for s in body)
    cover = plan.get("cover_seconds", min(max(1, round(budget / (3 * len(body) + 1))),
                                          left - len(free)) if free else left)
    remaining = left - cover
    if cover < int(bool(free)) or remaining < len(free) or not free and remaining:
        raise ValueError("Time budget must cover the opening and each slide")
    for i, s in enumerate(free):
        s["seconds"] = remaining // len(free) + int(i < remaining % len(free))
    plan.update(cover_seconds=cover, duration_seconds=budget)


def prepare(raw, config, index, root):
    from jsonschema import Draft202012Validator
    schema = d.read(BASE / "schemas/talk-outline.schema.json")
    error = next(Draft202012Validator(schema).iter_errors(raw), None)
    if error:
        raise ValueError(f"{error.json_path}: {error.message}")
    plan = json.loads(d.packed(raw))
    for k in ("seed_deck", "template", "deck"):
        if k not in plan and k in config:
            plan[k] = config[k]
    if plan.get("seed_deck") and plan.get("template"):
        raise ValueError("Choose template or seed_deck")
    plan["case_id"] = config["case_id"]
    plan.setdefault("language", language(config, index))
    plan.setdefault("paper", index["paper"])
    deck = d.relative(plan["deck"])
    if not deck.lower().endswith(".pptx"):
        raise ValueError("Expected relative .pptx deck name")
    if plan["paper"]:
        d.safe(root, plan["paper"])
    for s in plan["slides"]:
        s.setdefault("source", plan["paper"])
        if not s["source"]:
            raise ValueError("Select paper or specify source on every page")
        d.safe(root, s["source"])
        if s["kind"] == "chart":
            chart = s["chart"]
            if "series" not in chart:
                chart["series"] = [{"name": chart.get("name", "Value"), "values": chart.pop("values")}]
            for item in chart["series"]:
                item.setdefault("name", "Value")
    schedule(plan, config)
    return plan


def replay(raw, values, source):
    """Embed the reviewed input, never a generated PPTX or a machine-specific work tree."""
    spec = {**raw, "responses": values}
    return f'''"""Rebuild with the panicle-talk engine and original source directory."""
import argparse, sys
p = argparse.ArgumentParser()
p.add_argument("--engine", default={str(BASE / "engine")!r})
p.add_argument("--input", "--source", default={str(source)!r})
p.add_argument("--work", "--scratch", default="replay-work")
p.add_argument("--output", "--publish", default="replay-output")
p.add_argument("--render-mode", default="auto")
a = p.parse_args()
sys.path.insert(0, a.engine)
import delivery
from panicle_talk import main
source, work, out = delivery.roots(a.input, a.work, a.output)
delivery.atomic_write(work / "deck_plan.json", {d.packed(spec)!r})
raise SystemExit(main(["build", "--source", str(source), "--work", str(work),
                       "--output", str(out), "--render-mode", a.render_mode]))
'''.encode()


def build(root, work, out, config, raw, plan, index, warnings, state, evidence, mode, values):
    from claim_audit import notes_text
    from slide_forge import forge
    from proof_gate import render, verify_deck
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp) / "release"
        deck = d.safe(stage, plan["deck"])
        deck.parent.mkdir(parents=True, exist_ok=True)
        images = {}
        for page, (slide, item) in enumerate(zip(plan["slides"], evidence), 2):
            if slide["kind"] == "figure":
                images[page] = d.safe(work, f"crops/slide-{page:03}.png")
                item["figure"] = crop_figure(root, index, slide, images[page])
        changes = forge(plan, root, images, deck, warnings)
        proof = verify_deck(deck, plan, config, root, warnings, evidence)
        proof["render_mode"] = render(deck, stage, mode, warnings)
        proof["warnings"] = list(dict.fromkeys(warnings))
        proof["calculations"] = [dict(slide=e["slide"], calculations=e["calculations"])
                                 for e in evidence if e["calculations"]]
        if plan.get("seed_deck"):
            d.atomic_write(stage / "slide_changes.json", d.packed(changes))
        opening = f"{plan['cover_seconds']} s" if plan["cover_seconds"] else "Opening included in the first section"
        notes = [f"# {plan['title']}", f"## 1 · {opening}", notes_text(plan["cover_notes"])]
        for i, s in enumerate(plan["slides"], 2):
            notes.extend([f"## {i} · {s['title']} · {s['seconds']} s", notes_text(s["notes"])])
        d.atomic_write(stage / "speaker_notes.md", ("\n\n".join(notes) + "\n").encode())
        d.atomic_write(stage / "evidence_map.json", d.packed({"slides": evidence}))
        d.atomic_write(stage / "slide_audit.json", d.packed(proof))
        d.atomic_write(stage / "reproduce.py", replay(raw, values, root))
        count = proof["page_count"]
        if d.file_map(root) != state["sources"]:
            raise ValueError("Source changed during build")
        public, private = d.publish(stage, out, work, config, count)
        base = dict(page_count=count, slide_count=count, duration_seconds=plan["duration_seconds"],
                    warnings=proof["warnings"], rendered=proof["render_mode"] == "office",
                    preview_sha256={k: v for k, v in public.items() if k.lower().endswith((".png", ".pdf"))})
        state.update(artifacts=public, private=private, base=base, deck=plan["deck"])
        return d.receipt(work, out, config, state, values)


def run(args, root, work, out, config):
    from claim_audit import audit
    from proof_gate import verify_deck
    inspect = args.action in ("inspect", "init")
    sources = d.file_map(root)
    index = index_input(root, work, config, inspect or args.action == "build")
    warnings = index["warnings"][:]
    if inspect:
        return dict(status="inspected", pages=len(index["pages"]), figures=len(index["figures"]),
                    paper=index["paper"], warnings=warnings)
    raw = d.read(d.unlinked(args.spec) if args.spec else d.safe(work, "deck_plan.json"))
    plan = prepare(raw, config, index, root)
    evidence = audit(plan, index, warnings)
    plan_sha = d.sha(d.packed(raw))
    values = raw.get("responses", {}).copy()
    extra = {}
    if args.finalize_values:
        extra = d.read(d.unlinked(args.finalize_values))
    d.protect(values)
    d.protect(extra)
    if args.action == "build":
        state = dict(sources=sources, plan_sha256=plan_sha,
                     index_sha256=d.sha(d.safe(work, "paper_pages.json").read_bytes()))
        return build(root, work, out, config, raw, plan, index, warnings, state, evidence,
                     args.render_mode, {**values, **extra})
    state, actual = d.reopen(work, out, sources, plan_sha, config)
    if d.sha(d.safe(work, "paper_pages.json").read_bytes()) != state["index_sha256"]:
        raise ValueError("Working page index changed since build")
    def artifact(name):
        return d.safe(out if name in state["artifacts"] else work / "artifacts", name)
    stored = d.read(artifact("evidence_map.json"))["slides"]
    for i, (s, e) in enumerate(zip(plan["slides"], evidence), 2):
        if s["kind"] == "figure":
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                e["figure"] = crop_figure(root, index, s, Path(tmp) / "check.png")
            crop = d.safe(work, f"crops/slide-{i:03}.png")
            if d.sha(crop.read_bytes()) != e["figure"]["sha256"]:
                raise ValueError("Working crop changed")
    if stored != evidence:
        raise ValueError("Evidence differs from cited pages")
    verify_deck(artifact(plan["deck"]), plan, config, root, warnings, evidence)
    for name, digest in state["artifacts"].items():
        if actual.get(name) != digest:
            raise ValueError("Artifact changed: " + name)
    values = {**state["values"], **extra}
    return d.receipt(work, out, config, state, values, strict=bool(extra),
                     script=replay(raw, values, root) if extra else None)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["inspect", "init", "build", "verify", "finalize"])
    p.add_argument("--source", "--input", default="/input")
    p.add_argument("--scratch", "--work", default="/app/work")
    p.add_argument("--publish", "--output", default="/app/output")
    p.add_argument("--spec")
    p.add_argument("--finalize-values")
    p.add_argument("--render-mode", choices=["auto", "office", "wireframe"], default="auto")
    args = p.parse_args(argv)
    old_tmp = tempfile.tempdir
    config = work = None
    try:
        root, work, out = d.roots(args.source, args.scratch, args.publish)
        work.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(work)
        config = d.task(root)
        result = run(args, root, work, out, config)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        result = {"status": "partial", "contract_valid": False, "issues": [error]}
        if work is not None and config is not None:
            try:
                if args.action == "build":
                    result = d.fail(work, out, config, error)
                else:
                    d.atomic_write(work / "last_failure.json", d.packed(result))
            except (OSError, ValueError):
                pass
    finally:
        tempfile.tempdir = old_tmp
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return int(result["status"] == "partial")


if __name__ == "__main__":
    raise SystemExit(main())
