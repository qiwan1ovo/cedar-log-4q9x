# Scion Revision

Build academic PowerPoint presentations from real `.pptx`/`.potx` templates or perform controlled, auditable revisions on existing decks with untouched-slide XML locks, native tables/charts/workbooks, aspect-preserving paper figures, speaker notes, cross-domain quantitative claim verification and PDF/PNG visual review.

## Local installation & commands

Requires Python 3.9+ and the following packages:

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B -m pip install python-pptx lxml Pillow PyMuPDF jsonschema
python3 -B "$KIT_HOME/engine/scion_revision.py" inspect
# Review /app/work/revision_digest.md and save /app/work/patch_spec.json
python3 -B "$KIT_HOME/engine/scion_revision.py" build
```

Optional: install LibreOffice (`soffice`/`libreoffice` on `PATH`) for real PDF export and per-slide PNG visual review (`SOFFICE_TIMEOUT`, default 90 seconds). Without LibreOffice, native XML, workbook, bounds, WCAG and factual audits still run and record the preview limitation honestly; contracts with a mandatory PDF remain `partial` rather than fabricating a placeholder PDF.

All commands accept `--input`, `--work`, `--output` (aliases `--source`, `--scratch`, `--publish`). Use `init` / `build` / `verify` / `finalize --finalize-values FILE` when stepping through stages manually.

## Package layout

| Path | Purpose |
|---|---|
| `engine/scion_revision.py` | Main CLI, template loader, slide composer, XML-locked editor and package auditor |
| `engine/claim_audit.py` | Read-only material/PDF/image indexer, quantitative claim audit, stale-reading detector, checklist and speaking time budget |
| `engine/delivery.py` | Path safety, multi-form output contract adapter, allowlist filtering and receipt sealing |
| `engine/deck_proof.py` | Optional LibreOffice PDF export, PNG preview generation and overlap/overflow visual review |
| `schemas/slide-delta.schema.json` | JSON Schema 2020-12 work-order contract and examples |
| `audit/tool_probes.py` | Six standalone adversarial fault-injection probes |
| `fixtures/smoke_check.py` | End-to-end offline synthetic presentation walkthrough |

## Key capabilities

- **Read-only source cataloging (`inspect`)**: Indexes `.pptx`/`.potx` presentations (canvas size, masters/layouts, shape IDs, tables, chart caches, embedded workbook formulas, speaker notes), `.md`/`.txt`/`.json` materials and work orders, `.pdf` documents (page count, TOC, text excerpts), `.csv`/`.tsv` headers, and `.png`/`.jpg` figure pixel dimensions and aspect ratios.
- **Template inheritance (`template`)**: Loads `.pptx` or `.potx` templates, strips sample slides and sample-only media, preserves masters, layouts, theme colors, footers and canvas dimensions (4:3, 16:9 or custom), auto-fits text sizes to avoid overflow, and reports inherited template contrast without aborting on template themes.
- **Rich slide authoring (`add`)**: Supports action titles, concise bullet lists (up to 7 points), two-column comparison layouts (`columns`), three-rule native tables (`table`), native editable charts with embedded workbooks (`chart`), aspect-preserving paper figures with captions (`figure`), source credits (`credit`), multi-paragraph speaker notes (`notes`), per-slide source anchors (`sources`) and speaking-time targets (`budget`).
- **Controlled editing (`edits`)**: Supports cross-run `words`, exact `cell`, single-point `point` (with atomic `mirror` table sync), full `series` workbook replacement, `chart_title`, multi-paragraph `rewrite`, speaker `note` (`before`/`after`, `set`, `replace_all`), aspect-safe `figure` insertion/replacement, plus `remove` and `order`, keeping untouched slides and untouched notes byte-identical.
- **Independent dual verification**: Separates `file_integrity_passed` (OPC, XML locks, workbook readback, canvas bounds, WCAG contrast, PDF review) from `factual_status` (cross-domain quantitative claim tuple verification that catches co-located metric swaps, group/unit/basis/direction drift, and flags unverified readings without discarding verified work), plus `stale_readings` detection and `checklist` readback.
- **Flexible contracts & deterministic replay**: Binds `editable_source`, `export_artifact`, `content_map`, `evidence_map`/`claim_source_map`, `slide_plan`/`deck_plan`, `speaker_notes`, `compliance_checks` and `exceptions` across flat maps, nested descriptors and JSON Schema. Exports `reproduce.py` and `reproduce.sh` to verify byte-identical replay against locked inputs.

## Offline verification

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/fixtures/smoke_check.py"
python3 -B "$KIT_HOME/audit/tool_probes.py"
python3 -B -m unittest discover -s "$KIT_HOME/tests" -v
```

## Known boundaries

- Single-point and full-series chart edits require a dedicated single-sheet embedded XLSX workbook without formulas; formula-driven cells and workbooks shared across multiple charts are intentionally protected.
- Real PDF/PNG visual verification requires LibreOffice + PyMuPDF in the runtime environment; when absent, native checks still execute and mark `rendered: false` with an explicit note in `warnings` and `exceptions`.
- Quantitative claim auditing verifies explicit numeric assertions anchored in local text, JSON, CSV/TSV or PDF sources; implicit multi-sentence inference remains subject to human review.
