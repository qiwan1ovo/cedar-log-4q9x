import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield folder.resolve()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import argparse
import importlib.util
import csv
import hashlib
import io
import itertools
import json
import math
import os
import posixpath
import re
import sqlite3
import statistics as stat
import warnings
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

_support = importlib.util.spec_from_file_location("delivery", Path(__file__).with_name("delivery.py"))
delivery = importlib.util.module_from_spec(_support)
_support.loader.exec_module(delivery)

def companion(stem):
    handle = importlib.util.spec_from_file_location(stem, Path(__file__).with_name(stem + ".py"))
    module = importlib.util.module_from_spec(handle)
    handle.loader.exec_module(module)
    return module


inputs = companion("analysis_inputs")
field = companion("field_tests")
reporting = companion("reporting")
SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "study-flow.schema.json"
DEFAULTS = delivery.DEFAULTS
crosscheck = companion("reconciliation")
UNKNOWN = inputs.MISSING
IDENTIFIER = re.compile(r"^(?:id|(?:plot|sample|plant|pot|specimen|subject|obs|unit)[_ -]?(?:id|no|code)|编号|样本号)$", re.I)
GROUP, QC = field.GROUP, field.QC
TOKEN = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")


class Hold(Exception):
    """The evidence does not justify releasing a completed result."""


class MirrorHold(Hold):
    """A pre-screening mirror conflict permits a reconciliation report only."""

    def __init__(self, intake, differences):
        self.intake = intake
        super().__init__("Mirror disagreement. " + " / ".join(differences))


def require(test, reason, error=ValueError):
    if not test:
        raise error(reason)


def file_in(root, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name),
            "Use a relative path separated by forward slashes")
    base = delivery.safe_root(root)
    path = base
    for piece in name.split("/"):
        require(piece not in {"", ".", ".."} and not piece.endswith((" ", ".")), "Invalid path " + name)
        path = path / piece
        require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
                and path.resolve().is_relative_to(base.resolve()), "Linked or escaping path")
    return path


def nonrepeating(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON key " + key)
        result[key] = value
    return result


def load(path):
    return json.loads(delivery.read_text(path), object_pairs_hook=nonrepeating,
                      parse_constant=lambda invalid: int(invalid))


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def persist(path, content):
    delivery.atomic_write(path, content if isinstance(content, bytes) else encoded(content))


def snapshot(root):
    result = {}
    for p in sorted(root.rglob("*")):
        require(not p.is_symlink(), "Symlink in study input")
        if p.is_file():
            name = p.relative_to(root).as_posix()
            result[name] = fingerprint(file_in(root, name).read_bytes())
    return result


def contract(declaration):
    fields, required = delivery.requirements(declaration)
    return fields - {"allowed_files"}, required


def validate(spec):
    if isinstance(spec, dict):
        spec = field.normalize(spec)
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    error = next(Draft202012Validator(load(SCHEMA)).iter_errors(spec), None)
    if error:
        raise ValueError(f"{error.json_path} {error.message}")
    if "report_template" in spec:
        name = spec["report_template"]
        require(delivery.contract_name(name) == name and name.lower().endswith(".md"),
                "Use a scratch-relative Markdown template")


def address(key):
    return {"file": key[0], "table": key[1]}


def pair(origin):
    return origin["file"], origin.get("table")


def sql_sources(path):
    for ext in ("-wal", "-journal"):
        sibling = path.with_name(path.name + ext)
        require(not sibling.is_symlink() and not sibling.exists(), "Use a closed SQLite snapshot")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        require(conn.execute("PRAGMA query_only").fetchone()[0] == 1, "Read-only check failed")
        schema = conn.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
        for table, ddl in schema.fetchall():
            if table.startswith("sqlite_") or re.search(r"CREATE\s+VIRTUAL\s+TABLE", ddl or "", re.I):
                continue
            quoted = '"' + table.replace('"', '""') + '"'
            headers = [s[0] for s in conn.execute("SELECT * FROM " + quoted + " LIMIT 0").description]
            order = ", ".join(str(i+1) for i in range(len(headers)))
            rows = []
            for ordinal, row in enumerate(conn.execute("SELECT * FROM " + quoted + " ORDER BY " + order), 1):
                require(not any(isinstance(v, bytes) for v in row), "Export BLOB columns separately")
                rows.append((ordinal, [str(v) if v is not None else "" for v in row]))
            yield table, headers, rows


def catalog(raw, files, spec=None):
    # Secondary snapshots can fail independently. Never defer failures in study measurements.
    spec = spec or {}
    auxiliary = {crosscheck.source(rule)["file"] for rule in
                 [*crosscheck.declared(spec), *spec.get("mirrors", spec.get("mirror_checks", []))]}
    primary = {feed["file"] for feed in (spec.get("observations"), spec.get("roster")) if feed}
    primary.update(q["after_source"]["file"] for q in spec.get("tests", [spec]) if q.get("after_source"))
    tables = {}
    for name in files:
        path = file_in(raw, name)
        ext = path.suffix.lower()
        if ext in {".csv", ".tsv"}:
            with io.StringIO(delivery.read_text(path), newline="") as source:
                reader = csv.reader(source, delimiter="\t" if ext == ".tsv" else ",", strict=True)
                fields = next(reader, [])
                records = [(reader.line_num, values or [""] * len(fields)) for values in reader]
                sources = [(None, fields, records)]
        elif ext in {".db", ".sqlite", ".sqlite3", ".db3"}:
            try:
                sources = list(sql_sources(path))
            except (ValueError, OSError, sqlite3.Error):
                if name in auxiliary - primary:
                    continue  # Re-run the requested SELECT under the read-only guard and record the exact error.
                raise
        else:
            continue
        for table, fields, records in sources:
            require(fields and all(c.strip() for c in fields) and len(fields) == len(set(fields)),
                    "Blank or repeated header in " + name)
            require(all(len(row) == len(fields) for _, row in records), "Ragged rows in " + name)
            tables[name, table] = (fields, [(index, dict(zip(fields, r))) for index, r in records])
    require(tables, "Supply at least one delimited table or SQLite relation")
    return tables


sentinel, missing, numeric = inputs.sentinel, inputs.is_missing, inputs.numeric


def survey(tables):
    profiles = []
    for key, (fields, records) in tables.items():
        columns = {}
        for field in fields:
            values = [r[field] for _, r in records]
            columns[field] = {"missing": sum(map(missing, values)), "distinct": len(set(values)),
                              "finite": sum(numeric(v) is not None for v in values)}
        profiles.append({"origin": address(key), "columns": columns, "rows": len(records)})
    return profiles


def propose(tables, profiles, case, raw):
    """Only infer from observed headers. A plausible identifier need not be unique before QC."""
    if not tables:
        return {}
    settings = field.normalize(case.get("study", {}))
    rankings = []
    for entry in profiles:
        columns = entry["columns"]
        ident = next((k for k, v in columns.items() if IDENTIFIER.search(k) and
                      v["missing"] < entry["rows"] and (v["distinct"] > 1 or entry["rows"] == 1)), None)
        candidates = [k for k in columns if k != ident and not GROUP.search(k) and not QC.search(k)
                      and not re.search(r"id$|code$|block|replicate|batch", k, re.I) and columns[k]["finite"]]
        candidates.sort(key=lambda k: not re.search(r"spad|nitrate|yield|chlorophyll|biomass|产量|^y$|outcome", k, re.I))
        rankings.append((entry["origin"], ident, candidates[0] if candidates else None))
    rankings.sort(key=lambda t: (t[2] is None, t[1] is None, t[0]["table"] is not None))
    origin = settings.get("observations", rankings[0][0])
    require(pair(origin) in tables, "Unknown observation source")
    _, guessed_id, candidate = next(item for item in rankings if pair(item[0]) == pair(origin))
    ident = settings.get("identity", guessed_id)
    declared = settings.get("method") or settings.get("tests")
    questions = settings.get("tests") or [settings]
    needs_reading = any(q.get("method") not in (*field.CORRELATIONS, "exploratory", *field.PAIRED)
                        and not q.get("reading") for q in questions)
    reading = settings.get("reading", candidate if needs_reading else None)
    fields = list(tables[pair(origin)][0])
    roster = None
    if ident and not declared:
        for other, (names, _) in tables.items():
            if other == pair(origin) or ident not in names or reading in names:
                continue
            if any(not any(pattern.search(k) for k in fields) and any(pattern.search(k) for k in names)
                   for pattern in (GROUP, QC)):
                roster = address(other)
                break
    roster = settings.get("roster", roster)
    if roster:
        require(pair(roster) in tables, "Unknown roster")
        fields += tables[pair(roster)][0]
    guessed_arm = next((k for k in fields if GROUP.search(k)), None)
    if settings.get("method") in field.UNGROUPED:
        guessed_arm = None
    arm = settings.get("arm", guessed_arm)
    quality = next((k for k in fields if QC.search(k)), None)
    template = file_in(raw, "narrative.md")
    spec = {"observations": origin, "roster": roster, "identity": ident, "arm": arm,
            "reading": reading, "unit": case.get("units", {}).get(reading, "SPAD" if (reading or "").lower() == "spad"
                                                                   else "as recorded"),
            "quality": quality, "pass_values": ["pass", "ok", "true", "1"], "fence": 1.5,
            "narrative": delivery.read_text(template) if template.is_file() else "", "responses": {}}
    spec.update(settings)
    if not declared:
        if not reading:
            spec["method"] = "exploratory"
        elif not arm or (ident is None and "arm" not in settings):
            spec["method"] = "describe"
    validate(spec)
    return spec


def reconcile(tables, spec):
    source = pair(spec["observations"])
    roster = pair(spec["roster"]) if spec["roster"] else None
    require(source in tables and (not roster or roster in tables), "Select surveyed input tables")
    require(source != roster, "The roster cannot be the observation table")
    key, arm, reading, qc = (spec[k] for k in ("identity", "arm", "reading", "quality"))
    names = [k for k in (key, arm, reading, qc) if k is not None]
    require(len(set(names)) == len(names), "Column roles must be distinct")
    require(not IDENTIFIER.search(reading) and not re.search(r"(^|_)code$|cultivar_code", reading, re.I),
            "A coded category cannot be the quantitative response")
    headers, observations = tables[source]
    roster_fields, roster_rows = tables[roster] if roster else ([], [])
    join = spec.get("join_key", key)
    fields, parent_fields = (roster_fields, headers) if spec.get("cardinality") == "1:m" else (headers, roster_fields)
    require((key is None or key in fields) and reading in fields, "Missing child measurement or identifier")
    require(not roster or (join in fields and join in parent_fields and reading not in parent_fields),
            "Parent table must contain keyed metadata, not a competing child measurement")
    require(set(names) <= set(headers + roster_fields + cleaning_columns(spec)), "Missing treatment or QC column")
    checks = crosscheck.compare_tables(tables, spec, inputs)
    conflicts = [f"{m['compared']} disagrees for IDs {m['different_ids']}" for m in checks
                 if m["automatic"] and m["required"] and not m["identical"]]
    audit = {"selected": address(source), "measurement_rows": len(observations),
             "metadata": spec["roster"], "roster_rows": len(roster_rows), "mirrors": checks,
             "unused": [address(t) for t in tables if t not in (source, roster)]}
    observations, roster_rows, join_info = field.linked_units(observations, roster_rows, spec, missing)
    if join_info:
        audit["join"] = join_info
    return audit, conflicts, observations, roster_rows


def quality_filter(observations, roster_rows, spec):
    key, group, reading, qc = (spec[k] for k in ("identity", "arm", "reading", "quality"))
    pass_set = {v.strip().casefold() for v in spec["pass_values"]}
    require(not any(missing(v) for v in pass_set), "A missing QC token cannot count as a pass")
    accepted, excluded, metadata = [], [], defaultdict(list)
    frequency = Counter(r[key] for _, r in observations)
    for index, row in roster_rows:
        metadata[row[key]].append((index, row))

    def log(side, pos, label, cause):
        excluded.append({"side": side, "record": pos, "id": label, "reason": cause})

    for number, row in observations:
        label = row[key]
        reasons = []
        extra_pos, extra = "", {}
        if missing(label):
            reasons.append("missing_id")
        elif frequency[label] != 1:
            reasons.append("duplicate_id")
        if spec["roster"] and not missing(label):
            matches = metadata.get(label, [])
            if not matches:
                reasons.append("unmatched")
            elif len(matches) > 1:
                reasons.append("ambiguous_roster")
            else:
                extra_pos, extra = matches[0]
        if group in row and group in extra and row[group] != extra[group]:
            reasons.append("arm_disagreement")
        arm = row.get(group, extra.get(group))
        if arm is not None and missing(arm):
            reasons.append("missing_arm")
        if qc:
            supplied = [data[qc] for data in (row, extra) if qc in data]
            if any(v.strip().casefold() not in pass_set for v in supplied):
                reasons.append("qc_fail")
        y = numeric(row[reading])
        if y is None:
            reasons.append("missing_reading" if missing(row[reading]) else "invalid_reading")
        if reasons:
            for reason in reasons:
                log("observation", number, label, reason)
        else:
            accepted.append({"id": label, "arm": arm, "value": y, "raw_value": row[reading],
                             "record": number, "roster_record": extra_pos})
    for number, row in roster_rows:
        label = row[key]
        if missing(label):
            log("roster", number, label, "missing_id")
        elif label not in frequency:
            log("roster", number, label, "unmatched")
        elif len(metadata[label]) > 1:
            log("roster", number, label, "duplicate_id")
    return accepted, excluded


def quantile(values, fraction):
    pos = (len(values)-1) * fraction
    floor = math.floor(pos)
    return values[floor] + (values[math.ceil(pos)] - values[floor]) * (pos-floor)


def mark_tails(accepted, fence):
    arms = sorted({r["arm"] for r in accepted})
    limits = {}
    for label in arms:
        values = sorted(r["value"] for r in accepted if r["arm"] == label)
        low, high = quantile(values, .25), quantile(values, .75)
        span = fence * (high-low)
        limits[label] = {"lower": low-span, "upper": high+span, "enabled": len(values) >= 4}
    for record in accepted:
        f = limits[record["arm"]]
        record["tail"] = bool(f["enabled"] and not f["lower"] <= record["value"] <= f["upper"])
    return arms, limits


def delimited(records, columns):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return stream.getvalue().replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def welch_pair(a, b, dist):
    diff = stat.fmean(a) - stat.fmean(b)
    u, v = stat.variance(a)/len(a), stat.variance(b)/len(b)
    if u + v == 0:
        return {"difference": diff, "t": None, "df": None, "p": None, "interval": None}
    se = math.sqrt(u + v)
    df = (u+v)**2 / (u*u/(len(a)-1) + v*v/(len(b)-1))
    half = float(dist.t.ppf(.975, df)) * se
    return {"difference": diff, "t": diff/se, "df": df, "ci_half_width": half,
            "p": float(2*dist.t.sf(abs(diff/se), df)), "interval": [diff-half, diff+half]}


def multiplicity(comparisons):
    ranked = sorted((item for item in comparisons if item["p"] is not None), key=lambda r: r["p"])
    total = len(comparisons)
    floor = 0
    for i, item in enumerate(ranked):
        floor = min(1, max(floor, item["p"] * (total-i)))
        item["holm"] = floor
    ceiling = 1
    for i, item in reversed(list(enumerate(ranked))):
        ceiling = min(ceiling, item["p"] * total/(i+1))
        item["bh"] = ceiling


def omnibus(groups, dist):
    n = [len(x) for x in groups]
    means = [stat.fmean(x) for x in groups]
    variances = [stat.variance(x) for x in groups]
    if any(v == 0 for v in variances):
        return {"method":"Welch ANOVA", "statistic":None, "df":None, "p":None,
                "limitation":"A group has zero variance."}
    k = len(groups)
    weights = [size/variance for size, variance in zip(n, variances)]
    total = sum(weights)
    avg = sum(w*m for w, m in zip(weights, means))/total
    correction = sum((1-w/total)**2/(size-1) for w, size in zip(weights, n))
    f = sum(w*(m-avg)**2 for w, m in zip(weights, means))/(k-1)
    f /= 1 + 2*(k-2)*correction/(k*k-1)
    df = (k*k-1)/(3*correction)
    return {"method":"Welch ANOVA", "statistic":f, "df":[k-1,df], "p":float(dist.f.sf(f, k-1, df))}


def infer(records, arms, dist):
    sets = [[r["value"] for r in records if r["arm"] == label] for label in arms]
    summaries = []
    for arm, seq in zip(arms, sets):
        varying = len(set(seq)) > 1
        summaries.append({"arm": arm, "n": len(seq), "mean": stat.fmean(seq) if seq else None,
                          "median": stat.median(seq) if seq else None,
                          "sd": stat.stdev(seq) if len(seq) >= 2 else None,
                          "shapiro_p": float(dist.shapiro(seq).pvalue) if dist is not None and varying and 3 <= len(seq) <= 5000 else None})
    result = {"n": len(records), "groups": summaries, "groups_by_arm": {g["arm"]: g for g in summaries},
              "contrast_direction": arms[0] + " - " + arms[1] if len(arms) == 2 else "omnibus",
              "levene_p": None, "pairs": [],
              "welch": {"p": None}, "rank": {"p": None}, "unavailable": []}
    if min(map(len, sets)) < 2:
        result["unavailable"].append("Fewer than two valid observations remain in an arm.")
        return result
    if dist is None:
        result["unavailable"].append("SciPy is unavailable. Only descriptive contrasts are reported.")
        for i, j in itertools.combinations(range(len(arms)), 2):
            result["pairs"].append({"left": arms[i], "right": arms[j], "holm": None, "bh": None,
                                    "difference": summaries[i]["mean"] - summaries[j]["mean"],
                                    "p": None, "interval": None, "df": None, "t": None})
        return result
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        p = float(dist.levene(*sets, center="median").pvalue)
    if math.isfinite(p):
        result["levene_p"] = p
    else:
        result["unavailable"].append("Median-centered Levene diagnostic is undefined.")
    if any(item["shapiro_p"] is None for item in summaries):
        result["unavailable"].append("Shapiro requires varying values, at least three and at most five thousand per arm.")
    for i, j in itertools.combinations(range(len(arms)), 2):
        comparison = welch_pair(sets[i], sets[j], dist)
        result["pairs"].append(dict(comparison, left=arms[i], right=arms[j], holm=None, bh=None))
    multiplicity(result["pairs"])
    if len(arms) == 2:
        result["welch"] = dict(result["pairs"][0], method="Welch t")
        a, b = sets
        if len(set(a+b)) == 1:
            result["rank"] = {"method":"Mann–Whitney U", "statistic":len(a)*len(b)/2,
                              "p":None, "rank_biserial":0.0}
            result["unavailable"].append("All ranks are tied.")
        else:
            rank = dist.mannwhitneyu(a, b, alternative="two-sided", method="auto")
            result["rank"] = {"method":"Mann–Whitney U", "statistic": float(rank.statistic),
                              "p":float(rank.pvalue), "rank_biserial":float(2*rank.statistic/(len(a)*len(b))-1)}
    else:
        result["welch"] = omnibus(sets, dist)
        if len({r["value"] for r in records}) == 1:
            result["rank"] = {"method":"Kruskal–Wallis", "p":None, "statistic":None}
            result["unavailable"].append("All ranks are tied.")
        else:
            h, p = dist.kruskal(*sets)
            result["rank"] = {"method":"Kruskal–Wallis", "statistic":float(h), "p":float(p)}
    if result["welch"]["p"] is None:
        result["unavailable"].append("Welch inference is undefined for these group variances.")
    return result


def comparisons(accepted, arms, limits):
    try:
        from scipy import stats
    except (ImportError, OSError):
        stats = None
    alternate = [row for row in accepted if not row["tail"]]
    primary, sensitivity = infer(accepted, arms, stats), infer(alternate, arms, stats)
    threshold = .05
    stability = {}
    for key in ("welch", "rank"):
        p, q = primary[key]["p"], sensitivity[key]["p"]
        stability[key] = ("unavailable" if p is None or q is None else
                          "same side of threshold" if (p < threshold) == (q < threshold)
                          else "crossed threshold")
    shifts = []
    for a, b in zip(primary["pairs"], sensitivity["pairs"]):
        left, right = a["difference"], b["difference"]
        shifts.append({"left":a["left"], "right":a["right"], "change":right-left,
                       "direction":"reversed" if left*right < 0 else
                                   "tied in one analysis" if (left == 0) != (right == 0) else
                                   "tied in both analyses" if left == right == 0 else "unchanged"})
    return {"primary": primary, "sensitivity": sensitivity, "stability": stability,
            "inference_available": stats is not None,
            "contrast_shifts":shifts,
            "cutoff": threshold, "fences": limits, "sensitivity_omissions": [
                {"id":r["id"], "arm":r["arm"], "reason":"outside_arm_iqr_fence"}
                for r in accepted if r["tail"]]}


def plot(records, arms, spec, analysis, work, table_hash):
    cache = file_in(work, "font-state")
    cache.mkdir(exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(cache)
    return companion("field_plots").response(records, arms, spec, analysis, table_hash)


def diagnostic_plots(records, table_hash, fit=None):
    return companion("field_plots").diagnostics(records, table_hash, fit or {})


def display(value):
    if value is None:
        return "unavailable"
    if isinstance(value, float):
        return format(value, ".10g")
    return str(value)


def substitute(template, metrics):
    residual = TOKEN.sub("", template)
    require(not re.search(r"\d|[{}]", residual), "Use metric tokens for all report numbers and braces", Hold)

    def insert(match):
        key = match[1]
        require(key in metrics, "Unknown metric " + key, Hold)
        return display(metrics[key])

    rendered = TOKEN.sub(insert, template)
    require("{{" not in rendered and "}}" not in rendered, "Unresolved template token", Hold)
    return rendered


def narrative(spec, analysis, counts):
    metrics = {**counts, "reading":spec["reading"], "unit":spec["unit"], "arm":spec["arm"],
               "cutoff":analysis["cutoff"], "fence":spec["fence"],
               "welch_stability":analysis["stability"]["welch"], "rank_stability":analysis["stability"]["rank"],
               "removed_n":len(analysis["sensitivity_omissions"])}
    metrics["contrast_direction"] = analysis["primary"]["contrast_direction"]
    lines = ["# {{reading}} by {{arm}}", "", spec["narrative"].strip(), "",
             "Contrast direction • {{contrast_direction}}.",
             "Input records = {{input_n}}. Retained = {{primary_n}}. Excluded observations = {{excluded_n}}.",
             "Roster exceptions = {{roster_exceptions}}. Response units are {{unit}}.", "",
             "The primary analysis retains all eligible observations. Sensitivity omits {{removed_n}} "
             "outside the within-arm quartiles extended by {{fence}} times the interquartile range.", ""]
    for phase, title in (("primary", "Primary analysis"), ("sensitivity", "Sensitivity analysis")):
        track = analysis[phase]
        metrics.update({phase+"_n": track["n"], phase+"_welch_p": track["welch"]["p"],
                        phase+"_rank_p": track["rank"]["p"], phase+"_levene_p":track["levene_p"]})
        lines.extend(["## " + title, "", "N = {{" + phase + "_n}}.", "",
                      "| Group | n | Mean | SD | Median | Shapiro p |", "| --- | --- | --- | --- | --- | --- |"])
        for i, group in enumerate(track["groups"]):
            prefix = phase + "_g" + str(i+1) + "_"
            for name, value in group.items():
                metrics[prefix+name] = value
            fields = ("arm", "n", "mean", "sd", "median", "shapiro_p")
            lines.append("| " + " | ".join("{{"+prefix+k+"}}" for k in fields) + " |")
        lines.extend(["", "Median-centered Levene p = {{" + phase + "_levene_p}}.",
                      track["welch"].get("method", "Welch") + " p = {{" + phase + "_welch_p}}.",
                      track["rank"].get("method", "Rank test") + " p = {{" + phase + "_rank_p}}."])
        for j, contrast in enumerate(track["pairs"]):
            prefix = phase + "_c" + str(j+1) + "_"
            for key in ("left", "right", "difference", "holm", "bh"):
                metrics[prefix + key] = contrast[key]
            limits = contrast["interval"] or [None, None]
            metrics[prefix + "lower"], metrics[prefix + "upper"] = limits
            metrics["confidence"] = "95%"
            lines.append(("{{@left}} minus {{@right}} has a mean difference of {{@difference}} "
                          "({{confidence}} unadjusted CI {{@lower}} to {{@upper}}). "
                          "Holm p = {{@holm}}. BH q = {{@bh}}.").replace("@", prefix))
        lines.extend(track["unavailable"] + [""])
    lines += ["## Comparison", "", "At the prespecified threshold of {{cutoff}}, Welch results were "
              "classified as {{welch_stability}} and rank results as {{rank_stability}}."]
    for i, shift in enumerate(analysis["contrast_shifts"], 1):
        prefix = "shift_c" + str(i) + "_"
        metrics.update({prefix + k:v for k,v in shift.items()})
        lines.append(("The difference between {{@left}} and {{@right}} changed by {{@change}} "
                      "{{unit}}. Direction was {{@direction}}.").replace("@", prefix))
    lines += ["",
              "Rank tests compare distributions. Median shifts require additional shape assumptions.",
              "A nonsignificant result cannot establish equivalence. This comparison assumes independent units.",
              "The sensitivity run does not replace the primary estimate.", ""]
    return metrics, substitute("\n".join(lines), metrics).encode("utf-8")


def verify_independently(raw, work, out, names, products, published):
    checker = companion("recheck_harvest")
    with crop_workspace() as tmp:
        audit = Path(tmp).resolve()
        for kind, data in products.items():
            content = file_in(out, names[kind]).read_bytes() if kind in published else data
            persist(file_in(audit, names[kind]), content)
        try:
            checker.verify(raw, work, audit)
        except Exception as exc:
            raise Hold("Independent verification failed. " + str(exc)) from exc


class StudyChain:
    """Append five immutable stage summaries. Replay compares exact content without repairing it."""

    def __init__(self, work, spec, sources, verifying):
        self.work = work
        self.verifying = verifying
        self.run = fingerprint(encoded({"sources": sources, "plan": spec}))
        self.previous = self.run

    def record(self, stage, **evidence):
        content = encoded({"stage": stage, "run": self.run, "previous_sha256": self.previous,
                           "evidence": evidence})
        path = file_in(self.work, "checkpoints/" + self.run + "/" + stage + ".json")
        if path.exists() or self.verifying:
            require(path.is_file() and path.read_bytes() == content, "Checkpoint changed or missing " + stage, Hold)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                handle.write(content)
        self.previous = fingerprint(content)


def prepare(tables, raw, spec):
    """Apply only declared projections and sequential formulas to the chosen observation source."""
    tables = dict(tables)
    origin = spec["observations"]
    key = pair(origin)
    query = spec.get("sql", origin.get("sql"))
    if "sql" in spec and "sql" in origin and spec["sql"] != origin["sql"]:
        raise ValueError("Declare one SQL projection")
    if query:
        fields, rows = inputs.select_rows(file_in(raw, origin["file"]), query)
        tables[key] = fields, [(i, dict(zip(fields, row))) for i, row in rows]
    require(key in tables, "Unknown observation source")
    if spec.get("roster") and spec["roster"].get("sql"):
        roster = spec["roster"]
        fields, rows = inputs.select_rows(file_in(raw, roster["file"]), roster["sql"])
        tables[pair(roster)] = fields, [(i, dict(zip(fields, row))) for i, row in rows]
    if spec.get("derive"):
        child = pair(spec["roster"]) if spec.get("cardinality") == "1:m" and spec.get("roster") else key
        source_fields = set(tables[child][0])
        for other, (fields, rows) in list(tables.items()):
            if other == child or (not query and set(fields) == source_fields):
                tables[other] = inputs.derive(fields, rows, spec["derive"], UNKNOWN)
    return tables


def cleaning_columns(spec):
    result = []
    for rule in spec.get("cleaning_steps", []):
        if "bin" in [rule.get(k) for k in ("type", "step", "action", "method", "op")]:
            result.append(inputs.bin_name(rule, rule.get("column", "")))
        if "impute" in [rule.get(k) for k in ("type", "step", "action", "method", "op")]:
            result.extend("imputed_" + k for k in rule.get("columns", [rule.get("column", "")]))
    return result


def append_cleaned(included, observed, spec, columns):
    """Carry the measured edits and generated flags through to the released per-question rows."""
    if not spec.get("cleaning_steps"):
        return
    lookup = dict(observed)
    changed = cleaning_columns(spec)
    for rule in spec["cleaning_steps"]:
        if any(x in ("impute", "winsorize") for x in (rule.get(k) for k in ("action", "type", "step", "method", "op"))):
            changed.extend(rule.get("columns", [rule.get("column")]))
    for c in dict.fromkeys(changed):
        alias = c if c not in columns else "cleaned_" + c
        while alias in columns:
            alias = "cleaned_" + alias
        columns.append(alias)
        for row in included:
            row[alias] = lookup[row["record"]].get(c, "")


def wide_table(tables, observed, roster, spec, intake, approved=None):
    """Keep source units before question-specific complete-case and subgroup decisions."""
    child = tables[pair(spec["observations"])]
    parent = tables[pair(spec["roster"])] if spec.get("roster") else ([], [])
    if spec.get("cardinality") == "1:m":
        child, parent = parent, child
    columns, extra, source = inputs.wide_layout(child[0], parent[0], spec)
    original, parents = dict(child[1]), dict(parent[1])
    key, qc = spec["identity"], spec["quality"]
    passed = {v.strip().casefold() for v in spec["pass_values"]}
    metadata = defaultdict(list)
    for pos, row in roster:
        metadata[row[key]].append(pos)
    counts = Counter(row[key] for _, row in observed)
    visits = any(q.get("time") for q in field.plans(spec).values())
    rows = []
    for pos, row in observed:
        label = row[key]
        if approved is not None and pos not in approved:
            continue
        if missing(label) or (not visits and counts[label] != 1):
            continue
        if spec["roster"] and len(metadata[label]) != 1:
            continue
        other = parents[metadata[label][0]] if spec["roster"] else {}
        if qc and any(r[qc].strip().casefold() not in passed for r in (row, other) if qc in r):
            continue
        if spec["arm"] in row and spec["arm"] in other and row[spec["arm"]] != other[spec["arm"]]:
            continue
        values = {k: v for k, v in row.items() if k is not None}
        if key is not None:
            values[key] = original[pos][key]
        values.update({alias: other[col] for alias, col in extra.items()})
        if source:
            values[source] = pos
        rows.append(values)
    intake.update(cleaned_rows=len(rows), cleaned_columns=columns)
    return delimited(rows, columns)


def report_source(work, spec):
    if "report_template" not in spec:
        return None
    name = delivery.contract_name(spec["report_template"])
    require(name == spec["report_template"] and name.lower().endswith(".md"), "Use a scratch-relative Markdown template")
    path = file_in(work, name)
    require(path.is_file(), "Missing report_template " + name)
    data = path.read_bytes()
    require(data.strip() and not data.startswith(b"\xef\xbb\xbf") and b"\r" not in data,
            "Use a nonempty UTF-8 LF Markdown template")
    return data.decode("utf-8")


def figure_links(names, products, allowed, plans):
    """Resolve links against the primary published Markdown file, including alias-only contracts."""
    visible = {k: n for k, n in names.items() if (allowed is None or n in allowed)}
    report = next((n for k, n in visible.items() if delivery.output_role(k) == "findings"), names["findings"])
    paths = {k: posixpath.relpath(n, posixpath.dirname(report) or ".") for k, n in visible.items()
             if (k in products or delivery.output_role(k) in products) and n.lower().endswith((".png", ".svg"))}
    preferred = {}
    for name in plans:
        for ext in ("png", "svg"):
            key = f"figure:{name}:{ext}"
            if key in paths:
                preferred[name] = paths[key]
                break
    return preferred, sorted(paths.values())


def report_stage(chain, products, article, intake, template, suffix=""):
    products["findings"] = article
    products["reconciliation"] = encoded(intake)
    chain.record("05-report" + suffix, reconciliation=fingerprint(products["reconciliation"]),
                 values=fingerprint(products["values"]), report=fingerprint(article),
                 report_template=template)


def render_figures(products, notes, data, arms, layout, analysis, work, digest, fit=None):
    try:
        products["svg"], products["png"] = plot(data, arms, layout, analysis, work, digest)
        products["diagnostics_svg"], products["diagnostics_png"] = diagnostic_plots(data, digest, dict(fit or {}, _agricultural=layout["_agricultural"]))
        if products["png"] is None or products["diagnostics_png"] is None:
            notes.append("Matplotlib/Pillow unavailable. SVG retained, PNG omitted.")
    except (ImportError, Hold, UserWarning) as exc:
        notes.append(str(exc))
    for key in list(products):
        if products[key] is None:
            del products[key]


def test_bundle(raw, tables, spec, work, fingerprints, verifying, chain, plans, render, names, allowed, template):
    source, roster = pair(spec["observations"]), spec["roster"]
    hdr, observed = tables[source]
    roster_fields, metadata = tables[pair(roster)] if roster else ([], [])
    require(not roster or pair(roster) != source, "Choose a separate keyed roster")
    join = spec.get("join_key", spec["identity"])
    require((join is None and not roster) or (join in hdr and (not roster or join in roster_fields)), "Missing observation or roster key")
    require(not spec["quality"] or spec["quality"] in hdr + roster_fields, "Unknown QC column")
    intake = {"selected": spec["observations"], "metadata": roster, "measurement_rows": len(observed),
              "roster_rows": len(metadata), "sql": spec.get("sql", spec["observations"].get("sql")),
              "derive": spec.get("derive", {})}
    second_sources = {pair(plan["after_source"]) for plan in plans.values() if "after_source" in plan}
    intake["mirrors"] = crosscheck.compare_tables(tables, spec, inputs, second_sources)
    observed, metadata, join_info = field.linked_units(observed, metadata, spec, missing)
    if join_info:
        intake["join"] = join_info
    chain.record("01-intake", alignment=fingerprint(encoded(intake)), sources=fingerprints)
    populations, tests, rejected, included, notes = {}, {}, [], [], []
    metrics = {"input_n": len(observed), "mirror_n": len(intake["mirrors"])}
    observed, intake["cleaning_ledger"], removed = inputs.clean(observed, spec)
    rejected.extend(dict(entry, test="all") for entry in removed)
    intake["funnels"] = {}
    for name, plan in plans.items():
        mode = plan["method"]
        if mode in field.PAIRED:
            require("before" in plan and "after" in plan, "Declare before and after")
        else:
            require(not {"time", "after_source", "before", "after"} & plan.keys(),
                    "Visit settings require a paired method")
        if mode == "ols":
            require(plan.get("predictors"), "List quantitative OLS predictors")
        if mode not in field.UNGROUPED:
            require(plan.get("arm", spec["arm"]), "Declare a treatment column")
        second = None
        if "after_source" in plan:
            feed = plan["after_source"]
            require(pair(feed) != source or feed.get("sql"), "Select a distinct follow-up source")
            if feed.get("sql"):
                columns, cells = inputs.select_rows(file_in(raw, feed["file"]), feed["sql"])
                second = [(i, dict(zip(columns, row))) for i, row in cells]
            else:
                second = tables[pair(feed)][1]
        data, log, details = field.selection(spec, plan, observed, metadata, second, numeric, missing)
        result = field.fit(plan, data, details, omnibus)
        result["unit"] = plan.get("unit") or spec.get("units", {}).get(result["reading"], spec["unit"])
        intake["funnels"][name] = inputs.funnel(observed, log)
        if result.get("warning"):
            notes.append(name + " " + result["warning"])
        tests[name], populations[name] = result, data
        for row in data:
            flat = dict(row, test=name)
            if "x" in flat:
                flat["x"] = json.dumps(flat["x"], allow_nan=False)
            included.append(flat)
        rejected.extend(dict(row, test=name) for row in log)
        for key, value in result.items():
            if value is None or isinstance(value, (float, int, str)):
                metrics[name + "_" + key] = value
    primary = next(iter(tests))
    plotted = spec.get("plot_test", primary)
    metrics.update(primary_n=tests[primary]["n"], primary_p=tests[primary]["p"], plot_test=plotted,
                   excluded_n=len(removed) + len({(row["side"], row["record"]) for row in rejected if row["test"] == primary}))
    members = {name: t["members"] for name, t in tests.items()}
    columns = ["test", "record", "after_record", "id", "arm", "before", "after", "value", "x", "tail"]
    append_cleaned(included, observed, spec, columns)
    analyzed = delimited(included, columns)
    products = {"analyzed": analyzed, "exclusions": delimited(rejected, ["test", "side", "record", "id", "reason"]),
                "members": encoded(members), "exclusion_details": encoded(rejected)}
    products["cleaned"] = wide_table(tables, observed, metadata, spec, intake)
    chain.record("02-screening", accepted=fingerprint(analyzed), cleaned=fingerprint(products["cleaned"]),
                 exclusions=fingerprint(encoded(rejected)))
    table_hash = fingerprint(analyzed)
    analysis = {"tests": tests, "plot_test": plotted, "primary_test": primary, "table_sha256": table_hash,
                "unit": spec["unit"], "plot_members": members[plotted]}
    products["contrasts"] = encoded(analysis)
    chain.record("03-analysis", contrasts=fingerprint(products["contrasts"]))
    agricultural = field.agricultural(spec, hdr + roster_fields)
    for name, fit in tests.items():
        keys = [f"figure:{name}:{ext}" for ext in ("svg", "png")]
        publish = [k for k in keys if k in names and (allowed is None or names[k] in allowed)]
        if not render or (not publish and name != plotted):
            continue
        data = populations[name]
        method = fit["method"]
        layout = dict(spec, reading=fit["reading"], unit=fit["unit"], figure_title=name,
                      arm=plans[name].get("arm", spec["arm"]), _agricultural=agricultural)
        if method in field.PAIRED:
            layout.update(arm="Paired change", reading="Difference")
        if method in field.BINARY:
            layout.update(reading="Event", unit="0 / 1")
        if method == "ols":
            layout.update(arm="Complete cases")
        arms = fit.get("levels", ["After - before"])
        if name == plotted:
            render_figures(products, notes, data, arms, layout, fit, work, table_hash, fit)
            pair_bytes = products.get("svg"), products.get("png")
        else:
            pair_bytes = plot(data, arms, layout, fit, work, table_hash)
        for k, image in zip(keys, pair_bytes):
            if k in publish and image is not None:
                products[k] = image
    chain.record("04-figure", table_sha256=table_hash, test=plotted, members=members[plotted],
                 files={k: fingerprint(v) for k, v in products.items() if k.endswith(("svg", "png"))})
    links, figures = figure_links(names, products, allowed, plans)
    article = field.report(spec, tests, metrics, substitute, agricultural, links)
    products["values"] = encoded(metrics)
    intake.update(crosscheck.evaluate(raw, file_in, inputs, spec, intake["mirrors"], metrics, analysis))
    article += delivery.audit_report(spec, intake, rejected, display)
    article = reporting.finish(article, template, metrics, analysis, intake, figures, agricultural)
    report_stage(chain, products, article, intake, template)
    return products, metrics, [], chain.previous, notes


def seal_replay(products, names, allowed, spec, hashes, template, tail, values):
    products["spec"] = ordered_spec(spec)
    delivery.bind_copies(names, products)
    expected = {names[k]: fingerprint(data) for k, data in products.items() if allowed is None or names[k] in allowed}
    products["reproduce"] = reproduce(spec, hashes, template, tail, values, expected)
    delivery.bind_copies(names, products)


def reproduce(spec, hashes, template=None, expected_tail=None, values=None, expected=None):
    content = '''import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description="Replay the approved study and compare its source and output bytes.")
parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
parser.add_argument("--source", "--input", type=Path, default=Path("/input"))
parser.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
parser.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
args = parser.parse_args()
home = args.kit_home if (args.kit_home / "engine").is_dir() else Path(".")
entry = home / "engine" / "harvest_trace.py"
import importlib.util
loader = importlib.util.spec_from_file_location("study_replay", entry)
core = importlib.util.module_from_spec(loader)
loader.loader.exec_module(core)
raw, work, out = [core.delivery.safe_root(p, directory=True) for p in (args.source, args.scratch, args.publish)]
if not (core.delivery.disjoint(raw, work) and core.delivery.disjoint(raw, out) and core.delivery.disjoint(work, out)):
    raise SystemExit("Choose separate replay directories")
if core.snapshot(raw) != EXPECTED:
    raise SystemExit("Original sources have changed")
def restore(name, content):
    path = core.file_in(work, name)
    if path.exists() and path.read_bytes() != content:
        raise SystemExit("Use a fresh replay directory: " + name)
    core.persist(path, content)
    return path
plan = restore("study_spec.json", PLAN)
if TEMPLATE is not None:
    restore(json.loads(PLAN)["report_template"], TEMPLATE)
extra = ["--finalize-values", restore("contract_values.json", MAPPING)] if MAPPING is not None else []
flags = ["-B", "-S"] if NO_SITE else ["-B"]
subprocess.run([sys.executable, *flags, str(entry), "run", "--spec", plan, "--source", raw,
                "--scratch", work, "--publish", out, *extra], check=True)
if TAIL and json.loads((args.scratch / "study-edition.json").read_bytes())["checkpoint_sha256"] != TAIL:
    raise SystemExit("The replay diverged from the released checkpoints")
for name, checksum in ARTIFACTS.items():
    if hashlib.sha256((args.publish / name).read_bytes()).hexdigest() != checksum:
        raise SystemExit("The replay changed " + name)
'''
    constants = {"NO_SITE": bool(sys.flags.no_site), "EXPECTED": dict(sorted(hashes.items())), "PLAN": ordered_spec(spec),
                 "TEMPLATE": template.encode("utf-8") if template is not None else None, "TAIL": expected_tail,
                 "MAPPING": encoded(values) if values else None, "ARTIFACTS": dict(sorted((expected or {}).items()))}
    header = "".join(key + " = " + repr(value) + "\n" for key, value in constants.items())
    return (header + content).encode("utf-8")


def ordered_spec(spec):
    # A mapping of derived features can refer to earlier features in insertion order.
    return (json.dumps(spec, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def whitelist(case, spec):
    return delivery.permitted(case, spec, field.plans(spec))


def bundle(raw, tables, spec, work, fingerprints, verifying, render, names=None, allowed=None, template=None):
    chain = StudyChain(work, spec, fingerprints, verifying)
    plans = field.plans(spec)
    names = names or published_names(spec, work)
    if plans:
        return test_bundle(raw, tables, spec, work, fingerprints, verifying, chain, plans, render, names, allowed, template)
    limitations, notes = [], []
    require(spec["arm"], "Set arm or declare a paired test or OLS")
    intake, differences, observations, roster = reconcile(tables, spec)
    if not verifying:
        persist(file_in(work, "alignment.json"), intake)
    else:
        require(load(file_in(work, "alignment.json")) == intake, "Source alignment changed", Hold)
    if differences:
        raise MirrorHold(intake, differences)
    chain.record("01-intake", alignment=fingerprint(encoded(intake)), sources=fingerprints)
    original_n = len(observations)
    observations, intake["cleaning_ledger"], removed = inputs.clean(observations, spec)
    accepted, excluded = quality_filter(observations, roster, spec)
    intake["funnels"] = {"all": inputs.funnel(observations, excluded)}
    excluded = removed + excluded
    arms, limits = mark_tails(accepted, spec["fence"])
    rejection_bytes = delimited(excluded, ["side", "record", "id", "reason"])
    if not verifying:
        persist(file_in(work, "qc-review.csv"), rejection_bytes)
    else:
        require(file_in(work, "qc-review.csv").read_bytes() == rejection_bytes, "QC ledger changed", Hold)
    require(2 <= len(arms), "Select a study with at least two eligible arms", Hold)
    observed_exclusions = {e["record"] for e in excluded if e["side"] == "observation"}
    roster_exclusions = {e["record"] for e in excluded if e["side"] == "roster"}
    require(len(observed_exclusions) + len(accepted) == original_n, "Row-count discrepancy", Hold)
    require(min(Counter(r["arm"] for r in accepted).values()) >= 2,
            "Primary contrasts require at least two independent records in each group", Hold)
    counts = {"input_n":original_n, "excluded_n":len(observed_exclusions),
              "roster_exceptions":len(roster_exclusions), "mirror_n":len(intake["mirrors"])}
    intake.update(counts)
    intake["reason_counts"] = dict(Counter(e["reason"] for e in excluded))
    columns = ["id", "arm", "value", "raw_value", "record", "roster_record", "tail"]
    append_cleaned(accepted, observations, spec, columns)
    analyzed = delimited(accepted, columns)
    table_hash = fingerprint(analyzed)
    cleaned = wide_table(tables, observations, roster, spec, intake, {r["record"] for r in accepted})
    chain.record("02-screening", accepted=table_hash, cleaned=fingerprint(cleaned),
                 exclusions=fingerprint(rejection_bytes), counts=counts)
    analyses = comparisons(accepted, arms, limits)
    members = {}
    for phase in ("primary", "sensitivity"):
        track = analyses[phase]
        active = [r for r in accepted if phase == "primary" or not r["tail"]]
        track["members"] = [r["id"] for r in active]
        for method in ("welch", "rank"):
            track[method]["members"] = track["members"]
            members[phase + "_" + method] = track["members"]
        for ordinal, pairwise in enumerate(track["pairs"], 1):
            pairwise["members"] = [r["id"] for r in active if r["arm"] in
                                   (pairwise["left"], pairwise["right"])]
            members[f"{phase}_c{ordinal}"] = pairwise["members"]
    analyses["plot_members"] = analyses["primary"]["members"]
    analyses["table_sha256"] = table_hash
    analyses["unit"] = spec["unit"]
    analyses["response"] = spec["reading"]
    suffix = ""
    if not analyses["inference_available"]:
        limitations.append("SciPy is unavailable. Counts and descriptive contrasts were retained without inference.")
        suffix = "-descriptive"
    chain.record("03-analysis" + suffix, contrasts=fingerprint(encoded(analyses)))
    products = {"cleaned": cleaned, "analyzed": analyzed, "exclusions": rejection_bytes,
                "contrasts": encoded(analyses)}
    products["members"] = encoded(members)
    products["exclusion_details"] = encoded([dict(row, test="all") for row in excluded] +
        [dict(row, test="sensitivity") for row in analyses["sensitivity_omissions"]])
    agricultural = field.agricultural(spec, intake["cleaned_columns"])
    if render:
        render_figures(products, notes, accepted, arms, dict(spec, _agricultural=agricultural), analyses, work, table_hash)
    chain.record("04-figure" + suffix, table_sha256=table_hash, limitations=limitations,
                 files={k: fingerprint(products[k]) for k in ("svg", "png", "diagnostics_svg", "diagnostics_png") if k in products})
    metrics, article = narrative(spec, analyses, counts)
    intake.update(crosscheck.evaluate(raw, file_in, inputs, spec, intake["mirrors"], metrics, analyses))
    article += delivery.audit_report(spec, intake, excluded, display)
    products["values"] = encoded(metrics)
    _, figures = figure_links(names, products, allowed, {})
    article = reporting.finish(article, template, metrics, analyses, intake, figures, agricultural)
    report_stage(chain, products, article, intake, template, suffix)
    return products, metrics, limitations, chain.previous, notes


def published_names(spec, out, required=()):
    names = delivery.publication_map(spec.get("outputs", {}), required, field.plans(spec))
    for name in names.values():
        file_in(out, name)
    return names


def inspect_delivery(out, names, products, spec, template=None, allowed=None):
    for kind in products:
        name = names[kind]
        actual = file_in(out, name)
        require(actual.is_file() and actual.read_bytes() == products[kind], "Altered or absent " + name, Hold)
    if field.plans(spec) or not {"values", "contrasts", "analyzed", "findings"} <= products.keys():
        return
    values = load(file_in(out, names["values"]))
    tests = load(file_in(out, names["contrasts"]))
    table = file_in(out, names["analyzed"])
    require(fingerprint(table.read_bytes()) == tests["table_sha256"], "Analysis lineage mismatch", Hold)
    with table.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for phase in ("primary", "sensitivity"):
        active = [r for r in rows if phase == "primary" or r["tail"] == "False"]
        require(values[phase+"_n"] == len(active) == tests[phase]["n"], "Drift in "+phase+" count", Hold)
        for group in tests[phase]["groups"]:
            nums = [float(r["value"]) for r in active if r["arm"] == group["arm"]]
            require(len(nums) == group["n"] and
                    (not nums or math.isclose(math.fsum(nums)/len(nums), group["mean"], rel_tol=1e-12)),
                    "Group mean or prevalence drift", Hold)
    counts = {k: values[k] for k in ("input_n", "excluded_n", "roster_exceptions", "mirror_n")}
    metrics, article = narrative(spec, tests, counts)
    if "reconciliation" in products and "exclusion_details" in products:
        article += delivery.audit_report(spec, json.loads(products["reconciliation"]),
                                         json.loads(products["exclusion_details"]), display)
        intake = json.loads(products["reconciliation"])
        _, figures = figure_links(names, products, allowed, {})
        article = reporting.finish(article, template, metrics, tests, intake, figures,
                                   field.agricultural(spec, intake["cleaned_columns"]))
        require(article == products["findings"], "Report drift", Hold)
    require(encoded(metrics) == encoded(values), "Metric drift", Hold)


def run(args):
    raw, work, out = (path.resolve() for path in (args.source, args.scratch, args.publish))
    private_stage = getattr(args, "integrated", False) and out.parent == work
    require(delivery.disjoint(raw, work) and delivery.disjoint(raw, out) and
            (private_stage or delivery.disjoint(work, out)), "Separate all three directories")
    case = load(file_in(raw, "case.json"))
    if getattr(args, "approved", None) is not None and args.stage == "init":
        case = dict(case, study=args.approved)
    fields, required = contract(case.get("output_contract", {}))
    required.update(delivery.requirements({"required_files": case.get("required_files", [])})[1])
    result = dict.fromkeys(fields)
    result.update(case_id=case["case_id"], status="partial", issues=[], warnings=[], artifacts={}, estimates={})
    verifying = args.stage == "verify"
    proposed = file_in(work, "study_spec.json")
    rules = load(proposed) if args.stage != "init" and proposed.is_file() else case.get("study", {})
    allowed = whitelist(case, rules)
    receipt = file_in(out if allowed is None or "result.json" in allowed else work, "result.json")
    release = delivery.Receipt(receipt, result, required, persist, case.get("output_contract"))
    release.publish_root = out
    if not verifying:
        release.save()
    try:
        task = delivery.read_text(file_in(raw, "task.md"))
        fingerprints = snapshot(raw)
        release.sources = fingerprints
        audit = file_in(work, "sources.json")
        lock = file_in(work, "study_spec.json")
        seal = file_in(work, "study-edition.json")
        if args.stage != "init":
            require(load(audit)["sha256"] == fingerprints, "Source changed after intake", Hold)
        tables = catalog(raw, fingerprints, rules)
        if args.stage == "init":
            if case.get("study", {}).get("observations"):
                tables = prepare(tables, raw, case["study"])
            profiles = survey(tables)
            persist(audit, {"sha256":fingerprints, "tables":profiles, "task":task})
            spec = getattr(args, "approved", None) or propose(tables, profiles, case, raw)
            validate(spec)
            published_names(spec, out, required)
            persist(lock, ordered_spec(spec))
            require(snapshot(raw) == fingerprints, "Inputs changed during intake", Hold)
            release.save()
            return 0
        spec = field.normalize(load(lock))
        validate(spec)
        names = published_names(spec, out, required)
        if verifying:
            # Detect a missing or edited release before spending time rendering fresh figures.
            # Matching bytes still require the independent raw reconstruction below.
            recorded = load(seal)
            for filename, digest in recorded["artifacts"].items():
                released = file_in(out, filename)
                require(released.is_file() and fingerprint(released.read_bytes()) == digest,
                        "Altered or absent " + filename, Hold)
        gaps = required - set(names.values()) - {"result.json"}
        if gaps and not getattr(args, "integrated", False):
            raise Hold("Assign output names for " + ", ".join(sorted(gaps)))
        if gaps:
            result["issues"].append("Unmapped required files: " + ", ".join(sorted(gaps)))
        require(set(spec.get("responses", {})) <= fields - {"case_id","status","issues","artifacts","estimates","N","checkpoint_sha256","warnings"},
                "Only additional contracted fields can be supplied manually")
        delivery.protect(spec.get("responses", {}))
        result.update(spec.get("responses", {}))
        allowed = whitelist(case, spec)
        if allowed is not None:
            if required - allowed:
                message = "Required files outside allowed_files: " + ", ".join(sorted(required - allowed))
                require(getattr(args, "integrated", False), message, Hold)
                result["issues"].append(message)
            for name in allowed:
                file_in(out, name)
            unexpected = [f for f in snapshot(out) if f not in allowed]
            require(not unexpected, "Files outside allowed_files: " + ", ".join(unexpected), Hold)
        render = allowed is None or any(delivery.output_role(k).endswith(("svg", "png"))
                                        and n in allowed for k, n in names.items())
        tables = prepare(tables, raw, spec)
        headings = list(tables[pair(spec["observations"])][0])
        if spec.get("roster"):
            require(pair(spec["roster"]) in tables, "Unknown roster")
            headings += tables[pair(spec["roster"])][0]
        spec = field.study_defaults(spec, headings, case.get("units"))
        if case.get("units"):
            spec.setdefault("units", case["units"])
        validate(spec)
        template = report_source(work, spec)
        complete, values, limitations, tail, notes = bundle(raw, tables, spec, work, fingerprints, verifying,
                                                            render, names, allowed, template)
        supplied_values = delivery._CONTEXT["values"] if delivery._CONTEXT else {}
        for key in set(supplied_values) & (values.keys() | {"N"}):
            actual = values["primary_n"] if key == "N" else values[key]
            require(encoded(supplied_values[key]) == encoded(actual), "Metric override: " + key)
        replay_values = recorded.get("replay_values", {}) if verifying else supplied_values
        seal_replay(complete, names, allowed, spec, fingerprints, template, tail, replay_values)
        evidence = json.loads(complete["reconciliation"])
        result.update({k: evidence[k] for k in ("metrics_reconciled", "reconciliation_checks")})
        for check in evidence["reconciliation_checks"]:
            if check["status"] != "matched":
                result["issues" if check["required"] else "warnings"].append(check["message"])
        products = {k: data for k, data in complete.items() if allowed is None or names[k] in allowed}
        require(products or allowed is not None and "result.json" in allowed,
                "No deliverable permitted by allowed_files", Hold)
        result["warnings"].extend(notes)
        result["checkpoint_sha256"] = tail
        result["issues"].extend(limitations)
        result["N"] = values["primary_n"]
        result["estimates"] = {k:values[k] for k in ("primary_n","primary_welch_p","primary_rank_p",
                               "sensitivity_n","sensitivity_welch_p","sensitivity_rank_p",
                               "welch_stability","rank_stability","excluded_n") if k in values}
        if field.plans(spec):
            result["estimates"] = values.copy()
        for key in fields & values.keys():
            if key in spec["responses"]:
                require(encoded(spec["responses"][key]) == encoded(values[key]), "Metric override: "+key)
            result[key] = values[key]
        unresolved = [key for key in sorted(fields) if key not in release.optional and result[key] is None and key not in values]
        require(not unresolved, "Unanswered result fields: "+", ".join(unresolved), Hold)
        result["artifacts"] = {names[k]:fingerprint(data) for k,data in products.items()}
        edition = {"configuration":fingerprint(encoded(spec)), "artifacts":result["artifacts"],
                   "intake":fingerprint(encoded(fingerprints)), "checkpoint_sha256":tail}
        require(snapshot(raw) == fingerprints, "Input mutation during study", Hold)
        release.expected.update(result["artifacts"])
        if not products:
            release.expected.add("result.json")
        if limitations:
            release.expected.update(name for name in names.values() if allowed is None or name in allowed)
        release.unavailable.update(((release.expected | required) - result["artifacts"].keys()) - {"result.json"})
        edition.update(unavailable=sorted(release.unavailable), replay_values=replay_values)
        if getattr(args, "integrated", False):
            context = delivery._CONTEXT
            context["details"] = {"cleaned_rows": evidence["cleaned_rows"], "cleaned_columns": evidence["cleaned_columns"]}
            analysis = json.loads(complete["contrasts"])
            tests = {name: analysis["tests"][name] for name in field.plans(spec)}
            if not tests:
                tests = {f"{phase}_{method}": dict(analysis[phase][method], n=analysis[phase]["n"])
                         for phase in ("primary", "sensitivity") for method in ("welch", "rank")}
            def brief(name, fit):
                candidates = [f"figure:{name}:{ext}" for ext in ("png", "svg")]
                if name == analysis.get("plot_test", "primary_welch"):
                    candidates.extend(k for k in products if delivery.output_role(k) in ("png", "svg"))
                selected = next((names[k] for k in candidates if k in products), None)
                return {"method": fit.get("method", name), "n": fit["n"], "p": fit["p"], "figure": selected}
            context["details"]["tests"] = {k: brief(k, v) for k, v in tests.items()}
        if verifying:
            require(load(seal) == edition, "Specification or evidence changed since build", Hold)
            release.refresh()
            if not result["all_present"] and not result["issues"]:
                result["issues"].append("Missing or empty output: " + ", ".join(result["missing_files"]))
                release.refresh()
            previous = delivery.original(load(receipt))
            require(previous.get("status") in ("partial", "completed"), "Invalid result status", Hold)
            previous["status"] = "partial"
            require(encoded(previous) == encoded(result), "Edited result fields", Hold)
            inspect_delivery(out, names, products, spec, template, allowed)
            if result["all_present"] or getattr(args, "integrated", False):
                verify_independently(raw, work, out, names, complete, products)
            if result["all_present"] and not limitations and result["metrics_reconciled"]:
                result["status"] = "completed"
        else:
            for kind, data in products.items():
                persist(file_in(out, names[kind]), data)
            persist(seal, edition)
        absent_on_disk = release.save(final=True)
        if not result["metrics_reconciled"] and not verifying and result["all_present"] and not limitations:
            return 0  # The partial edition was built. Only verify/finalize can certify it.
        return int(bool(absent_on_disk or limitations or not result["metrics_reconciled"]))
    except MirrorHold as exc:
        intake = exc.intake
        evidence = crosscheck.evaluate(raw, file_in, inputs, {}, intake["mirrors"], {}, {})
        intake.update(evidence)
        result.update(evidence)
        result["issues"].append(str(exc))
        result["issues"].extend(item["message"] for item in evidence["reconciliation_checks"]
                                if item["required"] and item["status"] != "matched")
        if not verifying:
            partial = {"reconciliation": encoded(intake), "findings": delivery.audit_report(spec, intake, [], display)}
            delivery.bind_copies(names, partial)
            for role, data in partial.items():
                name = names[role]
                if allowed is None or name in allowed:
                    persist(file_in(out, name), data)
                    result["artifacts"][name] = fingerprint(data)
            release.expected.update(result["artifacts"])
        release.save()
        raise
    except Exception as exc:
        result["issues"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def template_text(path):
    path = delivery.safe_root(path)
    require(path.is_file() and path.suffix.lower() == ".md", "Select a regular Markdown template")
    text = path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    require(text.strip(), "Empty report_template")
    return text


def bind_template(work, plan, path):
    text = template_text(path)
    name = "report_template.md"
    persist(file_in(work, name), text.encode("utf-8"))
    return dict(plan, report_template=name)


def summary(data, details, error=None):
    decision = data.get("output_contract_check", {})
    issues = list(data.get("issues", []))
    for key, label in (("missing_fields", "Missing required fields"), ("invalid_fields", "Invalid fields"),
                       ("missing_files", "Missing required files")):
        if decision.get(key):
            issues.append(label + ": " + ", ".join(decision[key]))
    if error:
        issues.append(error)
    valid = bool(data.get("contract_valid") and data.get("status") == "completed" and not issues)
    answer = {"status": "completed" if valid else "partial", "contract_valid": valid,
              "metrics_reconciled": data.get("metrics_reconciled"), "N": data.get("N"),
              "cleaned_rows": None, "cleaned_columns": [], "tests": {}, **details,
              "needs_agent_mapping": decision.get("needs_agent_mapping", []),
              "missing_files": data.get("missing_files", []), "artifacts": sorted(data.get("artifacts", {})),
              "warnings": data.get("warnings", []), "issues": list(dict.fromkeys(issues))}
    print(json.dumps(answer, ensure_ascii=True, allow_nan=False, separators=(",", ":")))
    return int(not valid)


def commit_release(staged, out, obsolete):
    """Publish only after verification. Commit the receipt last, rolling back a failed replacement."""
    previous = {}
    try:
        for name, known_hash in obsolete.items():
            path = file_in(out, name)
            data = path.read_bytes()
            require(fingerprint(data) == known_hash, "Prior artifact changed: " + name)
            previous[path] = data
            path.unlink()
        for name in sorted(snapshot(staged), key=lambda n: (n == "result.json", n)):
            target = file_in(out, name)
            previous[target] = target.read_bytes() if target.exists() else None
            persist(target, file_in(staged, name).read_bytes())
    except Exception:
        for path, data in reversed(previous.items()):
            if data is None:
                path.unlink(missing_ok=True)
            else:
                persist(path, data)
        raise


def run_all(context, options, supplied):
    """Run the same study and independent checks with a single staged publication."""
    import tempfile
    raw, work, out = (context[k] for k in ("source", "work", "publish"))
    work.mkdir(parents=True, exist_ok=True)
    lock, audit = file_in(work, "study_spec.json"), file_in(work, "sources.json")
    if audit.exists():
        require(load(audit)["sha256"] == context["sources"], "Source changed after intake")
    if supplied is None and lock.is_file():
        supplied = load(lock)
    if supplied is not None:
        validate(supplied)
    if options.report_template:
        template_text(options.report_template)
    previous = {p: p.read_bytes() if p.is_file() else None for p in (
        lock, audit, context["seal"], work / "study-edition.json", work / "result.json",
        work / "alignment.json", work / "qc-review.csv", work / "report_template.md")}
    known = {}
    if previous[context["seal"]] and previous[work / "study-edition.json"]:
        prior = json.loads(previous[context["seal"]])
        if prior.get("sources") == context["sources"]:
            published = json.loads(previous[work / "study-edition.json"])["artifacts"]
            if prior["native"].get("artifacts") == published:
                known = {**published, "result.json": prior["digest"]}
    try:
        with tempfile.TemporaryDirectory(dir=work, prefix="release_") as folder:
            staged = Path(folder).resolve()
            context.update(publish=staged, verb="init")
            args = argparse.Namespace(source=raw, scratch=work, publish=staged, approved=supplied,
                                      stage="init", integrated=True)
            if not audit.exists():
                run(args)
            require(supplied is not None or lock.is_file(), "Missing locked study_spec.json")
            spec = supplied if supplied is not None else load(lock)
            if options.report_template:
                spec = bind_template(work, spec, options.report_template)
            validate(spec)
            report_source(work, spec)
            allowed = context["allowed"] = whitelist(context["case"], spec)
            existing = snapshot(out)
            managed = {n: sha for n, sha in existing.items() if known.get(n) == sha}
            if allowed is not None:
                extra = existing.keys() - allowed - managed.keys()
                require(not extra, "Files outside allowed_files: " + ", ".join(sorted(extra)))
                if "result.json" not in allowed:
                    (staged / "result.json").unlink(missing_ok=True)
            persist(lock, ordered_spec(spec))
            for stage in ("build", "verify"):
                args.stage = context["verb"] = stage
                run(args)
            # Verification has already reloaded and reconstructed the entire edition. Finalize its
            # native receipt and the requested contract mapping without rendering everything again.
            context["verb"] = "finalize"
            receipt = (staged if allowed is None or "result.json" in allowed else work) / "result.json"
            native = delivery.original(load(receipt))
            if native.get("issues") or not native.get("all_present"):
                native["status"] = "partial"
            decision = delivery.write_receipt(receipt, native, set(native["artifacts"]))
            require(snapshot(raw) == context["sources"], "Input mutation before publication")
            obsolete = {n: sha for n, sha in managed.items() if not (staged / n).is_file()}
            commit_release(staged, out, obsolete)
            return summary(decision, context["details"])
    except Exception as exc:
        for path, data in previous.items():
            if data is None:
                path.unlink(missing_ok=True)
            elif not path.is_file() or path.read_bytes() != data:
                persist(path, data)
        return summary({}, {}, error=str(exc))


def legacy_main():
    parser = argparse.ArgumentParser(description="Clean, analyze and reconcile scientific data with record-level provenance.",
                                     epilog="Use inspect then run --spec FILE [--report-template FILE] "
                                            "[--finalize-values FILE], or review the stages separately.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for name, description in (("init","Survey sources and propose a study"),
                              ("build","Reconcile, screen, compare, plot and write"),
                              ("verify","Recompute the study and audit the published files")):
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("--source", "--input", type=Path, default=Path("/input"))
        command.add_argument("--scratch", "--work", type=Path, default=Path("/app/work"))
        command.add_argument("--publish", "--output", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage == "verify" or isinstance(exc, Hold) else 2


def main():
    workflow = argparse.Namespace(whitelist=whitelist, run_all=run_all, summary=summary,
                                  bind_template=bind_template, report_source=report_source, template_text=template_text)
    return delivery.dispatch("harvest_trace", legacy_main, inspector=(catalog, survey, propose, numeric, missing),
                             workflow=workflow)


if __name__ == "__main__":
    sys.exit(main())
