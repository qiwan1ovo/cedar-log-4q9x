"""Local evidence checks and decimal arithmetic for field observations."""
import ast
import re
from decimal import Decimal, DecimalException, localcontext
from typing import NamedTuple


class FactError(Exception):
    """A factual conflict that must stop publication."""


def check(ok, message):
    if not ok:
        raise FactError(message)


# A cited number is a complete signed token. Codes and printed precision remain literal.
TOKEN = re.compile(r"(?<![\d.])[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+−-]?\d+)?|"
                   r"(?<!\d)[+−-]?\.\d+(?:[eE][+−-]?\d+)?")
UNITS = re.compile(r"^\s*(%|‰|°[CF]|个百分点|百分点|倍|×|percentage points?(?![A-Za-z])|fold(?![A-Za-z])|minutes?(?![A-Za-z])|min(?![A-Za-z])|(?:[A-Za-zµμ]+(?:\s*/\s*[A-Za-zµμ]+)+(?:[²³])?|"
                   r"(?:p|n|µ|μ|m|k|M)?(?:mol|g|L|Pa|m|W|J|V|s)|cm|t|ha|h|d|K|SPAD|ppm|days?|hours?|hrs?|secs?|mins?|bushels?|tonnes?|acres?)"
                   r"(?:\s+[A-Za-zμµ]+[−-]\d+)*(?![A-Za-z/]))")
CODES = re.compile(r"(?:^|[\s_-])(?:id|code|year|cultivar|genotype|plot|arm|group|treatment|replicate|batch|"
                   r"block|treatment_id|accession|sample|date|index|n)(?:$|[\s_-])|品种|编码|编号|重复|小区", re.I)


def canonical(s):
    return re.sub(r"\s+", " ", str(s).strip()).replace("−", "-").replace("–", "-").replace("％", "%")


def numbers(text):
    normal = canonical(text)
    for match in TOKEN.finditer(normal):
        unit = UNITS.match(normal[match.end():])
        yield match[0], re.sub(r"\s*/\s*", "/", unit[1]) if unit else ""


def token_present(label, text):
    # Check boundaries so a cultivar called 01 cannot match 101.
    label = canonical(label)
    start = r"(?<![a-zA-Z0-9])" if re.match("[A-Za-z0-9]", label) else ""
    end = r"(?![a-zA-Z0-9])" if re.search("[A-Za-z0-9]$", label) else ""
    return bool(re.search(start + re.escape(label) + end, canonical(text), 0 if len(label) == 1 else re.I))


def quantities(record):
    cells = record.get("cells", {})
    scales = [canonical(v) for k, v in cells.items() if k.strip().casefold() in
              {"unit", "units", "单位", "量纲", "measurement_unit"}]
    for header, value in cells.items():
        if CODES.search(header):
            continue
        explicit = [canonical(s) for s in re.findall(r"[\[(]([^)\]]+)[)\]]", header)]
        if UNITS.fullmatch(header.strip()):
            explicit.append(canonical(header))
        for number, suffix in numbers(value):
            if suffix:
                yield header, number, suffix
            elif canonical(value) == number:
                for unit in explicit or scales:
                    yield header, number, unit


def support(record, token, unit):
    if unit and "cells" in record:
        return any(value == token and scale == unit for _, value, scale in quantities(record))
    return any(value == token and (not unit or actual == unit) for value, actual in numbers(record["text"]))


# A qualifier must belong to the same observation, never to the other arm.
BREAK = re.compile(r"(?<=[.!?])\s+|[。！？;；，\n]|,(?!\d{3}(?:\D|$))|"
                   r"\s+(?:compared (?:with|to)|versus|vs\.?|whereas|while|but|against)\s+|"
                   r"(?<=\s)and(?=\s+[^.;,]{1,45}\d)|而(?=[\w\u3400-\u9fff])", re.I)
SINGLE = re.compile(r"\b(?:single|individual|one) (?:experimental )?(?:plots?|devices?|samples?|plants?)\b|"
                    r"单(?:个|一)?(?:小区|样株|植株|样品|样本|装置|设备|样方)|单株|单个体", re.I)
MEAN = re.compile(r"\b(?:mean|average|averaged)\b|均值|平均", re.I)
MEDIAN = re.compile(r"\bmedian\b|中位数", re.I)
RANGE = re.compile(r"\brange\b|极差|取值范围", re.I)
UNTESTED = re.compile(r"\b(?:untested|unverified|unvalidated|not (?:yet )?(?:tested|evaluated|validated|"
                      r"verified|assessed|performed|confirmed|demonstrated)|remains? to be (?:tested|evaluated|"
                      r"verified|validated)|no (?:field )?validation)\b|(?:尚|仍|还)?未(?:经|能|曾|予以)?"
                      r"(?:测试|试验|验证|证实|评估|评价|开展|推广|进行|放大|完成)|有待(?:验证|测试)", re.I)
NONSIG = re.compile(r"\b(?:no (?:statistically )?significant|not (?:statistically )?significant(?:ly)?|"
                    r"non[- ]?significant|did not (?:differ|increase|decrease) significantly)\b|"
                    r"无(?:统计学)?显著|未(?:达(?:到)?|见|呈现)?(?:统计学)?显著|不显著|无统计学意义", re.I)
NEGATIVE = re.compile(r"\b(?:not|none|no|negative|declined|reduced|decreased|fell|lower)\b|"
                      r"无|未|不|下降|降低|减少|负向|低于|(?<!\d)-\d", re.I)
LIMIT = re.compile(r"\b(?:only|limited|limitation|restricted|cannot|caution|uncertain)\b|"
                   r"局限|仅|只适用|不能|不可|尚待|不宜|受限|不足", re.I)
VALIDATED = re.compile(r"\b(?:validated|confirmed|verified|demonstrated|proven|established|"
                       r"successfully (?:tested|scaled)|was (?:evaluated|tested)|has been tested)\b|"
                       r"(?:已(?:经)?|成功|完成)(?:完成)?(?:[^。；，\s]{0,12})?(?:验证|证实|确认|测试|推广|"
                       r"放大|开展|试验|评估)|可(?:以)?(?:直接)?推广|广泛适用|证明了", re.I)
SIGNIFICANT = re.compile(r"\bsignificant(?:ly)?\b|显著|有统计学意义", re.I)
DOUBLE = re.compile(r"\b(?:doubled|double[sd]?|two[- ]?fold|twice)\b|翻(?:了|一)?倍|增至两倍|达到两倍", re.I)
DELTA = re.compile(r"\b(?:delta|change|gap|difference|gain(?:ed)?|increase[d]?|decrease[d]?|by|higher|lower|more|less|"
                   r"ratio|fold|relative|versus|vs|exceeded|rose|fell|improvement)\b|差|增|减|高出|低于|"
                   r"高于|下降|上升|提高|降低|变化|倍|比|幅度", re.I)
TOPICS = [re.compile(p, re.I) for p in (
    r"跨季|多季|跨年|多年|跨地|多点|放大|大规模|推广|外推|scale[- ]?up|scaling|multi[- ]?(?:site|season|year)|"
    r"cross[- ]?(?:site|season|year)|other (?:sites|seasons)|extrapolat",
    r"产量|增产|减产|yield|harvest", r"生物量|biomass", r"株高|height", r"病害|disease",
    r"存活|survival|成活", r"叶绿素|chlorophyll|SPAD", r"根系|root", r"发芽|germination",
    r"氮素|含氮|nitrogen", r"灌溉|irrigat", r"干旱|drought", r"温度|temperature",
)]


def clauses(text):
    return [s.strip() for s in BREAK.split(text) if s.strip()]


def aggregation(text):
    for name, pattern in (("mean", MEAN), ("median", MEDIAN), ("single", SINGLE), ("range", RANGE)):
        if pattern.search(text):
            return name
    return "unspecified"


def same_topic(left, right):
    a = {i for i, p in enumerate(TOPICS) if p.search(left)}
    b = {i for i, p in enumerate(TOPICS) if p.search(right)}
    return not a or not b or bool(a & b)


def record_parts(record):
    return [record["text"]] if "cells" in record else clauses(record["text"])


def matches_column(label, header, cells):
    # A stage can be stored in a row alongside separate treatment columns.
    return (any(token_present(label, str(v)) for v in cells.values()) or
            token_present(label, header) or not any(token_present(label, k) for k in cells))


def bind(record, labels, token, unit, where):
    """Return the exact row or unambiguous measurement clause behind a datum."""
    labels = [canonical(s) for s in labels if s]
    check(all(token_present(label, record["text"]) for label in labels), f"{where} label absent from source")
    if "cells" in record:
        matching = [h for h, value, scale in quantities(record) if token == value and unit == scale]
        check(matching, f"{where} needs the exact value and unit in its row")
        check(any(all(matches_column(label, h, record["cells"]) for label in labels) for h in matching),
              f"{where} cites a different column")
        return record["text"]
    for part in record_parts(record):
        if (all(token_present(label, part) for label in labels) and
                [v for v, u in numbers(part) if u == unit] == [token]):
            return part
    raise FactError(f"{where} needs one signed measurement with its label and unit in the same clause")


def anchor_item(item, records, where, diagram, *, empirical=True, extra_labels=()):
    key = item.get("source")
    check(key in records, f"{where} source {key} is outside this page")
    record = records[key]
    labels = [item.get("subject"), item.get("label"), *extra_labels]
    if empirical:
        check(not (diagram.search(record["text"]) or record.get("schematic") or record.get("scope") == "schematic"),
              f"{where} schematic values cannot establish empirical quantities")
    if item.get("quote") is not None:
        quote = canonical(item["quote"])
        check(quote and quote in canonical(record["text"]), f"{where} quote does not occur in {key}")
    for field in ("locator", "file"):
        if field in item:
            check(item[field] == record.get(field), f"{where} wrong {field} for {key}")
    if "page" in item:
        check(re.match(r"^(?:page|p\.?)\s*" + re.escape(str(item["page"])) + r"\b", record["locator"], re.I),
              f"{where} wrong physical page for {key}")
    check(("value" in item) == ("unit" in item), f"{where} needs a paired value and unit")
    if "value" in item:
        value, unit = canonical(item["value"]), canonical(item["unit"])
        check(unit and TOKEN.fullmatch(value), f"{where} invalid quantity")
        part = bind(record, labels, value, unit, f"{where} ({key})")
    else:
        part = next((s for s in record_parts(record) if all(token_present(l, s) for l in labels if l)), None)
        check(part, f"{where} needs its subject in {key}")
    if item.get("quote") is not None:
        check(quote in canonical(part) or canonical(part) in quote,
              f"{where} quote and observation refer to different clauses in {key}")
    conditions = item.get("conditions", [])
    for condition in [conditions] if isinstance(conditions, str) else conditions:
        check(token_present(condition, part), f"{where} unsupported condition for this observation in {key}")
    given = item.get("aggregation", "unspecified")
    actual = aggregation(part)
    check(given == "unspecified" or actual in ("unspecified", given), f"{where} contradictory aggregation in {key}")
    return part, actual if given == "unspecified" else given


def verify_claims(claims, records, prior, diagram):
    verified = []
    for i, claim in enumerate(claims, 1):
        where = f"Claim {i}"
        check(all(claim.get(k) for k in ("source", "subject", "metric")), f"{where} missing subject, metric or source")
        polarity = claim.get("polarity", "observed")
        scope = claim.get("scope", "current_trial")
        key = claim["source"]
        part, agg = anchor_item(claim, records, where, diagram,
                                empirical=scope != "schematic" or polarity == "observed")
        rec = records[key]
        # Do not attach a named biological endpoint to a different endpoint, even with matching units.
        metric = claim["metric"]
        known = [p for p in TOPICS[1:10] if p.search(metric)]
        if known and any(p.search(part) for p in TOPICS[1:10]):
            check(any(p.search(part) for p in known), f"{where} wrong metric in {key}")
        is_prior = key in prior or rec.get("prior") or rec.get("scope") in ("prior", "prior_work")
        check(scope != "current_trial" or not is_prior, f"{where} prior work is not the current trial")
        check(scope != "prior_work" or is_prior, f"{where} needs a credited prior source")
        if claim.get("comparator"):
            check(any(token_present(claim["comparator"], r["text"]) for r in records.values()),
                  f"{where} comparator is absent from this page's evidence")
        if polarity == "observed":
            check(not UNTESTED.search(part), f"{where} presents an untested outcome as observed")
        elif polarity == "limitation":
            check(LIMIT.search(part) or UNTESTED.search(part) or NONSIG.search(part) or SINGLE.search(part),
                  f"{where} unsupported limitation in {key}")
        else:
            marker = {"negative": NEGATIVE, "untested": UNTESTED, "not_significant": NONSIG}.get(polarity)
            check(marker and marker.search(canonical(part)), f"{where} unsupported polarity in {key}")
        verified.append(dict(claim, scope=scope, polarity=polarity, aggregation=agg,
                             file=rec.get("file"), locator=rec.get("locator"), verified=True))
    return verified


class Amount(NamedTuple):
    value: Decimal
    unit: str
    aggregation: str


FOLD = {"fold", "倍", "×"}
POINTS = {"percentage point", "percentage points", "百分点", "个百分点"}


def arithmetic(formula, values):
    """Interpret a bounded expression tree. A constant cannot supply a missing baseline."""
    formula = formula.strip()
    check(0 < len(formula) <= 256, "Derived formula is empty or too long")
    try:
        tree = ast.parse(formula, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise FactError("Invalid derived formula") from exc
    check(sum(1 for _ in ast.walk(tree)) <= 96, "Derived formula is too complex")
    used = []

    def visit(node):
        if isinstance(node, ast.Name):
            check(node.id in values, f"Unknown derived input {node.id}")
            if node.id not in used:
                used.append(node.id)
            return values[node.id]
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            token = ast.get_source_segment(formula, node)
            check(TOKEN.fullmatch(token), "Use a decimal constant")
            number = Decimal(token)
            check(abs(number.adjusted()) <= 100, "Derived constant is out of range")
            return Amount(number, "", "unspecified")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand)
            return value if isinstance(node.op, ast.UAdd) else value._replace(value=-value.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            if node.func.id == "abs" and len(node.args) == 1:
                arg = visit(node.args[0])
                return arg._replace(value=abs(arg.value))
            if node.func.id == "round" and len(node.args) in (1, 2):
                arg = visit(node.args[0])
                digits = ast.get_source_segment(formula, node.args[1]) if len(node.args) == 2 else "0"
                check(re.fullmatch(r"-?\d{1,2}", digits) and abs(int(digits)) <= 16, "Invalid rounding precision")
                return arg._replace(value=round(arg.value, int(digits)))
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = visit(node.left), visit(node.right)
            aggs = {a.aggregation, b.aggregation} - {"unspecified"}
            check(len(aggs) <= 1, "Cannot compare different aggregation levels")
            agg = next(iter(aggs), "unspecified")
            if isinstance(node.op, (ast.Add, ast.Sub)):
                check(a.unit == b.unit, "Addition or subtraction requires the same input unit")
                return Amount(a.value + b.value if isinstance(node.op, ast.Add) else a.value - b.value, a.unit, agg)
            if isinstance(node.op, ast.Mult):
                check(not (a.unit and b.unit), "Product has an unsupported compound unit")
                return Amount(a.value * b.value, a.unit or b.unit, agg)
            check(b.value != 0, "Zero denominator in derived metric")
            check(not b.unit or a.unit == b.unit, "Ratio needs comparable units")
            return Amount(a.value / b.value, "" if b.unit else a.unit, agg)
        raise FactError("Only decimal arithmetic, abs and round are allowed in derived formulas")

    answer = visit(tree.body)
    check(used and set(used) == set(values), "Derived input set differs from the formula")
    return answer, used


def derive(metric, records, diagram):
    where = f"Derived metric {metric.get('name', '?')}"
    raw = metric.get("inputs")
    check(isinstance(raw, (list, dict)) and 0 < len(raw) <= 32, f"{where} needs explicit inputs")
    entries = raw.items() if isinstance(raw, dict) else (
        (i.get("name") or i.get("variable") or i.get("var"), i) for i in raw)
    values, ledger = {}, {}
    for name, item in entries:
        check(isinstance(name, str) and re.fullmatch(r"[A-Za-z_]\w*", name) and
              name not in ("round", "abs") and name not in values, f"{where} invalid or repeated input name")
        check(isinstance(item, dict) and "value" in item and "unit" in item, f"{where} incomplete input {name}")
        part, agg = anchor_item(item, records, f"{where} input {name}", diagram)
        rec = records[item["source"]]
        value = Decimal(canonical(item["value"]).replace(",", ""))
        check(abs(value.adjusted()) <= 300, f"{where} input outside the decimal range")
        values[name] = Amount(value, canonical(item["unit"]), agg)
        ledger[name] = dict(item, file=rec.get("file"), locator=rec.get("locator"),
                            aggregation=agg, evidence=part, verified=True)
    answer, used = arithmetic(metric["formula"], values)
    unit = canonical(metric["unit"])
    valid_unit = (unit == answer.unit or (unit in POINTS and answer.unit == "%") or
                  (unit in FOLD | {"%"} and not answer.unit))
    check(valid_unit, f"{where} output unit is inconsistent with the formula")
    token = canonical(metric["value"])
    check(TOKEN.fullmatch(token), f"{where} needs a finite decimal declaration")
    declared = Decimal(token.replace(",", ""))
    check(abs(declared.adjusted()) <= 300 and abs(answer.value.adjusted()) <= 300,
          f"{where} result outside the decimal range")
    tolerance = Decimal("0.5").scaleb(declared.as_tuple().exponent)
    check(abs(answer.value - declared) <= tolerance, f"{where} recomputed {answer.value}, declared {token}")
    result = dict(metric, inputs=ledger, recomputed=str(answer.value), tolerance=str(tolerance), verified=True)
    if len(used) == 2:
        a, b = [values[name] for name in used]
        if a.unit == b.unit and b.value > 0:
            result["input_ratio"] = str(a.value / b.value)
    return result


def derived_metrics(metrics, records, diagram):
    try:
        with localcontext() as context:
            context.prec = 48
            return [derive(metric, records, diagram) for metric in metrics]
    except (ArithmeticError, DecimalException, RecursionError, TypeError, KeyError, AttributeError, ValueError) as exc:
        raise FactError("Invalid derived inputs or decimal arithmetic") from exc


# Typical treatment codes and local subject phrases, including the trailing arm in "Y for B".
EN_ENTITY = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][A-Z0-9_-]{0,14}|[A-Za-z]+\d+)(?![A-Za-z0-9])|"
                       r"(?i:\b(?:drought|irrigated|irrigation|control|treated|untreated|rainfed|wet|dry|"
                       r"heat|stress|fertilized|unfertilized|baseline|experimental|stressed)\b)|"
                       r"(?i:\b[a-z][\w-]*(?=\s+(?:achieved|yielded|produced|recorded|gave|reached|"
                       r"averaged|had|was|measured|returned|attained|showed|:|=)\b))|"
                       r"(?i:(?<=for )[a-z][\w-]*)")
ZH_ENTITY = re.compile(r"(?:干旱|控水|缺水|水淹|常规灌溉|灌溉|正常灌水|灌水|节水|充分供水|"
                       r"雨养|施肥|施氮|不施氮|对照|试验|实验|增温|高温|低温)(?:处理)?(?:组|区)?|"
                       r"(?:品种|处理|小区|组别)[A-Za-z0-9甲乙丙丁]+|[甲乙丙丁](?:组|区)?|"
                       r"[\u3400-\u9fff]{1,8}(?:处理|组|区|品种)(?=为|达|的|产量|[:：\s])")
GENERIC = {"the", "a", "an", "to", "for", "yield", "yields", "record", "mean", "average", "change",
           "level", "increase", "decrease", "difference", "crop", "value", "unit", "trial", "treatment",
           "stage", "temperature", "versus", "group", "plot", "plots", "spad", "figure", "fig", "rice", "wheat",
           "sample", "season", "amount", "it", "data", "result", "growth", "all", "of", "by", "in", "at"}
UP = re.compile(r"\b(?:outyielded|rose|greater|higher|exceeded|increased|improved|positive|gained)\b|"
                r"高于|增产|上升|增加|提高|正向", re.I)
DOWN = re.compile(r"\b(?:decreased|fell|declined|lower|negative|reduced|lost)\b|低于|减产|下降|降低|减少|负向", re.I)


def entities(part, cells, header):
    labels = {m[0] for pattern in (EN_ENTITY, ZH_ENTITY) for m in pattern.finditer(part)
              if m[0] == "A" or m[0].casefold() not in GENERIC}
    if cells:
        labels.update(canonical(v) for k, v in cells.items()
                      if (CODES.search(k) or re.search(r"stage|variety|处理|组别|生育期", k, re.I))
                      and not TOKEN.fullmatch(canonical(v)))
        labels = {s for s in labels if matches_column(s, header, cells)}
    return {s for s in labels if s and not UNITS.fullmatch(s)}


def readings(records):
    for key, rec in records.items():
        if "cells" in rec:
            for header, value, unit in quantities(rec):
                yield key, value, unit, entities(rec["text"], rec["cells"], header)
            measured_headers = {header for header, _, _ in quantities(rec)}
            for header, cell in rec["cells"].items():
                if header not in measured_headers and not CODES.search(header) and TOKEN.fullmatch(canonical(cell)):
                    yield key, canonical(cell), "", entities(rec["text"], rec["cells"], header)
        else:
            for part in record_parts(rec):
                labels = entities(part, {}, "")
                for value, unit in numbers(part):
                    # Untagged paired scores still bind to their arms. Exclude the numeric
                    # suffix of a cultivar, figure or treatment code from such bindings.
                    if unit or (labels and re.search(r"为|达|[:：=]|\b(?:was|were|scored|achieved|"
                                                     r"yielded|measured|for|recorded|reached)\b", part, re.I)
                                and not any(token_present(value, name) or name.endswith(value) for name in labels)):
                        yield key, value, unit, labels


class Ledger:
    """Keep declared and computed evidence local to one independently cited page."""

    def __init__(self, page, records, prior, diagram):
        self.records = records
        self.claims = verify_claims(page.get("claims", []), records, prior, diagram)
        self.derived = derived_metrics(page.get("derived_metrics", []), records, diagram)
        for metric in self.derived:
            for operand in metric["inputs"].values():
                if operand["source"] in prior:
                    check(operand.get("scope") != "current_trial", "Derived input misattributes prior work")
                    operand["scope"] = "prior_work"
        self.observations = list(readings(records))
        self.parts = [(k, p) for k, rec in records.items() for p in record_parts(rec)]
        self.bindings = {}
        for key, value, unit, labels in self.observations:
            for label in labels:
                self.bindings.setdefault((label, unit), set()).add((key, value))
        # Explicitly named arms provide stronger constraints than vocabulary inferred from prose.
        for item in self.claims:
            if "value" in item:
                pair = (canonical(item["subject"]), canonical(item["unit"]))
                self.bindings.setdefault(pair, set()).add((item["source"], canonical(item["value"])))

    def consistency(self, part, value, unit, where, eligible):
        for (label, scale), pairs in self.bindings.items():
            if (unit and scale != unit) or not token_present(label, part):
                continue
            if not unit:
                if not any(v == value for _, v, _, _ in self.observations):
                    continue  # A cultivar number, sample count or year is not an arm's measurement.
                if any(v == value and k in eligible for (name, _), readings in self.bindings.items()
                       if name == label for k, v in readings):
                    continue
            check(any(v == value and k in eligible for k, v in pairs),
                  f"{where} assigns {value} {unit} to the wrong treatment ({label})")
        for claim in self.claims:
            if "value" not in claim or not token_present(claim["subject"], part):
                continue
            if unit and unit != canonical(claim["unit"]) and not token_present(claim["metric"], part):
                continue
            if not unit and not any(v == value for _, v, _, _ in self.observations):
                continue
            alternatives = [c for c in self.claims if c["subject"] == claim["subject"] and
                            c["metric"] == claim["metric"] and "value" in c]
            check(any(canonical(c["value"]) == value and (not unit or canonical(c["unit"]) == unit)
                      for c in alternatives), f"{where} conflicts with the declared claim for {claim['subject']}")

    def compare_direction(self, part, where):
        up, down = bool(UP.search(part)), bool(DOWN.search(part))
        if up == down or re.search(r"\b(?:not|never)\b|未|并非|没有", part, re.I):
            return
        for claim in self.claims:
            subject, metric = claim["subject"], claim["metric"]
            if not token_present(subject, part):
                continue
            if not same_topic(part, metric):
                continue
            check(not (up and claim["polarity"] == "negative"),
                  f"{where} reverses a negative observation for {subject}")
            if "value" not in claim:
                continue
            value = Decimal(canonical(claim["value"]).replace(",", ""))
            if up and value < 0:
                raise FactError(f"{where} reverses a negative observation for {subject}")
            for other in self.claims:
                if (other["subject"] == subject or other["metric"] != metric or
                        other.get("unit") != claim["unit"] or "value" not in other):
                    continue
                target = other["subject"]
                if token_present(target, part) and part.casefold().find(subject.casefold()) < part.casefold().find(target.casefold()):
                    baseline = Decimal(canonical(other["value"]).replace(",", ""))
                    check(value > baseline if up else value < baseline, f"{where} reverses the treatment comparison")

    def polarity(self, part, where, eligible):
        candidates = [(k, s) for k, s in self.parts if k in eligible and same_topic(s, part)]
        if MEAN.search(part):
            # A mean for the other arm does not authorize averaging a single plot.
            named = {label for label, _ in self.bindings if token_present(label, part)}
            amounts = {(v, u) for v, u in numbers(part) if u}
            related = [s for _, s in candidates if (not named or any(token_present(label, s) for label in named))
                       and (not amounts or amounts.intersection(numbers(s)) or " = " in s)]
            if not any(MEAN.search(s) for s in related):
                check(not any(SINGLE.search(s) for s in related),
                      f"{where} reports a single observation as a mean")
        asserts_validation = VALIDATED.search(part) and not UNTESTED.search(part)
        asserts_significance = SIGNIFICANT.search(part) and not NONSIG.search(part)
        for key, source in candidates:
            if (re.search(r"\b(?:no (?:increase|improvement|response|effect)|did not (?:increase|improve))\b|"
                          r"未见(?:提升|增加|改善)|没有(?:提高|增加)|未提高", source, re.I)
                    and UP.search(part) and not re.search(r"\b(?:not|no)\b|未|没有", part, re.I)):
                raise FactError(f"{where} reverses a negative finding in {key}")
            if UNTESTED.search(source) and (asserts_validation or asserts_significance):
                raise FactError(f"{where} reverses an untested result in {key}")
            if NONSIG.search(source) and asserts_significance:
                raise FactError(f"{where} reverses statistical significance in {key}")
        self.compare_direction(part, where)
        if DOUBLE.search(part) and not re.search(r"\bnot\b|未|没有|并非|不足|不到", part, re.I):
            ratios = [Decimal(d["input_ratio"]) for d in self.derived if "input_ratio" in d]
            if self.derived:
                check(ratios and min(ratios) >= Decimal("1.95"),
                      f"{where} exaggerates a computed ratio as doubled")
            elif not any(DOUBLE.search(s) for _, s in candidates):
                pairs = [(Decimal(v.replace(",", "")), u) for k, v, u, _ in self.observations if k in eligible and u]
                check(len(pairs) == 2 and pairs[0][1] == pairs[1][1] and min(pairs)[0] > 0 and
                      max(pairs)[0] / min(pairs)[0] >= Decimal("1.95"),
                      f"{where} lacks evidence for a doubled result")

    def text(self, text, eligible, where, audit, heading=""):
        check(not re.search(r"\{\{|\}\}|\b(?:TBD|TO[ -]?DO|LOREM IPSUM)\b", text, re.I),
              "Unfinished text in " + where)
        for quote in re.findall(r'“([^”]+)”|"([^"]+)"', text):
            check(any(canonical(quote[0] or quote[1]) in canonical(r["text"]) for r in eligible.values()),
                  f"{where} quote is absent from cited evidence")
        for fragment in clauses(text):
            part = (heading + " " + fragment).strip()
            self.polarity(part, where, eligible)
            for value, unit in numbers(fragment):
                originals = [k for k, rec in eligible.items() if support(rec, value, unit)]
                computed = next((d for d in self.derived if canonical(d["value"]) == value and
                                 canonical(d["unit"]) == unit and
                                 all(i["source"] in eligible for i in d["inputs"].values())), None)
                check(originals or computed, f"{where} lacks evidence for {value} {unit}".strip())
                row = {"field": where, "token": value, "unit": unit, "sources": originals}
                if computed and (not originals or DELTA.search(part)):
                    row.update(derived_metric=computed["name"],
                               sources=list(dict.fromkeys(i["source"] for i in computed["inputs"].values())))
                    if not DELTA.search(part) and not token_present(computed["name"], part):
                        self.consistency(part, value, unit, where, eligible)
                        for operand in computed["inputs"].values():
                            label = operand.get("subject") or operand.get("label")
                            if label and token_present(label, part) and unit == canonical(operand["unit"]):
                                check(value == canonical(operand["value"]),
                                      f"{where} assigns a derived quantity to the raw treatment {label}")
                else:
                    self.consistency(part, value, unit, where, eligible)
                audit.append(row)


    def table_row(self, table, row):
        key = row["sources"][0]
        rec = self.records[key]
        cells = row["cells"]
        context = " ".join(cell for cell in cells if not TOKEN.fullmatch(canonical(cell)))
        for header, col, cell in zip(table["headers"], row["columns"], cells):
            self.polarity(header + " " + context, row["field"], {key})
            for label, _ in self.bindings:
                if token_present(label, header):
                    check(token_present(label, col) or token_present(label, context),
                          f"{row['field']} heading changes the treatment")
            for field, value, scale in quantities(rec):
                if canonical(field).casefold() == canonical(col).casefold():
                    self.consistency(context + " " + header, value, scale, row["field"], {key})

