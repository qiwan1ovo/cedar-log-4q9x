# Typography for crop figures

## Lock the edition and the occurrence

- Read the task, approved glossary and `font_rules` before choosing a face or translating.
- Chinese instructions can describe an English-only figure. Keep the requested figure language.
- Produce only the requested edition(s). Start each separate edition from the unmarked original.
- Give repeated labels distinct IDs. Identify a node by its position and incoming or outgoing arrow.
- Keep protected cultivar IDs, SPAD, LAI and NDVI verbatim where required. An explicit exception
  applies only to the named occurrence. Skip glossary entries absent from the figure.

## Match the hierarchy

- Match the original family, weight, color, alignment and baseline within each group of peers.
- For bilingual lettering, center Chinese above English as one block unless an order is specified.
- Set the secondary line 1–2 pt smaller or use a lighter weight. Keep both lines legible.
- Preserve the angle and reading direction of vertical and rotated axes. Fit the whole label
  in its reading orientation, then check both ends against ticks, units and panel letters.

## Resolve crowding in order

1. Measure adjacent blank space in the same title band, node or axis gutter. Subtract borders,
   ticks, error bars, arrowheads and leader lines before widening the text area.
2. Wrap at a phrase boundary. Keep a value with its unit, a formula with its exponent and
   a statistic with its comparator. Preserve every condition, including `(n = 6)` and `p < 0.05`.
3. Use about 1.2× line spacing. If necessary, reduce all sibling labels by the same step.
   Keep text at least 8 pt at final publication size. Raster pixel sizes depend on resolution.
4. If the full wording still collides, record the constraint and flag `needs_review`.
   Never drop a qualifier, stretch glyphs or cover a curve to make the text fit.

## Check units and easily confused glyphs

Keep approved strings verbatim. When setting new text, space values and units (`10 μm`, `25 °C`).
Attach percent and angular degree signs (`35%`, `45°`). Keep signs tight to signed values.

| Inspect | Crop-figure check |
| --- | --- |
| `0/O`, `1/l/I` | Read cultivar codes and `LAI` character by character. |
| `α/a`, `μ/µ` | Preserve the specified Greek letter or micro sign in `10 μm`. |
| `×/x`, `−/-` | Check magnification and the minus in `ΔT = −2.4 °C`. |
| `≤/<`, `±/+` | Match the statistical test and uncertainty exactly. |
| `CO₂`, `10⁻³` | Check the lowered 2 and both raised characters, including the minus. |
| `°C/℃`, `·/.` | Verify temperature notation, decimal places and compound units. |

## Delete cleanly

- Remove superseded lettering and any dangling slash, divider or punctuation it leaves behind.
- Reconstruct the local paper, shading or texture. Trace crossing lines through the cleared area
  and preserve their endpoints, thickness and color. A flat patch can erase a data mark.
- At 3×, check for ghost strokes, outlines, seams and broken connectors. At reading size,
  compare spacing and hierarchy with neighboring panels before accepting the edit.
