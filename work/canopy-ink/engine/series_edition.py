"""Orchestrate field intake, panel composition, publication and verification."""
import argparse
import re
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from ink_common import (QUEUE, contract, delivery, digest, encode, inventory, load, local,
                        require, save, svg_source)
from plan_config import (asset_source, complete_series, merge, protect_plan, resolve_panel,
                         series_plan)
from svg_pipeline import (PortableCanvas, bind_slots, count_assets, normalized_asset,
                          scientific_fingerprint)
from style_engine import bind_series, series_style
from audit_render import (approved_image, bind_publication, check_vector, contact_sheet,
                          count_issues, evidence, preview_name, readback_issues, restore_if_worse, sheet_names)


def needs(task, files, inputs):
    requested = set(files)
    for line in task.splitlines():
        if re.search(r"\b(required?|requires|must|deliver|create|add|generate)\b|必须|新增|交付|生成|必交|补绘|补充|新图|补画|绘制", line, re.I):
            for name in re.findall(r"[\w./-]+\.(?:svg|png)(?![A-Za-z0-9_])", line, re.I):
                name = name.removeprefix("/input/").removeprefix("/app/output/").removeprefix("./")
                if name not in inputs:
                    requested.add(name)
    return sorted(requested)


def publication_names(case, spec, wanted):
    """Bind result keys to genuine series products before queuing any new artwork."""
    rules = case.get("output_contract", {})
    required, _ = delivery.requirements(rules, mandatory_only=True)
    required.update(delivery.requirements({"required_fields": case.get("required_fields", [])},
                                          mandatory_only=True)[0])
    descriptors = delivery.descriptors(rules)
    allowed = delivery.permitted(case) or set()
    new_panels = set()
    for scope in (case, *delivery.result_schemas(rules)):
        new_panels.update(delivery.requirements({}, scope.get("required_figures"))[1])
    targets = spec.get("sheet_targets") or {s: s for s in spec["sheets"]}
    panels = [targets[n] for n in spec["sheets"]]
    primary = panels[0] if panels else None
    if spec.get("primary_sheet"):
        source = resolve_panel(spec["primary_sheet"], targets)
        require(source is not None, "primary_sheet must name one of the input panels")
        primary = targets[source]
    roles = {"caption": "caption.md", "caption_md": "caption.md", "report": "report.md",
             "report_md": "report.md", "summary_json": "figure_details.json", "results": "figure_details.json",
             "results_json": "figure_details.json", "figure_details": "figure_details.json",
             "style_json": "style.json", "assets_map": "assets_map.json", "reproduce_py": "reproduce.py"}
    if primary:
        roles.update(figure=primary, figure_svg=primary, figure_png=sheet_names(primary)[1],
                     figure_pdf=str(PurePosixPath(primary).with_suffix(".pdf")))
    aliases, copies = {}, {}
    destinations = {name for name in wanted if PurePosixPath(name).name in
                    {"figure.svg", "figure.png", "figure.pdf", "caption.md"}}
    supplied = {str(PurePosixPath(name).with_suffix(suffix))
                for k in ("supplies", "generated_svg", "generated_image") for name in spec.get(k, {})
                for suffix in (".svg", ".png")}
    existing = {name for panel in panels for name in sheet_names(panel)}
    overlay = {**spec.get("answers", {}), **(delivery._CONTEXT or {}).get("values", {})}
    grid = preview_name(spec, wanted)

    def proof_source(target):
        # A named proof must correspond to the same treatment as its source SVG.
        path = PurePosixPath(target)
        if path.suffix.lower() not in {".png", ".pdf"} or target == grid:
            return None
        vector = str(path.with_suffix(".svg"))
        if vector in new_panels or vector in supplied:
            return None
        source = resolve_panel(vector, targets) or resolve_panel(path.with_suffix(".svg").name, targets)
        if source:
            return str(PurePosixPath(targets[source]).with_suffix(path.suffix))
        return None
    for key in sorted(required.intersection(roles)):
        rule = descriptors.get(key, {})
        if rule.get("type") in ("array", "object"):
            continue
        source = roles[key]
        requested = delivery.requested_path(rule)
        if key in overlay:
            require(not requested or overlay[key] == requested, "File binding changed for " + key)
            requested = overlay[key]
        if key == "figure":
            suffix = PurePosixPath(delivery.contract_name(requested)).suffix.lower() if requested else ""
            if not suffix and rule.get("type") in ("png", "svg", "pdf"):
                suffix = "." + rule["type"]
            if not suffix:
                candidates = [n for n in (wanted or allowed)
                              if n not in new_panels and n != grid and n.lower().endswith((".png", ".svg", ".pdf"))]
                if len(candidates) == 1:
                    suffix = PurePosixPath(candidates[0]).suffix.lower()
            require(suffix in ("", ".svg", ".png", ".pdf"), "Unsupported figure extension")
            source = roles["figure_" + suffix[1:]] if suffix else primary
        suffix = PurePosixPath(source).suffix.lower()
        if not requested:
            for collection in (wanted, allowed):
                choices = [n for n in collection if n not in new_panels and n != grid and n.lower().endswith(suffix)
                           and n != "result.json"]
                if source in choices:
                    break
                if len(choices) == 1 and (suffix != ".md" or
                        ("caption" in choices[0].lower()) == key.startswith("caption")):
                    requested = choices[0]
                    break
        target = delivery.contract_name(requested or source)
        require(PurePosixPath(target).suffix.lower() == suffix and target != "result.json",
                "Wrong output format for " + key)
        aliases[key] = requested or source
        if target in existing or target in supplied or target in new_panels:
            source = target
        elif key in {"figure", "figure_png", "figure_pdf"}:
            source = proof_source(target) or source
        merge(copies, target, source)
    for target in sorted(set(wanted) - copies.keys() - supplied - existing - new_panels):
        source = proof_source(target)
        if source:
            copies[target] = source
    for target in sorted(destinations - copies.keys() - supplied - existing - new_panels):
        role = "caption" if target.endswith(".md") else "figure_" + PurePosixPath(target).suffix[1:]
        if role in roles:
            copies[target] = roles[role]
    return aliases, copies


def panel_requests(wanted, copies, spec=None):
    # Keep every unbound filename as a real drawing request. Aliases only rename
    # existing deliverables and must never stand in for additional treatments.
    grid = preview_name(spec or {}, wanted)
    return [name for name in wanted if name != grid and copies.get(name, name) == name]


def pending_figures(panels, wanted):
    known = {f for p in panels for f in sheet_names(p)}
    missing = {}
    for name in wanted:
        extension = PurePosixPath(name).suffix.lower()
        if name not in known and extension in {".png", ".svg"}:
            key = name if extension == ".svg" else str(PurePosixPath(name).with_suffix(".svg"))
            missing.setdefault(key, []).append(name)
    return missing


def submissions(spec, missing):
    vectors, images = {}, {}
    for field, target in (("supplies", vectors), ("generated_svg", vectors), ("generated_image", images)):
        for name, path in spec.get(field, {}).items():
            require(PurePosixPath(name).suffix.lower() in {".png", ".svg"}, "Invalid new figure name")
            destination = str(PurePosixPath(name).with_suffix(".svg"))
            require(destination in missing, "Unexpected supplied figure " + name)
            merge(target, destination, path)
    require(not vectors.keys() & images.keys(), "Choose one source per new figure")
    return vectors, images


def drawing_tasks(spec, task, missing, vectors, images):
    return [{"destination": key, "deliver": names, "brief": task, "ink": spec["ink"],
             "models": spec["sheets"], "motifs": spec["library"], "terms": spec["lexicon"],
             "required_counts": spec.get("required_counts", {}),
             "format": "editable SVG" if key in names else "approved PNG, JPEG or SVG"}
            for key, names in missing.items() if key not in vectors and (key not in images or key in names)]


def prepare_assets(page, raw, styles, spec):
    """Use the same frozen SVG for the symbol and the portable handoff."""
    assets, symbols = {}, {}
    for key, name in sorted(spec["library"].items()):
        drawing = asset_source(raw, spec, key, styles)
        xml = normalized_asset(drawing)
        assets[key] = {"source": name, "inline_svg": xml, "sha256": digest(xml.encode("utf-8")),
                       "viewBox": ET.fromstring(xml).attrib["viewBox"]}
        if name not in symbols:
            code = "ci-" + digest(name.encode("utf-8"))[:16]
            symbols[name] = {"id": code, "xml": page.motif({"xml": xml, "css": ""}, code)}
    return assets, symbols


def compose(page, raw, work, src, styles, spec, wanted, task, render):
    targets = spec.get("sheet_targets") or {s: s for s in spec["sheets"]}
    missing = pending_figures(targets.values(), wanted)
    vectors, images = submissions(spec, missing)
    queue = drawing_tasks(spec, task, missing, vectors, images)
    issues = ["Drawing needed: " + item["destination"] for item in queue]
    pieces, output = {}, {QUEUE: encode(queue), "drawing_tasks.json": encode(queue)}
    warnings = []
    for destination, filename in images.items():
        png = sheet_names(destination)[1]
        require(png in missing[destination], "An approved bitmap cannot replace a required editable SVG")
        output[png] = approved_image(work, filename)
        pieces[png] = {"preview": png, "vector_sha256": None, "raster_sha256": digest(output[png]),
                       "renderer": "approved_image", "style_audit": {"stroke_widths": []},
                       "used": [], "asset_counts": {}, "labels": None, "icons": None}
        warnings.append(png + " is an approved bitmap. Vector style and label checks do not apply.")
    unrendered = []
    assets, symbols = prepare_assets(page, raw, styles, spec)
    drawings = {targets[source]: svg_source(raw, source, styles) for source in spec["sheets"]}
    drawings.update({name: svg_source(work, vectors[name], {}) for name in sorted(vectors)})
    # Freeze the reference for every treatment before changing the first panel.
    baselines = {name: scientific_fingerprint(d, spec) for name, d in drawings.items()}
    bind_series(spec["ink"], [bind_slots(d, spec) for d in drawings.values()])
    sources = {target: source for source, target in targets.items()}
    for svg, drawing in drawings.items():
        png = sheet_names(svg)[1]
        require(svg not in output and png not in output, "Ambiguous export " + svg)
        proof = page.press(drawing, spec, symbols)
        xml, proof["style_audit"] = series_style(proof.pop("xml"), spec["ink"], painted=True)
        output[svg] = (xml + "\n").encode("utf-8")
        if proof["errors"] and svg in sources:
            previous = local(raw, sources[svg]).read_bytes()
            output[svg] = restore_if_worse(drawing, previous, proof, output[svg])
        review = delivery.decode(output[svg])
        proof["science"] = baselines[svg]
        proof["asset_counts"] = count_assets(review, spec["library"])
        try:
            check_vector(review, baselines[svg], spec["library"], proof["asset_counts"])
        except ValueError as exc:
            issues.append(svg + " / " + str(exc))
        frame = re.sub(r"^\s*<\?xml\s+[^?]*\?>", "", review, count=1, flags=re.I)
        backend, previews = render([frame.encode("utf-8")])
        if previews:
            output[png] = previews[0]
        else:
            unrendered.append(svg)
        advisory = ("Review transformed bounds", "Review transformed clip", "Review icon bounds",
                    "Review unspecified SVG viewport", "Review relative SVG length")
        for message in proof.pop("errors"):
            (warnings if message.startswith(advisory) else issues).append(svg + " / " + message)
        if not proof["nodes"]:
            issues.append(svg + " / No visible artwork")
        pieces[svg] = dict(proof, source=sources.get(svg, vectors.get(svg)),
                           preview=png if previews else None, vector_sha256=digest(output[svg]),
                           raster_sha256=digest(output[png]) if previews else None, renderer=backend)
    if not pieces and not queue:
        issues.append("No panels")
    issues.extend(count_issues(spec.get("required_counts", {}), pieces, spec["library"], targets))
    return output, pieces, issues, unrendered, warnings, assets


def inspect_series(argv):
    parser = argparse.ArgumentParser(description="Read the plot series and prepare a local review plan")
    parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
    parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    parser.add_argument("--spec", "--plan", type=Path)
    opts = argv if isinstance(argv, argparse.Namespace) else parser.parse_args(argv)
    raw, work, out = map(delivery.safe_root, (opts.source, opts.scratch, opts.publish))
    for a, b in ((raw, work), (work, out), (out, raw)):
        require(not (a.is_relative_to(b) or b.is_relative_to(a)), "Use three disjoint directories")
    src = inventory(raw)
    styles = {name: delivery.read_text(local(raw, name)) for name in src if name.lower().endswith(".css")}
    draft, origin = series_plan(raw, work, src, styles, opts.spec, inspecting=True)
    case = load(local(raw, "case.json")) if "case.json" in src else {}
    task = delivery.read_text(local(raw, "task.md")) if "task.md" in src else ""
    fields, files = contract(case)
    wanted = needs(task, files, src)
    _, copies = publication_names(case, draft, wanted)
    wanted = sorted(set(wanted) | copies.keys())
    missing = pending_figures(draft["sheet_targets"].values(), panel_requests(wanted, copies, draft))
    summary = ["# Crop diagram series inventory", "", "Style source — " + origin,
               "Panel count — " + str(len(draft["sheets"])),
               "Registered artwork — " + str(len(draft["library"])),
               "Glossary entries — " + str(len(draft["lexicon"])), "",
               "| Source | Role | Delivery path | SHA-256 |", "|---|---|---|---|"]
    for name, checksum in src.items():
        role = ("panel" if name in draft["sheets"] else
                "asset" if name in draft["library"].values() else "reference")
        target = draft["sheet_targets"].get(name, "")
        summary.append(f"| {name} | {role} | {target} | {checksum} |")
    summary.extend(["", "## Publication checks", "", "Required fields — " + ", ".join(sorted(fields)),
                    "Required outputs — " + ", ".join(sorted(wanted)),
                    "New artwork needed — " + ", ".join(sorted(missing)), ""])
    for key, value in draft.get("required_counts", {}).items():
        if isinstance(value, dict):
            summary.extend(f"- {key} / {token} requires {count} visible uses." for token, count in value.items())
        else:
            summary.append(f"- {key} requires {value} visible uses across the series.")
    targets = [local(work, n) for n in ("series_digest.md", "starter.json", "series.starter.json")]
    if opts.spec:
        require(delivery.safe_root(opts.spec) not in targets, "Choose a separate approved spec filename")
    require(src == inventory(raw), "Inputs changed during inspection")
    save(targets[0], ("\n".join(summary) + "\n").encode("utf-8"))
    for path in targets[1:]:
        save(path, draft)
    return 0


def execute(args, render):
    raw, work, out = (p.resolve() for p in (args.source, args.scratch, args.publish))
    for a, b in ((raw, work), (raw, out), (work, out)):
        require(not (a.is_relative_to(b) or b.is_relative_to(a)), "Choose three disjoint roots")
    case = load(local(raw, "case.json"))
    fields, files = contract(case)
    result = {key: None for key in fields}
    result.update(case_id=case["case_id"], status="partial", problems=[], pieces={}, warnings=[])
    allowed = delivery.permitted(case)
    receipt = local(out if allowed is None or "result.json" in allowed else work, "result.json")
    checking = args.step == "verify"
    release = delivery.Receipt(receipt, result, files, save, case.get("output_contract"))
    release.output_root = out
    if not checking:
        release.save()
    try:
        task = delivery.read_text(local(raw, "task.md")) if (raw / "task.md").is_file() else ""
        src = inventory(raw)
        release.sources = src
        wanted = needs(task, files, src)
        for name in set(wanted) | (allowed or set()):
            local(out, name)
        require(allowed is None or set(wanted) <= allowed, "A required output is outside allowed_files")
        styles = {k: delivery.read_text(raw/k) for k in src if k.lower().endswith(".css")}
        index = local(work, "intake.json")
        lock = local(work, "spec.json")
        if args.step == "init":
            preserve = lock.is_file() and (not index.is_file() or load(index).get("sha256") == src)
            explicit = (delivery._CONTEXT or {}).get("explicit")
            spec, _ = series_plan(raw, work, src, styles, explicit=explicit)
            _, copies = publication_names(case, spec, wanted)
            wanted = sorted(set(wanted) | copies.keys())
            save(index, {"sha256": src, "requested": wanted, "stylesheets": list(styles),
                         "automatic": bool((delivery._CONTEXT or {}).get("automatic"))})
            if explicit is not None:
                if explicit != lock:
                    save(lock, delivery.read_object(explicit))
            elif not preserve:
                save(lock, spec)
            pending = pending_figures(spec["sheet_targets"].values(), panel_requests(wanted, copies, spec))
            save(local(work, "drawing_tasks.json"), drawing_tasks(spec, task, pending, {}, {}))
            release.save()
            return 0
        require(load(index)["sha256"] == src, "Input changed since init")
        spec = complete_series(load(lock), raw, src, styles)
        protect_plan(spec, raw, src)
        require(set(spec["answers"]) <= set(fields) - delivery.SYSTEM_FIELDS,
                "Only additional contract fields can be answered")
        delivery.protect(spec["answers"])
        result.update(spec["answers"])
        aliases, copies = publication_names(case, spec, wanted)
        result.update(aliases)
        wanted = sorted(set(wanted) | copies.keys())
        release.required.update(copies)
        output, pieces, issues, unrendered, warnings, assets = compose(
            PortableCanvas(), raw, work, src, styles, spec, panel_requests(wanted, copies, spec), task, render)
        grid = preview_name(spec, wanted)
        if grid:
            require(grid not in output and grid not in copies, "Conflicting contact sheet path")
            comparison = contact_sheet(pieces, output)
            if comparison is None:
                warnings.append("Side-by-side preview unavailable. Check all PNG proofs and Pillow.")
            elif allowed is None or grid in allowed:
                output[grid] = comparison
            elif not checking:
                save(local(work, grid), comparison)
        result["pieces"] = pieces
        for key, rule in delivery.descriptors(case.get("output_contract")).items():
            if key in {"results", "figure_details", "figures"} and result.get(key) is None:
                if rule.get("type") == "object":
                    result[key] = pieces
                elif rule.get("type") == "array":
                    result[key] = list(pieces)
        result["warnings"] = warnings
        widths = sorted({w for piece in pieces.values() for w in piece["style_audit"]["stroke_widths"]})
        if len(widths) > 1:
            result.setdefault("warnings", []).append(
                "Review mixed stroke widths (" + ", ".join(widths) + "). Preserve quantitative encodings.")
        result["problems"] = issues
        if unrendered:
            note = ("No usable SVG rasterizer for " + ", ".join(unrendered) +
                    ". Edited SVG retained. PNG preview and raster verification unavailable.")
            warnings.append(note)
        issues.extend("Unanswered: " + k for k in fields if k not in release.optional and result[k] is None)
        if not checking:
            save(local(work, "drawing_tasks.json"), output["drawing_tasks.json"])
        output.update(evidence(work, spec, src, pieces, warnings, issues, assets))
        bind_publication(output, spec, copies)
        if allowed is not None:
            output = {k: v for k, v in output.items() if k in allowed}
            existing = inventory(out) if out.exists() else {}
            if set(existing) - allowed:
                issues.append("Unexpected files outside allowed_files: " + ", ".join(sorted(set(existing) - allowed)))
        if not any(k.lower().endswith((".svg", ".png", ".pdf")) for k in output):
            issues.append("No figure could be delivered")
        issues.extend("Missing deliverable: " + file for file in wanted
                      if file not in output and file != "result.json")
        require(src == inventory(raw), "Inputs changed during rendering")
        stamp = local(work, "edition.json")
        edition = {"lock": digest(encode(spec)), "artifacts": {k: digest(v) for k,v in output.items()}}
        release.expected.update(output)
        release.unavailable.update(set(wanted) - output.keys() - {"result.json"})
        if checking:
            release.refresh()
            try:
                previous = delivery.original(load(receipt))
                require(previous.get("status") in ("completed", "partial"), "Invalid result status")
                previous["status"] = "partial"
                if previous != result:
                    issues.append("Result differs from the locked series")
            except (OSError, ValueError) as exc:
                issues.append("Invalid prior result: " + str(exc))
            if load(stamp) != edition:
                issues.append("Specification or edition changed since build")
            for name, data in output.items():
                path = local(out, name)
                if not path.is_file() or path.read_bytes() != data:
                    issues.append("Missing or altered export: " + name)
        else:
            for name, data in output.items():
                save(local(out, name), data)
            # Retire only an unchanged preview created by our own prior edition.
            if unrendered and stamp.is_file():
                previous = load(stamp).get("artifacts", {})
                for name in unrendered:
                    png = sheet_names(name)[1]
                    old = local(out, png)
                    if old.is_file() and digest(old.read_bytes()) == previous.get(png):
                        old.unlink()
            save(stamp, edition)
        issues.extend(readback_issues(out, output, copies, pieces, spec["library"]))
        if checking and not issues:
            result["status"] = "completed"
        absent_on_disk = release.save(final=True)
        return absent_on_disk or int(bool(issues))
    except Exception as exc:
        result["problems"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise
