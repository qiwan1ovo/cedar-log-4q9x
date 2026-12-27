"""Independent readings, file bindings and a small, deterministic publication contract."""
from collections import Counter, defaultdict
import hashlib
import io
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
        data = next((data[k] for k in ("rows", "labels", "checks", "entries", "items", "readback", "observations")
                     if k in data), data)
    if isinstance(data, list):
        counts = Counter(row["source_text"] for row in labels)
        pairs = ((labels[i]["label_id"] if i < len(labels) and counts[labels[i]["source_text"]] == 1
                  else None, v) for i, v in enumerate(data))
    elif isinstance(data, dict):
        pairs = data.items()
    else:
        return {}
    result = {}
    for key, row in pairs:
        if isinstance(row, str):
            row = {"actual_text": row}
        if isinstance(row, dict):
            ident = row.get("label_id") or row.get("id") or row.get("anchor") or row.get("node_id") or key
            if ident is not None:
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


def _reading(item, action, inline=False):
    fields = ("observed_text", "actual_text", "readback", "actual", "observed")
    # The plan's "text" may name the source or replacement, never an observation.
    if not inline:
        fields += ("text",)
    texts = [item[k] for k in fields if isinstance(item.get(k), str)]
    actual = texts[0] if texts else None
    negative = False
    if action == "delete":
        actual = next((text for text in texts if text), actual)
        flags = [item.get(k) for k in ("erased", "deleted")]
        negative = any(v is False for v in flags)
        if actual is None and any(v is True for v in flags):
            actual = ""
    return actual, negative


_HASH_FIELDS = ("figure_sha256", "candidate_sha256", "sha256", "zoom_sha256")


def _current_reading(records, candidate, figure, zooms):
    """A transcription may be unbound. Every supplied digest must match the release."""
    supplied = final_binding = False
    for record in records:
        for field in _HASH_FIELDS:
            if field not in record:
                continue
            supplied = True
            value = str(record[field]).lower()
            if field == "zoom_sha256":
                if value not in zooms:
                    return False
            elif value != figure:
                return False
            if field in ("figure_sha256", "zoom_sha256"):
                final_binding = True
    return not supplied or final_binding or candidate == figure


def label_report(plan, metrics, raw, figure, readings, layout=None, xml=None, ocr=None,
                 verified_flag=False, readback_error=False):
    labels = plan["labels"]
    warnings = list(plan.get("warnings", [])) + list(metrics.get("warnings", []))
    candidate_hash, figure_hash = digest(raw), digest(figure)
    strips = defaultdict(list)
    for strip in metrics.get("strips", []):
        if not strip.get("margin"):
            strips[strip["label_id"]].append(strip["sha256"])
    if readings is None and not readback_error:
        readings = next((plan[k] for k in ("readback", "visual_readback")
                         if isinstance(plan.get(k), (dict, list))), None)
    manifest = readings if isinstance(readings, dict) else {}
    observed = observations(readings, labels)
    occurrences = Counter(r["source_text"] for r in labels)
    ids = {r["label_id"] for r in labels}
    defects = metrics.get("blocking_defects", [])
    comp = metrics.get("composition") or {}
    changed_fraction = comp.get("final_changed_fraction", comp.get("changed_fraction", 0)) or 0
    is_svg = xml is not None or comp.get("mode") == "svg"
    by_label = defaultdict(list)
    for defect in defects:
        key, code = defect.get("label_id"), defect["code"]
        if key is not None:
            by_label[key].append(code)
        location = key if key is not None else f'box {defect.get("bbox")}'
        warnings.append(f"{location}: {code}. Inspect the final comparison strip.")
    checks = []
    for row in labels:
        key, source = row["label_id"], row["source_text"]
        action = row.get("action", "delete" if row.get("delete") else "edit")
        goal = "" if action == "delete" else source if action == "retain" else row["expected_text"]
        item = observed.get(key)
        if item is None and source and occurrences[source] == 1 and source not in ids:
            item = observed.get(source)
        zooms = strips.get(key) or strips.get(None, [])
        actual, negative = _reading(item or {}, action)
        records = (manifest, item or {})
        if item is None and readings is None and not readback_error:
            actual, negative = _reading(row, action, inline=True)
            records = (plan, row)
        basis = "unread"
        hash_bound = False
        if actual is not None or negative:
            if _current_reading(records, candidate_hash, figure_hash, zooms):
                basis = "visual_readback"
                hash_bound = any(field in record for record in records for field in _HASH_FIELDS)
            else:
                actual, negative, basis = None, False, "stale_readback"
                warnings.append(f"{key}: stale readback hash or missing final binding. Read the final figure again.")
        elif xml is not None and key in xml:
            actual, basis = xml[key], "svg_text"
        elif ocr and key in ocr and action != "delete":
            actual, basis = ocr[key], "ocr"
        if action == "delete":
            wording = actual == "" and not negative
        elif action == "retain":
            wording = actual == source
        else:
            wording = bool(folded(goal)) and actual is not None and folded(actual) == folded(goal)
        match = wording and not row.get("conflict", False) and not by_label[key]
        if match:
            status = "verified"
        elif actual is None and not negative:
            status = "unverified"
            if basis == "unread":
                warnings.append(f"{key}: unread {action}. Supply an independent final-image reading.")
        else:
            status = "mismatch"
            if not wording:
                warnings.append(f"{key}: deletion not confirmed or residual text reported." if action == "delete"
                                else f"{key}: exact wording differs. Review signs, units and letter case.")
        checks.append(dict(label_id=key, action=action, source_text=source, expected_text=goal,
                           actual_text=actual, status=status, match=match, verification_basis=basis,
                           readback_hash_bound=hash_bound, zoom_sha256=zooms[0] if zooms else None,
                           pixel_defects=by_label[key],
                           override_protected=bool(row.get("override_protected"))))
    count = sum(c["match"] for c in checks)
    bases = {c["verification_basis"] for c in checks}
    report_basis = next(iter(bases)) if len(bases) == 1 else "unread"
    complete = bool(checks) and count == len(checks) and not defects and metrics.get("passed", True)
    visual = complete and report_basis == "visual_readback"
    if not checks:
        warnings.append("No active labels were supplied for verification.")
    if not is_svg and changed_fraction <= 0 and not complete:
        warnings.append("Candidate image is unchanged from original. Supply an edited figure.")
    if not visual:
        warnings.append("Independent visual confirmation is incomplete. Inspect the final figure.")
    return {**{k: plan[k] for k in ("case_id", "scenario", "target_language", "not_in_figure",
                                     "protected_terms", "wide_banner")},
            "all_verified": complete, "visual_verified": visual, "verification_basis": report_basis,
            "total_labels": len(checks),
            "verified_count": count, "outside_changed_pixels": metrics.get("outside_changed_pixels"),
            "candidate_sha256": candidate_hash, "figure_sha256": figure_hash,
            "labels": checks, "checks": checks, "warnings": list(dict.fromkeys(warnings)),
            "absent_terms": plan.get("absent_terms", []), "blocking_defects": defects,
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
    explicit_roles = set()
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
                        if aliases.get(name, name) in names:
                            explicit_roles.add(aliases.get(name, name))
        props = section.get("properties") or {}
        for key, spec in {**section, **props}.items():
            role = aliases.get(key, key)
            name = file_name(spec)
            if role in names:
                explicit_roles.add(role)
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
    if "figure" not in explicit_roles:
        img_exts = (".svg",) if vector else (".png", ".jpg", ".jpeg")
        img_reqs = [r for r in sorted(required) if r.lower().endswith(img_exts)]
        if len(img_reqs) == 1:
            names["figure"] = img_reqs[0]
            explicit_roles.add("figure")
    if (names["result"] in required and names["labels_check"] == "labels_check.json"
            and names["labels_check"] not in required):
        checks = [r for r in required if r.lower().endswith(".json") and r != names["result"]]
        if len(checks) == 1 and checks[0] not in values.values():
            names["labels_check"] = checks[0]
    include_labels_check = (
        not required
        or "labels_check" in explicit_roles
        or names["labels_check"] in required
    )
    if not include_labels_check:
        names.pop("labels_check", None)
    for key in sorted(fields):
        if key == "result":
            values[key] = names[key]
        elif key in aliases and aliases[key] in names:
            values[key] = names[aliases[key]]
        elif key in case and key not in values:
            values[key] = case[key]
    for key in extra.keys() - fixed - aliases.keys() - names.keys():
        values.pop(key, None)
    if len(set(names.values())) != len(names):
        raise ValueError("Figure, label report and result need distinct files.")
    return names, required, fields, values


def encode_figure(figure_bytes, target_name, vector):
    lower = target_name.lower()
    if vector:
        if not lower.endswith(".svg"):
            raise ValueError("The requested figure format does not match the selected route.")
        return figure_bytes
    if lower.endswith(".png"):
        return figure_bytes
    if lower.endswith((".jpg", ".jpeg")):
        with Image.open(io.BytesIO(figure_bytes)) as im:
            im.load()
            rgb = im.convert("RGB")
            stream = io.BytesIO()
            rgb.save(stream, format="JPEG", quality=95)
            return stream.getvalue()
    raise ValueError("The requested figure format does not match the selected route.")


def publish(case, report, figure, source_files, work, out, extra, tools, vector=False):
    if not isinstance(extra, dict):
        raise ValueError("Expected a JSON object for --finalize-values.")
    names, required, fields, values = contract(case, vector, extra)
    if digest(figure) != report["figure_sha256"]:
        raise ValueError("The release differs from the audited figure.")
    files = {names["figure"]: figure}
    if "labels_check" in names:
        files[names["labels_check"]] = encoded(report)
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
    defects = report["blocking_defects"]
    verified = summary["all_verified"] and summary["visual_verified"] and not defects
    status = "completed" if verified else "needs_review"
    result = dict(**summary, status=status,
                  verification_basis=report.get("verification_basis", "unread"),
                  figure=names["figure"], figure_sha256=report["figure_sha256"],
                  blocking_defects=defects, outside_changed_pixels=report["outside_changed_pixels"],
                  tools_used=tools,
                  sources=source_files, warnings=warnings,
                  artifacts=[{"path": n, "sha256": digest(data)} for n, data in files.items()],
                  change_record=[{k: c[k] for k in ("label_id", "action", "source_text", "expected_text", "status")}
                                 for c in report["checks"]],
                  uncertainty=[],
                  contract_valid=True, all_present=True, output_contract_check={})
    if "labels_check" in names:
        result["labels_check"] = names["labels_check"]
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
    if not result["contract_valid"] or not verified:
        result["status"] = "needs_review"
        result["uncertainty"] = list(warnings)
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
