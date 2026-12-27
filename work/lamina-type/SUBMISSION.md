# Lamina Type · scientific lettering on crop figures

Correct crop labels, translate flowcharts, restore formula glyphs and remove obsolete thresholds. Each visible occurrence has its own anchor. Protected English terms can have one explicitly authorized correction. Absent glossary entries stay out of the editing prompts.

Use the capability scope to choose full-canvas editing, local typesetting, localized compositing or native SVG text editing. The raster audit checks each target and retained region, residual deletion ink, interrupted connectors and connected changes outside authorized boxes. Wide banners get separate 3× margin views.

Read the final figure blind and bind the transcription to its digest or final comparison strips. The CLI publishes contract deliverables with `needs_review` for missing or stale readings, mismatches, blocking pixel defects or incomplete answers. Only a valid contract and complete visual verification with no blocking defects earn `completed`. A structural redraw, excessive aspect drift or an unsafe or missing deliverable stops publication.

## Offline checks

Run with Python 3.9+, Pillow and a font covering the test glyphs. Set `LAMINA_FONT_DIR` to restrict font discovery to one directory.

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -B -m unittest discover -s tests -v
python3 -B checks/fault_probes.py
```

One synthetic wheat panel isolates five fault classes. Tests change the wrong occurrence, miss or invent a glossary node or alter an acronym, lose formula glyphs, damage a threshold deletion, or shift an arrow endpoint. Clean and scoped-override controls must pass without warnings. Six CLI probes also cover redaction, mask confinement, invalid evidence, structural damage, broken input and output contracts.

These checks measure synthetic cases. Inspect new figures independently, especially textured backgrounds, faint strokes and confusable scientific characters.
