# Plotgrain · traceable field-trial figures

## The field question

A crop physiologist wants to compare leaf chlorophyll across two wheat cultivars at anthesis. The plot register preserves cultivar identifiers with leading zeroes. A second sheet records signed temperature differences between the canopy and surrounding air. Both sheets include repeated measurements, and some samples were below the instrument limit. A reader should be able to tell which records contributed to each figure and how the printed error bars were calculated.

The toolbox keeps each scientific choice in a reviewed specification. The file and table select an observation source. The axis columns determine the displayed population. A split field creates distinct series. The approved N provides a check on silent population changes. The analyst records the endpoint and unit in the axis labels and gives each panel its own output stem.

## Building a print set

Inspection inventories available data without changing the source or the release. Initialization records input digests and a column survey. The operator then confirms whether an integer field denotes a cultivar, block, visit or measured quantity. A low-cardinality cultivar code must not become a timeline. A strip plot displays individual field measurements and offsets colliding points without changing their measured vertical coordinates.

Signed bar charts keep the physical zero baseline. Ordered trends display means at recorded coordinates. Paired scatter plots require complete observations on both axes. An empirical distribution accumulates frequencies at unique observations, preserving repeated values. Each panel can display up to eight distinguishable groups. The legend and marks use redundant visual encodings so that color is not the sole indication of treatment.

For means, an analyst may select sample SD, SE or two-sided Student intervals. Each estimate with uncertainty needs enough observations for a variance. A sample with no variation has different evidence from an empty group. Confirmed zeroes remain available, while omitted observations have their reasons recorded. The chart caption states the sample count and group sizes and explains the meaning of the marks and interval bars.

## Independent evidence

The publication includes a vector SVG, PDF, high-resolution PNG, caption and plot coordinates for each stem. The coordinates carry a SHA-256 reference to the original table. The release binds artifact hashes to the approved configuration. A separate reader opens the raw table and reconstructs counts, category membership, data coordinates and applicable uncertainty measures. Editable vector labels and the dimensions of the print raster receive additional checks.

Verification reopens the saved products. A damaged PNG or edited caption fails even if the rest of the set is unchanged. An updated source and a matching replacement plot still differ from the original intake. The operator can repeat the full build in the same output directory with the approved files. Confirmation of a new source requires a fresh inventory.

## Contract and provenance

An empty allowed_files array makes the full evidence public. A nonempty list limits the visible file set. A required file must have an actual, nonempty product. The receipt preserves the supplied case identifier, source hashes, artifact hashes, a change record and the scope of verification. Open scientific fields remain in needs_agent_mapping until supplied with the correct types. A final answer file may add a station identifier or independently derived agronomic measurement without granting permission to replace the verified plot data or the case status.

## Reproducible local checks

The six offline synthetic probes use disposable wheat records and named regression cases from the test suite. They measure observable behavior on this machine. They do not constitute a score on unpublished evaluations.

| Local challenge | Observable result |
|---|---|
| Empty trial directory | Inspection and initialization succeed without inventing field records |
| Replace a saved print or caption | The altered file is identified during readback |
| Replace both the input and matching plots | The source lock detects the new snapshot |
| Omit a required field or give a string for a numerical mean | The receipt remains partial and identifies the field |
| Supply the computed number twice | Both runs agree on values, hashes and status |
| Attempt a path escape or edit evidence | Protected fields and changed files are rejected |

From the package directory run `python3 -B audit/tool_probes.py`, `python3 -B fixtures/smoke_check.py` and `python3 -B -m unittest discover -s tests -v`. The demonstration creates a wheat table in a disposable directory, executes all release phases and reopens the published files. It never distributes static plot files as input fixtures.

## Limits of interpretation

The source table determines the unit of analysis. A plotted record count cannot establish independent biological replication. Figure checks cannot tell whether two sampling days were exchangeable, whether repeated leaves were correctly aggregated, or whether the original treatment assignment was valid. The researcher should inspect the field protocol alongside the output and report any unresolved design uncertainty before drawing a biological conclusion.
