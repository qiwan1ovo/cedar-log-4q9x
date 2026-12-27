# Plotgrain

Plotgrain turns field observations into editable SVG, vector PDF, print PNG (default 320 DPI), bilingual captions and source-linked `.points.json` ledgers. Use Python 3.9+, Matplotlib and Pillow locally. PyMuPDF adds rendered PDF checks. SciPy and jsonschema have built-in fallbacks. No network service is needed.

## Choose the table and endpoint

From the package root, run `python3 -B engine/plotgrain.py inspect`. Read the task, case contract, data dictionary and `/app/work/plot_digest.md` together. Each CSV, TSV and ordinary SQLite table has a column profile. Confirm treatment, experimental unit, units, expected chart and required files before editing `/app/work/viz_spec.json`. An unedited starter can select an unrelated table or endpoint. Ambiguous drafts trigger a receipt warning.

[SKILL.md](SKILL.md) covers all 11 modes, aliases, annotation types and the staged workflow. This wide-table example plots two treatments without altering the input.

```json
{
  "plots": [{
    "file": "plots.db", "table": "water", "mode": "trend", "stem": "irrigation",
    "x": "date", "y_cols": ["CK", "T1"], "series_name": "Treatment", "value_name": "Water",
    "ylabel": "Water (mm)", "missing_tokens": ["-888"], "gap_policy": "break_shared_x",
    "expectations": {
      "expected_source": {"file": "plots.db", "relation": "water"},
      "expected_columns": {"x": "date", "y_cols": ["CK", "T1"]},
      "expected_groups": ["CK", "T1"], "min_valid_n": 4,
      "preserve_measured_zero": true, "expected_whiskers": "none",
      "require_gap_breaks": [{"x": "2025-06-03", "group": "CK"}]
    }
  }]
}
```

- `trend` and `scatter` accept numeric x, `YYYY-MM-DD`, `YYYY/MM/DD` and dates with `HH:MM[:SS]`. The ledger stores days since 1970-01-01 with a `date_ticks` lookup. Wide series expand in row and column order. The ledger keeps the original record and `source_column` for every cell.
- Measured zeros contribute to N. `raw_rows` counts source rows and `raw_records` counts observations after expansion. Exclusion reasons count affected cells. `sampled_missing` records have a valid x and group. `absent` lists unsampled shared x coordinates. A valid replicate at the same x keeps its estimate.
- The default `break_missing` stops lines at entirely missing samples. `break_shared_x` includes absent coordinates. `connect` bridges both. `glyphs` stays finite and `gaps` records breaks. `SD`, `SE` and Student `CI95` require n ≥ 2 per estimate.
- Set expectations from the brief. Root and panel rules must both hold. A column list requires those names among selected source columns. A mapping also fixes channel roles. `exact_valid_n` applies to a whole panel. A bare gap coordinate requires a break in at least one series. Use a group for a specific treatment. Set `require_zero_baseline` for bars, counts, histograms or stacks.
- Categorical comparisons retain the first eight Okabe–Ito encodings. Check spacing and grayscale legibility at 9–16 groups. Split larger comparisons. Install a matching CJK font when `cjk_font_fallback` appears and inspect the PNG and PDF before release.

## Verify and redraw

```sh
python3 -B engine/plotgrain.py run --plan /app/work/viz_spec.json
python3 -B engine/plotgrain.py verify
python3 -B engine/recheck_series.py
python3 -B /app/output/reproduce.py --kit-home . --source /input --scratch /app/new-work --publish /app/new-output
python3 -B engine/plotgrain.py verify --source /input --scratch /app/new-work --publish /app/new-output
```

Use disjoint source, scratch and publication directories. Outside the package directory set `--kit-home` to the package path. Open contracts include the replay script and `report.md`. The script checks original hashes and embeds the plan. For answers added after building, pass the same `--finalize-values FILE` to the replay script. These answers stay separate from the published code.

`verify` checks the locked edition and invokes an independent replay of source rows, estimates, interval half-widths, caption counts and exported artwork. SVG checks use actual marker coordinates, paths, plot frame and zero line. PNG checks cover resolution and dimensions, with marker-area ink checks for plans with expectations. For restricted `allowed_files`, use `verify` to check private evidence and the public subset. Inspect `result.json` and resolve outstanding fields with `finalize --finalize-values FILE` as described in [SKILL.md](SKILL.md).

## Offline checks

```sh
python3 -B -m unittest discover -s tests -v
python3 -B fixtures/smoke_check.py
python3 -B audit/tool_probes.py
python3 -B audit/ablation_check.py
```

The paired synthetic trial compares first-table selection, zero imputation, connected lines and hash-only acceptance with explicit field requirements and independent verification. It injects SVG and CI95 faults, refreshes the manifest and redraws three figures in empty directories. The results describe these cases only. Review field transcription, independence of biological replicates and the original statistical tests for any significance letters.
