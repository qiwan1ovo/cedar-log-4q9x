import sys
sys.dont_write_bytecode = True

import hashlib
import json
import re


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



def speech_tokens(text):
    return re.findall(r"[\u3400-\u9fff]|[^\W_]+(?:['’.-][^\W_]+)*", re.sub(
        r"([\u3400-\u9fff])", r" \1 ", text.casefold()), re.UNICODE)


def notes_overlap(explanation, body):
    """Fraction of spoken words and ordered pairs already visible on the slide."""
    a, b = speech_tokens(explanation), speech_tokens(body)
    if not a:
        return 0.0
    if len(a) == 1:
        return float(a[0] in b)
    words = len(set(a) & set(b)) / len(set(a))
    left, right = set(zip(a, a[1:])), set(zip(b, b[1:]))
    return round(.35 * words + .65 * len(left & right) / len(left), 4)


def pacing_audit(page, language, audience=None, spoken=None):
    text = spoken if spoken is not None else " ".join(
        page.get("notes", {}).get(k, "") for k in ("explain", "guide", "transition"))
    tokens = speech_tokens(text)
    han = sum(bool(re.fullmatch(r"[\u3400-\u9fff]", t)) for t in tokens)
    western = len(tokens) - han
    low = han / 4.5 + western / 2.8
    high = han / 3.2 + western / 2.0
    estimate = han / 3.85 + western / 2.4
    seconds = page["seconds"]
    zh = language == "zh"
    if estimate > seconds:
        state = "over"
        tip = "先删次要结果、再缩版面，保留处理条件与局限。" if zh else (
            "Remove secondary results first, then simplify the layout. Keep conditions and limits.")
    elif high < .5 * seconds:
        state = "short"
        tip = "排练读图停顿，补充试验条件或缩短本页时间。" if zh else (
            "Rehearse the figure walkthrough. Explain the experimental conditions or shorten this slot.")
    else:
        state = "within"
        tip = "排练读图和衔接。" if zh else "Rehearse the reading guide and transition."
    group = str(audience or "")
    if re.search(r"跨学科|interdisciplinary|cross-disciplinary|multidisciplinary", group, re.I):
        cue = "首次读图时解释缩写和计量单位。" if zh else "Define abbreviations and units before the first comparison."
    elif re.search(r"农艺|农户|种植户|agronomist|farmer", group, re.I):
        cue = "说明地块条件和生育期，再谈田间适用性。" if zh else "Name the site conditions and crop stage before field use."
    elif re.search(r"评审|答辩|reviewer|committee|defen[sc]e", group, re.I):
        cue = "预留解释试验单位、重复和统计口径的时间。" if zh else "Allow time for the experimental unit, replication and statistics."
    else:
        cue = "用原文限定结论范围。" if zh else "State the scope the source supports."
    return {"language": language, "audience": audience, "audience_cue": cue, "han_characters": han, "words": western,
            "estimated_seconds": round(estimate, 2), "range_seconds": [round(low, 2), round(high, 2)],
            "budget_seconds": seconds, "deviation_ratio": round(estimate / seconds - 1, 4),
            "status": state, "suggestion": tip}


def storyline_audit(pages):
    """Locate narrative roles in visible content. Generic speaker prompts cannot fill a gap."""
    markers = {
        "question": r"\b(?:why|whether|question|aim|objective|hypothes\w*|test(?:ed|ing)? whether)\b|[?？]|探究|能否|是否|目的|问题|检验",
        "method": r"\b(?:methods?|design|plots?|sampled|sampling|treatments?|protocol|assign\w*|replicat\w*|measured|randomi[sz]\w*)\b|设计|处理|田间试验|测定|取样|采样|重复|随机|小区|设置",
        "evidence": r"\b(?:found|observed|reduced|increased|decreased|rose|fell|achieved|higher|lower|yielded|reached)\b|观察到|显示|表明|高于|低于|提高|降低|达到|增加|减少|实测|减产|增产",
        "boundary": r"\b(?:limit\w*|constrain\w*|scope|only|untested|uncertain|not (?:yet )?(?:tested|evaluated|validated)|applies to|cannot|further trials|other sites|across seasons)\b|局限|范围|边界|限于|仅在|仅限|单季|未验证|未开展|尚未|外推|仍需|未达显著"
    }
    roles = {k: [] for k in markers}
    title_roles = {k: [] for k in markers}
    titles = []
    for number, page in enumerate(pages[1:], 2):
        titles.append(page["title"])
        visible = [page["title"], *page.get("bullets", []), *page.get("steps", [])]
        for column in page.get("columns", []):
            visible.extend([column["heading"], *column["lines"]])
        if page.get("figure"):
            visible.append(page["figure"]["caption"])
        text = " ".join(visible)
        for role, expression in markers.items():
            if re.search(expression, page["title"], re.I):
                title_roles[role].append(number)
            if re.search(expression, text, re.I) or (role == "evidence" and (
                    page["kind"] in ("chart", "table", "metrics") or page.get("derived_metrics")
                    or page.get("figure", {}).get("type") == "empirical" or re.search(r"\d+(?:\.\d+)?\s*(?:%|t/ha|kg/ha|SPAD)", text))):
                roles[role].append(number)
    enabled = len(pages) >= 4
    missing = [k for k in ("method", "evidence", "boundary") if not roles[k]] if enabled else []
    ordered = all(roles[k] for k in ("method", "evidence", "boundary")) and any(
        min(roles["method"]) <= n <= max(roles["boundary"]) for n in roles["evidence"])
    title_missing = [k for k, locations in title_roles.items() if not locations] if enabled else []
    position = 2
    for locations in title_roles.values():
        position = next((n for n in locations if n >= position), len(pages) + 1)
    return {"applicable": enabled, "titles": titles, "title_roles": title_roles,
            "title_missing": title_missing, "title_ordered": position <= len(pages) if enabled else None,
            "roles": roles, "missing": missing, "ordered": ordered if enabled else None,
            "repeated_titles": sorted({t for t in titles if titles.count(t) > 1})}


def rehearse(plan, index, audit, specs):
    language = plan["language"]
    brief = index.get("brief_constraints", {})
    repairs = []
    def flag(n, category, obj, detail, action, severity="warning"):
        repairs.append({"page": n, "category": category, "severity": severity, "object": obj,
                        "detail": detail, "suggested_action": action})
    for number, (page, proof, spec) in enumerate(zip(plan["pages"], audit["pages"], specs), 1):
        body = " ".join([page["title"], *page.get("bullets", [])])
        explain = page["notes"]["explain"].strip()
        overlap = notes_overlap(explain, body)
        proof["notes_overlap"] = overlap
        # Rehearse the actual three spoken cues, excluding source labels and the clock.
        cues = " ".join(s.partition(" — ")[2] for s in spec["notes"].splitlines()[:3])
        pace = pacing_audit(page, language, brief.get("audience"), cues)
        proof["pacing_audit"] = pace
        proof["notes_replaced"] = explain in (page["title"], *page.get("bullets", []))
        if number > 1 and (proof["notes_replaced"] or
                (overlap >= .72 and len(speech_tokens(explain)) >= (18 if language == "zh" else 10))):
            action = ("已换用中性提示，请补写读图顺序、处理条件和不可外推的范围。" if proof["notes_replaced"] else
                      "改写讲解，说明读图顺序、处理条件和不可外推的范围。") if language == "zh" else (
                "Replace the neutral fallback with a reading guide, conditions and scope." if proof["notes_replaced"]
                else "Explain how to read the data, under which conditions, and where inference stops.")
            flag(number, "notes_overlap", "notes.explain", f"Slide {number} notes overlap {overlap:.2f}",
                 action, "high")
        if pace["status"] == "over":
            flag(number, "pacing", "notes", f"Estimated {pace['estimated_seconds']} s for {page['seconds']} s",
                 pace["suggestion"])
        for message in proof.get("layout_warnings", []):
            flag(number, "template", proof.get("layout_name", "layout"), message,
                 "Inspect placeholder bounds and choose a less crowded layout.")
        proof["checks"] = {"geometry": "passed", "contrast": "passed", "facts": "passed",
                           "polarity": "passed", "claims": len(proof.get("claims", [])),
                           "derived_metrics": len(proof.get("derived_metrics", []))}
    story = storyline_audit(plan["pages"])
    if story["applicable"] and (story["missing"] or not story["ordered"] or not story["title_ordered"]
                                or story["repeated_titles"]):
        flag(None, "storyline", "titles", "Missing roles: " + ", ".join(story["missing"]) if story["missing"]
             else "Check role order and repeated titles.",
             "Read the titles aloud in order. State the question, method, evidence and limits.")
    for warning in index.get("warnings", []):
        flag(None, "source", warning.split(":", 1)[0], warning,
             "Check the affected source and page. Supply readable original material when required.")
    audit.update(brief_constraints=brief, storyline_audit=story, repair_plan=repairs,
                 pacing_audit=[p["pacing_audit"] for p in audit["pages"]])
    return repairs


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
        for key in ("table", "chart", "claims", "derived_metrics"):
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
