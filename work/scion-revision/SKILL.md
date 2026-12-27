---
name: scion-revision
description: Build academic PowerPoint decks from templates or revise existing PPTX files with untouched-slide XML locks, native tables/charts/workbooks, aspect-safe paper figures, speaker notes, quantitative claim verification and PDF/PNG visual review.
---

# Scion Revision

Use this skill to produce or revise editable, evidence-backed academic presentations from real research materials, work orders, templates (`.pptx`/`.potx`) and starting decks.
Read `/input/case.json`, `/input/task.md`, any `material.json` or `artifacts/slide-workorder.json`, paper PDFs/Markdown/tables and figures before drafting a plan. Keep `/input` strictly read-only, stage plans in `/app/work`, and verify deliverables in `/app/output`.

## Step 1 — Inspect real inputs in one command

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/scion_revision.py" inspect
# Review /app/work/revision_digest.md, /app/work/object_inventory.json and /app/work/revision.starter.json.
# Save your reviewed plan to /app/work/patch_spec.json (or revision_plan.json / revision.starter.json), then build:
python3 -B "$KIT_HOME/engine/scion_revision.py" build
```

`inspect` catalogs all `.pptx`/`.potx` files (slides, canvas inches, layouts, shape IDs, tables, chart series, embedded workbook formulas, notes), text/Markdown/JSON passages and work-order metadata, PDF page counts/TOC/excerpts, CSV/TSV headers, and PNG/JPEG figure pixel dimensions and aspect ratios.
- If `/input` contains both a starting deck and a template, inspect both explicitly and set `"draft"` and `"template"` in `patch_spec.json` (`"draft": null, "template": "..."` for template-based creation; `"draft": "starting-deck.pptx"` for revising an existing deck).
- Match the work order's exact output filename via `"deliver"` (for example `"deliver": "presentation.pptx"` when requested).
- `build` automatically resolves plans in order `--plan`/`--spec` → `patch_spec.json` → `revision_plan.json` → `revision.starter.json`, executes edits/generation, runs independent native + visual + factual audits, and publishes verified files. Use `verify` for an independent post-delivery readback or `finalize --finalize-values FILE` only if `output_contract_check.needs_agent_mapping` lists extra computed fields. All commands accept `--input`/`--work`/`--output` (aliases `--source`/`--scratch`/`--publish`).

## Step 2 — Plan the academic storyline and avoid common slide defects

Before writing `patch_spec.json`, align the deck to the audience, slide target and speaking duration:
1. **Narrative arc & time budget**: Map slides to `Problem → Method → Key Results → Limitations & Conclusion`. Assign each slide a `role` and `seconds`, and set `"budget": {"minutes": <target>, "audience": "<audience>", "target_slides": <N>}`.
2. **Action titles & low density**: Make every slide title state the concrete takeaway rather than a generic label (`"Results"`). Keep bullets concise (3–5 crisp points, never raw pasted abstracts). Use `columns` for side-by-side method/ablation comparisons.
3. **Original figures vs. native charts/tables**:
   - Insert bitmap plots, micrographs or architecture diagrams via `figure` (aspect-ratio preserved, never stretched or fabricated) with an accurate `caption` and source numbering.
   - Use native `table` (three-rule academic styling) or `chart` (with embedded XLSX workbook) only when exact numeric values exist in the source material.
4. **Speakable notes with limitations**: Write multi-paragraph `notes` (`\n`-separated) covering transitions, spoken interpretation of key numbers, experimental conditions and study limitations, sized to the speaking budget (~135 English words/min or ~200 CJK chars/min).
5. **Source traceability & anti-swap claim audit**: Attach `sources` anchors (`file`, `locator`, `figure_or_table`) and `credit` footlines to each slide, and add `evidence_checks` for key quantitative claims to guard against swapping co-located metrics, groups, denominators, units (`%` vs `pp`), or inequality directions.

## Step 3 — Declarative work-order patterns (`patch_spec.json`)

All slide, shape, table row/column, chart series/point and insertion `at` indices are **one-based** (`layout` index on templates is zero-based, or pass a layout name).

### Pattern A — Build a new deck from a real `.pptx`/`.potx` template
Sample slides and sample-only media are stripped cleanly while masters, layouts, theme colors, footers and canvas dimensions (4:3, 16:9 or custom) are preserved.

```json
{
  "draft": null,
  "template": "artifacts/target-template.pptx",
  "deliver": "presentation.pptx",
  "budget": {"minutes": 6, "audience": "peer reviewers", "target_slides": 3},
  "add": [
    {
      "role": "cover",
      "title": "Cross-Modal Retrieval Cuts Latency 3.4x Without Accuracy Loss",
      "lines": ["Methods & Empirical Findings", "Peer Review Seminar"],
      "notes": "Open with the core takeaway and talk roadmap.\nState the evaluation benchmark scope.",
      "sources": [{"file": "material.json", "locator": "$.title"}]
    },
    {
      "role": "result",
      "title": "Model X reaches 93.6% accuracy on Cohort B (n=120)",
      "figure": {"path": "artifacts/fig2.png", "caption": "Fig. 2: Latency vs. accuracy frontier."},
      "lines": ["Outperforms baseline by +4.2 pp.", "Retains 85% recall under noisy inputs."],
      "credit": "Source: Section 3.2, Fig. 2 & Table 1",
      "notes": "Walk through Fig. 2 left to right.\nNote that Cohort B excludes missing-sensor trials."
    },
    {
      "role": "limitations",
      "title": "Ablation confirms gain; single-center cohort remains a limit",
      "columns": [
        {"heading": "Validated Gains", "lines": ["3.4x lower p95 latency.", "Consistent across 3 folds."]},
        {"heading": "Scope Limits", "lines": ["Single-center data (n=120).", "Requires quantized weights."]}
      ],
      "notes": "Summarize trade-offs and immediate next validation steps."
    }
  ],
  "evidence_checks": [
    {"slide": 2, "measure": "accuracy", "entity": "Model X", "window": "Cohort B",
     "figure": 93.6, "unit": "%", "basis": "n=120",
     "origin": "material.json", "anchor": "$.results[0].text",
     "excerpt": "Model X achieved 93.6% accuracy and 85% recall on Cohort B (n=120)."}
  ]
}
```

### Pattern B — Targeted revision of an existing deck (with XML lock on untouched slides)
Untouched slides and untouched speaker notes remain byte-identical.

```json
{
  "draft": "starting-deck.pptx",
  "deliver": "presentation.pptx",
  "edits": [
    {"op": "words", "slide": 1, "shape": 2, "before": "Leaf SPDA", "after": "Leaf SPAD", "count": 1},
    {"op": "point", "slide": 2, "shape": 3, "series": 1, "point": 1, "before": "3.14", "after": "-0.72",
     "mirror": {"slide": 1, "shape": 4, "row": 2, "column": 2}},
    {"op": "chart_title", "slide": 2, "shape": 3, "before": "3.14", "after": "-0.72"},
    {"op": "rewrite", "slide": 1, "shape": 5, "lines": ["Revised finding for review panel.", "Key caveat noted."]},
    {"op": "note", "slide": 2, "replace_all": "Updated reading is -0.72.\nExplain measurement window."}
  ],
  "remove": [],
  "order": [],
  "add": [],
  "checklist": [
    {"id": "WO-1", "slide": 2, "target": "notes", "expected": {"contains": "-0.72", "absent": "3.14"}}
  ]
}
```

Supported `edits[]` operations:
- `words` (`text`/`replace`): exact cross-run literal replacement preserving styling and fields.
- `cell` (`table`): exact full-cell update on non-subordinate table cells (keep leading zeros / trailing decimals as strings).
- `point` (`chart`) with optional `mirror`: single chart point + embedded XLSX cell + mirrored table cell in one atomic step.
- `series` (`replace_chart`): full category & series replacement on a dedicated formula-free embedded-workbook chart.
- `chart_title`: update native `<c:title>` text (`before`/`after` or `text`).
- `rewrite` (`set_text`): rewrite multi-paragraph text frames for audience/compression adaptation while keeping first-paragraph styling and fitting font size safely.
- `note` (`notes`): edit existing notes (`before`/`after`), populate empty notes (`set`), or overwrite multi-paragraph notes (`replace_all`).
- `figure` (`image`): insert an aspect-safe PNG/JPEG (`path`, optional `caption`, `box: [x,y,w,h]`) or replace an existing picture (`shape`).
- Use `remove` (original positions), `order` (retained original positions) and `add` (with optional one-based final `at` position) to delete, reorder or append slides.

## Step 4 — Review dual verification and refine

After `build`, inspect `/app/output/result.json` and visual previews:
- **File vs. factual checks are reported separately**: verify `file_integrity_passed`, `bounds_check`, `wcag`, `stale_readings` (leftover old numbers in captions, titles, notes or summary slides), `checklist_results`, `time_budget` and `factual_status` (`verified`, `review_required`, `conflict_detected`, `not_applicable`).
- Explicit conflicts (e.g., metric swap, wrong unit or reversed inequality) block release with details in `/app/work/claim_audit_failure.json`; unsupported numbers without source citations stay in `unverified_claims` with `review_required: true` while preserving verified edits.
- When LibreOffice is installed (`SOFFICE_TIMEOUT`, default 90s), `build` exports real `slides.pdf` and `previews/slide-NNN.png` and checks for blank pages, overlapping lines and PDF edge overflow.

## Step 5 — Delivery contract and budget discipline

- Open deliveries publish the editable PPTX, `slides.pdf` + `previews/` (when rendered), `deck_plan.json`, `speaker_notes.md` (when notes exist or requested), `evidence_map.json`, `content_map.json`, `change_log.md`, `reproduce.py`, `reproduce.sh` and `result.json`.
- Contracts bind `editable_source`, `deck`, `pptx`, `output_pptx`, `revised_deck`, `slide_deck`, `presentation`; `export_artifact`, `deck_pdf`, `pdf`, `presentation_pdf`; `content_map`, `evidence_map`/`claim_source_map`, `slide_plan`/`deck_plan`, `speaker_notes`, `change_log`, `compliance_checks` and `exceptions` across flat maps, nested descriptors and JSON Schema. `allowed_files` trims publication when non-empty.
- **Budget rule (64 calls / 900s)**: deliver a complete, verified v1 bundle within the first 40% of budget, then iterate on storyline clarity, stale readings and visual polish, keeping the final 25% for readback checks. Never fabricate missing figures, data or PDF exports—report real gaps honestly in `exceptions`.
- Exit 0 = verified success; Exit 1 = unresolved check or evidence conflict; Exit 2 = invalid input or usage.
