"""Read-only brief, manuscript and trial record parsers. No TeX execution or includes."""
import json
import re
import unicodedata


def _language(case, task, evidence):
    lang = str(case.get("language", "")).strip().lower()
    if re.match(r"^(?:zh|cn|chinese|中文|汉语)", lang):
        return "zh", "case.json"
    if re.match(r"^(?:en|english|英文|英语)", lang):
        return "en", "case.json"
    for code, pattern in (("zh", r"用中文|中文(?:汇报|演示|讲稿|制作)|语言[：:\s]*中文|\bin Chinese\b"),
                          ("en", r"用英[文语]|英[文语](?:汇报|演示|讲稿|制作)|语言[：:\s]*英[文语]|\bin English\b")):
        if re.search(pattern, task, re.I):
            return code, "task.md directive"

    def ratio(text):
        chinese = len(re.findall(r"[\u3400-\u9fff]", text))
        words = len(re.findall(r"[A-Za-z]+", text))
        return chinese / max(1, chinese + words * 2), chinese + words * 2

    # Keep a long English article from swamping a short Chinese instruction.
    cleaned = re.sub(r"\x60[^\x60]*\x60|[\w./-]+\.(?:pptx|pdf|md|png)|\b(?:PPTX?|PDF|PNG)\b", "", task, flags=re.I)
    prompt, length = ratio(cleaned)
    papers = {}
    for row in evidence.values():
        if "cells" not in row:
            papers.setdefault(row.get("file", ""), []).append(row["text"])
    primary = max(papers.values(), key=lambda rows: sum(map(len, rows)), default=[])
    article, size = ratio(" ".join(primary))
    weight = .75 if length >= 4 and size else (1 if length and not size else 0)
    score = weight * prompt + (1 - weight) * article
    return ("zh" if score >= .5 else "en"), "task.md + manuscript" if weight else "manuscript" if size else "default"


def _duration(text):
    # Timing per slide and field-treatment durations are not total speaking time.
    spans = []
    expression = re.compile(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*[- ]?\s*(分钟|分(?![析组为配])|minutes?\b|mins?\b|秒钟?|seconds?\b|secs?\b|s\b)"
        r"(?:\s*(?:and\s*)?(\d+)\s*(?:秒钟?|seconds?\b|secs?\b|s\b))?", re.I)
    for match in expression.finditer(text):
        before = re.split(r"[,，。;；\n]", text[:match.start()])[-1][-48:]
        after = text[match.end():match.end()+28]
        if (re.search(r"每(?:一)?[页张]|单页|per slide|each slide", before, re.I) or
                re.match(r"\s*(?:/页|每页|per slide|each slide|a slide)", after, re.I)):
            continue
        explicit = bool(re.search(r"时长|总时间|总计|限时|讲解|汇报|报告|演讲|duration|total|speaking time|talk", before, re.I)
                        or re.match(r"\s*(?:talk|presentation|briefing|汇报|报告)", after, re.I))
        minutes = match[2].lower().startswith(("分", "m"))
        seconds = round(float(match[1]) * (60 if minutes else 1)) + int(match[3] or 0)
        spans.append((explicit, seconds))
    if spans:
        return max(spans, key=lambda item: item[0])[1]


def constraints(case, task, evidence, path_check, required=()):
    """Collect separately enforceable bounds. A maximum is never an equality."""
    result, conflicts = {}, []
    fields = [case] + [case[k] for k in ("brief", "constraints", "presentation", "requirements", "task", "deck")
                       if isinstance(case.get(k), dict)]
    rules = case.get("output_contract", {})
    outputs = ([rules] if isinstance(rules, dict) else []) + fields
    original = task
    task = unicodedata.normalize("NFKC", task)
    for key, aliases in {
        "exact_slides": ("slide_count", "exact_slides", "page_count", "exact_pages", "num_slides"),
        "min_slides": ("min_slides", "min_pages", "minimum_slides"),
        "max_slides": ("max_slides", "max_pages", "maximum_slides"),
        "duration_seconds": ("duration_seconds", "talk_seconds", "time_seconds", "duration_minutes",
                             "talk_minutes", "time_minutes", "duration")
    }.items():
        for obj in fields:
            for name in aliases:
                if name not in obj or obj[name] is None:
                    continue
                raw = obj[name]
                try:
                    if key == "duration_seconds":
                        value = _duration(str(raw)) or round(float(raw) * (60 if name.endswith("_minutes") else 1))
                    else:
                        value = int(str(raw).strip())
                    if value <= 0:
                        raise ValueError()
                except (ValueError, TypeError, OverflowError):
                    conflicts.append(f"case.json: invalid {name} = {raw!r}")
                    continue
                _constraint(result, conflicts, key, value)

    unit = r"\s*(?:页(?:幻灯片)?|张(?:幻灯片)?|slides?\b|pages?\b)"
    patterns = (
        ("range", r"(?:between\s+)?(?<!\d)(\d+)\s*(?:-|~|–|—|至|到|\bto\b|\band\b)\s*(\d+)" + unit),
        ("max_slides", r"(?:不(?:得)?超过|最多|至多|上限(?:为)?|控制在|≤|<=|at most|up to|no more than|"
                       r"not (?:more than|exceed(?:ing)?)|maximum(?: of)?|max\.?|limit(?:ed)? to)\s*[:=]?\s*(\d+)" + unit),
        ("max_slides", r"(?<!\d)(\d+)" + unit + r"\s*(?:之?以内|内\b|以下|max(?:imum)?\b|or (?:fewer|less))"),
        ("min_slides", r"(?:不少于|不得少于|至少|最低|下限(?:为)?|≥|>=|at least|no fewer than|minimum(?: of)?|min\.?)"
                       r"\s*[:=]?\s*(\d+)" + unit),
        ("min_slides", r"(?<!\d)(\d+)" + unit + r"\s*(?:以上|or more)"),
        ("exact_slides", r"(?:共(?:计)?|恰好|正好|总共|总计|合计|固定(?:为)?|必须为|严格为|页数(?:为)?|exactly|"
                         r"a total of|slide count|total of|precisely)\s*[:=]?\s*(\d+)" + unit),
        ("exact_slides", r"\b(?:an?\s+)?(\d+)[- ]slide\s+(?:talk|presentation|briefing|deck)\b"),
        ("exact_slides", r"(?:制作|生成|准备|需|做|produce|prepare|create|make)\s*(?:一份|一个)?\s*(\d+)" + unit)
    )
    # Remove matched spans so that '制作 8 页以内' cannot also become '制作 8 页'.
    remaining = task
    for kind, pattern in patterns:
        def record(match):
            if kind == "range":
                _constraint(result, conflicts, "min_slides", int(match[1]))
                _constraint(result, conflicts, "max_slides", int(match[2]))
            else:
                _constraint(result, conflicts, kind, int(match[1]))
            return " " * len(match[0])
        remaining = re.sub(pattern, record, remaining, flags=re.I)
    seconds = _duration(task)
    if seconds is not None:
        _constraint(result, conflicts, "duration_seconds", seconds)
    low, high = max(2, result.get("min_slides", 2)), min(150, result.get("max_slides", 150))
    exact = result.get("exact_slides")
    if low > high or (exact is not None and not low <= exact <= high):
        conflicts.append(f"Slide count incompatible with supported range {low}–{high} (exact {exact})")
    if "duration_seconds" in result and not 5 * (exact or low) <= result["duration_seconds"] <= min(36000, 900 * (exact or high)):
        conflicts.append("Speaking time incompatible with slide count and 5–900 seconds per slide")

    audience = next((obj[k] for obj in fields for k in ("audience", "target_audience", "listeners", "audience_type")
                     if isinstance(obj.get(k), (str, list)) and obj[k]), None)
    if not audience:
        match = re.search(r"(?:目标听众|听众|受众|汇报对象|(?:target )?audience)\s*(?:为|是|[:=])\s*([^，,。.;；\n]+)", task, re.I)
        if not match:
            match = re.search(r"(评审专家|专家评审|田间农艺师|农艺师|课题组答辩|课题组|跨学科(?:听众|受众|专家|评委)?|答辩委员会|"
                              r"种植户|农户|育种团队|(?:interdisciplinary|multidisciplinary|cross-disciplinary) (?:audience|panel)|"
                              r"(?:field )?agronomists?|crop scientists?|(?:expert )?reviewers?|(?:thesis )?defen[cs]e (?:committee|panel)|"
                              r"(?:rice )?breeding team|farmers?)", task, re.I)
        if match:
            audience = match[1].strip()
    if audience:
        result["audience"] = audience
    result["language"], result["language_source"] = _language(case, task, evidence)

    required_decks = sorted(name for name in required if name.lower().endswith(".pptx"))
    if len(required_decks) == 1:
        result["output_pptx"] = path_check(required_decks[0])
    for key, aliases in {
        "output_pptx": ("output_pptx", "deck_name", "pptx_name", "pptx_filename", "output_filename", "deck_path"),
        "preview_pdf": ("preview_pdf", "pdf_preview", "output_pdf", "preview_pdf_path", "pdf_path"),
        "preview_dir": ("preview_dir", "preview_directory", "preview_folder", "png_dir", "preview_path")
    }.items():
        values = [obj[k] for obj in outputs for k in aliases if isinstance(obj.get(k), str) and obj[k].strip()]
        explicit = _task_path(original, key)
        if explicit:
            values.append(explicit)
        for value in values:
            value = value.strip().rstrip("/") if key == "preview_dir" else value.strip()
            target = "preview_pdf" if key == "preview_dir" and value.lower().endswith(".pdf") else key
            if target == "output_pptx" and not value.lower().endswith(".pptx"):
                conflicts.append(f"Expected a PPTX output path, got {value!r}")
                continue
            try:
                value = path_check(value)
            except ValueError as exc:
                conflicts.append(str(exc))
                continue
            _constraint(result, conflicts, target, value)
    if conflicts:
        result["conflicts"] = list(dict.fromkeys(conflicts))
    return result


def _constraint(result, conflicts, key, value):
    if key == "max_slides":
        result[key] = min(value, result.get(key, value))
    elif key == "min_slides":
        result[key] = max(value, result.get(key, value))
    elif key in result and result[key] != value:
        conflicts.append(f"Conflicting {key}: {result[key]!r} and {value!r}")
    else:
        result[key] = value


def _task_path(text, key):
    """Only output directives may name a destination. A template or input PDF is not a deliverable."""
    prefixes = {
        "output_pptx": r"output_pptx|deck_name|(?:pptx?|演示文稿|幻灯片)?(?:文件名|命名|输出|保存|导出|交付)|"
                       r"(?:save|export|deliver|name|write)(?: (?:the )?(?:deck|presentation|pptx?|file))?|"
                       r"(?:pptx?|output)(?: file(?:name)?| name)?",
        "preview_pdf": r"preview_pdf|pdf_preview|output_pdf|(?:PDF\s*)?预览(?:文件|PDF|路径)?|导出PDF|"
                       r"pdf(?: preview| output| file)?|preview(?: pdf| file)?",
        "preview_dir": r"preview_dir|png_dir|(?:逐页\s*)?(?:PNG\s*)?预览(?:图|文件)?(?:目录|文件夹|路径)?|"
                       r"preview(?:s)?(?: folder| directory| dir| path)?|png(?: folder| directory| dir)"
    }
    suffix = {"output_pptx": r"\.pptx", "preview_pdf": r"\.pdf", "preview_dir": ""}[key]
    separator = (r"(?:\s*(?:文件名|文件|文件夹|目录|为|是|至|到|在|放入|存放|放在|放到|输出|保存|导出|写入|命名|请|路径|"
                 r"as\b|in(?:to)?\b|to\b|under\b|named\b|(?:is|go)\b|[:：=]))+")
    # Capture spaces in quoted names while keeping punctuation outside the path.
    pattern = (r"(?:" + prefixes[key] + r")\x60?(?:" + separator + r"|\s+)\s*(?:[\x60\"'“]([^\x60\"'”\r\n]+?"
               + suffix + r")[\x60\"'”]|([^\s\x60\"'，。；,;：:]+?" + suffix + r")(?=$|[\s，。；,;!）)]|\.(?![\w.])))")
    for match in re.finditer(pattern, text, re.I):
        value = match[1] or match[2]
        if key == "preview_dir":
            lead = match[0][:match.start(1 if match[1] else 2) - match.start()]
            if (value.lower().endswith((".pptx", ".pdf", ".png")) or
                    not re.search(r"dir|folder|path|\b(?:in|to|under)\b|目录|文件夹|路径|放|保存|输出|[:：=]|[\x60\"'“]", lead, re.I)):
                continue
        return value


def json_rows(text):
    """Return one independent observation per JSON object. Keep decimals and signed zeros lexical."""
    def unique(items):
        row = {}
        for key, value in items:
            if key in row:
                raise ValueError(f"Duplicate JSON field {key!r}")
            row[key] = value
        return row

    data = json.loads(text, object_pairs_hook=unique, parse_float=str, parse_int=str,
                      parse_constant=lambda bad: int(bad))
    if not isinstance(data, (list, dict)):
        raise ValueError("Trial JSON needs an object or an array")

    def records(value, locator):
        if isinstance(value, dict):
            cells = {k: (str(v).lower() if isinstance(v, bool) else str(v))
                     for k, v in value.items() if not isinstance(v, (dict, list)) and v is not None}
            if cells:
                yield locator, " | ".join(f"{k} = {v}" for k, v in cells.items()), cells
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    step = "." + key if key.isidentifier() else "[" + json.dumps(key, ensure_ascii=False) + "]"
                    yield from records(child, locator + step)
        elif isinstance(value, list):
            for n, child in enumerate(value):
                yield from records(child, f"{locator}[{n}]")
        elif isinstance(value, str) and value.strip():
            yield locator, value, None

    yield from records(data, "$")


def _unbrace(text, opening):
    depth = 0
    for i in range(opening, len(text)):
        if i and text[i-1] == "\\":
            continue
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if not depth:
                return text[opening+1:i], i + 1
    raise ValueError("Unclosed LaTeX group")


def _tex_plain(value):
    value = re.sub(r"\\(?:label|index)\s*\{[^{}]*\}", "", value)
    value = re.sub(r"\\(?:text|textbf|textit|textrm|emph|mathrm|mathbf|operatorname|mbox)\b", "", value)
    value = re.sub(r"\\(?:,|;|quad\b|qquad\b| )|~", " ", value)
    value = re.sub(r"\\([%_&#$])", r"\1", value)
    return re.sub(r"\s+", " ", re.sub(r"[{}$]", "", value)).strip()


def tex_rows(text):
    """Read balanced titles/captions and ordinary tabular rows, without expanding TeX."""
    text = "\n".join(re.sub(r"(?<!\\)%.*", "", line) for line in text.splitlines())
    command = re.compile(r"\\(?:title|(?:sub){0,2}section|chapter|paragraph|caption)\*?\s*(?:\[[^\]]*\])?\s*\{")
    # Replace commands with separate records, leaving every physical newline in place.
    position, chunks = 0, []
    for match in command.finditer(text):
        if match.start() < position:
            continue
        chunks.append((False, position, text[position:match.start()]))
        content, position = _unbrace(text, match.end() - 1)
        chunks.append((True, match.start(), content))
    chunks.append((False, position, text[position:]))
    table, columns = False, None
    line_number, previous = 1, 0
    for heading, offset, content in chunks:
        line_number += text.count("\n", previous, offset)
        previous = offset
        if heading:
            if _tex_plain(content):
                yield f"line {line_number}", _tex_plain(content), None
            continue
        paragraph, start = [], None
        for n, raw in enumerate(content.splitlines() + [""], line_number):
            begin = re.search(r"\\begin\{(?:tabular\*?|tabularx|longtable)\}", raw)
            end = re.search(r"\\end\{(?:tabular\*?|tabularx|longtable)\}", raw)
            line = raw.strip()
            if begin or end or table or not line or re.match(r"\\(?:begin|end)\{", line):
                if paragraph:
                    yield f"line {start}", " ".join(paragraph), None
                    paragraph = []
                if begin:
                    table, columns = True, None
                    line = re.sub(r"^\\begin\{[^{}]+\}(?:\s*\{[^{}]*\}){0,2}", "", line)
                if table:
                    line = re.sub(r"\\(?:toprule|midrule|bottomrule|hline)\b|\\end\{[^{}]+\}", "", line)
                    for row in re.split(r"\\\\(?:\[[^\]]*\])?", line):
                        if not re.search(r"(?<!\\)&", row):
                            continue
                        values = [_tex_plain(cell) for cell in re.split(r"(?<!\\)&", row)]
                        if columns is None:
                            if not all(values) or len(set(values)) != len(values):
                                raise ValueError(f"Invalid TeX table header on line {n}")
                            columns = values
                        else:
                            if len(values) != len(columns):
                                raise ValueError(f"Inconsistent TeX table on line {n}")
                            cells = dict(zip(columns, values))
                            yield f"line {n}", " | ".join(f"{k} = {v}" for k, v in cells.items()), cells
                    if end:
                        table = False
                    continue
                line = re.sub(r"\\(?:begin|end)\{[^{}]+\}(?:\[[^\]]*\])?", "", line)
            if re.match(r"\\(?:documentclass|usepackage|author|date|bibliography|maketitle|includegraphics|"
                        r"input|include|centering|newcommand|renewcommand|def|write|itemsep)\b", line):
                continue
            passage = _tex_plain(line)
            if passage:
                if not paragraph:
                    start = n
                paragraph.append(passage)


_PANEL = re.compile(r"(?:[(（]([A-Za-z])[)）]|(?<![A-Za-z])([A-Z])[.．](?=\s|[\u3400-\u9fff])|(左图|右图))")


def panels(caption):
    """Panel descriptions are caption spans, never invented pixel coordinates."""
    marks = list(_PANEL.finditer(caption))
    result = {}
    for i, mark in enumerate(marks):
        key = next(x for x in mark.groups() if x).lower()
        stop = marks[i+1].start() if i + 1 < len(marks) else len(caption)
        description = caption[mark.end():stop].strip(" \t:：,，;；.。")
        if description:
            result[key] = description
    return result


def physical_columns(blocks, page_width):
    """Cluster text starts across a large gutter. Full-width text separates vertical sections."""
    if len(blocks) < 2:
        return blocks
    narrow = [(r, text) for r, text in blocks if r.width < page_width * .62]
    anchors = []
    for rect, _ in sorted(narrow, key=lambda item: item[0].x0):
        if not anchors or rect.x0 - anchors[-1] >= page_width * .19:
            anchors.append(rect.x0)
    if len(anchors) < 2:
        return sorted(blocks, key=lambda item: (item[0].y0, item[0].x0))

    def column(x):
        return min(range(len(anchors)), key=lambda i: abs(anchors[i] - x))

    ordered, section = [], []
    for rect, text in sorted(blocks, key=lambda item: (item[0].y0, item[0].x0)):
        idx = column(rect.x0)
        if rect.width >= page_width * .62 or (idx + 1 < len(anchors) and rect.x1 > anchors[idx+1] + 3):
            ordered.extend(sorted(section, key=lambda item: (column(item[0].x0), item[0].y0, item[0].x0)))
            section = []
            ordered.append((rect, text))
        else:
            section.append((rect, text))
    ordered.extend(sorted(section, key=lambda item: (column(item[0].x0), item[0].y0, item[0].x0)))
    return ordered


# These speaking cues are instructions, not new experimental findings. A page's
# bullet is always a complete source sentence or a complete, identified trial row.
_ROLES = {
    "question": (r"aim|asked|question|objective|hypothes|whether|evaluate|effect of|研究目的|探究|考察|问题|是否|影响",
                 ("研究问题取决于比较对象", "说明作物、生育期和研究者要区分的处理。", "先找到原文中提出的问题。"),
                 ("The comparison defines the research question", "Identify the crop, growth stage and contrast of interest.",
                  "Locate the study objective in the cited passage.")),
    "design": (r"design|treatment|random|replicat|plot|method|sown|irrigat|sample|设计|试验|处理|随机|重复|小区|取样|播种|灌溉",
               ("试验设计决定处理如何比较", "区分试验单位与重复测量，交代处理的实施条件。", "沿处理名称核对取样时期和地点。"),
               ("The design defines which plots can be compared", "Distinguish experimental units from repeated observations.",
                "Locate the treatment labels, sampling stage and site.")),
    "measurement": (r"measur|assay|standard|harvest|sampling|scor|测定|观测|收获|取样|指标",
                    ("测定方法界定指标的含义", "解释取样对象如何影响对结果的解读。", "对照原文核查测定单位与记录方式。"),
                    ("The measurement method defines the outcome", "Explain how the sampled material shapes interpretation.",
                     "Check the reported unit and measurement protocol.")),
    "result": (r"\d+\.?\d*\s*(?:%|t/ha|kg|g|cm|spad)|yield|increas|decreas|fell|reduc|result|observ|产量|提高|降低|变化|结果|达到|测得",
               ("核心结果须结合原始观测解读", "指出处理对应的实测值，保留符号和原始精度。", "先读指标及单位，再核对处理名称。"),
               ("The field observations anchor the main result", "Explain the signed observations at their reported precision.",
                "Read the outcome and unit before identifying each treatment.")),
    "comparison": (r"control|compar|versus|relative|than|difference|contr[a-z]+|对照|相较|相比|比较|差异|高于|低于",
                   ("处理差异须对照相同的测定口径", "交代比较基准，区分单次观测与汇总统计。", "核查对照与处理的单位是否一致。"),
                   ("Comparisons require a common measurement basis", "Identify the reference treatment and aggregation method.",
                    "Read the original units on both sides of the comparison.")),
    "scope": (r"limit|only|caution|untested|not (?:test|evaluat)|further|remain|scope|season|局限|仅|尚未|未验证|适用|限制|外推|跨季|有待",
              ("结论适用范围受试验条件限制", "区分已有观测与仍需验证的问题，说明哪些情形不能外推。", "从证据中找出地点、季节与处理范围。"),
              ("Trial conditions limit the scope of inference", "Separate observations from questions that still require testing.",
               "Trace limits on site, season and treatment to the cited passage."))
}


def _allocate(seconds, roles):
    # Integer, bounded largest-remainder allocation. Reserve more time for reading outcomes.
    weights = [dict(cover=2, scope=4, result=6, comparison=5).get(role, 4) for role in roles]
    allocated = [5] * len(roles)
    remaining = seconds - sum(allocated)
    while remaining:
        order = [i for i, value in enumerate(allocated) if value < 900]
        total = sum(weights[i] for i in order)
        portions = {i: divmod(remaining * weights[i], total) for i in order}
        for i, (share, _) in portions.items():
            delta = min(900 - allocated[i], share)
            allocated[i] += delta
            remaining -= delta
        for i in sorted(order, key=lambda i: -portions[i][1]):
            if remaining and allocated[i] < 900:
                allocated[i] += 1
                remaining -= 1
    return allocated


def narrative(brief, plan, candidates, table_rows, intro):
    """Find the best unused citation for each section. Never invent a missing comparison or baseline."""
    exact = brief.get("exact_slides")
    low, high = brief.get("min_slides", 2), brief.get("max_slides", 150)
    if "conflicts" in brief or not any(k in brief for k in ("exact_slides", "min_slides", "max_slides")):
        return []
    pool = list(dict.fromkeys(candidates[1:] + table_rows))
    count = exact or min(high, max(low, min(5, len(pool) + 1)))
    if not 4 <= count <= 150 or len(pool) < 3 or count > len(pool) + 3:
        return []
    if "duration_seconds" not in brief:
        plan["duration"] = max(plan["duration"], count * 25)
    if not 5 * count <= plan["duration"] <= 900 * count:
        return []
    roles = ["cover", "design", "result", "scope"]
    if count >= 5:
        roles.insert(-1, "comparison")
    if count >= 6:
        roles.insert(1, "question")
    if count >= 7:
        roles.insert(3, "measurement")
    roles[-1:-1] = ["result"] * (count - len(roles))
    slots = _allocate(plan["duration"], roles)
    zh = plan["language"] == "zh"
    labels = ("explain", "guide", "transition")
    pages = [{"kind": "cover", "title": candidates[0][1], "seconds": slots[0], "story_role": "cover",
              "sources": [candidates[0][0]], "bullets": [intro[0]], "notes": dict(zip(labels, intro[1:]))}]
    # Reserve evidence of scope first, before general result words can consume it.
    selected, used = {}, set()
    for idx in sorted(range(1, count), key=lambda i: ("scope", "design", "question", "measurement",
                                                       "comparison", "result").index(roles[i])):
        pattern = _ROLES[roles[idx]][0]
        choice = max(pool, key=lambda item: (item not in used, bool(re.search(pattern, item[1], re.I)),
                                             bool(re.search(r"\d", item[1])) if roles[idx] == "result" else False))
        selected[idx] = choice
        used.add(choice)
    for i, role in enumerate(roles[1:], 1):
        key, quote = selected[i]
        headline, explain, guide = _ROLES[role][1 if zh else 2]
        if role == "result" and roles.count(role) > 1:
            # Distinguish parallel result pages by their actual observations whenever they fit.
            if not re.search(r"[?？;；|]", quote) and (5 <= len(quote) <= 44 if zh else 3 <= len(quote.split()) <= 17):
                headline, quote = quote, headline
        if i == count - 1:
            transition = "回顾本次试验能回答的问题。" if zh else "Close with the question this trial can answer."
        else:
            transition = _ROLES[roles[i + 1]][1 if zh else 2][2]
        pages.append({"kind": "claim", "title": headline, "story_role": role, "seconds": slots[i],
                      "sources": [key], "bullets": [quote], "notes": dict(zip(labels, (explain, guide, transition)))})
    return pages

