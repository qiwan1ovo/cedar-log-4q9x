# Auditing wheat measurements from the field sheet

## Define one observation

Treat a plot visit and a treatment mean as different observation units. For a visit, combine plot and batch identifiers with block or date as the protocol requires. For an aggregate, keep the estimate and its dispersion together (including paired `unit_column` and `scale_only` on independent `SD`/`SE` columns, or `dispersion_column` in long format). If the source lacks a defensible key, an empty `key` preserves every record.

A second sample with the same measured value may represent a genuine replicate. Leading zeros in plot and variety codes matter. Read the original character fields before grouping. Optional `normalize_keys` / `case_insensitive_keys` normalize grouping keys only while preserving the raw ID spelling in output tables.

## Five measurement states

| Scientific state | Example | Evidence |
|---|---|---|
| Measured value | `0`, `0.0`, `1,250.5`, `2.51` | Retain the numeric value. The zero guard warns about a zero sentinel. |
| Absent cell | Empty field or database null | Distinguish `empty` from `sql_null`. |
| Missing code | `NA`, `NR`, `not reported`, `—`, `-999` | Retain the original token and `missing` or `sentinel` classification. |
| Non-detect | `ND`, `undetected`, `trace` | Preserve `not_detected` without inventing a detection limit. |
| Censoring | `<LOD`, `<DL`, `<MDL`, `<LOQ`, `BDL`, `>ULOQ`, `<=500 ug/L`, `≤0.50 mg/L` | Retain normalized operator (`<`, `<=`, `>`, `>=`) and convert any known threshold into `_bound`. |

Leave the point estimate empty for censored observations. A numeric limit comes from the inequality itself or declared thresholds (`lod`/`dl`/`mdl`, `loq`/`rl`/`mql`, `uloq`/`ulod`) in source units; `<LOQ` never silently falls back to `lod`. An unknown limit stays unknown. Converted `minimum` and `maximum` describe the expected range of observed values without erasing out-of-range measurements.

Retain corrupt text (`NaN`, `∞`, garbled characters, `unit_conflict`) for review. Intervals support open/closed brackets, `–`/`—`/`~`/`..`/`至`, thousands commas (`[1,000, 2,000]`), no-space numeric ranges (`20-30 °C`) and repeated units (`20 °C – 30 °C`). Reversed endpoints require review; swapping them would hide a transcription error.

## Check the arithmetic and reversibility

- `1.20×10⁻³ mW` represents `0.00120 mW` or `0.00000120 W`. Prefix case distinguishes `mW` from `MW`.
- Exponents apply to prefixes (`1 cm² = 0.0001 m²`, `1 cm⁻² = 10000 m⁻²`). Built-in exact rational units cover mass, amount, volume (`L`/`dL`/`cL`/`mL`/`µL`/`nL`), length, area, time (`s`/`min`/`h`/`d`), energy (`J`/`kJ`/`MJ`/`cal`/`kcal`), pressure (`Pa`/`kPa`/`bar`/`mbar`/`atm`/`mmHg`), conductance, power, mass ratios (`%`/`‰`/`ppm`/`ppb`/`ppt`), temperatures (`°C`/`K`/`°F`) and dimensionless indicators (`pH`, `OD600`, `dimensionless: true`).
- To convert mass and amount, supply positive `molar_mass` in `g/mol`. Custom linear or affine `conversions` (`{"factor": "-2", "offset": "10"}`) support arbitrary sensor calibrations; negative slopes automatically reverse interval endpoints/brackets, flip censoring inequalities (`<` ↔ `>`, `<=` ↔ `>=`) and scale spreads by `|factor|`.
- The central estimate uses `x × multiplier / divisor + offset`. A `±` spread or `scale_only` dispersion column takes only `|multiplier / divisor|`. Thus `25 ± 2 °C` becomes `298.15 ± 2 K` and `68 °F` with `SD = 3.6 °F` becomes `293.15 K` with `SD = 2 K`.
- Explicit `places` or `significant_digits` use exact rational `ROUND_HALF_EVEN` rounding. Every numeric lineage row records three independent flags: `conversion_exact`, `display_rounded` and `recoverable_from_display` (strictly `false` whenever rounding occurred).
- Inline units are resolved explicitly: compatible inline units auto-convert when `from_unit` is omitted or `allow_inline_units: true` is set, while contradictions between an inline unit and a paired `unit_column` (or locked `from_unit`), or incompatible physical dimensions, leave the output cell blank as `corrupt` with a `unit_conflict` explanation.

## Decide the fate of repeated records

`equal` collapses an equivalent group and isolates a conflicting group. `most_complete` scores usable measurements, populated text and informative censoring. `authoritative` ranks declared sources before completeness. Ties use stable source content, so changing row order preserves the winning content. `keep_conflicts` retains every disagreement with its reason and collapses fully equivalent records.

All duplicate comparisons use exact unrounded rational values, spreads, bounds and normalized operators (`<` distinct from `<=`; `1.241` and `1.244` rounded to `1.24` never collapse; `<=500 ug/L` and `≤0.50 mg/L` collapse order-invariantly). `recheck_ledger.py` independently re-proves every equivalent merge against the raw source files.

Keep ambiguous numeric dates (`03/04/24`) verbatim with `ambiguous_date`. On declared `date_columns` (or with `normalize_dates: true`), unambiguous ISO, slash, named-month, Chinese `YYYY年M月D日` and ISO-timestamp strings normalize to ISO 8601 while impossible calendar dates (`2026-02-30`) flag `corrupt`.

## Intake resilience and quality ledgers

Dirty CSV/TSV exports and OOXML `.xlsx` workbooks support opt-in intake switches (`skip_preamble_rows`, `skip_blank_rows`, `skip_repeated_headers`, `skip_footer_prefixes`, `ragged_rows`, `repair_mojibake`, `allow_cached_formulas`). Skipped physical lines are written to `skipped_rows.csv` and verified for exact conservation (`physical_records == header_records + data_records + skipped_rows`).

1. `missing.csv` identifies gaps, missing codes, unknown readings and censored bounds.
2. `invalid.csv` separates damaged values, `unit_conflict` cells, negative spreads and reversed or incomplete intervals.
3. `duplicates.csv` records repeated complete keys and their selected representatives.
4. `outliers.csv` screens retained scalar readings by measurement (`N ≥ 4`) using Tukey `1.5×IQR` and Modified-Z `> 3.5` without automatic deletion.
5. `report.md` summarizes every measurement with a per-field quality table showing explicit observation denominators `N`.
