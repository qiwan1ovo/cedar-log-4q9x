"""Lamina Type: prepare, edit and check one crop-science figure at a time."""
import sys
sys.dont_write_bytecode = True

import argparse
import io
import re
from pathlib import Path
from xml.parsers.expat import ExpatError

from PIL import Image, ImageDraw, ImageFont

if __package__:
    from . import intake, pixels, typeset, vector
    from .evidence import confined, digest, encoded, label_report, ocr_rows, publish, read_json, save
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import intake, pixels, typeset, vector
    from evidence import confined, digest, encoded, label_report, ocr_rows, publish, read_json, save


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
    rows = user.get("labels", user.get("edits", starter["labels"]))
    if isinstance(rows, dict):
        rows = [dict(v, label_id=k) if isinstance(v, dict) else {"source_text": k, "expected_text": v}
                for k, v in rows.items()]
    absent = plan.get("not_in_figure") or []
    active, absent, seen = [], [absent] if isinstance(absent, str) else list(absent), set()
    for i, row in enumerate(rows, 1):
        item = intake.normalize_label(row, mode, order, i)
        key, source = item["label_id"], item["source_text"]
        if item["not_in_figure"] or key in absent or source in absent:
            if key not in absent and source not in absent:
                absent.append(key)
            continue
        if key in seen:
            raise ValueError(f"Duplicate label_id {key}. Give each occurrence its own ID.")
        seen.add(key)
        if source in protected:
            plan["warnings"].append(f"{key}: retained protected English term {source}.")
            continue
        if mode == "en" and re.search(r"[\u3400-\u9fff]", item["expected_text"]):
            plan["warnings"].append(f"{key}: Chinese replacement conflicts with the English edition.")
            item["conflict"] = True
        for term in plan["protected_terms"]:
            pattern = r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])"
            if re.search(pattern, source) and not re.search(pattern, item["expected_text"]):
                plan["warnings"].append(f"{key}: missing protected English term {term}. Review the plan.")
                item["conflict"] = True
        if item.get("box"):
            item["box"] = [round(float(n)) for n in item["box"]]
        active.append(item)
    if plan["scenario"] == starter["scenario"] == "targeted_typo" and active:
        plan["scenario"] = intake.scenario({}, "", active, mode)
    if plan["scenario"] == "long_title_and_delete":
        titles = [row for row in active if not row["delete"]]
        if titles:
            title = max(titles, key=lambda r: ("title" in r["label_id"].lower(), len(r["expected_text"])))
            title.setdefault("lines", 2)
    plan.update(labels=active, not_in_figure=absent)
    return plan


def prompts(plan):
    w, h = plan["size"]
    common = [f"Use the complete original {w} × {h} canvas. Keep its exact aspect ratio and edges.",
              "Preserve all other pixels, plot data, arrows, scales, legends, cultivar IDs and line weights.",
              "keep_as_english — retain these exact English terms: " + (", ".join(plan["protected_terms"]) or "(none listed)"),
              "Coordinates are original pixels [left, top, right, bottom], measured from the upper left.",
              "Keep notation outside the targets intact. Character references only: CO₂, 10⁻³, µ/μ, −, ±, ≤, °C.",
              "Never add a watermark, checklist, grid, label ID or character reference to the image."]
    direct = ["# Edit the full figure", *common,
              f"Language lock: {plan['target_language']}. Line order: {', '.join(plan['bilingual_order'])}.",
              "Use only the replacements below. Match each original lettering style, color and baseline."]
    erase = ["# Clean erase only", *common,
             "Generate ZERO new text. Erase only the listed source lettering. Leave the regions empty.",
             "Reconstruct the underlying paper, fills, gradients and texture. Remove all old strokes and halos.",
             "Do not typeset, translate, redraw the diagram or insert replacement characters."]
    for i, row in enumerate(plan["labels"], 1):
        location = row.get("erase") or row.get("mask") or row.get("box") or row.get("location", "")
        anchor = f'{i}. [{row["label_id"]}] {location} — “{row["source_text"]}”'
        erase.append(f"{anchor}: remove all ink of this label only.")
        action = ("delete completely, including residual ink" if row["delete"]
                  else f'replace exactly with “{row["expected_text"]}”')
        if row.get("lines") == 2:
            action += " on two visually balanced lines at a phrase boundary. Keep numbers with units"
        direct.append(f"{anchor}: {action}.")
    return "\n\n".join(direct) + "\n", "\n\n".join(erase) + "\n"


def inputs(args):
    source, work, out = (path.resolve() for path in (args.source, args.work, args.output))
    roots = (source, work, out)
    if any(x == y or x in y.parents or y in x.parents for i, x in enumerate(roots) for y in roots[:i]):
        raise ValueError("Use separate input, working and output directories.")
    work.mkdir(parents=True, exist_ok=True)
    spec = Path(args.plan or "labels.plan.json")
    user = {}
    if args.command != "inspect" and (args.plan or (work / spec).is_file()):
        user = read_json(work / spec)
    original = args.original or (user.get("original") if isinstance(user, dict) else None)
    case, starter, brief = intake.discover(source, original)
    if args.command == "inspect":
        save(confined(work, "case_brief.md"), brief)
        save(confined(work, "labels.starter.json"), starter)
        return starter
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
        edited, xml = vector.edit(data, plan["labels"])
        if cmd == "svg":
            save(confined(work, args.out or "edited.svg"), edited)
            save(confined(work, "svg_check.json"), {"sha256": digest(edited), "text": xml})
            return plan
        candidate = (work / args.candidate).read_bytes() if args.candidate else edited
        if candidate != edited:
            xml = vector.verify(candidate, plan["labels"])
        metrics = {"warnings": [], "composition": {"mode": "svg"}}
        figure, layout, final = candidate, None, None
        tools = ["Python XML"]
    else:
        if cmd == "svg":
            raise ValueError("Select an SVG source.")
        original = bitmap(data)
        layout, xml = None, None
        tools = ["Pillow"]
        meta = confined(work, "typesetting.json")
        generated = cmd in ("render", "erase-render") or args.clean or args.uniform_bg
        if generated:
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
        mask = typeset.erase_mask(original.size, plan["labels"], [source, work]) if layout else None
        final, metrics = pixels.audit(original, image, plan["labels"], plan["scenario"], work,
                                      exact=layout is not None, mask=mask)
        if layout is not None:
            metrics["outside_changed_pixels"] = max(metrics["outside_changed_pixels"],
                                                     layout["outside_changed_pixels"])
            metrics["warnings"].extend(layout["warnings"])
        figure = png(final)
        metrics["passed"] = metrics["grid_corr"] >= .65 and metrics["aspect_drift"] <= .05
        metrics.update(candidate_sha256=digest(candidate), figure_sha256=digest(figure))
        save(confined(work, "figure_audit.json"), metrics)
        save(confined(work, "review.png"), figure)
        if not metrics["passed"]:
            raise ValueError(f"Check figure structure: grid_corr={metrics['grid_corr']}, "
                             f"aspect_drift={metrics['aspect_drift']:.3%}. See figure_audit.json.")
    reading = work / (args.readback or "readback.json")
    try:
        observed = read_json(reading) if args.readback or reading.is_file() else None
    except (OSError, ValueError):
        plan["warnings"].append("Cannot read the optional transcription. Inspect the current image.")
        observed = None
    ocr = None
    if args.ocr and final is not None:
        ocr = ocr_rows(final, plan["labels"], plan["target_language"], metrics["warnings"])
        if ocr:
            tools.append("pytesseract")
    report = label_report(plan, metrics, candidate, figure, observed, layout, xml, ocr)
    save(confined(work, "labels_check.json"), report)
    if cmd in ("audit", "audit-only"):
        return report
    extras = read_json(work / args.finalize_values) if args.finalize_values else {}
    names = [src, *(source / n for n in ("case.json", "task.md", "capability_scope.json",
                                         "font_rules.json", "terms.json", "terms.csv", "output_contract.json"))]
    sources = [{"path": p.relative_to(source).as_posix(), "sha256": digest(p.read_bytes())}
               for p in names if p.is_file()]
    return publish(case, report, figure, sources, work, out, extras, tools, is_svg)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "grid", "prompt", "render", "erase-render",
                                             "audit", "audit-only", "svg", "deliver", "finalize"))
    parser.add_argument("--input", "--source", dest="source", type=Path, default=Path("/input"))
    parser.add_argument("--work", "--scratch", dest="work", type=Path, default=Path("/app/work"))
    parser.add_argument("--output", "--publish", dest="output", type=Path, default=Path("/app/output"))
    parser.add_argument("--original", "--image", help="Source filename under the input root")
    parser.add_argument("--plan", help="Approved plan, defaults to labels.plan.json in work")
    parser.add_argument("--step", type=int, default=50)
    parser.add_argument("--out", help="Working image filename for grid, render or svg")
    parser.add_argument("--font", help="Preferred font file for typesetting")
    route = parser.add_mutually_exclusive_group()
    route.add_argument("--clean", "--clean-base", help="Cleaned background for typesetting")
    route.add_argument("--uniform-bg", action="store_true", help="Sample flat backgrounds from border rings")
    route.add_argument("--candidate", "--edited", help="Edited full canvas or a previous render")
    parser.add_argument("--readback", help="Independent visual transcription in JSON")
    parser.add_argument("--ocr", action="store_true", help="Try local Tesseract for unread labels")
    parser.add_argument("--finalize-values", help="Additional result fields as a JSON object")
    args = parser.parse_args(argv)
    try:
        summary = inputs(args)
        for key in ("case_id", "original", "scenario", "target_language", "wide_banner", "status",
                    "contract_valid", "figure", "labels_check", "verified_count", "total_labels",
                    "visual_verified", "outside_changed_pixels"):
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
