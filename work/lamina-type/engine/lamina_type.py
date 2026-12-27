"""Lamina Type: prepare, edit and check one crop-science figure at a time."""
import sys
sys.dont_write_bytecode = True

import argparse
from collections import Counter
import io
import re
from pathlib import Path
from xml.parsers.expat import ExpatError

from PIL import Image, ImageDraw, ImageFont

if __package__:
    from . import intake, pixels, typeset, vector
    from .evidence import confined, contract, digest, encode_figure, encoded, label_report, ocr_rows, publish, read_json, save
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import intake, pixels, typeset, vector
    from evidence import confined, contract, digest, encode_figure, encoded, label_report, ocr_rows, publish, read_json, save


def bitmap(data):
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        return image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")


def png(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def grid(image, step):
    if step < 1:
        raise ValueError("Grid step must be positive.")
    w, h = image.size
    copy = image.convert("RGBA")
    overlay = Image.new("RGBA", image.size)
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()
    for x in range(0, w, step):
        draw.line((x + 1, 0, x + 1, h), fill=(255, 255, 255, 175))
        draw.line((x, 0, x, h), fill=(0, 38, 65, 195))
    for y in range(0, h, step):
        draw.line((0, y + 1, w, y + 1), fill=(255, 255, 255, 175))
        draw.line((0, y, w, y), fill=(0, 38, 65, 195))
    for axis, total, pitch in ((0, w, 36), (1, h, 16)):
        stride = step * max(1, (pitch + step - 1) // step)
        for i in range(stride if axis else 0, total, stride):
            positions = [(2, i + 2), (w - 34, i + 2)] if axis else [(i + 2, 1), (i + 2, h - 15)]
            for pos in positions:
                draw.rectangle(draw.textbbox(pos, str(i), font=font), fill="#05233c")
                draw.text(pos, str(i), fill="#fff694", font=font)
    return Image.alpha_composite(copy, overlay)


def plan_for(starter, user):
    if isinstance(user, list):
        user = {"labels": user}
    plan = {**starter, **user}
    plan.update(warnings=list(starter["warnings"]), case_id=starter["case_id"],
                wide_banner=starter["wide_banner"], size=starter["size"])
    if starter["language_locked"]:
        mode, order = starter["target_language"], starter["bilingual_order"]
    else:
        selected = intake.languages(user.get("target_language") or user.get("languages"))
        order = intake.languages(user.get("bilingual_order") or user.get("language_order")) or selected
        mode = ("bilingual" if len(selected) == 2 else selected[0]) if selected else starter["target_language"]
        if not selected and len(order) == 2:
            mode = "bilingual"
        order = order or starter["bilingual_order"]
    plan.update(target_language=mode, bilingual_order=order)
    protected = list(starter["protected_terms"])
    for k in sorted(intake.PROTECT):
        terms = user.get(k, [])
        protected.extend([terms] if isinstance(terms, str) else terms or [])
    plan["protected_terms"] = list(dict.fromkeys(protected))
    row_key = next((k for k in ("labels", "edits", "replacements", "corrections", "items", "entries", "changes")
                    if k in user), None)
    rows = user[row_key] if row_key else starter["labels"]
    if isinstance(rows, dict):
        rows = [dict(v, label_id=k) if isinstance(v, dict) else {"source_text": k, "expected_text": v}
                for k, v in rows.items()]
    active, skipped, seen = [], [], set()
    absent = list(starter.get("not_in_figure") or [])
    declared_absent = user.get("not_in_figure") or []
    absent.extend([declared_absent] if isinstance(declared_absent, str) else declared_absent)
    if row_key:
        for row in starter["labels"]:
            if row["not_in_figure"] and row["source_text"] not in absent:
                absent.append(row["source_text"])
    for i, row in enumerate(rows, 1):
        item = intake.normalize_label(row, mode, order, i)
        key, source = item["label_id"], item["source_text"]
        if item["not_in_figure"] or key in absent or source in absent:
            if key not in absent and source not in absent:
                absent.append(key)
            skipped.append(dict(label_id=key, source_text=source, expected_text=item["expected_text"],
                                action="absent_skip", not_in_figure=True))
            continue
        if key in seen:
            raise ValueError(f"Duplicate label_id {key}. Give each occurrence its own ID.")
        seen.add(key)
        explicit = row_key in ("labels", "edits", "replacements", "corrections", "changes") or (
            row_key is not None and row.get("action") == "edit")
        scoped = intake.scoped_edit(item, explicit)
        if source in protected and item["action"] != "retain" and not scoped:
            if not (item.get("box") or item.get("anchor")):
                continue
            item.update(action="retain", delete=False, expected_text=source)
        if item["action"] == "edit" and mode == "en" and re.search(r"[\u3400-\u9fff]", item["expected_text"]):
            plan["warnings"].append(f"{key}: Chinese replacement conflicts with the English edition.")
            item["conflict"] = True
        changes = list(intake.protected_changes(item, plan["protected_terms"]))
        if changes and scoped:
            item.update(override_protected=True, scoped_overrides=changes)
        else:
            for term in changes:
                plan["warnings"].append(f"{key}: missing protected English term {term}. Review the plan.")
                item["conflict"] = True
        if item.get("box"):
            boxes = item["box"]
            if isinstance(boxes[0], (tuple, list)):
                item["box"] = [[round(float(n)) for n in box] for box in boxes]
            else:
                item["box"] = [round(float(n)) for n in boxes]
        active.append(item)
    if plan["scenario"] == starter["scenario"] == "targeted_typo" and active:
        plan["scenario"] = intake.scenario({}, "", active, mode)
    if plan["scenario"] == "long_title_and_delete":
        titles = [row for row in active if row["action"] == "edit"]
        if titles:
            title = max(titles, key=lambda r: ("title" in r["label_id"].lower(), len(r["expected_text"])))
            if str(title.get("wrap")).lower() not in ("false", "1"):
                title.setdefault("lines", 2)
    accounted = {s[k] for s in skipped for k in ("source_text", "label_id")}
    for term in dict.fromkeys(absent):
        if term not in accounted:
            skipped.append(dict(source_text=term, action="absent_skip", not_in_figure=True))
    plan.update(labels=active, not_in_figure=list(dict.fromkeys(absent)), absent_terms=skipped)
    return plan


def prompts(plan):
    w, h = plan["size"]

    def location(row):
        return (row.get("box") or row.get("erase") or row.get("mask") or row.get("location")
                or row.get("anchor") or row.get("node_id") or row["label_id"])

    absent = {s.get(k) for s in plan.get("absent_terms", []) for k in ("source_text", "expected_text")}
    edits = [r for r in plan["labels"] if r["action"] in ("edit", "delete")]
    counts = Counter(r["source_text"] for r in edits)
    keep = []
    for term in plan["protected_terms"]:
        if term in absent:
            continue
        exceptions = [f'[{r["label_id"]}] at {location(r)}' for r in edits if term in r.get("scoped_overrides", [])]
        scope = " (except explicitly targeted occurrence " + ", ".join(exceptions) + ")" if exceptions else ""
        keep.append(f"keep_as_english{scope}: {term}")
    references = [s for s in ("CO₂", "10⁻³", "µ/μ", "−", "±", "≤", "°C")
                  if not absent.intersection(s.split("/"))]
    common = [f"Use the complete original {w} × {h} canvas. Keep its exact aspect ratio and edges.",
              "Preserve all other pixels, plot data, arrows, scales, legends, cultivar IDs and line weights.",
              *keep,
              "Coordinates are original pixels [left, top, right, bottom], measured from the upper left.",
              "Keep notation outside the targets intact. Character references only: " + ", ".join(references) + ".",
              "Never add a watermark, checklist, grid, label ID or character reference to the image."]
    direct = ["# Edit the full figure", *common,
              f"Language lock: {plan['target_language']}. Line order: {', '.join(plan['bilingual_order'])}.",
              "Use only the replacements below. Match each original lettering style, color and baseline."]
    erase = ["# Clean erase only", *common,
             "Generate ZERO new text. Erase only the listed source lettering. Leave the regions empty.",
             "Reconstruct the underlying paper, fills, gradients and texture. Remove all old strokes and halos.",
             "Do not typeset, translate, redraw the diagram or insert replacement characters."]
    for i, row in enumerate(edits, 1):
        anchor = f'{i}. [{row["label_id"]}] Modify ONLY the occurrence of “{row["source_text"]}” at {location(row)}'
        other = f'Leave all other occurrences of “{row["source_text"]}” pixel-identical'
        if counts[row["source_text"]] > 1:
            other += " except those separately listed for editing"
        erase.append(f"{anchor}: remove all ink of this label only. {other}.")
        action = ("delete completely, including residual ink" if row["delete"]
                  else f'replace exactly with “{row["expected_text"]}”')
        if row.get("lines") == 2:
            action += " on two visually balanced lines at a phrase boundary. Keep numbers with units"
        direct.append(f"{anchor}: {action}. {other}.")
    return "\n\n".join(direct) + "\n", "\n\n".join(erase) + "\n"


def _resolve_plan(work, explicit):
    if explicit:
        return work / explicit
    candidates = [work / name for name in ("labels.plan.json", "labels_plan.json", "plan.json")
                  if (work / name).is_file()]
    if candidates:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    return None


def _resolve_readback(work, explicit):
    if explicit:
        return work / explicit
    for name in ("readback.json", "visual_readback.json", "labels_readback.json"):
        path = work / name
        if path.is_file():
            return path
    return work / "readback.json"


def inputs(args):
    source, work, out = (path.resolve() for path in (args.source, args.work, args.output))
    roots = (source, work, out)
    if any(x == y or x in y.parents or y in x.parents for i, x in enumerate(roots) for y in roots[:i]):
        raise ValueError("Use separate input, working and output directories.")
    work.mkdir(parents=True, exist_ok=True)
    plan_path = _resolve_plan(work, args.plan)
    user = {}
    if args.command != "inspect" and plan_path is not None:
        user = read_json(plan_path)
    original = args.original or (user.get("original") if isinstance(user, dict) else None)
    case, starter, brief = intake.discover(source, original)
    if args.command == "inspect":
        save(confined(work, "case_brief.md"), brief)
        save(confined(work, "labels.starter.json"), starter)
        return starter
    if not user and plan_path is None:
        starter_file = work / "labels.starter.json"
        if starter_file.is_file():
            try:
                disk_starter = read_json(starter_file)
                if isinstance(disk_starter, dict) and (disk_starter.get("labels") or not starter["labels"]):
                    user = disk_starter
            except (OSError, ValueError):
                pass
    plan = plan_for(starter, user)
    if not starter["original"]:
        raise ValueError("No source figure. Select one with --original.")
    src = confined(source, starter["original"])
    data = src.read_bytes()
    is_svg = src.suffix.lower() == ".svg"
    cmd = args.command
    if cmd == "grid":
        if is_svg:
            raise ValueError("Use SVG node IDs for editable text.")
        save(confined(work, args.out or "grid.png"), png(grid(bitmap(data), args.step)))
        return plan
    if cmd in ("prompt", "render", "erase-render") or is_svg or args.clean or args.uniform_bg:
        if any(row.get("conflict") for row in plan["labels"]):
            raise ValueError(" ".join(plan["warnings"]))
    if cmd == "prompt":
        edit, erase = prompts(plan)
        save(confined(work, "edit_prompt.md"), edit)
        save(confined(work, "erase_prompt.md"), erase)
        return plan
    if is_svg:
        if cmd in ("render", "erase-render"):
            raise ValueError("Use svg for editable sources.")
        edits = [r for r in plan["labels"] if r["action"] != "retain"]
        retained = [r for r in plan["labels"] if r["action"] == "retain"]
        edited, xml = vector.edit(data, edits)
        if retained:
            xml.update(vector.verify(edited, retained))
        if cmd == "svg":
            save(confined(work, args.out or "edited.svg"), edited)
            save(confined(work, "svg_check.json"), {"sha256": digest(edited), "text": xml})
            return plan
        candidate = (work / args.candidate).read_bytes() if args.candidate else edited
        if candidate != edited:
            xml = vector.verify(candidate, plan["labels"])
        metrics = {"warnings": [], "composition": {"mode": "svg", "changed_fraction": 1.0 if candidate != data else 0.0}}
        figure = encode_figure(candidate, contract(case, True)[0]["figure"], True)
        metrics.update(candidate_sha256=digest(candidate), figure_sha256=digest(figure))
        layout, final = None, None
        tools = ["Python XML"]
    else:
        if cmd == "svg":
            raise ValueError("Select an SVG source.")
        original = bitmap(data)
        layout, xml = None, None
        tools = ["Pillow"]
        meta = confined(work, "typesetting.json")
        generated = cmd in ("render", "erase-render") or args.clean or args.uniform_bg
        scope = starter.get("capability_scope", {})
        if generated:
            if not intake.typesetting_allowed(scope):
                raise ValueError("Local typesetting fallback is disallowed by capability_scope.")
            clean = bitmap((work / args.clean).read_bytes()) if args.clean else None
            rules = {**starter["font_rules"], **(plan.get("font_rules") or {})}
            if args.font:
                rules["font_path"] = args.font
            image, layout = typeset.render(original, clean, plan["labels"], rules, [source, work], args.uniform_bg)
            candidate = png(image)
            layout.update(sha256=digest(candidate), source_sha256=digest(data),
                          labels_sha256=digest(encoded(plan["labels"])))
            save(confined(work, args.out or "rendered.png"), candidate)
            save(meta, layout)
            if cmd in ("render", "erase-render"):
                return layout
        else:
            default = "rendered.png" if (work / "rendered.png").is_file() else "edited.png"
            path = work / (args.candidate or default)
            candidate = path.read_bytes()
            image = bitmap(candidate)
            if meta.is_file():
                try:
                    old = read_json(meta)
                    if (old.get("sha256") == digest(candidate) and old.get("source_sha256") == digest(data)
                            and old.get("labels_sha256") == digest(encoded(plan["labels"]))):
                        layout = old
                except (ValueError, AttributeError):
                    plan["warnings"].append("Unreadable typesetting record. Review as a native edit.")
        if args.composite and not intake.compositing_allowed(scope):
            raise ValueError("Localized patch compositing is disallowed by capability_scope.")
        mask = typeset.erase_mask(original.size, plan["labels"], [source, work]) if layout else None
        target = contract(case, False)[0]["figure"]
        figure = None

        def encode_release(result):
            # Measure the decoded release, including any lossy contract conversion.
            nonlocal figure
            figure = encode_figure(png(result), target, False)
            return result if target.lower().endswith(".png") else bitmap(figure)

        final, metrics = pixels.audit(original, image, plan["labels"], plan["scenario"], work,
                                      exact=layout is not None, mask=mask, composite=args.composite,
                                      final_transform=encode_release)
        if layout is not None:
            metrics["outside_changed_pixels"] = max(metrics["outside_changed_pixels"],
                                                     layout["outside_changed_pixels"])
            metrics["warnings"].extend(layout["warnings"])
        metrics["passed"] = metrics["grid_corr"] >= .65 and metrics["aspect_drift"] <= .05
        metrics.update(candidate_sha256=digest(candidate), figure_sha256=digest(figure))
        save(confined(work, "figure_audit.json"), metrics)
        save(confined(work, "review.png"), png(final) if not target.lower().endswith(".png") else figure)
        if not metrics["passed"]:
            raise ValueError(f"Check figure structure: grid_corr={metrics['grid_corr']}, "
                             f"aspect_drift={metrics['aspect_drift']:.3%}. See figure_audit.json.")
    reading = _resolve_readback(work, args.readback)
    readback_error = False
    try:
        observed = read_json(reading) if args.readback or reading.is_file() else None
    except (OSError, ValueError):
        plan["warnings"].append("Cannot read the transcription. Inspect the current image.")
        observed = None
        readback_error = True
    ocr = None
    if args.ocr and final is not None:
        ocr = ocr_rows(final, plan["labels"], plan["target_language"], metrics["warnings"])
        if ocr:
            tools.append("pytesseract")
    report = label_report(plan, metrics, candidate, figure, observed, layout, xml, ocr,
                          verified_flag=args.verified, readback_error=readback_error)
    save(confined(work, "labels_check.json"), report)
    if cmd in ("audit", "audit-only"):
        # Keep answers out of the blind transcription form. SVG has no raster strips.
        rows = {}
        for check in report["checks"]:
            field = "erased" if check["action"] == "delete" else "observed_text"
            item = {"action": check["action"], field: None}
            if check["zoom_sha256"] is not None:
                item["zoom_sha256"] = check["zoom_sha256"]
            rows[check["label_id"]] = item
        save(confined(work, "readback.template.json"), {"figure_sha256": metrics["figure_sha256"], "rows": rows})
        return report
    extras = read_json(work / args.finalize_values) if args.finalize_values else {}
    names = [src, *(source / n for n in ("case.json", "task.md", "task.txt", "instructions.md",
                                         "capability_scope.json", "font_rules.json", "terms.json", "terms.csv",
                                         "glossary.json", "glossary.csv", "output_contract.json"))]
    for key in ("task_file", "terms_file", "glossary_file", "capability_scope_file", "font_rules_file"):
        names.extend(confined(source, n) for n in intake.declared_files(case, key))
    sources = [{"path": p.relative_to(source).as_posix(), "sha256": digest(p.read_bytes())}
               for p in dict.fromkeys(names) if p.is_file()]
    return publish(case, report, figure, sources, work, out, extras, tools, is_svg)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "grid", "prompt", "render", "erase-render",
                                             "audit", "audit-only", "svg", "deliver", "finalize"))
    parser.add_argument("--input", "--source", dest="source", type=Path, default=Path("/input"))
    parser.add_argument("--work", "--scratch", dest="work", type=Path, default=Path("/app/work"))
    parser.add_argument("--output", "--publish", dest="output", type=Path, default=Path("/app/output"))
    parser.add_argument("--original", "--image", help="Source filename under the input root")
    parser.add_argument("--plan", help="Approved plan, defaults to labels.plan.json or labels_plan.json in work")
    parser.add_argument("--step", type=int, default=50)
    parser.add_argument("--out", help="Working image filename for grid, render or svg")
    parser.add_argument("--font", help="Preferred font file for typesetting")
    route = parser.add_mutually_exclusive_group()
    route.add_argument("--clean", "--clean-base", help="Cleaned background for typesetting")
    route.add_argument("--uniform-bg", action="store_true", help="Sample flat backgrounds from border rings")
    route.add_argument("--candidate", "--edited", help="Edited full canvas or a previous render")
    parser.add_argument("--composite", action="store_true", help="Composite localized changes over the original (<=45%%)")
    parser.add_argument("--verified", action="store_true", help="Legacy flag only. Cannot replace an independent final-image reading")
    parser.add_argument("--readback", help="Independent visual transcription in JSON")
    parser.add_argument("--ocr", action="store_true", help="Try local Tesseract for unread labels")
    parser.add_argument("--finalize-values", help="Additional result fields as a JSON object")
    args = parser.parse_args(argv)
    try:
        summary = inputs(args)
        for key in ("case_id", "original", "scenario", "target_language", "wide_banner", "status",
                    "contract_valid", "figure", "labels_check", "verified_count", "total_labels", "all_verified",
                    "visual_verified", "verification_basis", "outside_changed_pixels"):
            if key in summary:
                print(f"{key} = {summary[key]}")
        for warning in summary.get("warnings", [])[:8]:
            print(f"Warning: {warning}")
        return 0
    except (OSError, ValueError, TypeError, KeyError, IndexError, ExpatError, Image.DecompressionBombError) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
