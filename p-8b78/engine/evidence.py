"""Independent readings, file bindings and a small, deterministic publication contract."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PureWindowsPath

from PIL import Image


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def save(path, data):
    """Publish a complete file in a single rename, even on a repeated run."""
    if not isinstance(data, bytes):
        data = data.encode() if isinstance(data, str) else encoded(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.write(data)
        except BaseException:
            temp.close()
            Path(temp.name).unlink(missing_ok=True)
            raise
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def confined(root, name):
    root = root.resolve()
    path = root / name
    if ".." in Path(name).parts or root not in path.resolve().parents or path.is_symlink():
        raise ValueError(f"Path escapes its assigned directory: {name}")
    return path


def folded(text):
    # A Chinese line break can occur between two characters without a space.
    text = re.sub(r"(?<=[\u3400-\u9fff]) *[\r\n]+ *(?=[\u3400-\u9fff])", "", text)
    return re.sub(r"[ \t\r\n\f\v]+", " ", text).strip(" ")


def observations(data, labels):
    """Allow keyed rows, ordered strings and the common list wrappers."""
    if isinstance(data, dict):
        data = next((data[k] for k in ("rows", "labels", "checks") if k in data), data)
    if isinstance(data, list):
        pairs = ((labels[i]["label_id"] if i < len(labels) else "", v) for i, v in enumerate(data))
    elif isinstance(data, dict):
        pairs = data.items()
    else:
        return {}
    result = {}
    for key, row in pairs:
        if isinstance(row, str):
            row = {"actual_text": row}
        if isinstance(row, dict):
            ident = row.get("label_id") or row.get("id") or row.get("anchor") or key
            result[str(ident)] = row
    return result


def ocr_rows(image, labels, mode, warnings):
    try:
        import pytesseract
        lang = {"zh": "chi_sim", "bilingual": "chi_sim+eng"}.get(mode, "eng")
        readings = {}
        for row in labels:
            if row.get("box") and not row["delete"]:
                patch = image.crop(row["box"])
                patch = patch.rotate(-int(row.get("rotation", 0)), expand=True)
                text = pytesseract.image_to_string(patch, lang=lang, config="--psm 6", timeout=12)
                if text.strip():
                    readings[row["label_id"]] = text.strip(" \r\n\t")
        return readings
    except Exception as exc:  # Optional package, executable, language pack or timeout.
        warnings.append(f"OCR unavailable ({type(exc).__name__}). Review the enlarged strips.")
        return {}


def label_report(plan, metrics, raw, figure, readings, layout=None, xml=None, ocr=None):
    labels = plan["labels"]
    warnings = list(plan.get("warnings", [])) + list(metrics.get("warnings", []))
    hashes = {digest(raw), digest(figure)}
    strips = {}
    for strip in metrics.get("strips", []):
        strips.setdefault(strip["label_id"], []).append(strip["sha256"])
    all_zooms = {sha for group in strips.values() for sha in group}
    manifest = readings if isinstance(readings, dict) else {}
    observed = observations(readings, labels)
    rendered = {r["label_id"]: r for r in (layout or {}).get("labels", [])}
    checks = []
    for row in labels:
        key, goal = row["label_id"], row["expected_text"]
        item = observed.get(key, {})
        actual = next((item[f] for f in ("actual_text", "observed_text", "text", "actual",
                                        "observed", "readback") if isinstance(item.get(f), str)), None)
        if item.get("erased") is True and not actual:
            actual = ""
        basis = "visual_readback" if actual is not None else "unread"
        for meta in (manifest, item):
            proof = meta.get("candidate_sha256") or meta.get("sha256")
            zoom = meta.get("zoom_sha256")
            accepted = strips[key] if meta is item and key in strips else all_zooms
            if ((proof and str(proof).lower() not in hashes) or
                    (zoom and str(zoom).lower() not in accepted)):
                warnings.append(f"{key}: stale readback hash. Inspect the current figure again.")
                actual, basis = None, "stale_readback"
                break
        if basis == "unread":
            if xml is not None and key in xml:
                actual, basis = xml[key], "svg_text"
            elif ocr and key in ocr:
                actual, basis = ocr[key], "ocr"
            elif key in rendered and not row["delete"] and rendered[key].get("ink_box"):
                actual = "\n".join(rendered[key]["lines"])
                basis = "typeset_glyphs"
        match = actual is not None and folded(actual) == folded(goal) and not row.get("conflict")
        if actual is not None and not match:
            warnings.append(f"{key}: exact wording differs. Review signs, units and letter case.")
        checks.append(dict(label_id=key, source_text=row["source_text"], expected_text=goal,
                           actual_text=actual, status="verified" if match else
                           ("mismatch" if actual is not None else "unverified"),
                           match=match, verification_basis=basis, zoom_sha256=strips.get(key, [None])[0]))
    count = sum(c["match"] for c in checks)
    complete = bool(checks) and count == len(checks)
    visual = complete and all(c["verification_basis"] == "visual_readback" for c in checks)
    if not visual:
        warnings.append("Independent visual confirmation is incomplete. Inspect the final figure.")
    return {**{k: plan[k] for k in ("case_id", "scenario", "target_language", "not_in_figure",
                                     "protected_terms", "wide_banner")},
            "all_verified": complete, "visual_verified": visual, "total_labels": len(checks),
            "verified_count": count, "outside_changed_pixels": metrics.get("outside_changed_pixels"),
            "candidate_sha256": digest(raw), "figure_sha256": digest(figure),
            "labels": checks, "checks": checks, "warnings": list(dict.fromkeys(warnings)),
            "pixel_audit": metrics}


def file_name(rule):
    if isinstance(rule, str):
        return rule
    if isinstance(rule, dict):
        for key in ("value", "path", "filename", "const", "default", "name"):
            if isinstance(rule.get(key), str):
                return rule[key]
        if isinstance(rule.get("enum"), list) and len(rule["enum"]) == 1:
            return rule["enum"][0]
    return None


def relative(name):
    name = str(name).removeprefix("/app/output/")
    if (not name or "\\" in name or PureWindowsPath(name).drive or ":" in name or
            name.startswith("/") or any(p in ("", ".", "..") for p in name.split("/"))):
        raise ValueError(f"Unsafe deliverable path: {name}")
    return name


def contract(case, vector, extra=None):
    """Interpret file bindings and requested answers without importing a schema evaluator."""
    rules = case.get("output_contract") or {}
    if isinstance(rules, list):
        rules = {"required_files": rules}
    if not isinstance(rules, dict):
        rules = {}
    names = {"figure": "figure.svg" if vector else "figure.png",
             "labels_check": "labels_check.json", "result": "result.json"}
    fields, required, values = set(), set(), {}
    extra = extra or {}
    fixed = set()
    aliases = {"figure_path": "figure", "labels_check_path": "labels_check",
               "result_path": "result", "output_figure": "figure"}
    for section in (rules, rules.get("result_schema"), rules.get("result.json"),
                    rules.get("result"), rules.get("files")):
        if not isinstance(section, dict):
            continue
        for key in ("required", "required_fields", "required_keys", "required_files",
                    "required_artifacts", "deliverables", "files"):
            items = section.get(key, [])
            if isinstance(items, str):
                items = [items]
            if isinstance(items, dict):
                items = [] if key == "files" else list(items.values())
            for item in items if isinstance(items, list) else []:
                name = file_name(item)
                if name:
                    if key in ("required_files", "required_artifacts", "deliverables", "files") or Path(name).suffix:
                        required.add(relative(name))
                    else:
                        fields.add(name)
        props = section.get("properties") or {}
        for key, spec in {**section, **props}.items():
            role = aliases.get(key, key)
            name = file_name(spec)
            if role in names:
                if name and Path(name).suffix:
                    names[role] = relative(name)
                continue
            if not isinstance(spec, dict):
                continue
            if spec.get("required") is True:
                fields.add(key)
            if spec.get("type") in ("path", "file") and (name or extra.get(key)):
                values[key] = relative(name or extra[key])
                fixed.add(key)
                if key in fields:
                    required.add(values[key])
            elif key in fields or key in props:
                for k in ("const", "value", "default"):
                    if k in spec:
                        if k != "default":
                            fixed.add(key)
                        values[key] = spec[k]
                        break
    for key in sorted(fields):
        if key == "result":
            values[key] = names[key]
        elif key in aliases:
            values[key] = names[aliases[key]]
        elif key in case and key not in values:
            values[key] = case[key]
    for key in extra.keys() - fixed - aliases.keys() - names.keys():
        values.pop(key, None)
    if len(set(names.values())) != len(names):
        raise ValueError("Figure, label report and result need distinct files.")
    return names, required, fields, values


def publish(case, report, figure, source_files, work, out, extra, tools, vector=False):
    if not isinstance(extra, dict):
        raise ValueError("Expected a JSON object for --finalize-values.")
    names, required, fields, values = contract(case, vector, extra)
    files = {names["figure"]: figure, names["labels_check"]: encoded(report)}
    if not names["figure"].lower().endswith(".svg" if vector else ".png"):
        raise ValueError("The requested figure format does not match the selected route.")
    for name in (*names.values(), *required):
        confined(out, name)
    for name in sorted(required - set(names.values())):
        path = confined(work, name)
        if path.is_file() and path.stat().st_size:
            files[name] = path.read_bytes()
        elif confined(out, name).is_file() and confined(out, name).stat().st_size:
            files[name] = confined(out, name).read_bytes()
        else:
            raise ValueError(f"Missing required contract file: {name}")
    warnings = list(report["warnings"])
    summary = {k: report[k] for k in ("case_id", "scenario", "target_language", "all_verified",
                                       "visual_verified", "total_labels", "verified_count")}
    result = dict(**summary, status="completed", figure=names["figure"],
                  labels_check=names["labels_check"], tools_used=tools,
                  sources=source_files, warnings=warnings,
                  artifacts=[{"path": n, "sha256": digest(data)} for n, data in files.items()],
                  change_record=[{k: c[k] for k in ("label_id", "source_text", "expected_text", "status")}
                                 for c in report["checks"]],
                  uncertainty=[] if report["visual_verified"] else
                  ["Visual verification is incomplete. See label-level evidence."],
                  contract_valid=True, all_present=True, output_contract_check={})
    for key, value in {**extra, **values}.items():
        if key in result:
            if value != result[key]:
                warnings.append(f"Ignored override of computed field {key}.")
        else:
            result[key] = value
    missing = sorted(k for k in fields if result.get(k) is None)
    if missing:
        warnings.append("Supply missing answers with --finalize-values: " + ", ".join(missing))
    result["contract_valid"] = not missing
    result["output_contract_check"] = {"required_files": sorted(required | set(names.values())),
                                       "missing_files": [], "missing_fields": missing,
                                       "needs_agent_mapping": bool(missing), "valid": not missing}
    receipt = encoded(result)
    for name, data in files.items():
        path = confined(out, name)
        save(path, data)
        if not path.is_file() or path.stat().st_size != len(data):
            raise ValueError(f"Missing or incomplete contract file: {name}")
    if not vector:
        with Image.open(confined(out, names["figure"])) as image:
            image.load()
    save(confined(out, names["result"]), receipt)
    return result
