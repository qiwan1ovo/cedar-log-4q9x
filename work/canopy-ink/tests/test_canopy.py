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
import io
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image
except ImportError:
    Image = None

ENGINE = Path(__file__).resolve().parents[1] / "engine" / "canopy_ink.py"
TAGS = "{h\x74tp://www.w3.org/2000/svg}"
ACCESSION = "001-稻-β"
PANEL = ('<svg xmlns="h\x74tp://www.w3.org/2000/svg" width="360" height="100" '
         'viewBox="0 0 360 100" id="rice">{}</svg>')
LEAF = ('<svg xmlns="h\x74tp://www.w3.org/2000/svg" viewBox="0 0 40 40">'
        '<rect x="2" y="3" width="18" height="30" fill="#177733"/>'
        '<circle cx="28" cy="21" r="7" fill="#edc321"/></svg>')
SLOT = '<rect data-asset="blade" x="12" y="25" width="40" height="40"/>'
PATHWAY = """
<style>#rice { --low: hsl(240,100%,50%) } #rice .pool { fill: var(--low) }</style>
<defs>
  <marker id="up" markerWidth="7" markerHeight="7"><path d="M0 0L6 3L0 6Z"/></marker>
  <marker id="stop" markerWidth="7" markerHeight="7"><path d="M2 0V6" stroke="red"/></marker>
</defs>
<rect class="pool" x="300" y="20" width="40" height="60"/>
<path d="M65 60H130" stroke="black" marker-end="url(#up)"/>
<path d="M150 60H240" stroke="black" marker-end="url(#stop)"/>
<text x="65" y="32">Rice leaf / Rice / 25 °C / n = 8</text>"""


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, allow_nan=False)
    path.write_bytes(data.encode("utf-8"))


class CropPanels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("canopy_cli", ENGINE)
        cls.engine = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.engine)
        # One real Chromium session serves the layout cases. Each command starts
        # with an empty document. Separate subprocess tests exercise cold starts.
        stack = contextlib.ExitStack()
        cls.addClassCleanup(stack.close)
        cls.page = stack.enter_context(cls.engine.browser_page())
        stack.enter_context(patch.object(cls.engine, "browser_page",
                                         lambda: contextlib.nullcontext(cls.page)))

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        box = Path(stack.enter_context(crop_workspace()))
        self.raw, self.work, self.out = [box / d for d in ("raw", "draft", "final")]
        self.spec = self.work / "spec.json"
        self.result = self.out / "result.json"
        self.contract()
        put(self.raw / "task.md", "Align the rice and wheat drought assay panels.")
        put(self.raw / "rice.svg", PANEL.format(SLOT + PATHWAY))
        put(self.raw / "blade.svg", LEAF)
        put(self.raw / "assets_map.json", {"blade": "blade.svg"})
        put(self.raw / "terms.csv", "before,after\nRice,Wheat\nRice leaf,Flag blade\nFlag blade,SPAD\n")
        put(self.raw / "style.json", {"fill": "hsl(120,100%,25%)", "text": "#123456",
                                      "stroke": "#304050", "family": "Arial", "size": 12})

    def contract(self, **clauses):
        put(self.raw / "case.json", {"case_id": ACCESSION, "output_contract": clauses})

    def run_cli(self, verb, allowed=(0,)):
        if self.page is not None:
            self.page.evaluate("() => document.body.replaceChildren()")
        argv = [str(ENGINE), verb, "--source", str(self.raw), "--scratch", str(self.work),
                "--publish", str(self.out)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stderr(io.StringIO()) as errors:
            code = self.engine.main()
        self.assertIn(code, allowed, (verb, errors.getvalue()))

    def snapshot(self):
        return {p.relative_to(self.raw): p.read_bytes() for p in self.raw.rglob("*") if p.is_file()}

    def test_series_round_trip(self):
        self.contract(required_fields=["plot_batch"], required_files=["rice.svg", "rice.png"])
        for site in ("upland", "lowland"):
            put(self.raw / site / "plot.svg", PANEL.format('<text x="10" y="35">SPAD 42</text>'))
        original = self.snapshot()
        self.run_cli("init")
        checkpoint = read(self.result)
        self.assertEqual(checkpoint["case_id"], ACCESSION)
        self.assertEqual(checkpoint["status"], "partial")
        self.assertIn("plot_batch", checkpoint)
        spec = read(self.spec)
        self.assertEqual(spec["ink"]["fill"].lower(), "#008000")
        self.assertEqual(spec["library"]["blade"], "blade.svg")
        self.assertEqual(len(spec["sheets"]), 3)
        spec["answers"]["plot_batch"] = "K-002"
        put(self.spec, spec)
        self.run_cli("build")
        self.assertEqual(read(self.result)["status"], "partial")
        self.run_cli("verify")
        report = read(self.result)
        self.assertEqual((report["status"], report["case_id"], report["plot_batch"]),
                         ("completed", ACCESSION, "K-002"))
        self.assertEqual(self.snapshot(), original)
        self.assertFalse((self.out / "blade.svg").exists())
        for name in ("upland/plot", "lowland/plot", "rice"):
            self.assertTrue((self.out / (name + ".svg")).is_file())
            self.assertEqual((self.out / (name + ".png")).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        svg = ET.parse(self.out / "rice.svg")
        self.assertEqual("".join(svg.find(".//" + TAGS + "text").itertext()),
                         "Flag blade / Wheat / 25 °C / n = 8")
        self.assertEqual([(p.get("d"), p.get("marker-end")) for p in svg.findall(TAGS + "path")],
                         [("M65 60H130", "url(#up)"), ("M150 60H240", "url(#stop)")])
        symbol = svg.find(".//" + TAGS + "defs/" + TAGS + "symbol")
        self.assertEqual(symbol.get("viewBox"), "0 0 40 40")
        use = svg.find(".//" + TAGS + "use")
        self.assertIn("#" + symbol.get("id"), use.attrib.values())
        for item in ET.fromstring(LEAF):
            saved = symbol.find(".//" + item.tag)
            for key, value in item.items():
                self.assertEqual(saved.get(key), value)
        if Image is not None:
            with Image.open(self.out / "rice.png") as png:
                self.assertEqual(png.convert("RGB").getpixel((png.width * 8 // 9, png.height // 2)),
                                 (0, 128, 0))

    def test_lost_inhibition(self):
        self.run_cli("init")
        self.run_cli("build")
        file = self.out / "rice.svg"
        put(file, file.read_text(encoding="utf-8").replace("url(#stop)", "url(#up)"))
        self.run_cli("verify", (1,))
        self.assertNotEqual(read(self.result)["status"], "completed")

    def test_geometry_gate(self):
        for x in (15, 355):
            with self.subTest(x=x):
                put(self.raw / "rice.svg", PANEL.format(SLOT + f'<text x="{x}" y="44">SPAD 31</text>'))
                self.run_cli("init")
                self.run_cli("build", (0, 1))
                self.run_cli("verify", (1,))
                self.assertNotEqual(read(self.result)["status"], "completed")

    def test_missing_required_panel(self):
        self.contract(required_files=["rice.svg", "new/wheat_salt.svg", "new/wheat_salt.png"])
        self.run_cli("init")
        self.run_cli("build", (1,))
        self.assertEqual(read(self.result)["status"], "partial")
        queue = self.out / ("image_model_re" + "quests.json")
        self.assertEqual(len(read(queue)), 1)
        self.assertIn("wheat_salt.svg", json.dumps(read(queue), allow_nan=False))
        self.assertFalse((self.out / "new/wheat_salt.svg").exists())
        self.run_cli("verify", (1,))
        put(self.work / "approved.svg", PANEL.format('<text x="20" y="50">Wheat, 50 mM NaCl</text>'))
        spec = read(self.spec)
        spec["supplies"]["new/wheat_salt.svg"] = "approved.svg"
        put(self.spec, spec)
        self.run_cli("build")
        self.run_cli("verify")
        self.assertEqual(read(queue), [])
        self.assertTrue((self.out / "new/wheat_salt.png").is_file())

    def test_scoped_style_and_split_term(self):
        (self.raw / "style.json").unlink()
        put(self.raw / "assay.css", """
            #rice { --wet:hsl(210, 100%, 40%) }
            #rice > .wet {fill:var(--wet) !important}
            #rice > text {font-size:13px; fill:hsl(0,100%,25%)}""")
        put(self.raw / "rice.svg", '<?xml-stylesheet href="assay.css" type="text/css"?>' +
            PANEL.format('<rect class="wet" x="12" y="10" width="20" height="20"/>'
                         '<text x="60" y="40">Rice <tspan>leaf</tspan>, Rice | 2 mg/kg</text>'))
        self.run_cli("init")
        ink = read(self.spec)["ink"]
        self.assertEqual((ink["fill"], ink["text"], ink["size"]), ("#0066cc", "#800000", 13))
        self.run_cli("build")
        self.run_cli("verify")
        text = ET.parse(self.out / "rice.svg").find(TAGS + "text")
        self.assertEqual("".join(text.itertext()), "Flag blade, Wheat | 2 mg/kg")
        self.assertIsNotNone(text.find(TAGS + "tspan"))

    def test_assets_in_task_do_not_create_spurious_tasks(self):
        put(self.raw / "task.md", "Add drought.svg using blade.svg and rice.svg as references.")
        put(self.raw / "common.css", ".xylem {stroke: #944305;fill:none}")
        put(self.raw / "plots" / "roots.svg", '<?xml-stylesheet href="../common.css"?>' +
            PANEL.format('<path class="xylem" d="M25 10V60"/>'))
        self.run_cli("init")
        self.run_cli("build", (1,))
        tasks = read(self.out / ("image_model_re" + "quests.json"))
        self.assertEqual([r["destination"] for r in tasks], ["drought.svg"])
        self.assertTrue((self.out / "plots" / "roots.svg").is_file())

    def test_scoped_motif_and_repeated_slots(self):
        put(self.raw / "blade.svg", LEAF.replace('<rect ', '''
            <defs><linearGradient id="sap"><stop stop-color="#11cc33"/>
            <stop offset="1" stop-color="gold"/></linearGradient></defs>
            <rect id="shade" ''').replace('#177733', 'url(#sap)'))
        put(self.raw / "rice.svg", PANEL.format('''
            <style>circle { fill: purple !important }</style>
            <defs><symbol id="shade" viewBox="0 0 2 2"><path d="M0 0H2" stroke="red"/></symbol>
            <linearGradient id="sap"><stop stop-color="blue"/></linearGradient></defs>
            <g transform="translate(2 0)">''' + SLOT + '</g>' + SLOT.replace('x="12"', 'x="86"')))
        self.run_cli("init")
        self.run_cli("build")
        self.run_cli("verify")
        tree = ET.parse(self.out / "rice.svg")
        ids = [e.get("id") for e in tree.iter() if e.get("id")]
        self.assertEqual(len(ids), len(set(ids)))
        uses = [u.get("href") for u in tree.findall(".//" + TAGS + "use")]
        self.assertEqual((len(uses), len(set(uses))), (2, 1))
        self.assertEqual(len(tree.findall(".//" + TAGS + "symbol")), 2)
        gradient = tree.find(".//" + TAGS + "rect").get("fill")
        self.assertNotEqual(gradient, "url(#sap)")
        self.assertIn(gradient[5:-1], ids)
        if Image is not None:
            with Image.open(self.out / "rice.png") as proof:
                self.assertEqual(proof.convert("RGB").getpixel((42, 46)), (237, 195, 33))

    def test_input_and_output_drift(self):
        self.run_cli("init")
        self.run_cli("build")
        png = self.out / "rice.png"
        original = png.read_bytes()
        png.write_bytes(original[:24])
        self.run_cli("verify", (1,))
        self.assertIn("rice.png", str(read(self.result)["problems"]))
        png.write_bytes(original)
        put(self.raw / "terms.csv", "before,after\nRice,Barley\n")
        self.run_cli("verify", (1,))
        self.assertIn("Input changed", str(read(self.result)["problems"]))

    def test_css_position_visibility_and_translucent_pigment(self):
        put(self.raw / "blade.svg", '''<svg id="botany" xmlns="h\x74tp://www.w3.org/2000/svg"
            viewBox="0 0 40 40"><style>
            #botany .vein {transform:translate(20px,10px); fill:#55bb33}
            #botany .dry {display:none}</style>
            <rect class="vein" width="12" height="12"/>
            <rect class="dry" width="15" height="15" fill="red"/></svg>''')
        put(self.raw / "rice.svg", PANEL.format(SLOT +
            '<rect x="140" y="25" width="40" height="40" fill="rgba(255,0,255,.2)"/>'))
        self.run_cli("init")
        self.run_cli("build")
        self.run_cli("verify")
        if Image is not None:
            with Image.open(self.out / "rice.png") as proof:
                pixels = proof.convert("RGBA")
                self.assertEqual(pixels.getpixel((17, 30))[3], 0)
                self.assertEqual(pixels.getpixel((38, 41)), (85, 187, 51, 255))
                self.assertEqual(pixels.getpixel((150, 35))[3], 51)

    def test_checkpoint_survives_rejected_input(self):
        put(self.raw / "case.json", {"case_id": 203, "output_contract": {
            "result_schema": {"required": ["spad_unit"]}, "cultivar": "string"}})
        put(self.raw / "rice.svg", PANEL.format('<script>throw Error("no")</script>'))
        self.run_cli("init", (2,))
        result = read(self.result)
        self.assertEqual((result["case_id"], result["status"]), (203, "partial"))
        self.assertTrue({"spad_unit", "cultivar"} <= result.keys())
        self.assertFalse(self.spec.exists())

    def test_reject_escaping_requirement(self):
        self.contract(required_files=["../leak.svg"])
        self.run_cli("init", (2,))
        self.assertFalse((self.out.parent / "leak.svg").exists())

    def test_clip_and_unresolved_css_paint(self):
        put(self.raw / "rice.svg", PANEL.format('''
            <style>.soil {fill:url(#absent)}</style>
            <rect class="soil" x="160" y="5" width="30" height="20"/>
            <defs><clipPath id="cut"><rect width="42" height="80"/></clipPath></defs>
            <g transform="translate(30 0)" clip-path="url(#cut)">
                <text x="15" y="24">Soil nitrate 24 mg/kg</text>
            </g>'''))
        self.run_cli("init")
        self.run_cli("build", (1,))
        self.run_cli("verify", (1,))
        issues = str(read(self.result)["problems"])
        self.assertIn("absent", issues)
        self.assertIn("Rectangular clip", issues)

    def test_bad_lock_stops_before_rendering(self):
        self.run_cli("init")
        spec = read(self.spec)
        spec["ink"]["size"] = -4
        put(self.spec, spec)
        self.run_cli("build", (2,))
        self.assertFalse((self.out / "rice.svg").exists())

    def test_utf16_terminology_and_locked_stroke_width(self):
        plot = PANEL.format('<defs><marker id="rise" markerWidth="7" markerHeight="7">'
                            '<path fill="tomato" d="M0 0L6 3L0 6Z"/></marker></defs>'
                            '<path d="M30 64H170" stroke="red" stroke-width="4" marker-end="url(#rise)"/>'
                            '<text x="15" y="28">稻穗 12 g</text>')
        (self.raw / "rice.svg").write_bytes(plot.encode("utf-16"))
        (self.raw / "style.css").write_bytes("text {fill:royalblue}".encode("utf-16"))
        (self.raw / "terms.csv").write_bytes("旧名,新名\n稻穗,小麦穗\n".encode("utf-16"))
        put(self.raw / "style.json", {"stroke": "rebeccapurple", "stroke-width": "1.75px"})
        before = self.snapshot()
        self.run_cli("init")
        self.assertEqual(read(self.spec)["ink"]["stroke_width"], 1.75)
        self.run_cli("build")
        self.run_cli("verify")
        drawing = ET.parse(self.out / "rice.svg")
        self.assertEqual(drawing.find(TAGS + "text").text, "小麦穗 12 g")
        self.assertEqual(drawing.find(".//" + TAGS + "marker/" + TAGS + "path").get("fill"), "#663399")
        audit = read(self.result)["pieces"]["rice.svg"]["style_audit"]
        self.assertEqual(audit["stroke_widths"], ["1.75"])
        self.assertEqual(audit["arrow_markers"], ["rise"])
        self.assertEqual(self.snapshot(), before)

    def test_overlong_replacement_restores_original_bytes(self):
        original = PANEL.format('<text x="300" y="52" font-size="12">Rice</text>').encode("utf-8")
        (self.raw / "rice.svg").write_bytes(original)
        put(self.raw / "terms.csv", "before,after\nRice,Rice tillering under prolonged drought\n")
        self.run_cli("init")
        self.run_cli("build", (1,))
        self.assertEqual((self.out / "rice.svg").read_bytes(), original)
        self.assertIn("rollback", read(self.result)["pieces"]["rice.svg"])
        self.run_cli("verify", (1,))
        self.assertEqual(read(self.result)["status"], "partial")

    def test_cli_help(self):
        for args in ([], ["init"], ["build"], ["verify"]):
            proc = subprocess.run([sys.executable, "-B", ENGINE, *args, "--help"],
                                  capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"usage", proc.stdout.lower())
