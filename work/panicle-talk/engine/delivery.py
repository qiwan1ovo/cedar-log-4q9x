"""Local-only paths, task constraints, atomic publication and receipt verification."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from source_reader import decode


def packed(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def read(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f"Duplicate JSON key in {path.name}")
        return obj
    obj = json.loads(decode(path.read_bytes()), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} must contain an object")
    packed(obj)
    return obj


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unlinked(path):
    path = Path(path)
    if ".." in path.parts:
        raise ValueError("Parent traversal is forbidden")
    path = path.absolute()
    for p in (path, *path.parents):
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise ValueError(f"Linked path: {p}")
    return path


def roots(*paths):
    paths = list(map(unlinked, paths))
    for i, a in enumerate(paths):
        for b in paths[i + 1:]:
            if a == b or a in b.parents or b in a.parents:
                raise ValueError("Source, scratch and publish must be disjoint")
    if not paths[0].is_dir():
        raise ValueError("Source directory does not exist")
    return paths


def relative(name):
    if not isinstance(name, str) or re.search(r'[\\:*?"<>|\x00-\x1f]', name):
        raise ValueError(f"Unsafe relative path: {name!r}")
    for part in name.split("/"):
        if not part or part.endswith((" ", ".")) or re.fullmatch(
                r"(?i)(CON|PRN|AUX|NUL|COM\d|LPT\d)(\..*)?", part):
            raise ValueError(f"Unsafe relative path: {name!r}")
    return name


def safe(root, name):
    return unlinked(Path(root) / relative(name))


def atomic_write(path, data):
    path = unlinked(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".panicle-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)


def file_map(root):
    result = {}
    for directory, folders, files in os.walk(root):
        for name in folders:
            unlinked(Path(directory) / name)
        for name in files:
            path = unlinked(Path(directory) / name)
            result[path.relative_to(root).as_posix()] = sha(path.read_bytes())
    return result


def task(root):
    def obj(name):
        path = safe(root, name)
        return read(path) if path.is_file() else {}
    case = obj("case.json")
    contract = {**case.get("output_contract", {}), **obj("output_contract.json")}
    brief = safe(root, "task.md")
    text = decode(brief.read_bytes()) if brief.is_file() else ""
    raw = {**case, **case.get("constraints", {}), **contract}
    config = {"task": text, "case_id": case.get("case_id")}
    for key, pattern in {
        "exact_slides": r"(?:exactly|共|恰好|正好|精确|总计|制作|生成)\s*(\d+)\s*(?:slides?|页|张)",
        "min_slides": r"(?:at least|最少|至少)\s*(\d+)\s*(?:slides?|页|张)",
        "max_slides": r"(?:at most|no more than|最多|不超过)\s*(\d+)\s*(?:slides?|页|张)",
        "duration_seconds": r"(\d+)\s*(?:seconds?\b|秒)",
    }.items():
        match = re.search(rf"\b{key}\s*[:=：]\s*(\d+)", text, re.I) or re.search(pattern, text, re.I)
        if key in raw or match:
            config[key] = int(raw.get(key, match and match[1]))
    interval = re.search(r"(\d+)\s*[-–~至到]\s*(\d+)\s*(?:页|张|slides?)", text, re.I)
    if interval:
        config.setdefault("min_slides", int(interval[1]))
        config.setdefault("max_slides", int(interval[2]))
    if "exact_slides" not in config and not {"min_slides", "max_slides"} & config.keys():
        count = re.search(r"(?<![第\d])(\d+)\s*[- ]?(?:slides?\b|页(?:学术)?(?:幻灯片|PPT)?|张幻灯片)", text, re.I)
        if count or raw.get("slide_count"):
            config["exact_slides"] = int(raw.get("slide_count", count and count[1]))
    mins = re.search(r"(\d+(?:\.\d+)?)\s*[- ]?(?:min(?:utes?)?\b|分钟)", text, re.I)
    if mins or raw.get("duration_minutes"):
        config.setdefault("duration_seconds", round(float(raw.get("duration_minutes", mins and mins[1])) * 60))
    combined = re.search(r"(\d+)\s*(?:分(?:钟)?|minutes?)\s*(\d+)\s*(?:秒|seconds?)", text, re.I)
    if combined and "duration_seconds" not in raw:
        config["duration_seconds"] = int(combined[1]) * 60 + int(combined[2])
    for k in ("template", "seed_deck", "paper", "language", "preview_dir", "preview_pdf"):
        if raw.get(k):
            config[k] = raw[k]
    if "language" not in config:
        if re.search("英文|英语|in English", text, re.I):
            config["language"] = "en"
        elif re.search("中文|汉语|in Chinese", text, re.I):
            config["language"] = "zh"

    files, fields, allowed, props = set(), set(), None, {}
    schema = next((raw[k] for k in ("result_schema", "result.json", "result_json", "result")
                   if isinstance(raw.get(k), dict)), contract)
    def names(items, filenames):
        if isinstance(items, dict):
            items = [dict(v, key=k) if isinstance(v, dict) else {"key": k, "type": v}
                     for k, v in items.items()]
        for item in ([items] if isinstance(items, str) else items):
            if isinstance(item, dict):
                key = next((item[k] for k in ("key", "name", "path", "filename", "file") if k in item), None)
                if not filenames and key:
                    props[key] = {k: v for k, v in item.items() if k not in ("key", "name", "required")}
                if item.get("optional") or item.get("required") is False:
                    continue
            else:
                key = item
            if not isinstance(key, str):
                raise ValueError("Invalid contract descriptor")
            yield relative(key.removeprefix("/app/output/")) if filenames else key

    for rules in (case, contract, schema):
        for k in ("required_files", "required_artifacts"):
            files.update(names(rules.get(k, []), True))
        for k in ("required_fields", "required_result_fields"):
            fields.update(names(rules.get(k, []), False))
        if "allowed_files" in rules:
            values = set(names(rules["allowed_files"], True))
            allowed = values if allowed is None else allowed & values
    fields.update(names(schema.get("required", []), False))
    if "properties" not in schema:
        for field in fields:
            props.setdefault(field, {})
    props.update(schema.get("properties", {}))
    spec = {**schema, "properties": props, "required": sorted(fields)}
    spec = {k: v for k, v in spec.items() if k not in
            ("required_files", "allowed_files", "required_fields", "required_result_fields")}
    if re.search(r'"\$(?:ref|dynamicRef|recursiveRef)"\s*:\s*"(?!#)', json.dumps(spec)):
        raise ValueError("External schema references are disabled")
    for key in ("preview_pdf", "preview_dir"):
        if key in config:
            config[key] = relative(config[key].removeprefix("/app/output/").rstrip("/"))
    if config.get("preview_pdf") and not config["preview_pdf"].lower().endswith(".pdf"):
        raise ValueError("preview_pdf must be a PDF")
    preferred = raw.get("output_pptx") or raw.get("deck_name") or raw.get("deck")
    if isinstance(preferred, dict):
        preferred = preferred.get("path") or preferred.get("value")
    match = re.search(r"(?:save as|output(?:_pptx)?|deliver|输出(?:为)?|保存为|文件名)[\s:=：`\"]*"
                      r"([\w./-]+\.pptx)\b", text, re.I)
    if not match:
        match = re.search(r"(?<![\w.])([\w./-]+\.pptx)\b", text, re.I)
    choices = sorted(f for f in files if f.lower().endswith(".pptx"))
    choices += sorted(f for f in allowed or () if f.lower().endswith(".pptx"))
    deck = preferred or (choices[0] if choices else match[1] if match else "talk.pptx")
    config.update(deck=relative(deck.removeprefix("/app/output/")), required_files=sorted(files),
                  allowed_files=sorted(allowed) if allowed is not None else None, result_schema=spec)
    return config


def routes(folder, config, count):
    """Map a requested PNG to its actual page, never substitute a different page."""
    paths = {k: k for k in file_map(folder)}
    items = set(config["required_files"]) | set(config["allowed_files"] or [])
    if config.get("preview_pdf"):
        items.add(config["preview_pdf"])
    for i in range(1, count + 1):
        src = f"previews/slide-{i:03d}.png"
        if config.get("preview_dir"):
            paths[f"{config['preview_dir']}/slide-{i:03d}.png"] = src
    for name in sorted(items):
        if name.lower().endswith(".pdf") and "slides.pdf" in paths:
            paths[name] = "slides.pdf"
        elif name.lower().endswith(".png"):
            stem = Path(name).stem
            m = re.search(r"(\d+)(?:页)?$", stem)
            page = int(m[1]) if m else 1 if stem.lower() in ("cover", "title", "封面", "preview") else 0
            if 0 < page <= count:
                paths[name] = f"previews/slide-{page:03d}.png"
    return paths


PROTECTED = set("""case_id deck status contract_valid output_contract_check warnings issues artifacts
sources page_count slide_count duration_seconds missing_files all_present preview_sha256 rendered
visual_verified provenance speaker_notes evidence_map audit reproduce change_record uncertainty
problems exports proofs raw_audit _state seal_sha256 output_pptx deck_name pptx_path preview_pdf""".split())


def protect(values):
    if not isinstance(values, dict) or PROTECTED.intersection(values) or any(k.startswith("_") for k in values):
        raise ValueError("Cannot replace system fields")


def publish(folder, out, work, config, count):
    paths = routes(folder, config, count)
    allowed = config["allowed_files"]
    existing = file_map(out)
    # Retire only unchanged files from this work tree's previous sealed generation.
    prior = safe(work, "delivery_record.json")
    managed = {}
    if prior.is_file():
        old = read(prior)
        if old.pop("seal_sha256", None) == sha(packed(old)):
            managed = dict(old["artifacts"])
            managed["result.json"] = old["_state"]["public_sha256"]
    expected = set(paths) | {"result.json"}
    if allowed is not None:
        expected.intersection_update(allowed)
    stale = {k for k, digest in managed.items() if k not in expected and digest and existing.get(k) == digest}
    if allowed is not None and (set(existing) - set(allowed) - stale):
        raise ValueError("Unexpected file outside allowed_files")
    public, private = {}, {}
    for name, original in paths.items():
        target = public if allowed is None or name in allowed else private
        target[name] = safe(folder, original).read_bytes()
        if not target[name]:
            raise ValueError(f"Empty artifact: {name}")
    for files, root in ((public, out), (private, safe(work, "artifacts"))):
        for name in files:
            safe(root, name)
        for name, data in files.items():
            atomic_write(safe(root, name), data)
    for name in stale:
        path = safe(out, name)
        if sha(path.read_bytes()) == managed[name]:
            path.unlink()
    return {k: sha(v) for k, v in public.items()}, {k: sha(v) for k, v in private.items()}


def public_view(record, schema):
    if schema.get("additionalProperties") is not False:
        return record
    props = schema.get("properties") or dict.fromkeys(schema["required"])
    return {k: v for k, v in record.items() if k in props or any(
        re.search(p, k) for p in schema.get("patternProperties", {}))}


def receipt(work, out, config, state, values, *, strict=False, script=None):
    from jsonschema import Draft202012Validator as Validator
    protect(values)
    spec = config["result_schema"]
    Validator.check_schema(spec)
    if values.keys() - public_view(values, spec).keys():
        raise ValueError("Extra response outside the closed result schema")
    if script is not None:
        bucket = "artifacts" if "reproduce.py" in state["artifacts"] else "private"
        state[bucket]["reproduce.py"] = sha(script)
    visible = config["allowed_files"] is None or "result.json" in config["allowed_files"]
    present = set(state["artifacts"])
    if visible:
        present.add("result.json")
    missing = sorted((set(config["required_files"]) | {state["deck"]}) - present)
    record = {**values, **state["base"], "artifacts": state["artifacts"], "sources": state["sources"],
              "case_id": config["case_id"], "deck": state["deck"], "status": "completed",
              "contract_valid": True, "all_present": not missing, "missing_files": missing,
              "issues": [], "output_contract_check": {"needs_agent_mapping": []}}
    paths = {"output_pptx": state["deck"], "deck_name": state["deck"], "pptx_path": state["deck"],
             "speaker_notes": "speaker_notes.md", "evidence_map": "evidence_map.json",
             "audit": "slide_audit.json", "reproduce": "reproduce.py", "change_record": "slide_changes.json",
             "preview_pdf": config.get("preview_pdf", "slides.pdf")}
    for k, name in paths.items():
        if name in present and (k in spec["properties"] or k in spec["required"]):
            record[k] = name
    public = public_view(record, spec)
    needs = set(spec["required"]) - public.keys()
    needs.update(k for k in spec["required"] if k not in PROTECTED and
                 (public.get(k) is None or isinstance(public[k], str) and not public[k].strip()))
    for error in Validator(spec).iter_errors(public):
        if error.validator == "required":
            if error.path:
                needs.add(error.path[0])
            else:
                needs.update(set(error.validator_value) - public.keys())
                continue
        elif error.path:
            needs.add(error.path[0])
        record["issues"].append(error.message)
    if strict and record["issues"]:
        raise ValueError("Invalid finalize values: " + " | ".join(record["issues"]))
    record["output_contract_check"]["needs_agent_mapping"] = sorted(needs - PROTECTED)
    if needs:
        record["issues"].append("Missing or invalid result fields: " + ", ".join(sorted(needs)))
    if missing:
        record["issues"].append("Missing required files: " + ", ".join(missing))
    if record["issues"]:
        record.update(status="partial", contract_valid=False)
    data = packed(public_view(record, spec))
    if script is not None:
        atomic_write(safe(out if bucket == "artifacts" else work / "artifacts", "reproduce.py"), script)
    if visible:
        atomic_write(safe(out, "result.json"), data)
    state.update(public_sha256=sha(data) if visible else None, values=values)
    full = {**record, "_state": state}
    full["seal_sha256"] = sha(packed(full))
    atomic_write(safe(work, "delivery_record.json"), packed(full))
    return record


def reopen(work, out, source_hashes, plan_sha, config):
    record = read(safe(work, "delivery_record.json"))
    if record.pop("seal_sha256", None) != sha(packed(record)):
        raise ValueError("Invalid private receipt seal")
    state = record["_state"]
    if source_hashes != state["sources"] or plan_sha != state["plan_sha256"]:
        raise ValueError("Source or plan changed since build")
    actual = file_map(out)
    if actual.get("result.json") != state["public_sha256"]:
        raise ValueError("Public result changed")
    if config["allowed_files"] is not None and set(actual) - set(config["allowed_files"]):
        raise ValueError("Unexpected file outside allowed_files")
    for name, digest in state["private"].items():
        if sha(safe(work / "artifacts", name).read_bytes()) != digest:
            raise ValueError(f"Private artifact changed: {name}")
    return state, actual


def fail(work, out, config, message):
    report = {"status": "partial", "contract_valid": False, "issues": [message],
              "case_id": config.get("case_id"), "warnings": []}
    atomic_write(safe(work, "last_failure.json"), packed(report))
    allowed = config.get("allowed_files")
    if allowed is None or "result.json" in allowed:
        atomic_write(safe(out, "result.json"), packed(public_view(report, config.get("result_schema", {}))))
    atomic_write(safe(work, "delivery_record.json"), packed(report))
    return report
