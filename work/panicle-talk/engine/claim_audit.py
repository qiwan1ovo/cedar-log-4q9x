"""Tie each slide to one contiguous physical-page excerpt before drawing it."""
import ast
import csv
import re
from collections import Counter, defaultdict
from decimal import Decimal, DecimalException

if __package__:
    from .source_reader import normalize
else:
    from source_reader import normalize


def notes_text(notes):
    if isinstance(notes, dict):
        notes = "\n".join(notes[k].strip() for k in ("explain", "guide", "caveat", "transition")
                          if isinstance(notes.get(k), str) and notes[k].strip())
    return notes.strip() if isinstance(notes, str) else ""


def is_schematic(s):
    return (s.get("kind") == "schematic" or s.get("role") == "schematic"
            or any(x.get("is_schematic") for x in (s, s.get("chart", {}), s.get("figure", {})))
            or bool(re.search(r"(?i)\bschematic\b|示意图", " ".join([
                *(s.get(k, "") for k in ("quote", "title", "summary", "locator")), *s.get("bullets", [])]))))


# Preserve signs, case, printed precision, superscripts and scientific notation.
NUM = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
BASE = (r"(?:[YZEPTGMkhdcmμµunpfazy]?(?:mol|kat|Pa|Hz|Wb|cd|Gy|Sv|Bq|Da|"
        r"eV|bar|cal|rad|lm|lx|ohm|Ah|Wh|[mgtsLlhKNAJVWCSFHTΩ])|min|mins|hrs?|"
        r"seconds?|minutes?|hours?|days?|weeks?|ha|rpm|ppm|ppb|bp|kDa|dB|mmHg|bps|px|percent|"
        r"°[CF]?|℃|℉|‰|%|％|percentage points?|pp|分钟|小时|秒|毫升|千克|公斤|厘米|毫米|千米|米|克|吨|个百分点)")
EXP = r"(?:\^?[−-]?\d+|[⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹]+)"
UNIT = rf"{BASE}{EXP}?(?:(?:\s*[/·⋅*]\s*{BASE}{EXP}?)|(?:\s+{BASE}{EXP}))*"
MEASURE = re.compile(rf"(?<![A-Za-z0-9_.+−-])({NUM})(?:\s*({UNIT})(?![A-Za-z]))?")
LABEL = re.compile(r"(?i)(?:\b(?:fig(?:ure)?|tab(?:le)?|step|slide|page|p|panel|eq)\.?|图|表|第)\s*$")


def unit(u):
    return re.sub(r"\s+", "", str(u)).replace("−", "-").replace("％", "%")


def number(v):
    raw = str(v).strip().replace("−", "-")
    if not re.fullmatch(NUM, raw):
        raise ValueError(f"invalid number {v}")
    return Decimal(raw)


def amounts(text):
    for m in MEASURE.finditer(text):
        if not LABEL.search(text[:m.start()]):
            yield m[1].replace("−", "-"), unit(m[2] or ""), m.start(), m.end()


def header_unit(text):
    m = re.search(rf"(?:^|[(（\[/ ])({UNIT})(?:[)）\]]|$)", str(text))
    return unit(m[1]) if m and (m[1] != "A" or "(" in text or "[" in text) else ""


def row_pairs(headers, row, default=""):
    """Recover explicit units from headings or a dedicated unit column."""
    u = next((str(v) for h, v in zip(headers, row)
              if h.strip().lower() in {"unit", "units", "单位"}), default)
    for h, v in zip(headers, row):
        if re.fullmatch(NUM, str(v).strip()):
            yield v, header_unit(h) or unit(u)


def excerpt(page, quote):
    q, text = normalize(quote), normalize(page["text"])
    # An excerpt cannot remove a leading minus or cut off decimal places.
    left = r"(?<![\d.+−-])" if q[:1].isdigit() else ""
    right = r"(?!\d|\.\d|[eE][+−-]?\d)" if q[-1:].isdigit() else ""
    if not q or not re.search(left + re.escape(q) + right, text):
        raise ValueError("quote not found on the specified physical page")
    if page["source"].lower().endswith((".csv", ".tsv")):
        delim = "\t" if page["source"].lower().endswith(".tsv") else ","
        rows = list(csv.reader(quote.strip().splitlines(), delimiter=delim))
        if rows and page.get("rows"):
            header = page["rows"][0]
            if rows[0] == header:
                rows = rows[1:]
            else:
                header = [h if h.lower() in {"unit", "units", "单位"} else "" for h in header]
            for row in rows:
                if row:
                    for v, u in row_pairs(header, row):
                        quote += f"\n{row[0]}: {v} {u}"
    return quote.replace("\u00ad", "")


def grounded(v, u, available, original=""):
    n, u = number(v), unit(u)
    raw = str(v).strip().replace("−", "-")
    for token, suffix in available:
        if (not u or suffix == u) and (raw == token if isinstance(v, str) else n == number(token)):
            return
    # An explicit, unfamiliar unit is admissible only as a complete, adjacent source token.
    if u and original and not re.fullmatch(UNIT, u):
        for token, _, start, _ in amounts(original):
            tail = original[start + len(token):].lstrip()
            pattern = r"\s*".join(map(re.escape, u)) + r"(?![a-zA-Z0-9/·⁰¹²³⁴⁵⁶⁷⁸⁹])"
            if (raw == token if isinstance(v, str) else n == number(token)) and re.match(pattern, tail):
                return
    raise ValueError(f"unsupported value or unit: {v} {u}")


BREAK = re.compile(r"(?i)[;；，。！？!?\n]|(?<!\d)[,.]|[,.](?!\d)|\b(?:but|whereas|while|yet|however|although)\b|但是|然而|但|而")
STOP = set(("a an the this these those that we in of for on to and from with was were is are has had have "
            "at by its their it or between showed yielded measured achieved reached reported group groups "
            "as over above beyond below than more up across not no single only one result results study "
            "later earlier then again initially finally after before also subsequently next now previously "
            "mean average significantly significant difference validated verified completed tested evaluated "
            "untested increased improved observed confirmed").split())


def terms(text):
    """Shared content words or CJK bigrams. Generic assertion words carry no topic."""
    words = {w.lower() for w in re.findall(r"[a-zA-Z]+", text)
             if w == "A" or w.lower() not in STOP}
    text = re.sub(r"尚未|未曾|已完成|已验证|验证|测试|显著|差异|平均|提高|提升|增加|本方法|实验|结果|表明|超过|达到|只有|单个|单|均值", " ", text)
    for word in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(word[i:i+2] for i in range(len(word)-1))
    return words


SCOPES = [
    (r"\b(?:not (?:yet )?(?:tested|evaluated|validated|verified)|untested)\b|尚?未(?:经|被|完成|进行)?(?:测试|验证|评估)",
     r"\b(?:validated|verified|completed|confirmed)\b|(?:已|通过|完成)(?:完成|了)?(?:验证|测试|评估)|已证实"),
    (r"\b(?:not (?:statistically )?significant|no (?:statistically )?significant difference)\b|无显著差异|不显著|未达显著",
     r"\bsignificant(?:ly)?\b|显著"),
    (r"\bsingle[- ](?:device|sample|plot|observation|specimen|patient)\b|单(?:样本|器件|小区|个样本|个器件)",
     r"\b(?:mean|average)\b|平均|均值"),
]


def check_scope(quote, texts):
    for clause in BREAK.split(quote):
        for neg, pos in SCOPES:
            if not re.search(neg, clause, re.I):
                continue
            topic = terms(MEASURE.sub(" ", clause)) - {"a"}
            for text in texts:
                for claim in BREAK.split(text):
                    if (re.search(pos, claim, re.I) and not re.search(neg, claim, re.I)
                            and not re.search(r"(?i)\b(?:not|never|no)\b|未|并非|没有|不能", claim)
                            and topic & terms(MEASURE.sub(" ", claim))):
                        raise ValueError(f"reversed limitation: {clause.strip()}")


def bindings(text):
    """Do not infer assignments for a coordinated list of subjects."""
    for part in BREAK.split(text):
        start = 0
        for raw, u, begin, end in amounts(part):
            if not u and (re.fullmatch(r"(?:1[6-9]|20|21)\d\d", raw)
                          or re.match(r"\s*(?:个|项|方面|页|篇|条|处|位|年|张|步|组|阶段|parts?\b|steps?\b)", part[end:])):
                start = end
                continue
            left = part[start:begin].strip()
            left = re.sub(r"(?i)^\s*(?:and\b|与|及|和)\s*", "", left)
            if not re.search(r"(?i)\b(?:and|or|vs|versus|compared)\b|和|与|及|、", left):
                yield terms(left), number(raw), u
            start = end


def subjects(quote):
    owners = defaultdict(set)
    for labels, v, u in bindings(quote):
        for label in labels:
            owners[label, u].add(v)
    unique = {k: next(iter(v)) for k, v in owners.items() if len(v) == 1}

    def check(labels, value, suffix):
        matches = {v for (name, u), v in unique.items()
                   if name in labels and (not suffix or suffix == u)}
        if len(matches) == 1 and value not in matches:
            own = next(iter(matches))
            for (name, u), v in unique.items():
                if (v == value and name not in labels and (not suffix or u == suffix)
                        and any(unique.get((w, u)) == own for w in labels)):
                    raise ValueError(f"subject/value swap: {value} vs {own}")
    return check


def arithmetic(formula, operands):
    """Evaluate a deliberately small arithmetic grammar with unit propagation."""
    if len(formula) > 300:
        raise ValueError("formula too long")
    tree = ast.parse(formula, mode="eval")
    used = set()

    def walk(node):
        if isinstance(node, ast.Name) and node.id in operands:
            used.add(node.id)
            o = operands[node.id]
            return number(o["value"]), Counter([unit(o["unit"])])
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value in (1, 100):
            return Decimal(node.value), Counter()
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            x, u = walk(node.operand)
            return (-x if isinstance(node.op, ast.USub) else x), u
        if isinstance(node, ast.BinOp):
            a, u = walk(node.left)
            b, v = walk(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                if u != v:
                    raise ValueError("addition/subtraction requires matching units")
                return (a+b if isinstance(node.op, ast.Add) else a-b), u
            if isinstance(node.op, ast.Mult):
                u.update(v)
                return a*b, u
            if isinstance(node.op, ast.Div):
                u.subtract(v)
                return a/b, u
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            args = node.args
            if node.func.id == "abs" and len(args) == 1:
                a, u = walk(args[0])
                return abs(a), u
            if node.func.id == "round" and len(args) in (1, 2):
                digits = args[1].value if len(args) == 2 and isinstance(args[1], ast.Constant) else 0
                if type(digits) is int and 0 <= digits <= 12 and (len(args) == 1 or isinstance(args[1], ast.Constant)):
                    a, u = walk(args[0])
                    return round(a, digits), u
        raise ValueError("unsafe or unsupported arithmetic")

    result = walk(tree.body)
    if used != set(operands):
        raise ValueError("unused or missing operands")
    return result


def derive(c, source, slide, lookup, texts):
    ops = c["operands"]
    if isinstance(ops, list):
        ops = {o["name"]: o for o in ops}
        if len(ops) != len(c["operands"]):
            raise ValueError("duplicate operand")
    if not ops or not c.get("name") or not c.get("unit"):
        raise ValueError("missing calculation name, unit or operands")
    evidence, stats = {}, set()
    for name, o in ops.items():
        if (not str(o.get("unit") or "").strip() or o.get("source", source) != source
                or ("page" in o) != ("quote" in o)):
            raise ValueError("operand needs unit and a same-paper page/quote pair")
        page, quote = o.get("page", slide["page"]), o.get("quote", slide["quote"])
        original = lookup(source, page, quote)
        grounded(o["value"], o["unit"], [(v, u) for v, u, *_ in amounts(original)], original)
        stats.add(o.get("statistic", o.get("aggregation")))
        marked = set()
        for part in BREAK.split(original):
            if any(number(v) == number(o["value"]) and u == unit(o["unit"])
                   for v, u, *_ in amounts(part)):
                for tag, pattern in zip(("single", "mean"), SCOPES[-1]):
                    if re.search(pattern, part, re.I):
                        marked.add(tag)
        if len(marked) == 1:
            stats.update(marked)
        evidence[name] = dict(o, source=source, page=page, quote=quote)
    if {"single", "mean"} <= stats:
        raise ValueError("incompatible single/mean samples")
    result, u = arithmetic(c["formula"], ops)
    stated, dest = number(c["value"]), unit(c["unit"])
    dimensions = {k: e for k, e in u.items() if e}
    simple = next(iter(dimensions)) if list(dimensions.values()) == [1] else None
    if simple and simple != dest and not (simple == "%" and dest in {"pp", "percentagepoints", "个百分点"}):
        raise ValueError("incorrect result unit")
    if abs(result - stated) > Decimal("0.5").scaleb(min(0, stated.as_tuple().exponent)):
        raise ValueError(f"recomputed {result}, declared {stated}")
    if len(ops) == 2 and re.search(r"(?i)\b(?:doubled|twice)\b|翻倍", " ".join(texts)):
        a, b = sorted(number(o["value"]) for o in ops.values())
        if a > 0 and b/a < Decimal("1.95"):
            raise ValueError("ratio below 1.95 cannot support doubling")
    return dict(c, recomputed=str(result), operands=evidence, verified=True)


def visible(s):
    lines = [s["title"], s.get("summary", ""), *s.get("bullets", []), *s.get("steps", [])]
    for col in s.get("columns", []):
        lines.extend([col["title"], *col["bullets"]])
    for k in s.get("kpis", []):
        lines.append(k["label"])
    return [line for line in lines if line]


def check_notes(notes, lines):
    plain = lambda text: re.sub(r"[\s.,，。;；:：!?！？]+", "", text).casefold()
    if not plain(notes_text(notes)) or plain(notes_text(notes)) in {
            plain(x) for x in [*lines, "".join(lines)]}:
        raise ValueError("missing or verbatim speaker notes")


def facts(s, source, original, lookup):
    lines = visible(s)
    displayed = lines[:]
    if s["kind"] == "findings" and not any(s.get(k) for k in ("bullets", "columns", "kpis")):
        displayed.append(s["quote"])
    check_notes(s.get("notes"), displayed)
    texts = [*lines, notes_text(s["notes"])]
    if re.fullmatch(r"(?i)(?:results?|background|methods?|discussion|conclusions?|introduction|"
                    r"overview|研究背景|方法|研究方法|结果|研究结果|结论|讨论|背景|引言|总结)[：:。.!！?？ ]*", s["title"].strip()):
        raise ValueError("empty section label instead of action title")
    prior = s.get("attribution", [])
    if isinstance(prior, str):
        prior = [prior]
    if s.get("role") == "prior" or prior:
        key = lambda x: re.sub(r"[\W_]+", " ", x.casefold()).strip()
        def credited(name):
            label = key(name)
            return (any(c.isalpha() for c in label)
                    and re.search(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])", key(s["quote"])))
        if not prior or not all(credited(a) for a in prior):
            raise ValueError("unmatched prior attribution")
    if s["kind"] == "chart" and is_schematic(s):
        raise ValueError("schematic cannot be presented as measured data")
    check_scope(s["quote"], texts)
    calculations = [derive(c, source, s, lookup, texts) for c in s.get("calculations", [])]
    available = [(v, u) for v, u, *_ in amounts(original)]
    available.extend((str(c["value"]).replace("−", "-"), unit(c["unit"])) for c in calculations)
    match = subjects(original)

    def datum(label, value, u):
        grounded(value, u, available, original)
        match(terms(label), number(value), unit(u))

    for k in s.get("kpis", []):
        datum(k["label"], k["value"], k.get("unit") or header_unit(k["label"]))
    chart = s.get("chart", {})
    for series in chart.get("series", [chart] if "values" in chart else []):
        if len(series["values"]) != len(chart["categories"]):
            raise ValueError("unequal chart categories and values")
        for label, v in zip(chart["categories"], series["values"]):
            name = series.get("name", "")
            datum(f"{label} {name}", v, series.get("unit") or chart.get("unit") or header_unit(name))
    if "table" in s:
        t = s["table"]
        for row in t["rows"]:
            if len(row) != len(t["headers"]):
                raise ValueError("table row width mismatch")
            for v, u in row_pairs(t["headers"], row, t.get("unit", "")):
                datum(str(row[0]), v, u)
            for header, cell in zip(t["headers"], row):
                if not re.fullmatch(NUM, str(cell).strip()):
                    for v, u, *_ in amounts(str(cell)):
                        if u and header_unit(header) and header_unit(header) != u:
                            raise ValueError("cell and table header have different units")
                        if u or re.match(NUM, str(cell).strip()):
                            datum(str(row[0]), v, u or header_unit(header))
    for text in texts:
        for v, u, *_ in amounts(text):
            if u or v.startswith(("+", "-")):
                grounded(v, u, available)
        for binding in bindings(text):
            match(*binding)
    return calculations


def audit(plan, index, warnings):
    pages = {(p["source"], p["page"]): p for p in index["pages"]}

    def lookup(source, page, quote):
        if type(page) is not int or page < 1 or (source, page) not in pages:
            raise ValueError(f"unknown physical page: {source} p.{page}")
        return excerpt(pages[source, page], quote)

    cover = [plan["title"], plan.get("subtitle", "")]
    check_notes(plan.get("cover_notes"), cover)
    cid = "" if plan.get("case_id") is None else str(plan["case_id"]).strip()
    token = r"(?<![a-zA-Z0-9])(?<!\d\.)" + re.escape(cid) + r"(?![a-zA-Z0-9]|\.\d)"
    for line in cover:
        if re.search(r"(?i)\bcase_id\b", line) or (cid and re.search(token, line)):
            raise ValueError("case_id on cover")
    evidence = []
    for i, s in enumerate(plan["slides"], 2):
        try:
            source = s.get("source") or plan.get("paper") or index["paper"]
            original = lookup(source, s["page"], s["quote"])
            calculations = facts(s, source, original, lookup)
            evidence.append(dict(slide=i, source=source, page=s["page"], quote=s["quote"],
                                 locator=s.get("locator", ""), role=s.get("role", "result"),
                                 attribution=s.get("attribution", []), calculations=calculations))
        except (KeyError, TypeError, ValueError, DecimalException, SyntaxError) as e:
            raise ValueError(f"slide {i}: {e}") from e
    return evidence
