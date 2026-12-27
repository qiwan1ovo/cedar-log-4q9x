# Lamina Type · Crop-figure lettering

Use the [CLI manual](SKILL.md) for typo repair, glossary translation, scientific notation, long titles, deletion and editable SVG. The [typography rules](references/typography-rules.md) cover bilingual hierarchy and scientific glyphs. The [execution playbook](references/edit-and-fallback.md) covers model prompts, scope, timing and recovery.

## Verification

- Each occurrence gets a distinct ID. Retain protected terms unless a specific occurrence is authorized for change. Skip absent glossary terms.
- Outside dilated targets, the mode-aware audit blocks clusters of at least 16 pixels with channel delta >12 for exact renders and localized composites. Full-canvas edits use a symmetric ±2 px search and require at least 24 residual pixels above 45. Raw outside changes above 5% prompt review without blocking an otherwise clean run.
- `audit` and `audit-only` write `readback.template.json` with the final figure hash, raster zoom hashes and blank observations. Transcribe edits and retained labels, and confirm deletions. Explicit readings can omit hashes. Every supplied hash must validate against the release.
- Completion requires independent visual readings, passing pixel checks and a valid output contract. Stale proof, unread lettering, residual ink and severed connectors require review. A grid correlation below 0.65 or aspect drift above 5% stops raster publication.

## Offline checks

Use Python 3.9+, Pillow and fonts covering the test glyphs. Set `LAMINA_FONT_DIR` to restrict font discovery.

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -B -m unittest discover -s tests -v
python3 -B checks/fault_probes.py
```

Synthetic crop panels test wrong occurrences, missed nodes, absent terms, protected names and formula errors against a clean control. Regressions cover scoped overrides, jitter versus displaced arrows, composite and JPEG evidence, and original ink sampling. Six CLI probes exercise redaction, mask containment, readback integrity, redraws, damaged canvases and unsafe or missing contract files.
