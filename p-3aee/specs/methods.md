# Editing a series of rice treatment diagrams

## Separate panels from library artwork

Register motifs in `assets_map.json`. For example, `{"assets":{"blade":"leaf.svg"},"required_counts":{"blade":2}}` declares a leaf used twice. A relative asset path is checked against the map directory and the input root. Panels can share the original file.

Discovery removes declared assets from the panel candidates. It also recognizes icon-like names and artwork in `icons`, `assets` and `symbols`. Review ambiguous files manually. A vector with an arbitrary name and no registration may be a standalone figure or an icon. Select the intended series in `sheets` and the shared artwork in `library`.

A panel named `paddy.svg` may show two flag leaves while `dry.svg` has none. The following alternatives convey different levels of precision.

| Declaration | Interpretation |
|---|---|
| `{"blade":2}` | Two instances across all panels. |
| `{"paddy.svg":{"blade":2},"dry.svg":{"blade":0}}` | A fixed count on each named panel. |
| `{"blade":{"paddy.svg":2,"dry.svg":0}}` | The same panel constraints organized by asset. |

A declaration of zero constrains the result. Check visible references to the registered symbol, including nested instances. The symbol definition itself contributes no occurrence. Hidden branches and fully transparent groups should not increase the count. Keep all original count constraints in the approved plan.

## Select an unambiguous slot

Prefer `data-asset`. An identifier, class, accessible label or direct child title can also identify a slot. For an unlabeled group, combine the text and its `tspan` fragments, look up the term and its aliases, then walk upwards to the nearest qualifying group.

A group with one text object and one candidate shape can retain the text while replacing the shape. When several candidates share a label, mark the correct one explicitly. Check that no scale bar, inhibition marker or arrow has been mistaken for a plant motif.

A valid view box or explicit dimensions define the motif geometry. Keep local gradients and colors inside the symbol. Prefixing internal identifiers prevents collisions when unrelated drawings both define a gradient called `sap`. Repeated visible uses of one definition still represent separate leaves.

## Resolve style with respect to the scientific encoding

Select the approved plan explicitly or review the discovered batch style against the first readable panel. The color parser supports 148 CSS names, hex, RGB, HSL, inherited paint and variables. Static declarations resolve against selector priority and local overrides. The final artwork carries resolved presentation attributes. Inspect it for leftover style rules and broken local references.

Keep gradients and unfilled regions distinct. Color alpha multiplies fill or stroke opacity and each applicable group opacity. For a single isolated mark at 50% paint alpha, 80% channel opacity and 50% group opacity, the resulting contribution is 20%. Applying the group factor twice would produce an erroneous 10%.

Omit `stroke_width` when the scale expresses nitrogen flux. A fixed width applies to visible strokes including implicit widths. A zero-width line stays hidden. Inspect active endpoint colors as well as the shape and orientation of their markers. Review unused definitions separately from active strokes.

Use `radius` for equal corners and `rx` or `ry` for independent radii. A single radius supplies the other axis when appropriate. With a requested `background`, check the page rectangle against the view box. Without it, preserve transparency.

## Replace terminology and size the text

The first two columns of a headed `terms.csv` specify the original and replacement terms. Match case and word boundaries. The longest eligible term wins and its replacement never enters the same pass again. A short cultivar name must not replace the prefix of a longer identifier.

An eligible source term may cross several text fragments. Retain the node hierarchy and inspect superscript and subscript baselines after substitution. Use explicit semantic roles for titles, ordinary labels and notes. Where roles are missing, original size and position can suggest a heading or footnote. Review all inferred levels before forcing new font sizes.

## Compare the finished series

Inspect corners, crop regions, text collisions and motif spacing first. Then verify treatment order, units, arrow direction, inhibition bars and repeated assets. Estimated text bounds depend on the actual font. Inspect curved paths, compound transforms and small indices in the rendered edition when available.

A new clipping or collision problem may restore the original panel. Check the panel detail for the reason, correct the translated wording or geometry, and rebuild. Compare both the retained vector and the new proof before publication.
