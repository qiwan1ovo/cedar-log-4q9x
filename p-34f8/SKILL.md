---
name: plotgrain
description: Draw research figures from crop trial observations, preserve treatment codes and units, and verify each plot against the source table, caption and print files.
---

# Plotgrain for field-trial figures

Use one record per experimental unit unless the trial protocol defines another grain.
Identify the crop, cultivar, sampling stage, treatment, endpoint and original unit in the trial brief.
Keep a numeric cultivar code such as 001 as a category. Treat days after emergence as ordered coordinates.
Read `/input/task.md`, `/input/case.json` and the source dictionary before choosing the figure.

## Inspect, plan and release

Run the commands in order. The three default roots are `/input`, `/app/work` and `/app/output`.
Use `--source`, `--scratch` and `--publish` after each verb to select disjoint local roots.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/plotgrain.py" inspect
python3 -B "$KIT_HOME/engine/plotgrain.py" init
# Review column-survey.json and approve /app/work/viz_spec.json.
python3 -B "$KIT_HOME/engine/plotgrain.py" build
python3 -B "$KIT_HOME/engine/plotgrain.py" verify
python3 -B "$KIT_HOME/engine/plotgrain.py" finalize --finalize-values /app/work/contract_values.json
```

Omit the values option when all required answers are already present.
Inspection lists sources and columns in `plot_digest.md` and writes `plot.starter.json` in scratch.
Initialization records the original file digests and creates a working specification.
An empty source permits intake. Add the study materials and repeat initialization before building.
Use the same approved specification and input snapshot through verification and finalization.
A compact plan needs `plots` with a feed file, mode, horizontal field and a vertical measurement except for counts and ECDFs.
Omitted sample sizes are recomputed from complete records. A supplied N must match. Omitted print settings use 320 DPI and no whiskers.
Extra study notes are allowed. Only the five named output kinds can change file paths. Use `--input`, `--work` and `--output` as root aliases.

## Rice at tillering

This example assumes six complete SPAD readings with a cultivar code in each row.
Replace all table, axis, headline and sample-count values with those confirmed for your trial.

```json
{
  "plots": [
    {
      "feed": {"file": "rice.csv", "relation": null},
      "stem": "crop", "mode": "strip",
      "horizontal": "cultivar_code", "vertical": "SPAD",
      "split": null, "whiskers": "none", "origin": 0,
      "palette": "Okabe-Ito", "N": 6, "dpi": 320,
      "xlabel": "Cultivar", "ylabel": "Leaf chlorophyll (SPAD)",
      "headline": "Rice at tillering"
    }
  ],
  "responses": {}
}
```

## Scientific checks

- Use `strip` for individual plot measurements and `count` for category frequencies.
- Use `bar` for means with a zero origin. Show negative treatment differences below zero.
- Use `scatter` for paired measurements, `trend` for ordered means and `ecdf` for empirical fractions.
- Preserve observed zero. Missing codes, censored tokens and incomplete pairs have explicit exclusions.
- Recalculate N after changing the source, selected columns, split or grouping.
- Use SD for sample variation, SE for mean precision and CI95 for two-sided Student intervals.
- Supply at least two observations for every displayed uncertainty estimate.
- Check marker shapes, fill patterns and line styles in grayscale. Split more than eight groups across panels.
- For SQLite, use the actual relation in a closed local snapshot. For CSV and TSV keep unique headers.
- Use unique stems or override file names by kind in `names`. Paths are relative to publication.

## Evidence and contract

Each stem produces editable SVG, vector PDF, a print PNG at 300 DPI or above, a caption and a points ledger.
Reopen the print set and cross-check original source hashes, plotted coordinates, group counts and confidence bars.
Verify replays `recheck_series.py` from the original data and rechecks the sealed artifact hashes.
Use `responses` for declared answers supplied with the plan. Final values are top-level JSON entries.
The output contract accepts required properties, typed field descriptions, required_fields and required_files.
An empty or absent allowed_files leaves the full evidence set visible. A nonempty list limits publication.
Inspect `result.json` for case_id, status, contract_valid and output_contract_check.needs_agent_mapping.
Sources, change_record, artifacts and uncertainty identify the materials and scope of verification.
Correct a missing mapping and rerun finalize. Changed source data requires a new inventory and approved plan.

| Observation | Action |
|---|---|
| A stable cultivar ID became a continuous axis | Restore the treatment factor and rebuild |
| Output hash or data hash differs | Trace the changed input or print and rerun the complete chain |
| Optional PDF rasterizer absent | Review the vector structure and PNG, then read warnings |
| Required print missing | Restore the plotting dependency and regenerate the synchronized set |

Budget 64 rounds / 900 seconds. Reserve time for original-table checks, print review and final contract validation.
Use README.md for the offline trial, adversarial probes and standalone unit suite.
