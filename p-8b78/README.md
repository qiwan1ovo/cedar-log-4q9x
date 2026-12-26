# Lamina Type

Correct labels on a scientific figure while preserving crop data, units and experimental qualifiers. Start with the [four-step workflow](SKILL.md) for raster editing, bilingual typography and editable SVG.

The command-line entry point is `engine/lamina_type.py`. Use Python 3.9+ and Pillow with installed fonts covering the target text. Optional fontTools, PyYAML and pytesseract support glyph checks, resource parsing and local OCR. Tesseract also needs its executable and language data.

```sh
export PYTHONDONTWRITEBYTECODE=1
python3 -B engine/lamina_type.py --help
python3 -B engine/lamina_type.py inspect --input /input --work /app/work --output /app/output
```

Inspection leaves inputs intact. Raster prompts are intended for an available image editor. The CLI makes no network calls. An operator reviews the returned image and supplies any independent transcription. See [verification and limitations](SUBMISSION.md) and the [license](LICENSE.md).
