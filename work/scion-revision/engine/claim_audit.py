import sys
sys.dont_write_bytecode = True

"""Read-only source indexing, cross-domain quantitative claim audit, stale-reading checks and talk timing."""

import contextlib
import csv
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path

_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.]|\.\d)"
)
_SENTENCE_SPLIT = re.compile(r"[。；;！？!?\n]+|(?<!\d)\.(?!\d)(?=\s|$)")
_CLAUSE_SPLIT = re.compile(
    r"[，,]+|\s+(?:and|while|whereas|versus|vs\.?|but|yet)\s+|(?:以及|而|但|同时)",
    re.I,
)
_UNIT_PATTERN = re.compile(
    r"^(?:percentage\s*points?|个?百分点|pp|ppt|ppm|ppb|[%‰]|"
    r"[μumkMGTn]?g/(?:m?[lL]|kg|g|m3)|[μumkMGTn]?mol/[lL]|[μumkMGTn]?M\b|"
    r"m/s|km/h|cm|mm|μm|um|nm|km|m\b|ms|min|hr|hrs|h\b|s\b|"
    r"psu|°c|°f|k\b|ev|kev|mev|db|hz|khz|mhz|ghz|mw|kw|w\b|gb|mb|kb|"
    r"t/ha|kg/ha|fold|×|x\b)",
    re.I,
)
_BASIS_RE = re.compile(
    r"(?:样本量|样本数|分母|基数|sample\s*size|total|out\s+of|(?<![a-z])n)\s*[=:为]?\s*(\d+)(?!\d)",
    re.I,
)
_SUMMARY_HEADING = re.compile(
    r"summary|overview|takeaways?|highlights?|conclusions?|key\s+findings?|main\s+results?|"
    r"汇总|总览|概览|总结|结论|小结|摘要|主要结果|核心结论|关键指标",
    re.I,
)

_WORKORDER_KEYS = {
    "mode": ("mode", "task_mode", "target_mode", "operation_mode", "模式", "目标模式"),
    "target_slides": (
        "slide_count", "page_count", "target_slide_count", "target_slides",
        "total_slides", "num_slides", "页数", "目标页数", "总页数",
    ),
    "audience": ("audience", "target_audience", "受众", "听众"),
    "duration": (
        "duration", "duration_minutes", "duration_seconds", "time_limit",
        "talk_minutes", "minutes", "时长", "汇报时长",
    ),
    "template": ("template", "template_path", "template_file", "target_template", "模板", "模板路径"),
    "starting_deck": ("starting_deck", "source_deck", "draft", "source_pptx", "初始稿", "原稿"),
    "deliver": ("deliver", "output_pptx", "editable_source", "输出文件名"),
    "constraints": ("constraints", "requirements", "rules", "restrictions", "约束", "要求"),
}

_RELATION_SYNONYMS = {
    ">=": (">=", "≥", "at least", "no less than", "not less than", "至少", "不低于", "不少于", "大于等于"),
    "<=": ("<=", "≤", "at most", "no more than", "not more than", "至多", "不高于", "不超过", "小于等于"),
    ">": (">", "greater than", "higher than", "above", "over", "exceeds", "exceeded", "大于", "高于", "超过"),
    "<": ("<", "less than", "lower than", "below", "under", "小于", "低于", "不足"),
    "up": ("↑", "increase", "increased", "increases", "rising", "rose", "gain", "gained", "higher by",
           "up", "上升", "提升", "提高", "增加", "增长", "升高", "上涨"),
    "down": ("↓", "decrease", "decreased", "decreases", "drop", "dropped", "decline", "declined",
             "reduction", "reduced", "lower by", "down", "下降", "降低", "减少", "回落", "衰减"),
    "=": ("=", "==", "equals", "equal to", "is", "was", "were", "等于", "为"),
}

_CONNECTOR_STOP = {
    "of", "is", "was", "were", "are", "be", "at", "in", "on", "to", "by", "for", "with",
    "from", "the", "a", "an", "that", "this", "our", "its", "their", "achieved", "reached",
    "obtained", "recorded", "measured", "showed", "yielded", "reported", "found", "had",
    "has", "have", "about", "approx", "approximately", "around", "nearly", "value", "score",
    "的", "为", "是", "在", "达", "达到", "约", "约为", "至", "到", "了", "中", "值",
}

_PERIOD_HINT = re.compile(
    r"(?:19|20)\d\d|q[1-4]\b|day\s*\d+|week\s*\d+|month\s*\d+|hour\s*\d+|t\d+\b|"
    r"baseline|followup|follow-up|post-|pre-|heading|flowering|maturity|harvest|"
    r"基线|随访|前期|后期|中期|初花期|灌浆期|抽穗期|成熟期|退潮期|涨潮期|[年月日期季]",
    re.I,
)


def _norm_space(text):
    text = unicodedata.normalize("NFKC", str(text)).replace("−", "-")
    return re.sub(r"\s+", " ", text).strip()


def _fold(text):
    text = _norm_space(text).casefold()
    text = re.sub(r"percentage\s*points?|个?百分点", "pp", text)
    return text


def _compact(text):
    return re.sub(r"\s+", "", _fold(text))


def _to_decimal(raw):
    text = str(raw).strip().replace("−", "-")
    try:
        val = Decimal(text)
    except InvalidOperation:
        return None
    return val if val.is_finite() else None


def _norm_unit(unit):
    if unit is None:
        return ""
    u = _compact(unit).strip("()[]")
    if u in ("×", "fold"):
        return "x"
    return u


def _norm_relation(rel):
    if not rel:
        return ""
    folded = _fold(rel).strip()
    compact = _compact(rel)
    for canon, aliases in _RELATION_SYNONYMS.items():
        for alias in aliases:
            if folded == alias or compact == _compact(alias):
                return canon
    return "INVALID"


def _detect_relation(prefix_text):
    cleaned = re.sub(r"[\s:：=]+$", "", _fold(prefix_text))
    cleaned = re.sub(r"(?:\s+(?:to|by|of|at)|\s*[至到了])+$", "", cleaned).strip()
    if not cleaned:
        return "="
    # Check multi-character and directional cues at the tail of the prefix first.
    for canon in (">=", "<=", ">", "<", "up", "down"):
        for alias in _RELATION_SYNONYMS[canon]:
            if alias.isascii() and alias.isalpha():
                if re.search(r"(?:^|[^a-z])" + re.escape(alias) + r"(?:\s+(?:of|to|by))?$", cleaned):
                    return canon
            elif cleaned.endswith(alias) or _compact(cleaned).endswith(_compact(alias)):
                return canon
    return "="


def _extract_unit_after(suffix_text, expected_unit=""):
    stripped = _fold(suffix_text).lstrip()
    if expected_unit:
        exp_norm = _norm_unit(expected_unit)
        if exp_norm and stripped.startswith(exp_norm):
            tail = stripped[len(exp_norm):]
            if not (exp_norm[-1].isalnum() and tail and tail[0].isalnum()):
                return exp_norm, tail.lstrip()
    match = _UNIT_PATTERN.match(stripped)
    if not match:
        return "", stripped
    return _norm_unit(match.group(0)), stripped[match.end():].lstrip()


def _extract_unit_before(prefix_text, expected_unit=""):
    # Matches header-style parenthesized units like "Yield (t/ha)" or "Throughput (req/s)"
    found = re.findall(r"[\(\[（]([^\)\]）]{1,24})[\)\]）]", _fold(prefix_text))
    exp_norm = _norm_unit(expected_unit) if expected_unit else ""
    for token in reversed(found):
        cleaned = token.strip()
        if _BASIS_RE.fullmatch(cleaned):
            continue
        if exp_norm and _norm_unit(cleaned) == exp_norm:
            return exp_norm
        m = _UNIT_PATTERN.fullmatch(cleaned)
        if m:
            return _norm_unit(m.group(0))
        if re.fullmatch(r"[a-zA-Z%‰°μ/·²³^-]{1,20}", cleaned):
            return _norm_unit(cleaned)
    return ""


def _meaningful_words(text):
    tokens = re.findall(r"[a-z][a-z0-9_-]{1,}|[\u4e00-\u9fff]{2,}", _fold(text))
    return [t for t in tokens if t not in _CONNECTOR_STOP and not _UNIT_PATTERN.fullmatch(t)]


def _term_present(term, haystack):
    target = _compact(term)
    if not target:
        return True
    blob = _compact(haystack)
    if not target.isascii():
        return target in blob
    folded_term = _fold(term)
    folded_hay = _fold(haystack)
    if len(target) <= 3 or target[-1].isdigit():
        pat = r"(?<![a-z0-9])" + re.escape(folded_term) + (r"(?!\d)" if target[-1].isdigit() else r"(?![a-z0-9])")
        return bool(re.search(pat, folded_hay))
    return folded_term in folded_hay or target in blob


def _split_windows_for_value(text, target_val, span_start=0, span_end=None):
    """Yield (left_ctx, right_ctx, inherited_subject_ctx) for each occurrence of target_val in its own clause."""
    span_end = len(text) if span_end is None else span_end
    for sent_match in re.finditer(r"[^\n。；;！？!?]+", text):
        s_start, s_end = sent_match.span()
        if s_end <= span_start or s_start >= span_end:
            continue
        sentence = sent_match.group(0)
        # Further split on non-decimal full stops
        sub_sents = []
        cursor = 0
        for dot in re.finditer(r"(?<!\d)\.(?!\d)(?=\s|$)", sentence):
            sub_sents.append((s_start + cursor, sentence[cursor:dot.start()]))
            cursor = dot.end()
        sub_sents.append((s_start + cursor, sentence[cursor:]))

        for base_pos, sub in sub_sents:
            if base_pos + len(sub) <= span_start or base_pos >= span_end:
                continue
            # Identify clauses inside this sentence
            clauses = []
            c_cur = 0
            for sep in _CLAUSE_SPLIT.finditer(sub):
                clauses.append((base_pos + c_cur, sub[c_cur:sep.start()]))
                c_cur = sep.end()
            clauses.append((base_pos + c_cur, sub[c_cur:]))

            # Subject context from the head of the sentence and shared qualifiers from the tail
            lead_subject = ""
            if clauses:
                first_clause = clauses[0][1]
                first_num = _NUM_RE.search(first_clause)
                lead_subject = first_clause[:first_num.start()] if first_num else first_clause
            basis_spans = [m.span() for m in _BASIS_RE.finditer(sub)]

            def is_basis_num(s_pos, e_pos):
                return any(bs <= s_pos and e_pos <= be for bs, be in basis_spans)

            main_nums = [m for m in _NUM_RE.finditer(sub) if not is_basis_num(m.start(), m.end())]
            tail_scope = ""
            if main_nums:
                after_last = sub[main_nums[-1].end():]
                u_tail = _UNIT_PATTERN.match(after_last.lstrip())
                if u_tail:
                    ws = len(after_last) - len(after_last.lstrip())
                    after_last = after_last[ws + u_tail.end():]
                tail_scope = after_last.strip()

            for idx, (c_pos, clause) in enumerate(clauses):
                if c_pos + len(clause) <= span_start or c_pos >= span_end:
                    continue
                c_basis_spans = [m.span() for m in _BASIS_RE.finditer(clause)]
                nums = [
                    m for m in _NUM_RE.finditer(clause)
                    if not any(bs <= m.start() and m.end() <= be for bs, be in c_basis_spans)
                ]
                if not nums:
                    continue
                for n_i, match in enumerate(nums):
                    abs_s, abs_e = c_pos + match.start(), c_pos + match.end()
                    if abs_s < span_start or abs_e > span_end:
                        continue
                    parsed = _to_decimal(match.group(0))
                    if parsed is None or parsed != target_val:
                        continue
                    # Bound left window to end of previous number (+ its trailing unit)
                    left_bound = 0
                    if n_i > 0:
                        prev_end = nums[n_i - 1].end()
                        tail_after_prev = clause[prev_end:match.start()]
                        u_m = _UNIT_PATTERN.match(tail_after_prev.lstrip())
                        if u_m:
                            ws = len(tail_after_prev) - len(tail_after_prev.lstrip())
                            left_bound = prev_end + ws + u_m.end()
                        else:
                            left_bound = prev_end
                    right_bound = nums[n_i + 1].start() if n_i + 1 < len(nums) else len(clause)
                    left_ctx = clause[left_bound:match.start()]
                    right_ctx = clause[match.end():right_bound]
                    # Also carry trailing parenthetical sample size from immediate next clause if bare
                    if idx + 1 < len(clauses) and n_i + 1 == len(nums):
                        nxt = clauses[idx + 1][1].strip()
                        if _BASIS_RE.fullmatch(nxt.strip("()（）")):
                            right_ctx = right_ctx + " " + nxt
                    shared_tail = tail_scope if (idx < len(clauses) - 1 or n_i < len(nums) - 1) else ""
                    yield left_ctx, right_ctx, (lead_subject if idx > 0 else ""), shared_tail


def catalog_materials(raw, files, read_text_fn):
    """Read-only inventory of text/markdown/json workorders, PDF papers and image figures in /input."""
    key_alias = {alias: canon for canon, aliases in _WORKORDER_KEYS.items() for alias in aliases}
    documents, pdfs, images, workorder_meta, notes = [], [], [], {}, []

    def record_meta(raw_key, value):
        k = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", str(raw_key).strip()).lower().replace("-", "_")
        canon = key_alias.get(k)
        if not canon or value in (None, ""):
            return
        if canon == "target_slides" and isinstance(value, list):
            value = len(value)
        elif canon == "template" and isinstance(value, dict):
            value = value.get("path") or value.get("file") or value
        elif k in ("duration_minutes", "talk_minutes", "minutes") and isinstance(value, (int, float)):
            value = f"{value} min"
        elif k == "duration_seconds" and isinstance(value, (int, float)):
            value = f"{value} s"
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        if isinstance(value, str) and len(value) > 360:
            value = value[:360]
        workorder_meta.setdefault(canon, value)

    for rel in sorted(files):
        path = raw / rel
        ext = path.suffix.lower()
        if ext in (".md", ".txt", ".json"):
            entry = {"file": rel, "kind": ext.lstrip("."), "passages": [], "metadata": {}}
            try:
                text = read_text_fn(path)
                entry["lines"] = len(text.splitlines())
                if ext == ".json":
                    parsed = json.loads(text)

                    def walk_json(node, loc="$"):
                        if isinstance(node, dict):
                            for k, v in node.items():
                                record_meta(k, v)
                                k_norm = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", str(k).strip()).lower().replace("-", "_")
                                if k_norm in key_alias and v not in (None, ""):
                                    entry["metadata"].setdefault(key_alias[k_norm], v if not isinstance(v, (dict, list)) else json.dumps(v, ensure_ascii=False)[:300])
                            for k, v in node.items():
                                walk_json(v, f"{loc}.{k}")
                        elif isinstance(node, list):
                            for idx, item in enumerate(node):
                                walk_json(item, f"{loc}[{idx}]")
                        elif node is not None:
                            if len(entry["passages"]) < 80:
                                entry["passages"].append({"locator": loc, "text": str(node)[:200]})

                    walk_json(parsed)
                else:
                    for lineno, raw_line in enumerate(text.splitlines(), 1):
                        stripped = raw_line.strip()
                        if not stripped:
                            continue
                        if len(entry["passages"]) < 80:
                            entry["passages"].append({"line": lineno, "locator": f"L{lineno}", "text": stripped[:200]})
                        m = re.match(r"^[-*#\s]*([^:：]{1,40})[:：]\s*(.+)$", stripped)
                        if m:
                            record_meta(m.group(1), m.group(2))
                            k_norm = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", m.group(1).strip()).lower().replace("-", "_")
                            if k_norm in key_alias:
                                entry["metadata"].setdefault(key_alias[k_norm], m.group(2)[:300])
            except (OSError, UnicodeError, ValueError, RecursionError) as exc:
                entry["warning"] = str(exc)
            documents.append(entry)
        elif ext == ".pdf":
            info = {"file": rel, "pages": 0, "toc": [], "excerpts": []}
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    try:
                        import pymupdf as fitz
                    except ImportError:
                        import fitz
                with fitz.open(str(path)) as doc:
                    info["pages"] = len(doc)
                    toc = doc.get_toc(simple=True) or []
                    info["toc"] = [{"level": lvl, "title": title, "page": pg} for lvl, title, pg in toc[:40]]
                    for page in doc:
                        if page.number >= 20:
                            break
                        snippet = " ".join(page.get_text("text").split())[:220]
                        if snippet:
                            info["excerpts"].append({"locator": f"P{page.number + 1}", "text": snippet})
            except Exception as exc:
                info["warning"] = f"PDF inspection skipped: {exc}"
                notes.append(f"PDF {rel}: {exc}")
            pdfs.append(info)
        elif ext in (".png", ".jpg", ".jpeg"):
            item = {"file": rel}
            try:
                from PIL import Image
                with Image.open(path) as img:
                    w, h = img.size
                    item.update(width=w, height=h, aspect_ratio=round(w / h, 3) if h else None, format=img.format)
            except Exception as exc:
                item["warning"] = str(exc)
                notes.append(f"Image {rel}: {exc}")
            images.append(item)

    return {
        "documents": documents,
        "pdfs": pdfs,
        "images": images,
        "workorder_summary": workorder_meta,
        "warnings": notes,
    }


def _read_source_text(raw, source_file, read_text_fn, cache):
    if source_file in cache:
        return cache[source_file]
    path = raw / source_file
    if not path.is_file():
        cache[source_file] = None
        return None
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
            with fitz.open(str(path)) as doc:
                pages = {p.number + 1: p.get_text("text") for p in doc}
            cache[source_file] = ("pdf", pages)
        except Exception:
            cache[source_file] = None
        return cache[source_file]
    try:
        cache[source_file] = ("text", read_text_fn(path))
    except (OSError, UnicodeError):
        cache[source_file] = None
    return cache[source_file]


def _json_node_at(doc, locator):
    keys = re.findall(r"[^.\[\]]+", locator[1:])
    node = doc
    parent = None
    for k in keys:
        parent = node
        if isinstance(node, dict) and k in node:
            node = node[k]
        elif isinstance(node, list) and k.isdigit() and int(k) < len(node):
            node = node[int(k)]
        else:
            return None, None
    return node, parent


def _source_windows(raw, files, claim, target_val, read_text_fn, cache):
    """Resolve source anchor and yield (left, right, lead_subject) tuples where excerpt and value genuinely exist."""
    origin = claim.get("origin")
    anchor = str(claim.get("anchor") or "").strip()
    excerpt = str(claim.get("excerpt") or "")
    if not origin or origin not in files or not excerpt.strip():
        return []
    loaded = _read_source_text(raw, origin, read_text_fn, cache)
    if loaded is None:
        return []
    kind, content = loaded
    ext = Path(origin).suffix.lower()

    if kind == "pdf":
        page_m = re.fullmatch(r"(?:P|Page\s*)(\d+)(?:\s*[-–]\s*P?(\d+))?", anchor, re.I)
        if page_m:
            p1, p2 = int(page_m.group(1)), int(page_m.group(2) or page_m.group(1))
            region = "\n".join(content.get(p, "") for p in range(p1, p2 + 1))
        else:
            region = "\n".join(content.values())
        norm_region = _norm_space(region)
        norm_excerpt = _norm_space(excerpt)
        if norm_excerpt not in norm_region:
            return []
        windows = []
        for m in re.finditer(re.escape(norm_excerpt), norm_region):
            windows.extend(_split_windows_for_value(norm_region, target_val, m.start(), m.end()))
        return windows

    # Structured CSV / TSV cell or row anchor
    cell_m = re.fullmatch(r"R(\d+)C(\d+)", anchor, re.I)
    line_m = re.fullmatch(r"(?:第|L(?:ines?)?|rows?)?\s*[:#]?\s*(\d+)(?:\s*[-–:]\s*L?(\d+))?行?", anchor, re.I)
    if ext in (".csv", ".tsv") and (cell_m or line_m):
        delim = "\t" if ext == ".tsv" else ","
        physical = content.splitlines()
        rows = list(csv.reader(physical, delimiter=delim))
        if not rows:
            return []
        headers = rows[0]
        if cell_m:
            r1 = r2 = int(cell_m.group(1))
            col_filter = int(cell_m.group(2)) - 1
        else:
            r1 = int(line_m.group(1))
            r2 = int(line_m.group(2) or r1)
            col_filter = None
        windows = []
        for r_idx in range(r1 - 1, r2):
            if not (0 < r_idx < len(rows)) or r_idx >= len(physical):
                continue
            if excerpt not in physical[r_idx] and _norm_space(excerpt) not in _norm_space(physical[r_idx]):
                continue
            row = rows[r_idx]
            row_ctx = " ".join(
                str(row[j]) for j in range(min(len(row), len(headers)))
                if j == 0 or re.search(r"entity|subject|group|station|method|model|line|cultivar|cohort|metric|period|time|站点|分组|品种|模型|方法|指标|时间|阶段", headers[j], re.I)
            )
            unit_cols = [str(row[j]).strip() for j in range(min(len(row), len(headers))) if _fold(headers[j]) in ("unit", "units", "单位") and str(row[j]).strip()]
            for j, cell_val in enumerate(row):
                if j >= len(headers) or (col_filter is not None and j != col_filter):
                    continue
                unit_hint = f" ({unit_cols[0]})" if len(unit_cols) == 1 else ""
                prefix = f"{row_ctx} {headers[j]}{unit_hint} "
                combined = prefix + str(cell_val)
                windows.extend(_split_windows_for_value(combined, target_val, len(prefix), len(combined)))
        return windows

    # JSON path anchor
    if ext == ".json" and anchor.startswith("$"):
        try:
            doc = json.loads(content)
        except json.JSONDecodeError:
            return []
        node, parent = _json_node_at(doc, anchor)
        if node is None:
            return []
        if isinstance(node, str):
            if excerpt not in node:
                return []
            windows = []
            for m in re.finditer(re.escape(excerpt), node):
                windows.extend(_split_windows_for_value(node, target_val, m.start(), m.end()))
            return windows
        rec = node if isinstance(node, dict) else (parent if isinstance(parent, dict) else None)
        if isinstance(rec, dict):
            raw_val = rec.get("value", rec.get("figure", node if not isinstance(node, dict) else None))
            if _to_decimal(raw_val) != target_val:
                return []
            serialized = json.dumps(rec, ensure_ascii=False)
            if excerpt not in content and excerpt not in serialized:
                return []
            left = " ".join(
                str(rec.get(k) or "")
                for k in ("entity", "subject", "group", "window", "timepoint", "measure", "metric", "relation", "comparator")
            )
            basis = str(rec.get("basis") or rec.get("denominator") or "")
            if basis.isdigit():
                basis = "n=" + basis
            right = str(rec.get("unit") or "") + (f" ({basis})" if basis else "")
            return [(left, right, "", "")]
        return []

    # Plain text / Markdown line range or heading anchor
    region = content
    if line_m:
        r1 = int(line_m.group(1))
        r2 = int(line_m.group(2) or r1)
        lines = content.splitlines(keepends=True)
        if not (1 <= r1 <= r2 <= len(lines)):
            return []
        region = "".join(lines[r1 - 1:r2])
    elif anchor:
        heading = re.search(
            r"(?m)^[ \t]*(?:#+\s*)?" + re.escape(anchor.lstrip("# ").strip()) + r"[ \t]*\r?$",
            content,
        )
        if not heading:
            return []
        region = re.split(r"\n#{1,6}\s+", content[heading.start():], 1)[0]

    if excerpt not in region:
        return []
    windows = []
    for m in re.finditer(re.escape(excerpt), region):
        line_start = region.rfind("\n", 0, m.start()) + 1
        line_end = region.find("\n", m.end())
        line_text = region[line_start:None if line_end == -1 else line_end]
        rel_start = m.start() - line_start
        rel_end = m.end() - line_start
        windows.extend(_split_windows_for_value(line_text, target_val, rel_start, rel_end))
    return windows


def _slide_observations(slide_record, target_val):
    """Collect candidate (location, left, right, lead_subject, shared_tail) tuples from final slide text, tables, charts and notes."""
    heading = next((obj["text"].splitlines()[0] for obj in slide_record["objects"] if obj.get("text", "").strip()), "")
    for obj in slide_record["objects"]:
        loc_base = f"shape {obj['shape']}"
        if obj.get("text"):
            for left, right, lead, tail in _split_windows_for_value(obj["text"], target_val):
                combined_lead = lead or (heading if obj["text"].splitlines()[0] != heading else "")
                yield loc_base, left, right, combined_lead, tail
        if obj.get("cells"):
            rows = obj["cells"]
            headers = rows[0] if rows else []
            for r_i in range(1, len(rows)):
                row = rows[r_i]
                row_ctx = " ".join(
                    str(row[j]) for j in range(min(len(row), len(headers)))
                    if j == 0 or re.search(r"entity|subject|group|station|method|model|line|cultivar|cohort|metric|period|time|站点|分组|品种|模型|方法|指标|时间|阶段", headers[j], re.I)
                )
                unit_cols = [str(row[j]).strip() for j in range(min(len(row), len(headers))) if _fold(headers[j]) in ("unit", "units", "单位") and str(row[j]).strip()]
                for c_i, cell_val in enumerate(row):
                    if c_i >= len(headers):
                        continue
                    unit_hint = f" ({unit_cols[0]})" if len(unit_cols) == 1 else ""
                    prefix = f"{row_ctx} {headers[c_i]}{unit_hint} "
                    combined = prefix + str(cell_val)
                    for left, right, lead, tail in _split_windows_for_value(combined, target_val, len(prefix), len(combined)):
                        yield f"{loc_base} table[{r_i + 1},{c_i + 1}]", left, right, heading, tail
        if obj.get("kind") == "chart":
            for ser in obj.get("series", []):
                ser_name = " ".join(ser.get("name") or [])
                cats = ser.get("categories") or []
                for pt_idx_str, val_str in ser.get("points", {}).items():
                    if _to_decimal(val_str) != target_val:
                        continue
                    pt_i = int(pt_idx_str) - 1
                    cat_label = cats[pt_i] if 0 <= pt_i < len(cats) else ""
                    axis_hint = obj.get("value_axis_title", "")
                    prefix = f"{cat_label} {ser_name} ({axis_hint})" if axis_hint else f"{cat_label} {ser_name}"
                    yield f"{loc_base} chart[{ser['index']},{pt_idx_str}]", prefix, "", heading, ""
    note_texts = (slide_record.get("notes") or {}).get("text") or []
    for n_text in note_texts:
        for left, right, lead, tail in _split_windows_for_value(n_text, target_val):
            yield "notes", left, right, lead or heading, tail


def _check_window(window, claim, *, on_slide=False, source_basis=None):
    """Evaluate one (left, right, lead, shared_tail) window against a quantitative claim tuple."""
    left, right, lead, shared_tail = window
    expected_unit = _norm_unit(claim.get("unit") or "")
    actual_unit_after, post_unit_right = _extract_unit_after(right, expected_unit)
    actual_unit_before = _extract_unit_before(left, expected_unit)

    if expected_unit:
        if actual_unit_after and actual_unit_after != expected_unit:
            return "unit_conflict"
        if not actual_unit_after and actual_unit_before != expected_unit:
            return "unit_conflict"
    else:
        # Dimensionless claim should not bind to a percentage or physical-unit quantity
        if actual_unit_after in ("%", "pp", "‰"):
            return "unit_conflict"

    # Measure / metric must appear in this value's immediate left or post-unit right window (never borrowed across another value).
    measure = claim.get("measure") or ""
    local_span = f"{left} {post_unit_right}"
    if not _term_present(measure, local_span):
        return "measure_conflict"

    # Reject if another distinct metric label appears strictly closer to the number than the claimed measure
    # on the same side (e.g., "recovery ... yield 85%" when checking measure="recovery").
    if _term_present(measure, left):
        folded_left = _fold(left)
        folded_m = _fold(measure)
        pos = folded_left.rfind(folded_m)
        if pos >= 0:
            between = folded_left[pos + len(folded_m):]
            for aliases in _RELATION_SYNONYMS.values():
                for w in aliases:
                    between = between.replace(w, " ")
            between = re.sub(r"[\(\[（][^\)\]）]*[\)\]）]", " ", between)
            leftover = [
                w for w in _meaningful_words(between)
                if not _term_present(w, claim.get("entity") or "")
                and not _term_present(w, claim.get("window") or "")
                and not _PERIOD_HINT.search(w)
            ]
            if leftover:
                return "measure_conflict"

    # Entity / subject check (can inherit sentence lead subject or slide heading if omitted in local clause)
    entity = claim.get("entity") or ""
    if entity:
        full_entity_scope = f"{lead} {left} {post_unit_right} {shared_tail}"
        if not _term_present(entity, full_entity_scope):
            if not on_slide:
                return "entity_conflict"
            local_words = [
                w for w in _meaningful_words(f"{left} {post_unit_right}")
                if not _term_present(w, measure) and not _term_present(w, claim.get("window") or "")
            ]
            if local_words or _meaningful_words(lead):
                return "entity_conflict"

    # Timepoint / sampling window check (shared sentence-tail qualifiers apply across coordinated clauses)
    period = claim.get("window") or ""
    if period:
        scope = f"{lead} {left} {right} {shared_tail}"
        if not _term_present(period, scope):
            if not on_slide or _PERIOD_HINT.search(scope):
                return "window_conflict"

    # Denominator / sample-size basis check (shared sentence-tail sample size also applies)
    basis_spec = str(claim.get("basis") or "").strip()
    local_counts = _BASIS_RE.findall(f"{left} {right} {shared_tail}")
    if source_basis and local_counts and local_counts != source_basis:
        return "basis_conflict"
    if basis_spec:
        spec_nums = _BASIS_RE.findall(basis_spec)
        expected_n = spec_nums[0] if spec_nums else (basis_spec if basis_spec.isdigit() else None)
        found_basis = (expected_n in local_counts) if expected_n else _term_present(basis_spec, f"{left} {right} {shared_tail}")
        if not found_basis:
            if not on_slide or local_counts or re.search(r"分母|样本|口径|基数|sample|total|out\s+of", f"{left} {right} {shared_tail}", re.I):
                return "basis_conflict"

    # Relation / comparator direction check
    raw_rel = claim.get("relation") or ""
    expected_rel = _norm_relation(raw_rel) if raw_rel else ""
    if expected_rel == "INVALID":
        return "relation_conflict"
    if expected_rel:
        actual_rel = _detect_relation(left)
        if actual_rel != expected_rel:
            return "relation_conflict"

    return ""


def normalize_claim(raw_item):
    """Accept canonical scion claim fields as well as natural aliases."""
    item = dict(raw_item)
    alias_map = {
        "slide": ("page", "slide_number"),
        "measure": ("metric", "indicator", "variable"),
        "entity": ("subject", "group", "cohort", "station", "model", "cultivar", "method"),
        "window": ("timepoint", "period", "stage", "phase"),
        "figure": ("value", "number", "reading"),
        "unit": ("units",),
        "relation": ("comparator", "operator", "direction"),
        "basis": ("denominator", "sample_size", "n"),
        "origin": ("source_file", "source", "file"),
        "anchor": ("locator", "location", "line", "section"),
        "excerpt": ("quote", "snippet", "text"),
    }
    for canon, aliases in alias_map.items():
        if canon not in item:
            for a in aliases:
                if a in item:
                    item[canon] = item[a]
                    break
    return item


def verify_claims(raw, files, final_slides, plan, read_text_fn):
    """Audit structured quantitative assertions independently against source files and reopened slides."""
    raw_claims = plan.get("evidence_checks") or []
    if not raw_claims:
        return {
            "factual_status": "not_applicable",
            "claims": [],
            "unverified_claims": [],
            "conflicts": [],
            "review_required": False,
            "warnings": [],
        }

    cache = {}
    records, unverified, conflicts, warnings = [], [], [], []
    is_edit = plan.get("draft") is not None

    for idx, entry in enumerate(raw_claims, 1):
        claim = normalize_claim(entry)
        slide_ref = claim.get("slide")
        basis_mode = claim.get("slide_basis", "original" if is_edit else "final")
        target = next(
            (s for s in final_slides if type(slide_ref) is int and (
                (s["original_position"] == slide_ref) if basis_mode == "original" else (s["number"] == slide_ref)
            )),
            None,
        )
        val = _to_decimal(claim.get("figure"))
        row = {
            "index": idx,
            "slide": slide_ref,
            "final_slide": target["number"] if target else None,
            "measure": claim.get("measure"),
            "entity": claim.get("entity"),
            "window": claim.get("window", ""),
            "figure": claim.get("figure"),
            "unit": claim.get("unit", ""),
            "relation": claim.get("relation", ""),
            "basis": claim.get("basis", ""),
            "origin": claim.get("origin"),
            "anchor": claim.get("anchor"),
            "excerpt": claim.get("excerpt"),
            "matched_at": None,
            "status": "verified",
            "reason": "",
            "review_required": False,
        }

        if target is None:
            row.update(status="conflict", reason="target_slide_missing", review_required=True)
        elif val is None or not str(claim.get("measure") or "").strip():
            row.update(status="unverified", reason="incomplete_assertion", review_required=True)
        else:
            src_windows = _source_windows(raw, files, claim, val, read_text_fn, cache)
            src_good = next((w for w in src_windows if not _check_window(w, claim, on_slide=False)), None)
            src_basis = _BASIS_RE.findall(f"{src_good[0]} {src_good[1]} {src_good[3]}") if src_good else None
            # Inherit comparator direction from verified source if claim omitted explicit relation
            effective_claim = dict(claim)
            if src_good and not effective_claim.get("relation"):
                inferred = _detect_relation(src_good[0])
                if inferred != "=":
                    effective_claim["relation"] = inferred

            slide_candidates = list(_slide_observations(target, val))
            evaluated = [
                (loc, _check_window((l, r, lead, tail), effective_claim, on_slide=True, source_basis=src_basis))
                for loc, l, r, lead, tail in slide_candidates
            ]
            hit_loc = next((loc for loc, err in evaluated if not err), None)
            row["matched_at"] = hit_loc

            if src_windows and src_good is None:
                row.update(status="conflict", reason=_check_window(src_windows[0], claim, on_slide=False), review_required=True)
            elif not evaluated:
                row.update(status="conflict", reason="missing_on_slide", review_required=True)
            elif hit_loc is None:
                row.update(matched_at=evaluated[0][0], status="conflict", reason=evaluated[0][1], review_required=True)
            elif not src_windows:
                row.update(status="unverified", reason="source_not_verified", review_required=True)

        records.append(row)
        if row["status"] == "conflict":
            conflicts.append(row)
            warnings.append(f"Claim #{idx} (slide {slide_ref}, {row['measure']}): {row['reason']}")
        elif row["status"] == "unverified":
            unverified.append(row)
            warnings.append(f"Claim #{idx} (slide {slide_ref}, {row['measure']}): {row['reason']}")

    overall = (
        "conflict_detected" if conflicts else
        "review_required" if unverified else
        "verified"
    )
    return {
        "factual_status": overall,
        "claims": records,
        "unverified_claims": unverified,
        "conflicts": conflicts,
        "review_required": bool(unverified or conflicts),
        "warnings": warnings,
    }


def detect_stale_readings(final_slides, edit_log):
    """Flag leftover old numeric values on revised slides or summary slides after quantitative edits."""
    from difflib import SequenceMatcher

    def nums_in(text):
        found = []
        for m in _NUM_RE.finditer(str(text)):
            d = _to_decimal(m.group(0))
            if d is not None:
                found.append(d)
        return found

    pairs = set()
    for entry in edit_log:
        req = entry["request"]
        res = entry.get("result") or {}
        op = req["op"]
        slide_no = req["slide"]
        if op in ("words", "cell", "chart_title"):
            old_n = nums_in(req.get("before", ""))
            new_n = nums_in(req.get("after", req.get("text", "")))
            for tag, i1, i2, j1, j2 in SequenceMatcher(None, old_n, new_n).get_opcodes():
                if tag == "replace":
                    for a, b in zip(old_n[i1:i2], new_n[j1:j2]):
                        if a != b:
                            pairs.add((slide_no, a, b))
        elif op == "point":
            a, b = _to_decimal(req["before"]), _to_decimal(req["after"])
            if a is not None and b is not None and a != b:
                pairs.add((slide_no, a, b))
        elif op == "series":
            for change_pair in res.get("changed_values", []):
                a, b = _to_decimal(change_pair[0]), _to_decimal(change_pair[1])
                if a is not None and b is not None and a != b:
                    pairs.add((slide_no, a, b))
        elif op == "rewrite":
            old_n = nums_in(res.get("before", ""))
            new_n = nums_in(res.get("after", ""))
            for tag, i1, i2, j1, j2 in SequenceMatcher(None, old_n, new_n).get_opcodes():
                if tag == "replace":
                    for a, b in zip(old_n[i1:i2], new_n[j1:j2]):
                        if a != b:
                            pairs.add((slide_no, a, b))

    if not pairs:
        return []

    findings = []
    for slide in final_slides:
        heading = next((o["text"].splitlines()[0] for o in slide["objects"] if o.get("text", "").strip()), "")
        is_summary = bool(_SUMMARY_HEADING.search(heading))
        scoped = [(p, old, new) for p, old, new in sorted(pairs) if is_summary or p == slide.get("original_position")]
        if not scoped:
            continue
        zones = []
        for obj in slide["objects"]:
            if obj.get("text"):
                zones.append((f"shape {obj['shape']} ({obj['name']})", obj["text"]))
            if obj.get("chart_title"):
                zones.append((f"chart {obj['shape']} title", obj["chart_title"]))
        for n_text in (slide.get("notes") or {}).get("text") or []:
            if n_text.strip():
                zones.append(("notes", n_text))
        for loc, text in zones:
            present_nums = set(nums_in(text))
            for orig_slide, old, new in scoped:
                if old in present_nums and new not in present_nums:
                    findings.append({
                        "slide": slide["number"],
                        "original_slide": slide.get("original_position"),
                        "location": loc,
                        "changed_from_slide": orig_slide,
                        "old_value": str(old),
                        "new_value": str(new),
                        "excerpt": text[:160],
                    })
    return findings


def evaluate_checklist(final_slides, plan):
    """Read back each declared work-order check item against the reopened deck."""
    items = plan.get("checklist") or []
    is_edit = plan.get("draft") is not None
    results, seen = [], set()
    for raw in items:
        cid = raw.get("id", raw.get("clause_id"))
        if type(cid) not in (str, int) or not str(cid).strip() or cid in seen:
            raise ValueError("Each checklist entry requires a unique id")
        seen.add(cid)
        slide_no = raw.get("slide", raw.get("page"))
        basis = raw.get("slide_basis", raw.get("page_basis", "original" if is_edit else "final"))
        slide = next(
            (s for s in final_slides if type(slide_no) is int and (
                (s["original_position"] == slide_no) if basis == "original" else (s["number"] == slide_no)
            )),
            None,
        )
        target = raw.get("target", "slide")
        shape_id = raw.get("shape", raw.get("shape_id"))
        row_idx = raw.get("row")
        col_idx = raw.get("column", raw.get("col"))
        if isinstance(target, dict):
            shape_id = target.get("shape", target.get("shape_id", shape_id))
            row_idx = target.get("row", row_idx)
            col_idx = target.get("column", target.get("col", col_idx))
            target_kind = target.get("kind", target.get("object", "slide"))
        else:
            target_kind = str(target)
        expected = raw.get("expected", raw.get("expected_state"))
        predicates = expected if isinstance(expected, dict) else {"contains": expected}
        if not predicates or any(k not in ("contains", "equals", "absent") for k in predicates):
            raise ValueError(f"Unsupported predicate in checklist item {cid}")

        observed = []
        if slide is not None:
            if target_kind == "notes" and shape_id is None:
                observed.extend((slide.get("notes") or {}).get("text") or [])
            else:
                first_text = next((o for o in slide["objects"] if o.get("text", "").strip()), None)
                for obj in slide["objects"]:
                    if shape_id is not None and obj["shape"] != shape_id:
                        continue
                    if target_kind == "title" and obj is not first_text:
                        continue
                    if target_kind == "body" and (obj is first_text or not obj.get("text")):
                        continue
                    if target_kind not in ("slide", "shape", "title", "body", "text", obj["kind"], obj["name"]):
                        continue
                    if obj["kind"] == "table":
                        for r_i, row in enumerate(obj.get("cells", []), 1):
                            for c_i, val in enumerate(row, 1):
                                if (row_idx is None or r_i == row_idx) and (col_idx is None or c_i == col_idx):
                                    observed.append(val)
                    elif obj["kind"] == "chart":
                        if obj.get("chart_title"):
                            observed.append(obj["chart_title"])
                        for ser in obj.get("series", []):
                            sname = " ".join(ser.get("name") or [])
                            cats = ser.get("categories") or []
                            for p_idx, p_val in ser.get("points", {}).items():
                                cat = cats[int(p_idx) - 1] if int(p_idx) - 1 < len(cats) else ""
                                observed.append(f"{cat} {sname} {p_val}".strip())
                    elif obj.get("text"):
                        observed.append(obj["text"])
                    elif obj["kind"] == "pic":
                        observed.append(obj.get("alt_text") or obj.get("name") or "figure")

        passed = bool(observed)
        for pred, want in predicates.items():
            term = str(want)
            pat = (r"(?<![\d.])" if term and term[0].isdigit() else "") + re.escape(term)
            if term and term[-1].isdigit():
                pat += r"(?!\d|\.\d)"
            hit = any(re.search(pat, txt) for txt in observed)
            if pred == "equals":
                passed &= term in observed
            elif pred == "absent":
                passed &= not hit
            else:
                passed &= hit
        results.append({
            "id": cid,
            "slide": slide_no,
            "final_slide": slide["number"] if slide else None,
            "target": target,
            "expected": expected,
            "observed": observed[:6],
            "passed": passed,
        })
    return results


def estimate_speech_seconds(notes_text):
    """Estimate natural presentation speaking duration (200 CJK chars/min, 135 English words/min)."""
    if not notes_text or not notes_text.strip():
        return 0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", notes_text))
    latin_words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", notes_text))
    return round((cjk / 200.0 + latin_words / 135.0) * 60.0, 1)


def build_deck_plan(final_slides, plan, case):
    """Create a deterministic per-slide narrative plan, source anchor ledger and speaking time budget."""
    budget_cfg = plan.get("budget") or {}
    target_sec = None
    if isinstance(budget_cfg.get("seconds"), (int, float)) and budget_cfg["seconds"] > 0:
        target_sec = float(budget_cfg["seconds"])
    elif isinstance(budget_cfg.get("minutes"), (int, float)) and budget_cfg["minutes"] > 0:
        target_sec = float(budget_cfg["minutes"]) * 60.0

    page_sources_by_orig = {}
    for item in plan.get("page_sources") or []:
        if isinstance(item, dict) and type(item.get("slide")) is int:
            page_sources_by_orig[item["slide"]] = item

    entries = []
    total_speech_sec = 0.0
    total_planned_sec = 0.0
    for slide in final_slides:
        orig = slide.get("original_position")
        add_idx = slide.get("addition_index")
        spec = plan["add"][add_idx] if add_idx is not None else page_sources_by_orig.get(orig, {})
        heading = next((o["text"].splitlines()[0] for o in slide["objects"] if o.get("text", "").strip()), "")
        note_blob = "\n".join((slide.get("notes") or {}).get("text") or [])
        speech_sec = estimate_speech_seconds(note_blob)
        planned_sec = float(spec["seconds"]) if isinstance(spec.get("seconds"), (int, float)) else (speech_sec or 45.0)
        total_speech_sec += speech_sec
        total_planned_sec += planned_sec
        entries.append({
            "slide": slide["number"],
            "state": slide["state"],
            "original_slide": orig,
            "role": spec.get("role") or ("cover" if slide["number"] == 1 else "content"),
            "title": heading,
            "objects": [o["kind"] for o in slide["objects"]],
            "credit": spec.get("credit"),
            "sources": spec.get("sources") or [],
            "notes_present": bool(note_blob.strip()),
            "estimated_speech_seconds": speech_sec,
            "planned_seconds": round(planned_sec, 1),
        })

    basis_total = total_speech_sec if total_speech_sec > 0 else total_planned_sec
    deviation = None
    within_budget = True
    warnings = []
    if target_sec is not None:
        deviation = round((basis_total - target_sec) / target_sec, 3)
        within_budget = abs(deviation) <= 0.25
        if not within_budget:
            warnings.append(
                f"Estimated talk duration ({basis_total:.0f}s) deviates by {deviation * 100:+.0f}% from target ({target_sec:.0f}s)."
            )

    return {
        "case_id": case.get("case_id"),
        "audience": budget_cfg.get("audience"),
        "slide_count": len(entries),
        "slides": entries,
        "time_budget": {
            "target_seconds": round(target_sec, 1) if target_sec is not None else None,
            "estimated_speech_seconds": round(total_speech_sec, 1),
            "planned_seconds": round(total_planned_sec, 1),
            "deviation_ratio": deviation,
            "within_budget": within_budget,
        },
        "warnings": warnings,
    }
