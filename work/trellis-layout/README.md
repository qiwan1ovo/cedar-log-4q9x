# Trellis Layout

Apply an institutional PPTX or POTX template to an editable research presentation, or compose slides from papers, figures and measurements. The workflow is suitable for research across disciplines. Agronomy examples illustrate how to preserve crop identifiers, treatment conditions and units.

## Run locally

Use Python 3.9+ with python-pptx, lxml, Pillow, PyMuPDF and jsonschema. LibreOffice is optional for production runs unless the contract requires a PDF. The full test suite requires a working local LibreOffice installation. No network service is required.

```sh
KIT_HOME=/skills/weekly-skill
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=/skills/trellis-layout
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=.
ENTRY="$KIT_HOME/engine/trellis_layout.py"
python3 -B "$ENTRY" inspect
# Review the generated starter and save /app/work/layout_plan.json
python3 -B "$ENTRY" run --plan /app/work/layout_plan.json
python3 -B "$ENTRY" verify
```

The defaults are `/input`, `/app/work` and `/app/output`. Use three disjoint directories. All actions accept `--input --work --output` or `--source --scratch --publish` with the corresponding paths. `inspect` writes only working files. `build` and `run` normally perform automatic readback. For an explicitly staged transfer, run `init`, edit `adapt_spec.json`, then run `build` and `verify`. Only the last step can mark a staged build completed. `finalize` verifies an existing edition and applies reviewed contract values.

A supplied `--plan` or `--spec` has priority. Otherwise the newest of `adapt_spec.json` and `layout_plan.json` wins over `layout.starter.json`. Source and template aliases include `source` and `master`. Only reviewed inputs are replayed. Re-inventory changed materials before reuse.

## Inspect the source

The read-only inventory includes input hashes, CSV/TSV headers, slide layouts, native placeholder boxes, theme colors and typefaces. Review `layout_digest.md` and `layout.starter.json`. The starter's `page_plan` summarizes the proposed role, layout and target sizes. Its `document_sources` maps each PDF, Markdown, TXT and TeX path to headings, captions and quantitative passages with page numbers. Text uses explicit form feeds and TeX page boundaries. PDF extraction uses the text layer and bookmarks. Scanned pages may have no text. No TeX is executed and no OCR is performed.

`case.json` and `task.md` are optional. Missing task text is empty. For a missing case file the engine starts with `{}`. The first available identifier among `case_id`, `id` and `task_id` is used with its original JSON type. A deterministic `auto-xxxxxxxx` ID comes from the SHA-256 of the sorted input snapshot when all are absent. Fallbacks produce warnings. Bad JSON, duplicate keys, unsafe paths and ambiguous deck assignments stop the run. An explicit contract remains binding.

## Choose or compose slides

For existing slides, select the PPTX draft and the target template. The following plan requests extra native objects on slide 2. A CSV or TSV chart needs distinct literal categories, unique column names and finite values. Use `column`, `bar` or `line`. An empty measurement is allowed in a table. A measured zero stays zero.

```json
{
  "draft": "rice.pptx",
  "template": "faculty.potx",
  "deliver": "adapted.pptx",
  "objects": [
    {"slide": 2, "type": "table", "file": "plots.csv", "columns": ["line", "wet_SPAD", "dry_SPAD"]},
    {"slide": 2, "type": "chart", "chart_type": "bar", "file": "plots.csv", "columns": ["line", "wet_SPAD", "dry_SPAD"]}
  ]
}
```

For a paper without a draft, create `pages` from checked evidence. This illustrative example assumes the named files exist and the PDF crop lies inside page 3.

```json
{
  "draft": null,
  "template": "faculty.potx",
  "table_style": {"header_fill": "accent1", "stripe_fill": "#D0D8E7", "body_fill": "transparent"},
  "pages": [
    {"title": "Wheat at heading", "subtitle": "North station\nSpring trial"},
    {
      "title": "Canopy response under irrigation",
      "left": {"picture": {"file": "study.pdf", "page": 3, "box": [42, 90, 302, 282]}},
      "right": {"table": {"headers": ["Plot", "Yield\n(t/ha)"], "rows": [["001", "6.3"], ["002", ""]]}},
      "metrics": [{"label": "Plot 001", "value": "6.3", "unit": "t/ha"}],
      "provenance": [{"file": "study.pdf", "page": 3, "figure": "Fig. 2", "conditions": "Irrigated", "uncertainty": "Unreported"}],
      "notes": "Plot 002 has no reported value."
    }
  ]
}
```

- Use `picture`, `image` or `figures` for input files. PNG and JPEG bytes pass through. BMP, TIFF, GIF and WebP use the first frame converted to PNG with a warning. PDF `page` starts at 1. The crop `box` is `[x0,y0,x1,y1]` in points from the upper left. A 3× render is capped at 24 million pixels.
- Use `left` and `right` or up to two `exhibits`, each containing a picture, text, table or chart. Inline charts accept `categories` plus `values` or `series`. An example is `{"categories":["001","002"],"series":[{"name":"SPAD","values":[41.2,38.7]}]}`. Top-level page CSV objects use `file` and `columns`. Optional `metrics` use the target accent color. References under `provenance` must resolve inside the input root.
- Leave `layouts` empty for semantic matching or supply one 1-based index or unique name per slide. A page may also name its `layout`. Cover, short section heading, comparison, table, chart, figure and standard content are scored separately. When new evidence turns an earlier section heading into a results page, the engine replaces the section layout in memory and records the choice in the audit. Empty custom layouts fall back to clear canvas regions with a warning.
- The default `title_pt` value 28 enables native sizing. Typical cover titles use 36–44 pt, up to 54 pt with a larger native title. Subtitles use 18–24 pt. Regular headings normally use 28–36 pt with at least 4 pt separation from body text. Long headings wrap and shrink to a floor of 14 pt or a higher selected floor. Other text starts at `body_pt` 18 with one estimated 2 pt reduction, controlled by `step_pt` and `min_pt`. The rendered repair pass is separate.
- Clear native placeholders retain their original geometry. Banners, grouped logos and page fields reserve space. Large background pictures are sampled as surfaces. Dynamic page numbers remain fields. Draft groups require explicit `"flatten_groups": true` to place children independently. Complex vector arrangements need visual review.

See [the JSON schema](schemas/layout-transfer.schema.json) for the full plan format.

## Check the result

| Evidence | What to review |
|---|---|
| `transfer_audit.json` and `transfer_report.md` | Per-page sizes, role, layout, slot bindings, XML and RGB contrast, measured defects, timings and repair comparisons |
| `evidence_map.json` | Input and image hashes, PDF crop and provenance, native objects, chart data and workbook SHA-256 |
| `speaker_notes.md` | Supplied notes and explicitly labeled suggested cues |
| `slides.pdf` and `previews/` | Real Office rendering when available |
| `render_review.json` in the work directory | Per-span RGB measurements, editable object IDs, cell positions, inherited warnings, trial history and page hashes |
| `result.json` | Status, contract checks, source and artifact digests, warnings and missing fields |

The engine reopens the deck, checks master, layout, theme, notes master and linked part bytes, and rejects generated AutoFit. Inherited AutoFit is listed for review. Scientific runs retain superscript and subscript baselines. Picture proportion error is limited to 2%. Native tables retain merges, multiline text, natural row heights and three explicit rules. Office banding is disabled. Each cell uses its effective fill. XML contrast below 4.0 blocks a cell and values from 4.0 to below 4.5 produce a warning. Charts receive theme colors and explicit text, axis and panel styles. Workbook bytes, formulas, caches, category order, axis units and title text are audited independently.

The renderer locates `soffice.com` or `soffice.exe` on Windows and `libreoffice` or `soffice` on Unix. A process lock serializes exports. `SOFFICE_TIMEOUT` defaults to 90 seconds. PyMuPDF samples rendered RGB pixels within and immediately around text. Editable contrast below 4.5:1, edge overflow, overlaps and title anomalies enter the repair gate. Frozen decorations qualify for advisory treatment only when no editable box intersects them. Up to two rounds may alter the affected slides and their private charts. Each round repeats the native audit and PDF export. Every edited page must improve and every untouched page must retain its pixel SHA-256. Remaining defects or regressions reject the candidate. Review complex artwork, local background changes, font substitutions, outlined text and scientific claims manually. Missing optional rendering is disclosed. A mandatory PDF cannot be replaced by a native-only check.

An empty or absent `allowed_files` gives open publication. A populated list restricts the output directory. A required `report.md` receives the same report. Contracts accept JSON Schema, nested descriptors, flat filename maps and explicit required fields or files. Use `output_contract_check.needs_agent_mapping` to locate unresolved answers and `finalize --finalize-values FILE` to supply reviewed values. Verify `completed` and `contract_valid` before delivery. Replay with `python3 -B /app/output/reproduce.py --kit-home "$KIT_HOME" --source /input --scratch /app/check-work --publish /app/check-output`. Replay requires the original snapshot and any reviewed overlay.

## Offline acceptance

```sh
KIT_HOME=/skills/weekly-skill
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=/skills/trellis-layout
[ -f "$KIT_HOME/engine/trellis_layout.py" ] || KIT_HOME=.
python3 -B "$KIT_HOME/fixtures/smoke_check.py"
python3 -B "$KIT_HOME/audit/tool_probes.py"
python3 -B -m unittest discover -s "$KIT_HOME/tests" -v
```

The native smoke check reopens the wheat presentation and the 6.3 t/ha observation. Nine probes cover read-only intake, independent tampering tests, RGB attribution, regression rejection and contract replay. The real rendering suite exports two initial decks in one local Office batch, checks the CLI input hashes against those decks, then exports the repaired deck separately. See [SUBMISSION.md](SUBMISSION.md) for measured times and counts.
