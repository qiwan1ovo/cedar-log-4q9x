import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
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
import re
import sqlite3
import statistics as stat
import tempfile
import warnings
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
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
SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "study-flow.schema.json"
DEFAULTS = {"analyzed": "analyzed.csv", "exclusions": "exclusions.csv",
            "reconciliation": "reconciliation.json", "contrasts": "contrasts.json",
            "values": "values.json", "svg": "response.svg", "png": "response.png",
            "diagnostics_svg": "diagnostics.svg", "diagnostics_png": "diagnostics.png",
            "findings": "findings.md", "members": "members.json", "exclusion_details": "exclusions.json",
            "reproduce": "reproduce.py", "spec": "study_spec.json"}
UNKNOWN = {"", "NA", "N/A", "ND", "<LOD", "NULL", "NAN", "-999"}
IDENTIFIER = re.compile(r"^(?:id|(?:plot|sample|plant|pot|specimen|subject|obs|unit)[_ -]?(?:id|no|code)|编号|样本号)$", re.I)
GROUP = re.compile(r"cultivar|treatment|arm|regime|genotype|variety|group|condition|stress|品种|处理|分组", re.I)
QC = re.compile(r"^(?:qc|quality|qc[_ -]?(?:flag|pass|status)|pass[_ -]?qc|质控)$", re.I)
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
TOKEN = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")


class Hold(Exception):
    """The evidence does not justify releasing a completed result."""


def require(test, reason, error=ValueError):
    if not test:
        raise error(reason)


def file_in(root, name):
    require(isinstance(name, str) and not re.search(r"[:\\\x00-\x1f]", name),
            "Use a relative path separated by forward slashes")
    path = root
    for piece in name.split("/"):
        require(piece not in {"", ".", ".."} and not piece.endswith((" ", ".")), "Invalid path " + name)
        path = path / piece
        require(not path.is_symlink() and path.resolve().is_relative_to(root), "Linked or escaping path")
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
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        Draft202012Validator = delivery.LocalValidator
    error = next(Draft202012Validator(load(SCHEMA)).iter_errors(spec), None)
    if error:
        raise ValueError(f"{error.json_path} {error.message}")


def address(key):
    return {"file": key[0], "table": key[1]}


def pair(origin):
    return origin["file"], origin.get("table")


def sql_sources(path):
    for ext in ("-wal", "-journal"):
        sibling = path.with_name(path.name + ext)
        require(not sibling.exists() or ext != "-wal" and sibling.stat().st_size == 0, "Use a closed SQLite snapshot")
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


def catalog(raw, files):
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
            sources = sql_sources(path)
        else:
            continue
        for table, fields, records in sources:
            require(fields and all(c.strip() for c in fields) and len(fields) == len(set(fields)),
                    "Blank or repeated header in " + name)
            require(all(len(row) == len(fields) for _, row in records), "Ragged rows in " + name)
            tables[name, table] = (fields, [(index, dict(zip(fields, r))) for index, r in records])
    require(tables, "Supply at least one delimited table or SQLite relation")
    return tables


def sentinel(token):
    normalized = token.strip().replace("−", "-")
    if not normalized.startswith("-") or not NUMBER.fullmatch(normalized):
        return False
    try:
        return Decimal(normalized) == -999
    except InvalidOperation:
        return False


def missing(token):
    return token.strip().upper() in UNKNOWN or sentinel(token)


def numeric(token):
    value = token.strip().replace("−", "-")
    if missing(value) or not NUMBER.fullmatch(value):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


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
    rankings = []
    for entry in profiles:
        fields = entry["columns"]
        ident = next((k for k in fields if IDENTIFIER.search(k)), None)
        candidates = [k for k in fields if k != ident and not GROUP.search(k) and not QC.search(k)
                      and not re.search(r"id$|code$|block|replicate|batch", k, re.I) and fields[k]["finite"]]
        candidates.sort(key=lambda k: not re.search("spad|nitrate|yield|chlorophyll|biomass|产量", k, re.I))
        if ident and candidates:
            rankings.append((entry["origin"], ident, candidates[0]))
    settings = case.get("study", {})
    if not rankings:
        require(all(k in settings for k in ("observations", "identity", "reading")),
                "Declare study.observations, identity and reading in case.json for unconventional headers")
        rankings.append((settings["observations"], settings["identity"], settings["reading"]))
    preferred, ident, reading = rankings[0]
    origin = settings.get("observations", preferred)
    ident, reading = settings.get("identity", ident), settings.get("reading", reading)
    require(pair(origin) in tables, "Unknown observation source")
    fields = list(tables[pair(origin)][0])
    roster = None
    for other, (names, _) in tables.items():
        if ident not in names or reading in names:
            continue
        if any(not any(pattern.search(k) for k in fields) and any(pattern.search(k) for k in names)
               for pattern in (GROUP, QC)):
            roster = address(other)
            break
    roster = settings.get("roster", roster)
    if roster:
        require(pair(roster) in tables, "Unknown roster")
        fields += tables[pair(roster)][0]
    arm = settings.get("arm") or next((k for k in fields if GROUP.search(k)), None)
    quality = next((k for k in fields if QC.search(k)), None)
    template = file_in(raw, "narrative.md")
    spec = {"observations": origin, "roster": roster, "identity": ident, "arm": arm,
            "reading": reading, "unit": case.get("units", {}).get(reading, "SPAD" if reading.lower() == "spad"
                                                                  else "as recorded"),
            "quality": quality, "pass_values": ["pass", "ok", "true", "1"], "fence": 1.5,
            "narrative": delivery.read_text(template) if template.is_file() else "",
            "responses": {}}
    spec.update(settings)
    validate(spec)
    return spec


def mirror_signature(rows, headers, spec):
    def canonical(k, value):
        if k == spec["reading"]:
            if sentinel(value):
                return Decimal(-999)
            if numeric(value) is not None:
                return Decimal(value.strip().replace("−", "-"))
        return value
    ordered = sorted(headers)
    return Counter(tuple(canonical(h, r[h]) for h in ordered) for _, r in rows)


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
    require(key in fields and reading in fields, "Missing child measurement or identifier")
    require(not roster or (join in fields and join in parent_fields and reading not in parent_fields),
            "Parent table must contain keyed metadata, not a competing child measurement")
    require(set(names) <= set(headers + roster_fields), "Missing treatment or QC column")
    checks, conflicts = [], []
    for base in (source, roster):
        if not base:
            continue
        columns, rows = tables[base]
        reference = mirror_signature(rows, columns, spec)
        for other, (fields, candidates) in tables.items():
            if base == other or set(columns) != set(fields) or (base == source and (
                    spec.get("sql") or spec["observations"].get("sql"))):
                continue
            alt = mirror_signature(candidates, fields, spec)
            mismatch = reference != alt
            id_pos = sorted(columns).index(join)
            changed = sorted({record[id_pos] for record in (reference-alt) + (alt-reference)})
            checks.append({"selected": address(base), "compared": address(other),
                           "identical": not mismatch, "different_ids": changed,
                           "missing_rows": sum((reference-alt).values()), "additional_rows": sum((alt-reference).values())})
            if mismatch:
                conflicts.append(f"{other!r} disagrees for IDs {changed!r}")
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
    return stream.getvalue().encode("utf-8")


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
    result = {"n": len(records), "groups": summaries, "levene_p": None, "pairs": [],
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


PALETTE = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#F0E442", "#000000")
SHAPES = ("o", "s", "^", "v", "P", "h", "p", "d")


def plot(records, arms, spec, analysis, work, table_hash):
    cache = file_in(work, "font-state")
    cache.mkdir(exist_ok=True)
    os.environ["MPLCONFIGDIR"] = str(cache)
    try:
        import matplotlib as mpl
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib import font_manager
        from PIL import Image
    except (ImportError, OSError) as exc:
        raise ImportError("Figure unavailable. Install Matplotlib and Pillow for print figures.") from exc
    fonts = ["DejaVu Sans"]
    available = {obj.name for obj in font_manager.fontManager.ttflist}
    for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei"):
        if name in available:
            fonts.append(name)
            break
    style = {"font.family": fonts, "font.size": 10, "svg.fonttype": "none", "svg.hashsalt": "harvest-trace",
             "axes.spines.top":False, "axes.spines.right":False, "axes.labelcolor":"#16382E",
             "text.color":"#16382E", "text.usetex":False}
    if "text.parse_math" in mpl.rcParams:
        style["text.parse_math"] = False
    with mpl.rc_context(style), warnings.catch_warnings():
        warnings.filterwarnings("error", message=r"Glyph .* missing from .*")
        fig = Figure(figsize=(8, 5), dpi=100, facecolor="white")
        FigureCanvasAgg(fig)
        axes = fig.subplots()
        axes.set_axisbelow(True)
        axes.grid(axis="y", linewidth=.7, color="#D7E1DA")
        axes.set_title(spec.get("figure_title", "Response by group"), loc="left", weight="bold", fontsize=15, pad=16)
        axes.set_title(f"N = {len(records)}", loc="right", fontsize=11, pad=16)
        ticklabels = []
        for i, item in enumerate(analysis["primary"]["groups"]):
            entries = [r for r in records if r["arm"] == item["arm"]]
            ticklabels.append(f"{item['arm']}\n(n = {item['n']})")
            for j, record in enumerate(entries):
                offset = 0 if len(entries) == 1 else .34 * (((j+1)*.61803398875) % 1 - .5)
                artist, = axes.plot(i+offset, record["value"], marker=SHAPES[i], ms=7.5,
                                    markeredgecolor="#152A24", markeredgewidth=1,
                                    markerfacecolor="white" if record["tail"] else PALETTE[i], linestyle="none")
                artist.set_gid("observation-" + str(record["record"]))
            axes.plot([i-.25, i+.25], [item["mean"]]*2, color="#122521", lw=2.1, gid=f"mean-{i}")
        axes.set_xlim(-.5, len(arms)-.5)
        axes.margins(y=.12)
        axes.set_xticks(range(len(arms)))
        axes.set_xticklabels(ticklabels)
        axes.set_xlabel(spec["arm"], labelpad=7)
        ylabel = f"{spec['reading']} ({spec['unit']})" if spec["reading"] != spec["unit"] else spec["reading"]
        axes.set_ylabel(ylabel, labelpad=8)
        note = "Black segments show group means."
        if analysis["sensitivity_omissions"]:
            note += " Open symbols are omitted only in the sensitivity analysis."
        fig.text(.065, .032, note, fontsize=9)
        fig.tight_layout(rect=(.015, .07, .99, .99), pad=1.2)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bounds = [t.get_window_extent(renderer) for t in axes.get_xticklabels()]
        require(not any(a.overlaps(b) for a, b in zip(bounds, bounds[1:])), "Group labels overlap", Hold)
        framed = axes.get_tightbbox(renderer)
        require(framed.xmin >= -1 and framed.xmax <= fig.bbox.width+1 and framed.ymin >= -1
                and framed.ymax <= fig.bbox.height+1, "Figure labels exceed the canvas", Hold)
        svg, png = io.BytesIO(), io.BytesIO()
        fig.savefig(svg, format="svg", metadata={"Creator":"Harvest Trace","Date":None,"Description":table_hash})
        fig.savefig(png, format="png", dpi=320, pil_kwargs={"compress_level": 2},
                    metadata={"Software":"Harvest Trace","Description":table_hash})
        fig.clear()
    tree = ET.fromstring(svg.getvalue())
    labels = {"".join(e.itertext()) for e in tree.iter() if e.tag.endswith("}text")}
    marks = {a.get("id") for a in tree.iter() if a.get("id", "").startswith("observation-")}
    require(marks == {"observation-" + str(r["record"]) for r in records}
            and {ylabel, f"N = {len(records)}"} <= labels, "SVG observation coverage failed", Hold)
    with Image.open(io.BytesIO(png.getvalue())) as image:
        require(min(image.info.get("dpi", (0,))) >= 300 and image.info.get("Description") == table_hash,
                "PNG resolution or table binding failed", Hold)
        pixels = image.convert("L")
        w, h = pixels.size
        edges = ((0, 0, w, 2), (0, 0, 2, h), (w-2, 0, w, h), (0, h-2, w, h))
        require(pixels.getextrema()[0] < 150 and all(pixels.crop(box).getextrema()[0] > 248 for box in edges),
                "Blank PNG or ink on the outer canvas edge", Hold)
    return svg.getvalue(), png.getvalue()


def diagnostic_plots(records, table_hash, fit=None):
    """Draw residual order and normal quantiles for only the prespecified plot population."""
    try:
        from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
    except ImportError as exc:
        raise ImportError("Install Pillow for residual diagnostics") from exc
    n = len(records)
    values = [r["value"] for r in records]
    if fit and fit["method"] == "ols":
        beta = [t["estimate"] for t in fit["coefficients"]]
        predicted = [beta[0] + sum(a*b for a, b in zip(beta[1:], r["x"])) for r in records]
    else:
        means = {g: stat.fmean(r["value"] for r in records if r["arm"] == g)
                 for g in {row["arm"] for row in records}}
        predicted = [means[r["arm"]] for r in records]
    residuals = [y-mu for y, mu in zip(values, predicted)]
    scale = max(map(abs, residuals)) or 1.
    rank = sorted(range(n), key=residuals.__getitem__)
    normal = [stat.NormalDist().inv_cdf((i+.5)/n) for i in range(n)]
    width = max(map(abs, normal)) or 1.
    ns = "ht" + "tp://www.w3.org/2000/svg"
    svg = [f'<svg xmlns="{ns}" width="960" height="380" viewBox="0 0 960 380">',
           f'<metadata>{table_hash}</metadata>', '<rect width="960" height="380" fill="white"/>']
    image = Image.new("RGB", (1920, 760), "white")
    canvas = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", size=28)
    except OSError:
        try:
            font = ImageFont.load_default(size=28)
        except TypeError:
            font = ImageFont.load_default()

    def caption(x, y, text):
        svg.append(f'<text x="{x}" y="{y}" font-family="sans-serif" font-size="14" fill="#173934">{text}</text>')
        canvas.text((2*x, 2*y-25), text, fill="#173934", font=font)

    def stroke(x, y, r, b, color):
        svg.append(f'<path d="M{x} {y}L{r} {b}" stroke="{color}"/>')
        canvas.line((2*x, 2*y, 2*r, 2*b), fill=color, width=2)

    caption(35, 27, "Crop trial residuals")
    caption(815, 27, f"N = {n}")
    caption(82, 60, "Residual by record order")
    caption(552, 60, "Normal quantile comparison")
    for offset in (80, 550):
        stroke(offset, 74, offset, 314, "#405f59")
        stroke(offset, 314, offset+350, 314, "#405f59")
        stroke(offset, 194, offset+350, 194, "#a5b7b3")
        for y, amount in ((90, scale), (198, 0), (305, -scale)):
            caption(offset-70, y, f"{amount:.3g}")
    caption(80, 342, "First")
    caption(396, 342, "Last")
    caption(542, 342, f"{-width:.3g}")
    caption(725, 342, "0")
    caption(887, 342, f"{width:.3g}")
    caption(80, 369, "Deviations from fitted values or group means. Points use the exact tested sample.")
    for panel, indexes in (("order", range(n)), ("quantile", rank)):
        for i, j in enumerate(indexes):
            x = 80 + 350*(i+.5)/n if panel == "order" else 725+170*normal[i]/width
            y = 194-105*residuals[j]/scale
            color = "#24624c" if panel == "order" else "#9d521e"
            tag = f'{panel}-{records[j]["record"]}'
            svg.append(f'<circle id="{tag}" cx="{x:.3f}" cy="{y:.3f}" r="3.5" fill="{color}"/>')
            canvas.ellipse((x*2-7, y*2-7, x*2+7, y*2+7), fill=color)
    info = PngImagePlugin.PngInfo()
    info.add_text("Description", table_hash)
    info.add_text("Population", str(n))
    png = io.BytesIO()
    image.save(png, format="PNG", pnginfo=info, compress_level=2, dpi=(320, 320))
    return ("\n".join(svg + ["</svg>", ""])).encode("utf8"), png.getvalue()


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
    lines = ["# {{reading}} by {{arm}}", "", spec["narrative"].strip(), "",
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


def test_bundle(raw, tables, spec, work, fingerprints, verifying, chain, plans, render):
    source, roster = pair(spec["observations"]), spec["roster"]
    hdr, observed = tables[source]
    roster_fields, metadata = tables[pair(roster)] if roster else ([], [])
    require(not roster or pair(roster) != source, "Choose a separate keyed roster")
    join = spec.get("join_key", spec["identity"])
    require(join in hdr and (not roster or join in roster_fields), "Missing observation or roster key")
    require(not spec["quality"] or spec["quality"] in hdr + roster_fields, "Unknown QC column")
    intake = {"selected": spec["observations"], "metadata": roster, "measurement_rows": len(observed),
              "roster_rows": len(metadata), "sql": spec.get("sql", spec["observations"].get("sql")),
              "derive": spec.get("derive", {})}
    intake["mirrors"] = []
    second_sources = {pair(plan["after_source"]) for plan in plans.values() if "after_source" in plan}
    if not intake["sql"]:
        reference = mirror_signature(observed, hdr, spec)
        for other, (columns, rows) in tables.items():
            if other == source or other in second_sources or set(columns) != set(hdr):
                continue
            same = mirror_signature(rows, columns, spec) == reference
            intake["mirrors"].append({"compared": address(other), "identical": same})
            require(same, "Mirror disagreement in " + other[0], Hold)
    observed, metadata, join_info = field.linked_units(observed, metadata, spec, missing)
    if join_info:
        intake["join"] = join_info
    chain.record("01-intake", alignment=fingerprint(encoded(intake)), sources=fingerprints)
    populations, tests, rejected, included, notes = {}, {}, [], [], []
    metrics = {"input_n": len(observed), "mirror_n": len(intake["mirrors"])}
    for name, plan in plans.items():
        mode = plan["method"]
        if mode in field.PAIRED:
            require("before" in plan and "after" in plan, "Declare before and after")
        else:
            require(not {"time", "after_source", "before", "after"} & plan.keys(),
                    "Visit settings require a paired method")
        if mode == "ols":
            require(plan.get("predictors"), "List quantitative OLS predictors")
        if mode not in (*field.PAIRED, "ols"):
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
        result["reading"] = plan.get("reading", spec["reading"])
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
                   excluded_n=len({(row["side"], row["record"]) for row in rejected if row["test"] == primary}))
    members = {name: t["members"] for name, t in tests.items()}
    columns = ["test", "record", "after_record", "id", "arm", "before", "after", "value", "x", "tail"]
    analyzed = delimited(included, columns)
    products = {"analyzed": analyzed, "exclusions": delimited(rejected, ["test", "side", "record", "id", "reason"]),
                "members": encoded(members), "exclusion_details": encoded(rejected),
                "reconciliation": encoded(intake)}
    chain.record("02-screening", accepted=fingerprint(analyzed), exclusions=fingerprint(encoded(rejected)))
    table_hash = fingerprint(analyzed)
    analysis = {"tests": tests, "plot_test": plotted, "primary_test": primary, "table_sha256": table_hash,
                "unit": spec["unit"], "plot_members": members[plotted]}
    products["contrasts"] = encoded(analysis)
    chain.record("03-analysis", contrasts=fingerprint(products["contrasts"]))
    data = populations[plotted]
    method = tests[plotted]["method"]
    layout = dict(spec, reading=tests[plotted]["reading"], arm=plans[plotted].get("arm", spec["arm"]))
    if method in field.PAIRED:
        layout.update(arm="Paired change", reading="Difference")
    if method in field.BINARY:
        layout.update(reading="Event", unit="0 / 1")
    if method == "ols":
        layout.update(arm="Complete cases")
    arms = tests[plotted].get("levels", ["After - before"])
    groups = []
    for label in arms:
        points = [r["value"] for r in data if r["arm"] == label]
        groups.append({"arm": label, "n": len(points), "mean": stat.fmean(points)})
    layout["figure_title"] = plotted
    if render:
        try:
            require(len(arms) <= len(PALETTE), "Too many treatments for print", Hold)
            products["svg"], products["png"] = plot(data, arms, layout, {"primary": {"groups": groups},
                                                        "sensitivity_omissions": []}, work, table_hash)
            products["diagnostics_svg"], products["diagnostics_png"] = diagnostic_plots(data, table_hash, tests[plotted])
        except (ImportError, Hold, UserWarning) as exc:
            notes.append(str(exc))
    chain.record("04-figure", table_sha256=table_hash, test=plotted, members=members[plotted],
                 files={k: fingerprint(products[k]) for k in ("svg", "png", "diagnostics_svg", "diagnostics_png") if k in products})
    products["findings"] = field.report(spec, tests, metrics, substitute)
    products["values"] = encoded(metrics)
    chain.record("05-report", values=fingerprint(products["values"]), report=fingerprint(products["findings"]))
    return products, metrics, [], chain.previous, notes


def reproduce(spec, hashes):
    content = '''import sys
sys.dont_write_bytecode = True

import argparse
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description="Rebuild the field study against the original source snapshot.")
parser.add_argument("--kit-home", type=Path, default=Path("/skills/weekly-skill"))
parser.add_argument("--source", type=Path, default=Path("/input"))
parser.add_argument("--scratch", type=Path, default=Path("/app/work"))
parser.add_argument("--publish", type=Path, default=Path("/app/output"))
args = parser.parse_args()
home = args.kit_home if (args.kit_home / "engine").is_dir() else Path(".")
entry = home / "engine" / "harvest_trace.py"
for step in ("init", "build", "verify"):
    subprocess.run([sys.executable, "-B", str(entry), step, "--source", args.source,
                    "--scratch", args.scratch, "--publish", args.publish], check=True)
    if step == "init":
        if json.loads((args.scratch / "sources.json").read_bytes())["sha256"] != EXPECTED:
            raise SystemExit("Original sources have changed")
        (args.scratch / "study_spec.json").write_bytes(PLAN)
'''
    prefix, suffix = content.split("EXPECTED", 1)
    return (prefix + repr(dict(sorted(hashes.items()))) + suffix.replace(
        "PLAN", repr(ordered_spec(spec)))).encode("utf-8")


def ordered_spec(spec):
    # A mapping of derived features can refer to earlier features in insertion order.
    return (json.dumps(spec, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")


def whitelist(case, spec):
    contract = case.get("output_contract", {})
    candidates = [o["allowed_files"] for o in (case, contract, spec)
                  if isinstance(o, dict) and o.get("allowed_files") not in (None, [])]
    if not candidates:
        return None
    require(all(isinstance(names, list) and all(isinstance(n, str) for n in names) for names in candidates),
            "allowed_files must list output paths")
    return set.intersection(*({n.removeprefix("/app/output/") for n in names} for names in candidates))


def bundle(raw, tables, spec, work, fingerprints, verifying, render):
    chain = StudyChain(work, spec, fingerprints, verifying)
    plans = field.plans(spec)
    if plans:
        return test_bundle(raw, tables, spec, work, fingerprints, verifying, chain, plans, render)
    limitations, notes = [], []
    require(spec["arm"], "Set arm or declare a paired test or OLS")
    intake, differences, observations, roster = reconcile(tables, spec)
    if not verifying:
        persist(file_in(work, "alignment.json"), intake)
    else:
        require(load(file_in(work, "alignment.json")) == intake, "Source alignment changed", Hold)
    require(not differences, "Mirror disagreement. " + " / ".join(differences), Hold)
    chain.record("01-intake", alignment=fingerprint(encoded(intake)), sources=fingerprints)
    accepted, excluded = quality_filter(observations, roster, spec)
    arms, limits = mark_tails(accepted, spec["fence"])
    rejection_bytes = delimited(excluded, ["side", "record", "id", "reason"])
    if not verifying:
        persist(file_in(work, "qc-review.csv"), rejection_bytes)
    else:
        require(file_in(work, "qc-review.csv").read_bytes() == rejection_bytes, "QC ledger changed", Hold)
    require(2 <= len(arms) <= len(PALETTE), "Select a study with two to eight eligible arms", Hold)
    observed_exclusions = {e["record"] for e in excluded if e["side"] == "observation"}
    roster_exclusions = {e["record"] for e in excluded if e["side"] == "roster"}
    require(len(observed_exclusions) + len(accepted) == len(observations), "Row-count discrepancy", Hold)
    require(min(Counter(r["arm"] for r in accepted).values()) >= 2,
            "Primary contrasts require at least two independent records in each group", Hold)
    counts = {"input_n":len(observations), "excluded_n":len(observed_exclusions),
              "roster_exceptions":len(roster_exclusions), "mirror_n":len(intake["mirrors"])}
    intake.update(counts)
    intake["reason_counts"] = dict(Counter(e["reason"] for e in excluded))
    analyzed = delimited(accepted, ["id", "arm", "value", "raw_value", "record", "roster_record", "tail"])
    table_hash = fingerprint(analyzed)
    chain.record("02-screening", accepted=table_hash, exclusions=fingerprint(rejection_bytes), counts=counts)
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
    products = {"analyzed": analyzed, "exclusions": rejection_bytes, "reconciliation": encoded(intake),
                "contrasts": encoded(analyses)}
    products["members"] = encoded(members)
    products["exclusion_details"] = encoded([dict(row, test="all") for row in excluded] +
        [dict(row, test="sensitivity") for row in analyses["sensitivity_omissions"]])
    if render:
        try:
            products["svg"], products["png"] = plot(accepted, arms, spec, analyses, work, table_hash)
            products["diagnostics_svg"], products["diagnostics_png"] = diagnostic_plots(accepted, table_hash)
        except (ImportError, Hold, UserWarning) as exc:
            notes.append(str(exc))
            suffix += "-no-figure"
    chain.record("04-figure" + suffix, table_sha256=table_hash, limitations=limitations,
                 files={k: fingerprint(products[k]) for k in ("svg", "png", "diagnostics_svg", "diagnostics_png") if k in products})
    metrics, article = narrative(spec, analyses, counts)
    products.update(values=encoded(metrics), findings=article)
    chain.record("05-report" + suffix, values=fingerprint(encoded(metrics)), report=fingerprint(article))
    return products, metrics, limitations, chain.previous, notes


def published_names(spec, out):
    names = dict(DEFAULTS, **spec.get("outputs", {}))
    folded = set()
    for kind, name in names.items():
        file_in(out, name)
        require(Path(name).suffix.lower() == Path(DEFAULTS[kind]).suffix, "Wrong output extension for " + kind)
        require(name.casefold() not in folded | {"result.json"}, "Publication name collision")
        folded.add(name.casefold())
    return names


def inspect_delivery(out, names, products, spec):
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
    require(encoded(metrics) == encoded(values) and article == products["findings"], "Report drift", Hold)


def run(args):
    raw, work, out = (path.resolve() for path in (args.source, args.scratch, args.publish))
    require(all(not l.is_relative_to(r) and not r.is_relative_to(l)
                for l,r in itertools.combinations((raw, work, out), 2)), "Separate all three directories")
    case = load(file_in(raw, "case.json"))
    fields, required = contract(case.get("output_contract", {}))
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
        tables = catalog(raw, fingerprints)
        if args.stage == "init":
            if case.get("study", {}).get("observations"):
                tables = prepare(tables, raw, case["study"])
            profiles = survey(tables)
            persist(audit, {"sha256":fingerprints, "tables":profiles, "task":task})
            spec = propose(tables, profiles, case, raw)
            for kind in ("svg", "png", "diagnostics_svg", "diagnostics_png", "findings"):
                choices = [name for name in required if name.lower().endswith(Path(DEFAULTS[kind]).suffix)
                           and (kind == "findings" or kind.startswith("diagnostics") == ("diagnostic" in name.lower()))]
                if len(choices) == 1:
                    spec.setdefault("outputs", {}).setdefault(kind, choices[0])
            validate(spec)
            published_names(spec, out)
            persist(lock, ordered_spec(spec))
            require(snapshot(raw) == fingerprints, "Inputs changed during intake", Hold)
            release.save()
            return 0
        spec = load(lock)
        validate(spec)
        names = published_names(spec, out)
        if verifying:
            # Detect a missing or edited release before spending time rendering fresh figures.
            # Matching bytes still require the independent raw reconstruction below.
            recorded = load(seal)
            for filename, digest in recorded["artifacts"].items():
                released = file_in(out, filename)
                require(released.is_file() and fingerprint(released.read_bytes()) == digest,
                        "Altered or absent " + filename, Hold)
        gaps = required - set(names.values()) - {"result.json"}
        require(not gaps, "Assign output names for " + ", ".join(sorted(gaps)), Hold)
        require(set(spec["responses"]) <= fields - {"case_id","status","issues","artifacts","estimates","N","checkpoint_sha256","warnings"},
                "Only additional contracted fields can be supplied manually")
        delivery.protect(spec["responses"])
        result.update(spec["responses"])
        allowed = whitelist(case, spec)
        if allowed is not None:
            require(not (required - allowed), "A required file is outside allowed_files", Hold)
            for name in allowed:
                file_in(out, name)
            unexpected = [f for f in snapshot(out) if f not in allowed]
            require(not unexpected, "Files outside allowed_files: " + ", ".join(unexpected), Hold)
        render = allowed is None or bool({names[k] for k in ("png", "svg", "diagnostics_png", "diagnostics_svg")} & allowed)
        tables = prepare(tables, raw, spec)
        complete, values, limitations, tail, notes = bundle(raw, tables, spec, work, fingerprints, verifying, render)
        complete.update(reproduce=reproduce(spec, fingerprints), spec=ordered_spec(spec))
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
        if verifying:
            require(load(seal) == edition, "Specification or evidence changed since build", Hold)
            release.refresh()
            previous = delivery.original(load(receipt))
            require(previous.get("status") in ("partial", "completed"), "Invalid result status", Hold)
            previous["status"] = "partial"
            require(encoded(previous) == encoded(result), "Edited result fields", Hold)
            inspect_delivery(out, names, products, spec)
            verify_independently(raw, work, out, names, complete, products)
            if not limitations:
                result["status"] = "completed"
        else:
            for kind, data in products.items():
                persist(file_in(out, names[kind]), data)
            persist(seal, edition)
        absent_on_disk = release.save(final=True)
        return int(bool(absent_on_disk or limitations))
    except Exception as exc:
        result["issues"].append(str(exc))
        result["status"] = "partial"
        release.save()
        raise


def legacy_main():
    parser = argparse.ArgumentParser(description="Reconcile crop records and compile a traceable group study.")
    commands = parser.add_subparsers(dest="stage", required=True)
    for name, description in (("init","Survey sources and propose a study"),
                              ("build","Reconcile, screen, compare, plot and write"),
                              ("verify","Recompute the study and audit the published files")):
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("--source", type=Path, default=Path("/input"))
        command.add_argument("--scratch", type=Path, default=Path("/app/work"))
        command.add_argument("--publish", type=Path, default=Path("/app/output"))
    args = parser.parse_args()
    try:
        return run(args)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1 if args.stage == "verify" or isinstance(exc, Hold) else 2


def main():
    return delivery.dispatch("harvest_trace", legacy_main)


if __name__ == "__main__":
    sys.exit(main())
