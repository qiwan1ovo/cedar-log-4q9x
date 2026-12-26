# Auditing wheat measurements from the field sheet

## Define one observation

Treat a plot visit and a treatment mean as different observation units. For a visit, combine plot and batch identifiers with block or date as the protocol requires. For an aggregate, keep the estimate and its dispersion together. If the source lacks a defensible key, an empty `key` preserves every record.

A second sample with the same measured value may represent a genuine replicate. Leading zeros in plot and variety codes matter. Read the original character fields before grouping.

## Five measurement states

| Scientific state | Example | Evidence |
|---|---|---|
| Measured value | `0`, `0.0`, `2.51` | Retain the numeric value. The zero guard warns about a zero sentinel. |
| Absent cell | Empty field or database null | Distinguish `empty` from `sql_null`. |
| Missing code | `NA` or `-999` | Retain the original token and missing or sentinel classification. |
| Non-detect | `ND` | Preserve `not_detected` without inventing a detection limit. |
| Censoring | `<LOD`, `>ULOQ` or `<0.01` | Retain the direction and convert a known threshold into `_bound`. |

Leave the point estimate empty for censored observations. A numeric limit comes from the inequality itself or the declared `lod` and `uloq` in source units. An unknown limit stays unknown. The converted `minimum` and `maximum` describe the expected range of observed values.

Retain corrupt text for review. A parseable reading outside the stated range keeps its value and receives a range flag. Intervals have separate endpoints and open or closed boundaries. Reversed endpoints require review. Swapping them would hide a transcription error.

## Check the arithmetic

- `1.20×10⁻³ mW` represents 0.00120 mW or 0.00000120 W. Prefix case distinguishes mW from MW.
- The exponent applies to the prefix as well. One cm² equals 0.0001 m² and one cm⁻² equals 10000 m⁻².
- To convert mass and amount, supply the analyte's positive molar mass in g/mol. Check that the denominator dimensions agree.
- The central estimate uses `x × multiplier / divisor + offset`. A spread takes only the scale. Thus 25 ± 1 °C becomes 298.15 ± 1 K.
- Decimal arithmetic preserves the available precision. Explicit `places` uses half-even rounding. Independent checks use rational arithmetic. Compare underlying measurements before treating rounded values as duplicates.

## Decide the fate of repeated records

`equal` collapses an equivalent group and isolates a conflicting group. `most_complete` scores usable measurements, populated text and informative censoring. `authoritative` ranks the declared sources before completeness. Unlisted sources come last. Ties use stable source content, so changing the row order preserves the winning content. `keep_conflicts` retains every disagreement with its reason and collapses fully equivalent records.

Keep ambiguous dates such as `03/04/24` unchanged. A date field cannot also be a measurement. Consult station records for the calendar convention before placing the visit in a phenological sequence.

## Inspect four separate quality ledgers

1. `missing.csv` identifies gaps, missing codes, unknown readings and bounds. Distinguish the mechanisms before estimating a missing fraction.
2. `invalid.csv` separates damaged or incomplete data, reversed limits, ambiguous dates and range flags. Some flagged records remain usable.
3. `duplicates.csv` identifies repeated complete keys and records their dispositions, including the selected representative. Empty keys provide no evidence of duplication.
4. `outliers.csv` screens retained scalar readings by measurement. With at least four eligible values the Tukey rule uses interpolated quartiles and 1.5 times the interquartile range. The modified Z rule flags absolute values above 3.5 using `0.67448975 × (x − median) / MAD` where MAD is positive. A zero MAD leaves the latter statistic undefined.

An extreme flag preserves the observation for field review. A late irrigation event or frost pocket may explain it. Reconcile retained, collapsed and isolated row counts independently of these overlapping flags. Each original cell should have exactly one lineage entry.
