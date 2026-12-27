import sys
sys.dont_write_bytecode = True

import datetime
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath

GARBLED_PATTERN = re.compile(r"\ufffd|锟斤拷|Ã[\x80-\xbf]|Â[\x80-\xbf]|â€|â‰|âˆ|ï»¿|[\x00-\x08\x0b\x0c\x0e-\x1f]")
_MOJIBAKE_TRIGGER = re.compile(r"Ã[\x80-\xbf]|Â[\x80-\xbf]|â€|â‰|âˆ|ï»¿")
_CP1252_RUN = re.compile(
    r"[\x80-\xff\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc"
    r"\u2013-\u2026\u2030\u2039\u203a\u20ac\u2122]+"
)

MAX_ZIP_ENTRIES = 500
MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_ENTRY_BYTES = 32 * 1024 * 1024
MAX_ROWS = 50000
MAX_COLS = 256
MAX_GRID_CELLS = 2_000_000

_DATE_FMT_IDS = {
    14, 15, 16, 17, 22, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36,
    45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58,
}
_CELL_REF = re.compile(r"^([A-Za-z]+)(\d+)$")
_DOCTYPE_OR_ENTITY = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.I)


def repair_mojibake_text(text):
    """Reversibly repair UTF-8-as-CP1252/Latin-1 mojibake when it strictly reduces corruption."""
    if not text or not _MOJIBAKE_TRIGGER.search(text):
        return text, False
    before_score = len(GARBLED_PATTERN.findall(text))

    def _try_decode(chunk):
        for enc in ("cp1252", "latin-1"):
            try:
                candidate = chunk.encode(enc).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if candidate != chunk and "\ufffd" not in candidate:
                if len(GARBLED_PATTERN.findall(candidate)) < len(GARBLED_PATTERN.findall(chunk)):
                    return candidate
        return None

    whole = _try_decode(text)
    if whole is not None and len(GARBLED_PATTERN.findall(whole)) < before_score:
        return whole, True

    changed = False

    def _sub(match):
        nonlocal changed
        fixed = _try_decode(match.group(0))
        if fixed is not None:
            changed = True
            return fixed
        return match.group(0)

    repaired = _CP1252_RUN.sub(_sub, text)
    if changed and len(GARBLED_PATTERN.findall(repaired)) < before_score:
        return repaired, True
    return text, False


def _col_to_index(letters):
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _strip_ns(tag):
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _safe_zip_member(name):
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name or "\x00" in name:
        raise ValueError("Unsafe workbook entry path: " + repr(name))
    parts = PurePosixPath(name).parts
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("Workbook path traversal rejected: " + name)
    return "/".join(parts)


def _resolve_rel_target(base_dir, target):
    if not target or "\\" in target or ":" in target or "\x00" in target:
        raise ValueError("Unsafe workbook relationship target: " + repr(target))
    raw = target.lstrip("/") if target.startswith("/") else (base_dir + "/" + target if base_dir else target)
    stack = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not stack:
                raise ValueError("Workbook relationship escapes archive root: " + target)
            stack.pop()
        else:
            stack.append(part)
    if not stack:
        raise ValueError("Empty workbook relationship target")
    return "/".join(stack)


def _read_xml_member(zf, member):
    info = zf.getinfo(member)
    if info.file_size > MAX_ENTRY_BYTES:
        raise ValueError("Workbook XML entry exceeds size cap: " + member)
    with zf.open(info, "r") as stream:
        data = stream.read(MAX_ENTRY_BYTES + 1)
    if len(data) > MAX_ENTRY_BYTES:
        raise ValueError("Workbook XML entry exceeds decompressed limit: " + member)
    if _DOCTYPE_OR_ENTITY.search(data):
        raise ValueError("Unsafe XML declaration in workbook: " + member)
    return ET.fromstring(data)


def _check_archive_security(zf):
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise ValueError("Workbook archive exceeds maximum entry count")
    total_size = 0
    names = set()
    for info in infos:
        if info.flag_bits & 0x1:
            raise ValueError("Encrypted workbook entry is not supported: " + info.filename)
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError("Symlink entry inside workbook archive: " + info.filename)
        clean_name = _safe_zip_member(info.filename.rstrip("/")) if info.filename.rstrip("/") else ""
        if info.file_size > MAX_ENTRY_BYTES:
            raise ValueError("Workbook entry exceeds size cap: " + info.filename)
        total_size += info.file_size
        if total_size > MAX_ZIP_BYTES:
            raise ValueError("Workbook archive exceeds uncompressed size cap")
        if clean_name:
            names.add(info.filename)
    for info in infos:
        if info.filename.lower().endswith(".rels"):
            root = _read_xml_member(zf, info.filename)
            for rel in root:
                if _strip_ns(rel.tag) == "Relationship":
                    if (rel.get("TargetMode") or "").strip().lower() == "external":
                        raise ValueError("External workbook relationship is blocked")
    return names


def _is_date_format(fmt_id, custom_formats):
    if fmt_id in _DATE_FMT_IDS:
        return True
    code = custom_formats.get(fmt_id)
    if not code:
        return False
    # Strip quoted strings, color/locale brackets, and escaped single chars.
    cleaned = re.sub(r'"[^"]*"', "", code)
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned)
    cleaned = re.sub(r"\\.", "", cleaned)
    cleaned = cleaned.split(";", 1)[0].lower()
    if any(ch in cleaned for ch in ("#", "0")) and not any(ch in cleaned for ch in ("y", "d", "h")):
        return False
    return bool(re.search(r"[yd]", cleaned) or ("h" in cleaned and "m" in cleaned))


def _excel_serial_to_iso(raw_val, date1904=False):
    try:
        value = Decimal(raw_val)
    except InvalidOperation:
        return raw_val
    if value < 0 or value > Decimal("2958465"):
        return raw_val
    days = int(value)
    frac = value - days
    if date1904:
        base = datetime.date(1904, 1, 1)
        dt = base + datetime.timedelta(days=days)
    else:
        if days == 0:
            return raw_val
        base = datetime.date(1899, 12, 30) if days >= 60 else datetime.date(1899, 12, 31)
        dt = base + datetime.timedelta(days=days)
    if frac == 0:
        return dt.strftime("%Y-%m-%d")
    total_seconds = int((frac * Decimal(86400)).to_integral_value())
    if total_seconds >= 86400:
        dt += datetime.timedelta(days=1)
        total_seconds -= 86400
    hh, rem = divmod(total_seconds, 3600)
    mm, ss = divmod(rem, 60)
    return f"{dt:%Y-%m-%d}T{hh:02d}:{mm:02d}:{ss:02d}"


def _read_shared_strings(zf, names):
    if "xl/sharedStrings.xml" not in names:
        return []
    root = _read_xml_member(zf, "xl/sharedStrings.xml")
    strings = []
    for si in root:
        if _strip_ns(si.tag) != "si":
            continue
        pieces = []
        for child in si:
            tag = _strip_ns(child.tag)
            if tag == "t":
                pieces.append(child.text or "")
            elif tag == "r":
                for sub in child:
                    if _strip_ns(sub.tag) == "t":
                        pieces.append(sub.text or "")
        strings.append("".join(pieces))
    return strings


def _read_date_styles(zf, names):
    if "xl/styles.xml" not in names:
        return set()
    root = _read_xml_member(zf, "xl/styles.xml")
    custom = {}
    date_xf_indices = set()
    for section in root:
        tag = _strip_ns(section.tag)
        if tag == "numFmts":
            for fmt in section:
                if _strip_ns(fmt.tag) == "numFmt" and fmt.get("numFmtId") is not None:
                    try:
                        custom[int(fmt.get("numFmtId"))] = fmt.get("formatCode", "")
                    except ValueError:
                        continue
    for section in root:
        if _strip_ns(section.tag) == "cellXfs":
            for idx, xf in enumerate(section):
                if _strip_ns(xf.tag) == "xf":
                    try:
                        fmt_id = int(xf.get("numFmtId", "0"))
                    except ValueError:
                        fmt_id = 0
                    if _is_date_format(fmt_id, custom):
                        date_xf_indices.add(idx)
    return date_xf_indices


def _workbook_sheet_targets(zf, names):
    if "xl/workbook.xml" not in names:
        raise ValueError("Missing xl/workbook.xml in workbook")
    wb_root = _read_xml_member(zf, "xl/workbook.xml")
    date1904 = False
    sheets_meta = []
    for child in wb_root:
        tag = _strip_ns(child.tag)
        if tag == "workbookPr":
            date1904 = (child.get("date1904") or "").strip().lower() in ("1", "true")
        elif tag == "sheets":
            for sheet in child:
                if _strip_ns(sheet.tag) == "sheet":
                    name = sheet.get("name")
                    rid = next((v for k, v in sheet.attrib.items() if _strip_ns(k) == "id"), None)
                    if name and rid:
                        sheets_meta.append((name, rid))
    rels_path = "xl/_rels/workbook.xml.rels"
    if rels_path not in names:
        raise ValueError("Missing xl/_rels/workbook.xml.rels in workbook")
    rels_root = _read_xml_member(zf, rels_path)
    rel_map = {}
    for rel in rels_root:
        if _strip_ns(rel.tag) == "Relationship":
            rid = rel.get("Id")
            target = rel.get("Target")
            if rid and target:
                rel_map[rid] = _resolve_rel_target("xl", target)
    targets = []
    for name, rid in sheets_meta:
        target = rel_map.get(rid)
        if target and target in names:
            targets.append((name, target))
    return date1904, targets


def read_xlsx_sheets(path, requested=None, allow_cached_formulas=False):
    """Yield (sheet_name, physical_rows, metadata) from an OOXML .xlsx workbook securely."""
    head = path.read_bytes()[:8]
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError("Encrypted or legacy binary Excel workbook is not supported")
    if not head.startswith(b"PK"):
        raise ValueError("Not a valid OOXML .xlsx archive: " + path.name)
    try:
        zf = zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Corrupt .xlsx archive: " + str(exc)) from exc
    with zf:
        names = _check_archive_security(zf)
        date1904, targets = _workbook_sheet_targets(zf, names)
        if not targets:
            raise ValueError("Workbook contains no readable worksheets")
        shared_strings = _read_shared_strings(zf, names)
        date_styles = _read_date_styles(zf, names)
        matched = False
        for sheet_name, target in targets:
            if requested is not None and sheet_name != requested:
                continue
            matched = True
            ws_root = _read_xml_member(zf, target)
            sheet_data = next((c for c in ws_root if _strip_ns(c.tag) == "sheetData"), None)
            populated = {}
            cached_formulas = []
            max_col = -1
            prev_row = 0
            if sheet_data is not None:
                for row_el in sheet_data:
                    if _strip_ns(row_el.tag) != "row":
                        continue
                    r_attr = row_el.get("r")
                    row_num = int(r_attr) if r_attr and r_attr.isdigit() else prev_row + 1
                    if row_num < 1 or row_num > MAX_ROWS:
                        raise ValueError(f"Worksheet {sheet_name} exceeds row cap at row {row_num}")
                    prev_row = row_num
                    row_cells = {}
                    seq_col = 0
                    for cell_el in row_el:
                        if _strip_ns(cell_el.tag) != "c":
                            continue
                        ref = cell_el.get("r") or ""
                        match = _CELL_REF.fullmatch(ref)
                        if match:
                            col_idx = _col_to_index(match.group(1))
                            coord = ref
                        else:
                            col_idx = seq_col
                            coord = f"R{row_num}C{col_idx + 1}"
                        seq_col = col_idx + 1
                        if col_idx >= MAX_COLS:
                            raise ValueError(f"Worksheet {sheet_name} exceeds column cap at {coord}")
                        cell_type = cell_el.get("t", "")
                        style_attr = cell_el.get("s")
                        style_idx = int(style_attr) if style_attr and style_attr.isdigit() else None
                        f_el = v_el = is_el = None
                        for child in cell_el:
                            ctag = _strip_ns(child.tag)
                            if ctag == "f":
                                f_el = child
                            elif ctag == "v":
                                v_el = child
                            elif ctag == "is":
                                is_el = child
                        if f_el is not None:
                            formula_text = (f_el.text or "").strip()
                            if not allow_cached_formulas:
                                raise ValueError(
                                    f"Formula cell {sheet_name}!{coord} requires allow_cached_formulas: true"
                                )
                            if v_el is None or v_el.text is None:
                                raise ValueError(f"Formula cell {sheet_name}!{coord} has no cached value")
                        if v_el is None and is_el is None and f_el is None:
                            continue
                        if cell_type == "s":
                            idx = int((v_el.text or "").strip())
                            if not (0 <= idx < len(shared_strings)):
                                raise ValueError(f"Invalid shared string index at {sheet_name}!{coord}")
                            text = shared_strings[idx]
                        elif cell_type == "inlineStr":
                            pieces = []
                            if is_el is not None:
                                for sub in is_el.iter():
                                    if _strip_ns(sub.tag) == "t":
                                        pieces.append(sub.text or "")
                            text = "".join(pieces)
                        elif cell_type == "b":
                            text = "TRUE" if (v_el is not None and (v_el.text or "").strip() == "1") else "FALSE"
                        elif cell_type in ("str", "e"):
                            text = (v_el.text or "") if v_el is not None else ""
                        else:
                            text = (v_el.text or "") if v_el is not None else ""
                            if style_idx in date_styles and text:
                                text = _excel_serial_to_iso(text, date1904=date1904)
                        if f_el is not None:
                            cached_formulas.append({
                                "sheet": sheet_name, "cell": coord,
                                "formula": (f_el.text or "").strip(), "cached": text,
                            })
                        row_cells[col_idx] = text
                        if col_idx > max_col:
                            max_col = col_idx
                    if row_cells:
                        populated[row_num] = row_cells
            if not populated:
                yield sheet_name, [], {"cached_formulas": cached_formulas, "sheet": sheet_name}
                continue
            min_row, max_row = min(populated), max(populated)
            width = max_col + 1
            if (max_row - min_row + 1) * width > MAX_GRID_CELLS:
                raise ValueError(f"Worksheet {sheet_name} grid size exceeds safety limit")
            physical_rows = []
            for r in range(min_row, max_row + 1):
                if r not in populated:
                    physical_rows.append((r, r, [], True))
                else:
                    rmap = populated[r]
                    last_col = max(rmap)
                    cells = [rmap.get(c, "") for c in range(last_col + 1)]
                    # Pad up to width if needed? Wait: preserve exact row span up to last populated cell
                    # so preamble banners (1 cell) and ragged rows remain distinguishable!
                    physical_rows.append((r, r, cells, False))
            yield sheet_name, physical_rows, {"cached_formulas": cached_formulas, "sheet": sheet_name,
                                              "sheet_width": width}
        if requested is not None and not matched:
            raise ValueError("Unknown worksheet " + requested)


def clean_physical_rows(raw_rows, name, relation, options, normalize_fn):
    """Apply explicit dirty-table intake rules while preserving exact physical row accounting."""
    skip_preamble = options.get("skip_preamble_rows", 0)
    skip_blank = bool(options.get("skip_blank_rows", False))
    skip_repeated = bool(options.get("skip_repeated_headers", False))
    footer_prefixes = [str(p) for p in (options.get("skip_footer_prefixes") or []) if str(p)]
    ragged_mode = options.get("ragged_rows", "error")
    is_xlsx = bool(options.get("_xlsx_pad_trailing", False))

    skipped = []
    idx = 0
    total = len(raw_rows)

    def _is_blank(cells, is_sparse):
        return is_sparse or not cells or all((normalize_fn(c) or "") == "" for c in cells)

    def _record_skip(start, end, cells, reason):
        skipped.append({
            "dataset": name, "relation": relation or "",
            "row": start, "line_end": end, "reason": reason,
            "raw_text": " | ".join("" if c is None else str(c) for c in cells),
        })

    if skip_preamble == "auto":
        non_blank_widths = [len(cells) for _, _, cells, sp in raw_rows if not _is_blank(cells, sp)]
        counts = Counter(non_blank_widths)
        # Prefer the widest consistent width (>=2) appearing at least twice, or max width.
        modal_candidates = [w for w, cnt in counts.items() if w >= 2 and cnt >= 2]
        target_width = max(modal_candidates) if modal_candidates else (max(non_blank_widths) if non_blank_widths else 0)
        while idx < total:
            start, end, cells, sp = raw_rows[idx]
            if _is_blank(cells, sp):
                _record_skip(start, end, cells, "preamble_blank")
                idx += 1
                continue
            non_empty = sum(1 for c in cells if normalize_fn(c))
            if target_width >= 2 and (len(cells) < target_width or non_empty == 1):
                _record_skip(start, end, cells, "preamble")
                idx += 1
                continue
            break
    elif isinstance(skip_preamble, int) and skip_preamble > 0:
        for _ in range(min(skip_preamble, total)):
            start, end, cells, _ = raw_rows[idx]
            _record_skip(start, end, cells, "preamble")
            idx += 1

    if skip_blank:
        while idx < total and _is_blank(raw_rows[idx][2], raw_rows[idx][3]):
            start, end, cells, sp = raw_rows[idx]
            _record_skip(start, end, cells, "sparse_blank_row" if sp else "blank_row")
            idx += 1

    if idx >= total:
        return [], [], skipped, {"physical_records": total, "header_records": 0,
                                 "data_records": 0, "skipped_rows": len(skipped), "padded_rows": 0}

    _, _, header_cells, _ = raw_rows[idx]
    columns = list(header_cells)
    header_records = 1
    header_width = len(columns)
    norm_header = [normalize_fn(c) or "" for c in columns]
    idx += 1

    data_records = []
    padded_rows = 0
    while idx < total:
        start, end, cells, sp = raw_rows[idx]
        idx += 1
        if _is_blank(cells, sp):
            if skip_blank:
                _record_skip(start, end, cells, "sparse_blank_row" if sp else "blank_row")
                continue
            data_records.append((start, end, [""] * header_width))
            continue
        first_non_empty = next((normalize_fn(c) or "" for c in cells if normalize_fn(c)), "")
        if footer_prefixes and any(first_non_empty.casefold().startswith(p.casefold()) for p in footer_prefixes):
            _record_skip(start, end, cells, "footer_note")
            continue
        # In .xlsx, trailing empty cells in a data row are not serialized as <c> elements;
        # pad trailing blanks up to header width while still catching overflow cells (> header_width).
        row_cells = list(cells)
        if is_xlsx and len(row_cells) < header_width:
            row_cells.extend([""] * (header_width - len(row_cells)))
        if skip_repeated and len(row_cells) == header_width and [normalize_fn(c) or "" for c in row_cells] == norm_header:
            _record_skip(start, end, row_cells, "repeated_header")
            continue
        if len(row_cells) != header_width:
            if ragged_mode == "quarantine":
                _record_skip(start, end, row_cells, "ragged_row")
                continue
            if ragged_mode == "pad":
                if len(row_cells) < header_width:
                    row_cells.extend([""] * (header_width - len(row_cells)))
                    padded_rows += 1
                else:
                    _record_skip(start, end, row_cells, "ragged_row_overflow")
                    continue
        data_records.append((start, end, row_cells))

    accounting = {
        "physical_records": total,
        "header_records": header_records,
        "data_records": len(data_records),
        "skipped_rows": len(skipped),
        "padded_rows": padded_rows,
    }
    return columns, data_records, skipped, accounting


def diagnose_dirty_rows(raw_rows, normalize_fn, is_xlsx=False):
    """Read-only structural scan for inspect: identify banners, blanks, repeats, footers, ragged rows."""
    hints = []
    recommended = {}
    if not raw_rows:
        return hints, recommended

    def _is_blank(cells, sp):
        return sp or not cells or all((normalize_fn(c) or "") == "" for c in cells)

    widths = [len(cells) for _, _, cells, sp in raw_rows if not _is_blank(cells, sp)]
    if not widths:
        return hints, recommended
    counts = Counter(widths)
    modal_candidates = [w for w, cnt in counts.items() if w >= 2 and cnt >= 2]
    target_w = max(modal_candidates) if modal_candidates else max(widths)

    preamble = 0
    for _, _, cells, sp in raw_rows:
        non_empty = sum(1 for c in cells if normalize_fn(c))
        if _is_blank(cells, sp) or (target_w >= 2 and (len(cells) < target_w or non_empty == 1)):
            preamble += 1
        else:
            break
    if preamble:
        hints.append(f"{preamble} leading preamble/banner line(s) before header")
        recommended["skip_preamble_rows"] = "auto"

    header_idx = preamble
    if header_idx >= len(raw_rows):
        return hints, recommended
    header = [normalize_fn(c) or "" for c in raw_rows[header_idx][2]]
    body = raw_rows[header_idx + 1:]
    blanks = sum(1 for _, _, cells, sp in body if _is_blank(cells, sp))
    if blanks:
        hints.append(f"{blanks} blank separator row(s)")
        recommended["skip_blank_rows"] = True
    repeats = sum(
        1 for _, _, cells, sp in body
        if not _is_blank(cells, sp) and len(cells) == len(header)
        and [normalize_fn(c) or "" for c in cells] == header
    )
    if repeats:
        hints.append(f"{repeats} repeated header row(s) inside table")
        recommended["skip_repeated_headers"] = True
    ragged = sum(
        1 for _, _, cells, sp in body
        if not _is_blank(cells, sp) and (len(cells) > len(header) if is_xlsx else len(cells) != len(header))
    )
    if ragged:
        hints.append(f"{ragged} ragged row(s) with column count != {len(header)}")
        recommended["ragged_rows"] = "quarantine"
    return hints, recommended
