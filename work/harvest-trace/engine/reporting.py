"""Render a locked Markdown body and append independently reproducible evidence."""
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, unquote


PLACEHOLDER = re.compile(r"\{\{([^{}\r\n]+)\}\}")
PRECISION = re.compile(r"\.[0-9]{1,2}[fFeEgG]")
IMAGE_EXTENSION = re.compile(r"\.(?:png|svg|jpe?g|gif|webp|tiff?|bmp|avif)(?:[?#].*)?$", re.I)
APPENDIX = "## Machine-generated appendix · 机器统计与溯源附录"


def _display(value):
    if value is None:
        return "unavailable"
    if type(value) is bool:
        return str(value).lower()
    return format(value, ".10g") if isinstance(value, float) else str(value)


def _lookup(expression, roots):
    """Traverse JSON containers only. No expression evaluation or attribute access."""
    path, colon, precision = expression.strip().partition(":")
    if colon and not PRECISION.fullmatch(precision):
        raise ValueError("Invalid report_template precision: " + expression)
    parts = path.split(".")
    node = roots if len(parts) > 1 else roots["values"]
    for part in parts:
        if part and isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and re.fullmatch(r"[0-9]{1,9}", part) and int(part) < len(node):
            node = node[int(part)]
        else:
            raise ValueError("Unknown report_template placeholder: " + path)
    if isinstance(node, (dict, list)):
        raise ValueError("Select a scalar report_template metric: " + path)
    if not colon or node is None:
        return _display(node)
    if type(node) not in (int, float):
        raise ValueError("Precision requires a numeric report_template metric: " + path)
    result = format(node, precision)
    if node and precision[-1] in "fF" and float(result) == 0:
        return format(node, ".6g")
    return result


class _EmbeddedImages(HTMLParser):
    """Collect HTML images embedded in Markdown without opening any files or URLs."""
    def __init__(self, check):
        super().__init__()
        self.check = check

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if tag in ("img", "source") and key == "srcset":
                for option in (value or "").split(","):
                    self.check((option.strip().split() or [""])[0])
            elif ((tag in ("img", "source") and key == "src") or
                  (tag == "image" and key in ("href", "xlink:href"))):
                self.check(value or "")
            elif tag == "a" and key == "href":
                self.check(value or "", False)


def _check_figures(body, figures):
    released = set(figures)

    def check(target, image=True):
        target = unquote(unescape(target.strip("<>")))
        if not image and (re.match(r"^(?:https?:)?//", target, re.I) or not IMAGE_EXTENSION.search(target)):
            return
        while target.startswith("./"):
            target = target[2:]
        if target not in released:
            raise ValueError("Figure not generated for this report_template: " + target)

    # Inline links, angle-delimited paths with spaces, and reference-style images.
    def reference(label):
        return " ".join(label.casefold().split())

    definitions = {reference(label): target for label, target in re.findall(
        r"(?m)^ {0,3}\[([^\]\n]+)\]:\s*(<[^>\n]+>|\S+)", body)}
    links = re.compile(r'(!?)\[((?:\\.|[^\]\\])*)\](?:\(\s*(<[^>\n]+>|(?:[^()\s]|\([^()\n]*\))+)'
                       r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)|\[([^\]\n]*)\])?""")
    for match in links.finditer(body):
        image, label, path, key = match.groups()
        if path is None:
            path = definitions.get(reference(key or label))
        if path is not None or image:
            check(path or "", bool(image))
    parser = _EmbeddedImages(check)
    parser.feed(body)
    parser.close()


def render(template, values, contrasts, reconciliation, figures):
    if isinstance(template, bytes):
        template = template.decode("utf-8-sig")
    template = template.replace("\r\n", "\n").replace("\r", "\n")
    roots = {"values": values, "contrasts": contrasts, "reconciliation": reconciliation}
    body = PLACEHOLDER.sub(lambda match: _lookup(match[1], roots), template)
    if "{" in body or "}" in body:
        raise ValueError("Unmatched or unresolved braces in report_template")
    _check_figures(body, figures)
    return body


def _summary(contrasts):
    """Derive the audit table from computed quantities, independently of the author's prose."""
    lines = ["### Statistics, assumptions and effect sizes", "",
             "| Question | Method | N | Statistic | p | Assumptions and diagnostics | Effect or summary |",
             "|---|---|---:|---|---:|---|---|"]

    def add(name, method, n, statistic, p, assumptions, effect):
        cells = [name, method, n, statistic, p, assumptions, effect or "—"]
        lines.append("| " + " | ".join(_display(v).replace("|", r"\|").replace("\n", " ") for v in cells) + " |")

    def effects(row):
        return ", ".join(k + " = " + _display(row[k]) for k in (
            "mean", "median", "iqr", "difference", "mean_difference", "risk_difference", "odds_ratio",
            "cohens_d", "hedges_g", "rank_biserial", "eta_squared", "epsilon_squared",
            "estimate", "r_squared", "adj_r_squared", "rmse") if k in row)

    for name, row in contrasts.get("tests", {}).items():
        mode = row["method"]
        note = row.get("assumptions", {}).get("method_fit") or row.get("p_method")
        if mode == "ols":
            note = ("Residual Shapiro p = " + _display(row.get("residual_shapiro_p")) +
                    ", RESET p = " + _display(row.get("reset_2", {}).get("p")))
        elif mode in ("paired_t", "wilcoxon"):
            note = "Independent pairs, " + _display(row.get("pair_n")) + " complete"
        elif mode == "exploratory":
            note = "Pairwise complete data, Holm and BH adjustments"
        elif mode == "categorical":
            note = "Group event rates with 95% Wilson intervals"
        elif mode == "chi_square":
            note = "Minimum expected count = " + _display(row.get("expected_min"))
        label = row["primary_statistic_label"]
        statistic = label + " = " + _display(row["statistic"]) if "statistic" in row else label
        add(name, mode, row["n"], statistic, row["p"], row.get("warning") or note or "—", effects(row))
    if "tests" not in contrasts:
        for phase in ("primary", "sensitivity"):
            row = contrasts[phase]
            for family in ("welch", "rank"):
                item = row[family]
                note = "Independent units, Levene p = " + _display(row["levene_p"])
                add(phase, item.get("method", family), row["n"], item.get("statistic", item.get("t")),
                    item["p"], note, effects(item))
    return "\n".join(lines)


def finish(article, template, metrics, analysis, intake, figures, agricultural):
    """Keep generated statistics, source audit and figure inventory outside template control."""
    evidence = article.decode("utf-8")
    if "tests" not in analysis:
        title = "Field trial results" if agricultural else "Scientific analysis report"
        evidence = "# " + title + "\n\n#" + evidence
    report, heading, audit = evidence.rpartition("\n## Field provenance\n")
    if heading:
        if not agricultural:
            heading = "\n## Data provenance\n"
        if template is not None:
            # Nested JSON in an audit rule can end in two closing braces. Keep it
            # readable in Markdown without creating apparent unexpanded tokens.
            audit = audit.replace("{", "&#123;").replace("}", "&#125;")
        evidence = report + heading + audit
    if template is not None:
        body = render(template, metrics, analysis, intake, figures)
        summary = ("### Source and screening summary\n\n"
                   "| Input records | Cleaned records | Cleaned columns | Primary N |\n"
                   "|---:|---:|---:|---:|\n| " + " | ".join(map(_display, (
                       metrics.get("input_n"), intake.get("cleaned_rows"),
                       len(intake.get("cleaned_columns", [])), metrics.get("primary_n")))) + " |\n\n"
                   "Analyzed table SHA-256 · " + analysis["table_sha256"])
        # Change the generated title only. Author-supplied headings are left intact.
        evidence = "\n\n".join((body.rstrip("\n"), APPENDIX, summary, _summary(analysis), "##" + evidence))
    if figures or template is not None:
        entries = ["- [" + path + "](" + quote(path, safe="/._-") + ")" for path in sorted(set(figures))]
        evidence += "\n## Figure inventory\n\n" + "\n".join(entries or ["No figures were released."]) + "\n"
    return evidence.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
