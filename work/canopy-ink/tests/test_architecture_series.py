"""End-to-end field editions, handoff to a new batch, and independent disk checks."""
import contextlib
import hashlib
import importlib.util
import io
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

KIT = Path(__file__).resolve().parents[1]
ENGINE = KIT / "engine" / "canopy_ink.py"
LOADER = importlib.util.spec_from_file_location("series_cli", ENGINE)
ink = importlib.util.module_from_spec(LOADER)
LOADER.loader.exec_module(ink)
NS = ink.PortableCanvas.ns
BLUE, ORANGE = "#0072B2", "#D55E00"
GLASS = "M4 2H16V26Q10 36 4 26Z"
TUBE = f'''<svg xmlns="{NS[1:-1]}" viewBox="0 0 20 32">
<defs><linearGradient id="sap"><stop stop-color="#87b69a"/><stop offset="1" stop-color="gold"/></linearGradient></defs>
<path d="{GLASS}" fill="url(#sap)" stroke="#243845"/><circle cx="10" cy="22" r="3" fill="#7a2020"/>
</svg>'''
STYLE = {"palette": [BLUE, ORANGE], "font_family": "Arial", "font_size": 14,
         "font_sizes": {"label": 16}, "text_color": "#102030", "connector_color": "#364456",
         "stroke_width": 1.5, "connector_width": 2.5, "corner_radius": 4}
TERMS = "variant,preferred,reviewer\nSample tube,Vial,field\nCO,Carbon monoxide,field\nVial,Double substitution,field\n"
SHEETS = ("series_a", "series_b")


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value.encode("utf-8") if isinstance(value, str) else ink.encode(value))


def panel(name, group='class="tube"', edges="", title="", mark=""):
    fill = "255,70,0" if name == "series_a" else "0,190,230"
    label = "Sample <tspan>tube</tspan>" if name == "series_a" else "Sample tube"
    rate = 14 if name == "series_c" else 10
    return f'''<svg xmlns="{NS[1:-1]}" width="680" height="250" viewBox="0 0 680 250">
    <g opacity="0.75"><rect id="n" data-slot="0" x="180" y="20" width="100" height="52"
       fill="rgba({fill},0.5)" fill-opacity="0.4" stroke="#364456"/></g>
    <rect id="canopy" data-slot="1" x="440" y="20" width="95" height="52" fill="#ffa500"/>
    <g {group}><rect x="18" y="18" width="40" height="64" fill="#888"/>
    <text x="18" y="114">{title}{label}</text>
    <g transform="translate(0,0)"><text x="18" y="160">5 mW</text></g></g>
    <line id="flux" x1="285" x2="430" y1="46" y2="46" stroke="#364456" stroke-dasharray="7 3"/>
    <text x="180" y="115">CO {rate} mg</text>
    <text x="180" y="150">CO2 10 mg  CO₂ 10 mg  CO<tspan baseline-shift="sub">2</tspan>  COD</text>
    <text x="180" y="181">COα CO⁺ CO_2 βCO CO⁻</text>{edges}{mark}</svg>'''


def texts(root):
    return ["".join(node.itertext()) for node in root.iter(NS + "text")]


class CanopyArchitecture(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix="series-test-", dir=KIT)
        self.addCleanup(sandbox.cleanup)
        self.base = Path(sandbox.name)
        self.select("first")
        self.setup_case(SHEETS)
        put(self.raw / "style.json", STYLE)
        put(self.raw / "tube.svg", TUBE)
        put(self.raw / "terms.csv", TERMS)
        put(self.raw / "assets_map.json", {"assets": {"tube": {"file": "tube.svg"}},
                                           "required_counts": {"tube": {n: 1 for n in SHEETS}}})
        # Most checks force a vector-only host. The contact-sheet test exercises real renderers.
        self.offline = patch.object(ink, "svg_proofs", return_value=(None, []))
        self.offline.start()
        self.addCleanup(self.offline.stop)

    def select(self, folder):
        self.raw, self.work, self.out = [self.base / folder / part for part in ("in", "work", "out")]

    def setup_case(self, sheets, **options):
        paths = [f"figures/{n}.svg" for n in sheets] + ["result.json"]
        put(self.raw / "case.json", {"case_id": "稻田-07", "output_contract": {"required_files": paths},
                                     **options})
        put(self.raw / "task.md", "统一水稻冠层试验面板，保留处理剂量和抑制方向。")
        for name in sheets:
            put(self.raw / (name + ".svg"), panel(name))

    def cli(self, verb="build", *extra, success=True):
        argv = [str(ENGINE), verb, "--input", str(self.raw), "--work", str(self.work),
                "--output", str(self.out), *map(str, extra)]
        errors = io.StringIO()
        with patch.object(sys, "argv", argv), contextlib.redirect_stderr(errors):
            status = ink.main()
        receipt = self.out / "result.json"
        result = ink.load(receipt) if receipt.is_file() else {}
        self.assertEqual(status == 0, success, (status, errors.getvalue(), result.get("problems")))
        if verb not in {"inspect", "--inspect", "init"}:
            self.assertEqual(result["status"], "completed" if success else "partial")
            self.assertIs(result["contract_valid"], success)
        return result

    def tree(self, name):
        return ET.parse(self.out / "figures" / (name + ".svg")).getroot()

    def assert_tube(self, root):
        uses = root.findall(".//" + NS + "use")
        self.assertEqual(len(uses), 1)
        use = uses[0]
        self.assertEqual(use.get("data-asset"), "tube")
        self.assertEqual([use.get(k) for k in ("x", "y", "width", "height")], ["18", "18", "40", "64"])
        ref = use.get("href")
        self.assertTrue(ref.startswith("#ci-"))
        symbol = root.find(f".//{NS}symbol[@id='{ref[1:]}']")
        self.assertIsNotNone(symbol)
        self.assertEqual(symbol.find(".//" + NS + "path").get("d"), GLASS)
        self.assertEqual(symbol.find(".//" + NS + "circle").get("fill"), "#7a2020")
        gradient = symbol.find(".//" + NS + "linearGradient").get("id")
        self.assertNotEqual(gradient, "sap")
        self.assertEqual(symbol.find(".//" + NS + "path").get("fill"), f"url(#{gradient})")

    def test_subdirectory_palette_terms_and_both_count_orientations(self):
        self.cli("--inspect")
        self.assertFalse(self.out.exists())
        self.assertIn("series_a.svg | panel | figures/series_a.svg", (self.work / "series_digest.md").read_text("utf8"))
        self.assertEqual(ink.load(self.work / "starter.json")["sheet_targets"],
                         {f"{n}.svg": f"figures/{n}.svg" for n in SHEETS})
        result = self.cli()
        self.assertEqual(ink.load(self.work / "drawing_tasks.json"), [])
        for name in SHEETS:
            self.assertFalse((self.out / f"{name}.svg").exists())
            tree = self.tree(name)
            self.assert_tube(tree)
            self.assertEqual(result["pieces"][f"figures/{name}.svg"]["asset_counts"], {"tube": 1})
            edge = tree.find(".//*[@id='flux']")
            self.assertEqual([edge.get(k) for k in ("x1", "x2", "y1", "y2", "stroke-dasharray", "stroke-width")],
                             ["285", "430", "46", "46", "7 3", "2.5"])
            self.assertEqual(tree.find(".//*[@id='canopy']").get("fill"), ORANGE)
            self.assertEqual(tree.find(".//" + NS + "text").get("font-size"), "16px")
        self.assertEqual(self.cli("verify"), result)
        mapping = ink.load(self.raw / "assets_map.json")
        mapping["required_counts"] = {"figures/series_a.svg": {"tube": 1}, "series_b.svg": {"tube": 1}}
        put(self.raw / "assets_map.json", mapping)
        self.work, self.out = self.base / "reverse-work", self.base / "reverse-out"
        self.cli("run")

    def test_semantic_identity_explicit_priority_and_multiplicative_alpha(self):
        for i, overrides in enumerate((
            {}, {"palette": [ORANGE, BLUE], "color_map": {"#ff4600": BLUE, "#00bee6": BLUE}},
            {"identity_colors": {"n": BLUE}, "color_remapping": {"#ff4600": ORANGE, "#00bee6": ORANGE}})):
            with self.subTest(style=overrides):
                self.work, self.out = self.base / f"w{i}", self.base / f"o{i}"
                put(self.raw / "style.json", {**STYLE, **overrides})
                self.cli()
                for name in SHEETS:
                    tree = self.tree(name)
                    node = tree.find(".//*[@id='n']")
                    self.assertEqual([node.get(k) for k in ("fill", "fill-opacity", "stroke", "stroke-width", "rx")],
                                     [BLUE, "0.2", "#364456", "1.5", "4"])
                    self.assertEqual(tree.find(NS + "g").get("opacity"), "0.75")

    def test_single_pass_split_terms_and_formula_boundaries(self):
        for name in SHEETS:
            put(self.raw / (name + ".svg"), panel(name, title="<title>CO</title><desc>CO</desc><metadata>CO</metadata>"))
        self.cli()
        for name in SHEETS:
            root = self.tree(name)
            label = root.find(".//" + NS + "text")
            self.assertEqual(texts(root)[0], "COCOCOVial")
            self.assertIn("Carbon monoxide 10 mg", texts(root))
            self.assertIn("CO2 10 mg  CO₂ 10 mg  CO2  COD", texts(root))
            self.assertIn("COα CO⁺ CO_2 βCO CO⁻", texts(root))
            self.assertEqual(root.find(".//*[@baseline-shift='sub']").text, "2")
            self.assertEqual(label.find(NS + "desc").text, "CO")

    def test_only_placeholder_geometry_replaced_with_nested_measurement_intact(self):
        self.cli()
        for name in SHEETS:
            root = self.tree(name)
            self.assert_tube(root)
            group = root.find(".//*[@class='tube']")
            self.assertIsNotNone(group.find(NS + "use"))
            self.assertIsNone(group.find(NS + "rect"))
            self.assertEqual("".join(group.find(NS + "text").itertext()), "Vial")
            mark = group.find(NS + "g")
            self.assertEqual(mark.get("transform"), "translate(0,0)")
            self.assertEqual(mark.find(NS + "text").text, "5 mW")

    def test_matching_group_id_and_preexisting_symbol_prefix_do_not_collide(self):
        reserved = "ci-" + hashlib.sha256(b"tube.svg").hexdigest()[:16]
        for name in SHEETS:
            put(self.raw / (name + ".svg"), panel(name, 'id="tube"', mark=f'<g id="{reserved}"/>'))
        self.cli()
        for name in SHEETS:
            tree = self.tree(name)
            ids = [n.get("id") for n in tree.iter() if n.get("id")]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertIn("tube", ids)
            self.assertIn(reserved, ids)
            self.assert_tube(tree)



    def test_handoff_to_c_local_inline_missing_and_tampered_assets(self):
        self.cli()
        prior, original = self.out, self.raw
        asset = ink.load(prior / "assets_map.json")["assets"]["tube"]
        self.assertEqual(asset["source"], "tube.svg")
        self.assertEqual(asset["viewBox"], "0 0 20 32")
        self.assertEqual(hashlib.sha256(asset["inline_svg"].encode()).hexdigest(), asset["sha256"])
        self.assertIn(GLASS, asset["inline_svg"])
        exported = ink.load(prior / "style.json")
        for key, value in STYLE.items():
            self.assertEqual(exported[key], value)
        for mode in ("snapshot", "local", "missing", "implicit", "invalid-hash", "current-count"):
            with self.subTest(mode=mode):
                self.select(mode)
                options = {} if mode == "implicit" else {"inherit": True}
                if mode == "current-count":
                    options["required_counts"] = {"series_c": {"tube": 2}}
                self.setup_case(["series_c"], **options)
                for name in ("assets_map.json", "style.json", "terms.csv"):
                    shutil.copyfile(prior / name, self.raw / name)
                data = ink.load(self.raw / "assets_map.json")
                if mode == "local":
                    shutil.copyfile(original / "tube.svg", self.raw / "tube.svg")
                    data["assets"]["tube"]["sha256"] = "f" * 64
                elif mode == "missing":
                    del data["assets"]["tube"]["inline_svg"]
                elif mode == "invalid-hash":
                    data["assets"]["tube"]["inline_svg"] += " "
                put(self.raw / "assets_map.json", data)
                if mode in ("missing", "invalid-hash", "current-count"):
                    result = self.cli(success=False)
                    message = str(result["problems"])
                    self.assertIn("tube", message)
                    self.assertIn({"missing": "inline_svg", "invalid-hash": "SHA-256",
                                   "current-count": "observed=1"}[mode], message)
                    continue
                result = self.cli()
                root = self.tree("series_c")
                self.assert_tube(root)
                self.assertIn("Vial", texts(root))
                self.assertIn("Carbon monoxide 14 mg", texts(root))
                self.assertEqual(root.find(".//*[@id='n']").get("fill"), BLUE)
                self.assertEqual(root.find(".//*[@id='n']").get("fill-opacity"), "0.2")
                self.assertEqual(result["pieces"]["figures/series_c.svg"]["asset_counts"], {"tube": 1})
                self.assertEqual(ink.load(self.out / "assets_map.json")["assets"]["tube"], asset)

    def test_separate_marker_colors_references_and_disk_tampering(self):
        edges = '''<defs>
          <marker id="up"><path d="M0 0L6 3L0 6Z"/></marker>
          <marker id="stop"><path d="M1 0V7" fill="none" stroke="black"/></marker></defs>
          <path id="positive" data-role="promote" stroke="red" fill="none" d="M20 220H150" marker-end="url(#up)"/>
          <path id="negative" data-role="inhibit" stroke="blue" fill="none" d="M180 220H310" marker-end="url(#stop)"/>'''
        put(self.raw / "reference_style.svg", panel("example"))
        put(self.raw / "style.json", {**STYLE, "role_colors": {"promote": BLUE, "inhibit": ORANGE}})
        for name in SHEETS:
            put(self.raw / (name + ".svg"), panel(name, edges=edges))
        for i, change in enumerate(("dose", "asset", "measurement", "endpoint", "dash", "inhibition")):
            with self.subTest(change=change):
                self.work, self.out = self.base / f"work{i}", self.base / f"out{i}"
                result = self.cli()
                self.assertEqual(len(result["pieces"]), 2)
                self.assertFalse((self.out / "reference_style.svg").exists())
                root = self.tree("series_a")
                for name, prop, edge, color in (("up", "fill", "positive", BLUE), ("stop", "stroke", "negative", ORANGE)):
                    self.assertEqual(root.find(f".//*[@id='{name}']/" + NS + "path").get(prop), color)
                    self.assertEqual(root.find(f".//*[@id='{edge}']").get("stroke"), color)
                if change == "dose":
                    label = next(t for t in root.iter(NS + "text") if "10 mg" in (t.text or ""))
                    label.text = label.text.replace("10 mg", "18 g")
                elif change == "asset":
                    symbol = root.find(".//" + NS + "symbol")
                    symbol[:] = []  # Keep the correct ID and viewBox while removing its artwork.
                elif change == "measurement":
                    group = root.find(".//*[@class='tube']")
                    group.remove(group.find(NS + "g"))
                elif change == "endpoint":
                    root.find(".//*[@id='flux']").set("x2", "330")
                elif change == "dash":
                    root.find(".//*[@id='flux']").attrib.pop("stroke-dasharray")
                else:
                    root.find(".//*[@id='negative']").set("marker-end", "url(#up)")
                file = self.out / "figures/series_a.svg"
                edited = ET.tostring(root, encoding="utf-8")
                file.write_bytes(edited)
                issues = self.cli("verify", success=False)["problems"]
                self.assertIn("SVG readback failed", str(issues))
                self.assertEqual(file.read_bytes(), edited)

    def test_shared_marker_conflict_is_explicit(self):
        edges = '''<defs><marker id="bar"><path stroke="black" d="M1 0V7"/></marker></defs>
            <line id="promote" x1="10" y1="200" x2="100" y2="200" stroke="black" marker-end="url(#bar)"/>
            <line id="inhibit" x1="130" y1="200" x2="220" y2="200" stroke="black" marker-end="url(#bar)"/>'''
        put(self.raw / "style.json", {**STYLE, "identity_colors": {"promote": BLUE, "inhibit": ORANGE}})
        put(self.raw / "series_a.svg", panel("series_a", edges=edges))
        self.assertIn("shared marker", str(self.cli(success=False)["problems"]))

    def test_explicit_selection_renaming_and_contact_sheet_under_whitelist(self):
        self.offline.stop()
        paths = ["crop/nitrogen.svg", "crop/control.svg", "result.json"]
        put(self.raw / "case.json", {"case_id": "Maize", "output_contract": {
            "required_files": paths, "allowed_files": paths}})
        put(self.raw / "standard.svg", panel("standard"))
        plan = self.base / "approved.json"
        put(plan, {"sheets": [{"source": name + ".svg", "output": target}
                              for name, target in zip(SHEETS, paths)], "contact_sheet": True})
        self.cli("build", "--plan", plan)
        self.assertEqual(sorted(ink.inventory(self.out)), sorted(paths))
        grid = (self.work / "contact_sheet.png").read_bytes()
        width, height = struct.unpack(">II", grid[16:24])
        self.assertGreaterEqual(width, 2 * 680)
        self.assertGreaterEqual(height, 250)
        self.cli("verify", "--spec", plan)

    def test_ambiguous_stem_count_and_missing_current_reference_are_blocked(self):
        put(self.raw / "other/series_a.svg", panel("series_a"))
        put(self.raw / "case.json", {"case_id": "Maize", "output_contract": {}})
        result = self.cli(success=False)
        self.assertIn("Ambiguous", str(result["problems"]))
        self.work, self.out = self.base / "next-work", self.base / "next-out"
        put(self.raw / "case.json", {"case_id": "Maize", "inherit": True,
                                    "sheets": ["series_a.svg", "series_b.svg"],
                                    "required_counts": {"never_seen": {"tube": 0}}})
        result = self.cli(success=False)
        self.assertIn("never_seen", str(result["problems"]))

    def test_static_cascade_channel_alpha_and_two_column_fallback(self):
        put(self.raw / "terms.csv", "田间词,统一词,备注\nSample tube,Vial,SPAD\n")
        css = '''<style>:root {--color: rgba(255,70,0,.5); --alpha: 40%}
            g.layer { fill-opacity:var(--alpha); stroke-opacity:0.5 }
            g.layer > rect[data-node="grain"] {fill: var(--color) !important; stroke:#0008}
            text.note {font: italic bold 12px Arial}</style>'''
        mark = '''<g class="layer" opacity="0.6"><rect data-node="grain" x="490" y="200" width="40" height="30"
                  style="fill:red"/></g><text x="10" y="212" class="note">SPAD 32</text>'''
        put(self.raw / "series_a.svg", panel("series_a", mark=css + mark))
        put(self.raw / "style.json", {**STYLE, "palette": {"grain": BLUE, "canopy": ORANGE}})
        self.cli()
        tree = self.tree("series_a")
        grain = tree.find(".//*[@data-node='grain']")
        self.assertEqual(grain.get("fill"), BLUE)
        self.assertEqual(grain.get("fill-opacity"), "0.2")
        self.assertAlmostEqual(float(grain.get("stroke-opacity")), 136 / 255 * .5)
        note = tree.find(".//*[@class='note']")
        self.assertEqual((note.get("font-style"), note.get("font-weight")), ("italic", "bold"))
        self.assertIn("Vial", texts(tree))


    def test_required_descriptor_routes_the_correct_treatment(self):
        # The primary A panel must never be copied as B just to satisfy a field name.
        for field in ("const", "path", "filename", "file"):
            with self.subTest(descriptor=field):
                self.work, self.out = self.base / ("w-" + field), self.base / ("o-" + field)
                target = "figures/series_b.svg"
                put(self.raw / "case.json", {"case_id": "Rice-B", "output_contract": {
                    "type": "object", "required": ["figure_svg"],
                    "properties": {"figure_svg": {"type": "string", field: target}}}})
                put(self.raw / "series_b.svg", panel("series_b").replace("10 mg", "23 mg"))
                result = self.cli()
                self.assertEqual(result["figure_svg"], target)
                self.assertEqual(result["pieces"][target]["source"], "series_b.svg")
                self.assertIn("Carbon monoxide 23 mg", texts(self.tree("series_b")))

    def test_color_mapping_propagates_across_identity_without_palette(self):
        put(self.raw / "style.json", {"color_remapping": {"#ff4600": BLUE}, "stroke": "#364456"})
        self.cli()
        for name in SHEETS:
            node = self.tree(name).find(".//*[@id='n']")
            self.assertEqual((node.get("fill"), node.get("fill-opacity")), (BLUE, "0.2"))

    def test_named_png_is_bound_to_its_own_treatment(self):
        self.offline.stop()
        target = "proofs/series_b.png"
        put(self.raw / "case.json", {"case_id": "Rice-B", "output_contract": {
            "figure_png": {"type": "string", "required": True, "value": target}}})
        put(self.raw / "series_b.svg", panel("series_b").replace("10 mg", "23 mg"))
        result = self.cli()
        self.assertEqual(result["figure_png"], target)
        self.assertEqual((self.out / target).read_bytes(), (self.out / "series_b.png").read_bytes())
        self.assertNotEqual((self.out / target).read_bytes(), (self.out / "series_a.png").read_bytes())

    def test_reinitialize_applies_approved_spec_and_retains_case_routes(self):
        self.cli("init")
        put(self.raw / "case.json", {"case_id": "Rice-renamed", "sheets": [
            {"source": "series_a.svg", "output": "figures/dry.svg"},
            {"source": "series_b.svg", "output": "figures/wet.svg"}],
            "output_contract": {"required_files": ["figures/dry.svg", "figures/wet.svg"]}})
        plan = self.base / "updated.json"
        put(plan, {"sheets": ["series_a.svg", "series_b.svg"], "identity_colors": {"n": "#23561a"}})
        self.cli("init", "--spec", plan)
        self.assertEqual(ink.load(self.work / "spec.json"), ink.load(plan))
        self.cli("run", "--spec", plan)
        self.assertEqual(self.tree("wet").find(".//*[@id='n']").get("fill"), "#23561a")


if __name__ == "__main__":
    unittest.main()
