# Canopy Ink

Coordinate colors, typography, labels and reusable SVG motifs across field-trial figures while preserving treatment order, inhibition markers, scientific units and visible asset counts.

## Rice nitrogen pathways with reusable flag-leaf motifs

A rice treatment series uses separate SVG files for the experimental panels and the leaf icon. A label spans two text fragments. Several instances of the same icon share a definition. An inhibition bar distinguishes a blocked pathway from a positive response.

The illustrator provides the source vectors and asset declarations. The crop scientist confirms terminology and connector semantics. A production reviewer checks visual alignment and the requested print formats.

## Local use

Use Python 3.9 or later. Install Pillow for image checks and a supported local renderer for required PNG proofs. The optional jsonschema validator checks the declared drawing plan. Complex browser-dependent layouts may need Playwright with a locally installed Chromium.

Keep the folder hierarchy intact. Start in the package directory or mount the package at `/skills/weekly-skill`.
Supply a field brief in `/input/task.md`, the case identifier and contract in `/input/case.json`, and the original trial materials.

```sh
KIT_HOME=/skills/weekly-skill
[ -d "$KIT_HOME/engine" ] || KIT_HOME=.
python3 -B "$KIT_HOME/engine/canopy_ink.py" inspect
# Review /app/work/series.starter.json and save the approved plan as /app/work/spec.json.
python3 -B "$KIT_HOME/engine/canopy_ink.py" build
```

Review the inventory before accepting the starter. Inspection is safe with an empty inbox. Real field materials are required to produce a scientific edition.

Direct builds verify the finished edition. Use `verify` to repeat the check. Only when `output_contract_check.needs_agent_mapping` lists an unanswered field, write the computed values to a JSON object and run `finalize --finalize-values PATH`. An absent or empty `allowed_files` keeps the full evidence set. A nonempty list restricts publication.

## Evidence to review

The open edition includes corrected panels, available preview images, detailed per-panel checks, a Markdown table, reusable style and asset settings, the approved plan and a replay script.

Begin with the treatment label and verify its whole-word replacement across text fragments. Follow the arrow to its endpoint. Count visible instances of the registered leaf symbol and review inherited opacity at the destination.

Verification reconstructs the expected series from source files and the locked plan. The reconstructed outputs are checked against the files on disk, with separate terms, instance counts and renderer details.

## Offline checks

Run from this package directory.

```sh
python3 -B audit/tool_probes.py
python3 -B fixtures/smoke_check.py
python3 -B -m unittest discover -s tests -v
```

Six offline synthetic probes exercise empty intake, two domain-specific changes, missing or mistyped contract values, idempotent finalization and tamper resistance. Two probes reuse selected unit tests and do not constitute additional independent studies.

The offline example draws a rice panel and icon dynamically, generates a small PNG swatch and checks the revised Flag leaf wording. It independently reads the delivered SVG, the one visible icon use and the replay script.

See [the operating guide](SKILL.md), [installation and replay](MANUAL.md), [methods](specs/methods.md), [delivery contracts](specs/contracts.md) and [the validation record](SUBMISSION.md).
