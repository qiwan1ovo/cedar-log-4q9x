# Lamina Type

Edit lettering in crop-science figures while preserving data, axes, arrows and protected names. Start raster tasks with the environment’s image-editing model on the unmarked original. Edit native SVG text directly. The local CLI prepares prompts, checks the final figure and publishes the requested files offline.

Read the [CLI manual](SKILL.md), [typography rules](references/typography-rules.md) and [edit and fallback playbook](references/edit-and-fallback.md). The CLI needs Python 3.9+ and Pillow. Optional dependencies include fontTools, PyYAML and pytesseract.

```sh
export PYTHONDONTWRITEBYTECODE=1
LT=engine/lamina_type.py
W=/app/work
python3 -B "$LT" inspect
# Review labels.starter.json, save labels.plan.json and generate the model prompts.
python3 -B "$LT" prompt
# Save the model's complete edit as "$W/edited.png".
python3 -B "$LT" audit --candidate "$W/edited.png"
cp "$W/readback.template.json" "$W/readback.json"
# Transcribe the final strips into readback.json before delivery.
python3 -B "$LT" deliver --candidate "$W/edited.png"
```

The mode-aware pixel audit tolerates ±2 px shifts in full-canvas edits and checks exact renders and localized composites strictly. The blind template binds observations to the final figure and zooms. Unread labels stay unverified. See [verification and limits](SUBMISSION.md) and [license](LICENSE.md).
