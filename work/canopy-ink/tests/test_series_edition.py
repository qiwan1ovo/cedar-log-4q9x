import sys
sys.dont_write_bytecode = True

import secrets
import shutil
from contextlib import contextmanager, ExitStack


@contextmanager
def crop_workspace():
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        yield str(folder.resolve())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


import contextlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET


KIT = Path(__file__).resolve().parents[1]


def module(name, path):
    source = importlib.util.spec_from_file_location(name, KIT / path)
    target = importlib.util.module_from_spec(source)
    source.loader.exec_module(target)
    return target


ink = module("series_engine", "engine/canopy_ink.py")
smoke = module("smoke_sample", "fixtures/smoke_check.py")
NS = ink.PortableCanvas.ns


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else ink.encode(data))


def svg(body):
    return f'<svg xmlns="{NS[1:-1]}" viewBox="0 0 500 220" width="500" height="220">{body}</svg>'


class SeriesEdition(unittest.TestCase):
    def setUp(self):
        cleanup = contextlib.ExitStack()
        self.addCleanup(cleanup.close)
        folder = Path(cleanup.enter_context(crop_workspace()))
        self.src, self.work, self.out = (folder / k for k in ("input", "work", "release"))
        self.spec = self.work / "spec.json"
        self.result = self.out / "result.json"
        self.contract(required_files=["rice.svg"])
        put(self.src / "task.md", "水稻田间氮肥试验")
        put(self.src / "rice.svg", svg(
            '<style>svg {--wet:hsl(120,50%,30%)} g {stroke:var(--wet)} '
            'line {stroke:inherit} text {fill:navy} rect {rx:9}</style>'
            '<text x="20" y="30" font-size="20">Nitrogen <tspan>trial</tspan></text>'
            '<g><rect x="30" y="70" width="40" height="40"/>'
            '<text x="100" y="99" font-size="13">Flag <tspan>leaf</tspan></text></g>'
            '<g><line x1="10" x2="380" y1="130" y2="130"/></g>'
            '<rect x="300" y="75" width="40" height="40"/>'
            '<text x="20" y="180" font-size="9">SPAD 32</text>'))
        put(self.src / "style.json", {"font_family": "Arial", "background": "#fff", "corner_radius": 4,
                                     "line_width": "2px", "title_size": 22, "label_size": 14, "note_size": 10})
        put(self.src / "flag.svg", svg('<circle cx="220" cy="110" r="95" fill="green"/>'))
        put(self.src / "root_icon.svg", svg('<circle cx="220" cy="110" r="95" fill="tan"/>'))
        put(self.src / "assets_map.json", {"assets": [{"id": "blade", "label": "Flag leaf", "file": "flag.svg"}],
                                            "required_counts": {"rice.svg": {"blade": 1}, "root_icon": 0}})
        put(self.src / "terms.csv", "source,target\nFlag leaf,Top leaf\n")
        cleanup.enter_context(patch.object(ink, "browser_page", lambda: contextlib.nullcontext(None)))
        cleanup.enter_context(patch.object(ink, "svg_proofs", return_value=(None, [])))

    def contract(self, **rules):
        put(self.src / "case.json", {"case_id": "稻-0007", "output_contract": rules})

    def step(self, verb, code=0):
        actual = ink.execute(SimpleNamespace(source=self.src, scratch=self.work, publish=self.out, step=verb))
        self.assertEqual(actual, code, self.result.read_bytes() if self.result.exists() else verb)


    def test_sparse_styles_inherit_trial_assets_and_leave_the_plan_untouched(self):
        plan = {"case_id": "rice-01", "notes": "flag leaf at heading",
                "ink": {"fill": "#117755", "comment": "Use the trial palette"}}
        put(self.spec, plan)
        before = self.spec.read_bytes()
        for phase in ("init", "build", "verify"):
            self.step(phase)
        self.assertEqual(self.spec.read_bytes(), before)
        published = ink.load(self.out / "spec.json")
        self.assertEqual(published["ink"]["fill"], "#117755")
        self.assertGreater(published["ink"]["size"], 0)
        self.assertEqual(published["sheets"], ["rice.svg"])
        self.assertEqual(published["required_counts"]["rice.svg"], {"blade": 1})
        self.assertEqual(published["lexicon"]["Flag leaf"], "Top leaf")
        self.assertEqual(ink.load(self.result)["status"], "completed")

    def test_implicit_width_nested_labels_and_exact_counts_without_renderer(self):
        for stage in ("init", "build", "verify"):
            self.step(stage)
        self.assertEqual(ink.load(self.spec)["sheets"], ["rice.svg"])
        self.assertFalse((self.out / "root_icon.svg").exists())
        tree = ET.parse(self.out / "rice.svg")
        self.assertEqual(tree.findall(".//" + NS + "style"), [])
        self.assertEqual(tree.find(".//" + NS + "line").get("stroke-width"), "2")
        self.assertEqual(tree.find(".//" + NS + "use").get("data-asset"), "blade")
        rects = tree.findall(NS + "rect")
        self.assertEqual(rects[0].get("fill"), "#ffffff")
        self.assertEqual((rects[1].get("rx"), rects[1].get("ry")), ("4", "4"))
        self.assertEqual([node.get("font-size") for node in tree.iter(NS + "text")], ["22px", "14px", "10px"])
        self.assertEqual([node.get("font-size") for node in tree.iter(NS + "tspan")], ["22px", "14px"])
        self.assertIn("Top leaf", "".join(tree.getroot().itertext()))
        result = ink.load(self.result)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["warnings"])
        self.assertEqual(result["pieces"]["rice.svg"]["asset_counts"], {"blade": 1})
        for name in ("reproduce.py", "report.md", "figure_details.json", "style.json", "assets_map.json", "spec.json"):
            self.assertTrue((self.out / name).is_file(), name)
        self.assertNotIn("{'", (self.out / "report.md").read_text(encoding="utf-8"))
        put(self.out / "report.md", "SPAD 32 → 39")
        self.step("verify", 1)

    def test_both_underuse_and_overuse_fail_without_changing_the_target(self):
        path = self.src / "assets_map.json"
        mapping = ink.load(path)
        for count in (0, 2):
            with self.subTest(target=count):
                mapping["required_counts"] = {"blade": count}
                put(path, mapping)
                self.step("init")
                self.step("build", 1)
                self.step("verify", 1)
                self.assertIn("observed=1", str(ink.load(self.result)["problems"]))
                spec = ink.load(self.spec)
                spec["required_counts"] = {}
                put(self.spec, spec)
                with self.assertRaisesRegex(ValueError, "weaken"):
                    self.step("build")

    def test_allowed_files_only_and_private_receipt(self):
        for names in (["result.json", "rice.svg"], ["rice.svg"]):
            self.out = self.out.parent / ("edition" + str(len(names)))
            self.contract(allowed_files=names, required_files=["rice.svg"])
            for stage in ("init", "build", "verify"):
                self.step(stage)
            self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(names))
            receipt = (self.out if "result.json" in names else self.work) / "result.json"
            self.assertEqual(ink.load(receipt)["status"], "completed")

    def test_missing_drawing_and_both_approved_input_formats(self):
        put(self.src / "task.md", "新增 saline.svg，另需交付乾旱图 drought.png。")
        self.step("init")
        queue = ink.load(self.work / "drawing_tasks.json")
        self.assertEqual({q["destination"] for q in queue}, {"saline.svg", "drought.svg"})
        self.step("build", 1)
        spec = ink.load(self.spec)
        spec["generated_svg"] = {"saline.svg": "approved.svg"}
        spec["generated_image"] = {"drought.png": "approved.png"}
        put(self.work / "approved.svg", svg('<text x="30" y="70">NaCl 50 mM</text>'))
        (self.work / "approved.png").write_bytes(smoke.png_patch())
        put(self.spec, spec)
        self.step("build")
        self.step("verify")
        self.assertEqual(ink.load(self.result)["status"], "completed")
        self.assertEqual(ink.load(self.out / "drawing_tasks.json"), [])
        self.assertTrue((self.out / "saline.svg").is_file())
        self.assertFalse((self.out / "drought.svg").exists())
        self.assertTrue((self.out / "drought.png").read_bytes().startswith(b"\x89PNG"))
        (self.work / "approved.png").write_bytes(b"not a bitmap")
        with self.assertRaises(OSError):
            self.step("verify")

    def test_mandatory_vector_cannot_be_replaced_by_bitmap(self):
        self.contract(required_files=["rice.svg", "seedling.svg"])
        self.step("init")
        spec = ink.load(self.spec)
        spec["generated_image"] = {"seedling.svg": "source.png"}
        put(self.spec, spec)
        with self.assertRaisesRegex(ValueError, "editable SVG"):
            self.step("build")
        self.assertFalse((self.out / "seedling.svg").exists())

    def test_reproduction_reopens_source_and_rebuilds_in_empty_directories(self):
        put(self.src / "rice.svg", svg('<rect x="12" y="12" width="20" height="20" data-asset="blade"/>'))
        for step in ("init", "build", "verify"):
            self.step(step)
        command = [sys.executable, "-B", self.out / "reproduce.py", "--source", self.src, "--kit", KIT,
                   "--scratch", self.work.parent / "again", "--publish", self.out.parent / "repeat"]
        result = subprocess.run(command, capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ink.load(self.out.parent / "repeat" / "result.json")["status"], "completed")
        self.assertEqual((self.out / "rice.svg").read_bytes(), (self.out.parent / "repeat" / "rice.svg").read_bytes())

    def test_read_only_series_inspection_respects_all_three_spec_sources(self):
        args = ["--source", self.src, "--scratch", self.work, "--publish", self.out]
        self.assertEqual(ink.inspect_series(list(map(str, args))), 0)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.spec.exists())
        starter = ink.load(self.work / "series.starter.json")
        self.assertEqual(starter["sheets"], ["rice.svg"])
        self.assertEqual(starter, ink.load(self.work / "starter.json"))
        self.assertIn("flag.svg | asset", (self.work / "series_digest.md").read_text(encoding="utf8"))
        supplied = self.work / "approved.json"
        for path, color in ((self.src / "spec.json", "#114433"), (self.spec, "#17444a"), (supplied, "#805124")):
            starter["ink"]["fill"] = color
            put(path, starter)
            before = path.read_bytes()
            options = [*args, "--spec", path] if path == supplied else args
            self.assertEqual(ink.inspect_series(list(map(str, options))), 0)
            self.assertEqual(ink.load(self.work / "starter.json")["ink"]["fill"], color)
            self.assertEqual(path.read_bytes(), before)
        self.step("init")
        self.assertEqual(ink.load(self.spec)["ink"]["fill"], "#17444a")

    def test_terminology_does_not_change_longer_plant_names_or_formulae(self):
        put(self.src / "terms.csv", "source,target\nN,Nitrogen\nRice,Wheat\nRice leaf,Flag blade\n")
        terms = ink.discover(self.src, ink.inventory(self.src))["lexicon"]
        canvas = ink.PortableCanvas()
        root = canvas.mount({"xml": svg(
            '<text>Rice <tspan>leaf</tspan> N <tspan>NUE</tspan> NH₄⁺ N₂ Ricegrass WildRice Rice</text>')})
        text = root.find(NS + "text")
        canvas.substitute(text, terms)
        self.assertEqual("".join(text.itertext()), "Flag blade Nitrogen NUE NH₄⁺ N₂ Ricegrass WildRice Wheat")

    def test_symbol_uses_follow_each_visible_instance_without_counting_defs(self):
        key = "ci-" + ink.digest(b"blade.svg")[:16]
        body = (f'<defs><symbol id="{key}"><circle r="7"/></symbol>'
                f'<symbol id="clump"><use href="#{key}" data-asset="blade"/></symbol></defs>'
                '<use href="#clump"/><g><use href="#clump"/></g><g opacity="0%"><use href="#clump"/></g>'
                '<use href="#clump" visibility="hidden"/>')
        self.assertEqual(ink.count_assets(svg(body), {"blade": "blade.svg"}), {"blade": 2})
        cycle = '<defs><symbol id="trap"><use href="#trap"/></symbol></defs><use href="#trap"/>'
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            ink.count_assets(svg(cycle), {})
