"""Independent checks of published figure membership, denominators and table binding."""
import hashlib
import json
import xml.etree.ElementTree as ET
from collections import Counter


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _vector(path, records, digest, diagnostic, features):
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError("Figure XML is invalid: " + path.name) from exc
    label = "Diagnostic figure" if diagnostic else "Figure"
    ids = [element.get("id") for element in root.iter() if element.get("id")]
    for prefix in (("order-", "quantile-") if diagnostic else ("observation-",)):
        actual = Counter(item for item in ids if item.startswith(prefix))
        _check(actual == Counter(prefix + record for record in records),
               "Diagnostic figure differs from tested records" if diagnostic else
               "Figure does not cover the exact tested records: " + path.name)
    labels = {"".join(tag.itertext()) for tag in root.iter() if tag.tag.endswith("}text")}
    _check(f"N = {len(records)}" in labels and root.get("data-population") == str(len(records)),
           "Wrong diagnostic denominator" if diagnostic else "Incorrect figure denominator: " + path.name)
    _check(root.get("data-table-sha256") == digest and root.findtext("{*}metadata") == digest,
           label + " table linkage changed: " + path.name)
    if features is not None:
        _check(root.get("data-feature-count") == str(features), "Figure feature count changed: " + path.name)
        # Check every matrix cell as well as its declared dimensionality.
        cells = Counter(item for item in ids if item.startswith(("pearson-", "spearman-")))
        expected = Counter(("pearson" if i <= j else "spearman") + f"-{i}-{j}"
                           for i in range(features) for j in range(features))
        _check(cells == expected, "Figure has an incomplete feature matrix: " + path.name)


def _raster(path, records, digest, diagnostic, features):
    try:
        from PIL import Image
    except (ImportError, OSError) as exc:
        raise ValueError("Install Pillow to verify the diagnostic PNG" if diagnostic else
                         "Install Pillow to verify the figure PNG") from exc
    try:
        with Image.open(path) as image:
            info = image.info
            _check(image.format == "PNG" and min(info.get("dpi", (0,))) >= 300,
                   "Figure is not a print-resolution PNG: " + path.name)
            _check(info.get("Population") == str(len(records)),
                   "Wrong raster diagnostic denominator" if diagnostic else
                   "Wrong raster figure denominator: " + path.name)
            _check(info.get("Description") == digest, "Diagnostic table linkage changed" if diagnostic else
                   "Figure table linkage changed: " + path.name)
            _check(json.loads(info.get("ObservationRecords", "null")) == records,
                   "Figure PNG records changed: " + path.name)
            if features is not None:
                _check(info.get("FeatureCount") == str(features), "Figure PNG feature count changed: " + path.name)
            image.verify()
    except (SyntaxError, OSError, json.JSONDecodeError) as exc:
        raise ValueError("Figure PNG is invalid: " + path.name) from exc


def graph(out, names, rows, keys, file_at, question=None, features=None):
    """Validate only available formats. A restricted release may contain neither or only one."""
    _check([row["id"] for row in rows] == keys, "Figure members differ from tested objects")
    records = [str(row["record"]) for row in rows]
    if question is None:
        paths = [(names.get("diagnostics_" + ext, "diagnostics." + ext), True) for ext in ("svg", "png")]
        paths.extend((names.get(ext, "response." + ext), False) for ext in ("svg", "png"))
    else:
        paths = [(f"figures/{question}.{ext}", False) for ext in ("svg", "png")]
    digest = None
    for name, diagnostic in paths:
        if not (out / name).is_file():
            continue
        path = file_at(out, name)
        if digest is None:
            digest = hashlib.sha256(file_at(out, names["analyzed"]).read_bytes()).hexdigest()
        checker = _vector if path.suffix.lower() == ".svg" else _raster
        checker(path, records, digest, diagnostic, None if diagnostic else features)
