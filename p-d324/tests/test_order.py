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


import hashlib
import io
import json
import posixpath
import runpy
import tempfile
import unittest
import zipfile
from pathlib import Path

try:
    from lxml import etree
    from PIL import Image
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
except ImportError as exc:
    raise RuntimeError("Install python-pptx, lxml and Pillow to test slide revisions") from exc


run_cli = runpy.run_path(str(Path(__file__).with_name("deck_checks.py")))["run_cli"]
ENGINE = Path(__file__).resolve().parents[1] / "engine" / "scion_revision.py"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def pack(path, pieces):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in pieces.items():
            archive.writestr(name, data)


def read_parts(path):
    with zipfile.ZipFile(path) as archive:
        return {key: archive.read(key) for key in archive.namelist()}


def true_order(parts):
    catalog = etree.fromstring(parts["ppt/presentation.xml"])
    refs = etree.fromstring(parts["ppt/_rels/presentation.xml.rels"])
    targets = {item.get("Id"): item.get("Target") for item in refs}
    return [posixpath.normpath(posixpath.join("ppt", targets[s.get(R + "id")])).lstrip("/")
            for s in catalog.find(P + "sldIdLst")]


def picture(colour):
    data = io.BytesIO()
    Image.new("RGB", (75, 38), colour).save(data, "PNG")
    return data.getvalue()


def make_trial(path):
    deck = Presentation()
    common = picture("#38744f")
    private = picture("#b99458")
    labels = ("Cultivar 001 at 25 °C", "Excluded nitrate pilot", "Wheat leaf SPAD", "Drought at flowering")
    edit_id = None
    for n, title in enumerate(labels, 1):
        page = deck.slides.add_slide(deck.slide_layouts[5])
        page.shapes.title.text = title
        page.notes_slide.notes_text_frame.text = f"Sampling block {n}. {title}."
        if n == 1:
            edit_id = page.shapes.title.shape_id
        if n in (1, 2):
            page.shapes.add_picture(io.BytesIO(common), Pt(40), Pt(140))
        if n == 2:
            page.shapes.add_picture(io.BytesIO(private), Pt(190), Pt(140))
            data = CategoryChartData()
            data.categories = ["Low nitrogen", "High nitrogen"]
            data.add_series("Soil nitrate (mg/kg)", [7.2, 28.1])
            page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(90), Pt(220), Pt(420), Pt(180), data)
    deck.save(path)
    pieces = read_parts(path)
    # Package filenames and visible positions need not agree, even before the first edit.
    main = etree.fromstring(pieces["ppt/presentation.xml"])
    ids = main.find(P + "sldIdLst")
    original = list(ids)
    ids[:] = [original[n-1] for n in (3, 1, 4, 2)]
    pieces["ppt/presentation.xml"] = etree.tostring(main, xml_declaration=True, encoding="UTF-8")
    for n in range(1, 5):
        name = f"ppt/slides/slide{n}.xml"
        # Whitespace after the root makes reserialization detectable even when text is unchanged.
        pieces[name] += b"\r\n" + b" " * n + b"\t\n"
    pack(path, pieces)
    return edit_id, common, private


class OriginalPositions(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(crop_workspace()))
        root = tmp
        self.source, self.work, self.out = [root / name for name in ("raw trial", "plan", "delivered")]
        self.source.mkdir()
        self.draft = self.source / "rice.pptx"
        self.key, self.shared, self.private = make_trial(self.draft)
        self.plan_file = self.work / "patch_spec.json"
        self.frozen = self.work / "v0.pptx"
        self.result = self.out / "result.json"
        self.delivery = self.out / "revised.pptx"
        self.case = {"case_id": "WHEAT-0007", "draft": "rice.pptx"}
        (self.source / "case.json").write_bytes(json.dumps(self.case).encode("utf-8"))
        (self.source / "task.md").write_bytes("核对试验区组、温度和小区编号。".encode("utf-8"))
        self.original = read_parts(self.draft)
        self.sequence = true_order(self.original)
        self.assertEqual(self.sequence, [f"ppt/slides/slide{i}.xml" for i in (3, 1, 4, 2)])
        self.before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        self.change = {"op": "words", "slide": 2, "shape": self.key, "before": "25 °C",
                       "after": "26 °C", "count": 1}

    def run_step(self, verb, success=True):
        process = run_cli(ENGINE, verb, self.source, self.work, self.out)
        report = json.loads(self.result.read_bytes())
        self.assertIn(process.returncode, (0,) if success else (1, 2),
                      (verb, process.stdout, process.stderr, report))
        self.assertEqual(report["case_id"], self.case["case_id"])
        self.assertEqual(report["status"], "completed" if verb == "verify" and success else "partial")
        self.assertEqual(self.before, {p.name: p.read_bytes() for p in self.source.iterdir()})

    def plan(self, **settings):
        saved = json.loads(self.plan_file.read_bytes())
        saved.update(settings)
        self.plan_file.write_bytes(json.dumps(saved, ensure_ascii=False).encode("utf-8"))

    def test_combined_revision_uses_original_visible_positions(self):
        self.run_step("init")
        self.assertEqual(self.frozen.read_bytes(), self.before["rice.pptx"])
        self.plan(remove=[4], order=[3, 2, 1], edits=[self.change])
        self.run_step("build")
        self.run_step("verify")
        changed = read_parts(self.delivery)
        self.assertEqual(true_order(changed), [self.sequence[n-1] for n in (3, 2, 1)])
        for member in (self.sequence[0], self.sequence[2]):
            self.assertEqual(changed[member], self.original[member])
        self.assertNotEqual(changed[self.sequence[1]], self.original[self.sequence[1]])
        slides = Presentation(self.delivery).slides
        self.assertEqual([slide.shapes.title.text for slide in slides],
                         ["Drought at flowering", "Cultivar 001 at 26 °C", "Wheat leaf SPAD"])
        self.assertIn("Sampling block 4", slides[0].notes_slide.notes_text_frame.text)
        self.assertIn("Sampling block 3", slides[2].notes_slide.notes_text_frame.text)
        for path in ("change_log.md", "content_map.json", "reproduce.sh"):
            self.assertTrue((self.out / path).read_bytes().strip(), path)
        self.assertTrue(json.loads((self.out / "content_map.json").read_bytes()))
        self.assertIn(b"python3 ", (self.out / "reproduce.sh").read_bytes())
        self.run_step("verify")

    def test_delete_prunes_only_unreferenced_parts(self):
        self.run_step("init")
        self.plan(remove=[4])
        self.run_step("build")
        self.run_step("verify")
        pieces = read_parts(self.delivery)
        self.assertEqual(true_order(pieces), self.sequence[:3])
        self.assertIn(self.shared, pieces.values())
        self.assertIn(self.private, self.original.values())
        self.assertNotIn(self.private, pieces.values())
        removed = {self.sequence[3], "ppt/slides/_rels/slide2.xml.rels",
                   "ppt/notesSlides/notesSlide2.xml", "ppt/notesSlides/_rels/notesSlide2.xml.rels"}
        extras = {name for name in self.original if name.startswith(("ppt/charts/", "ppt/embeddings/"))}
        self.assertTrue(any(path.endswith(".xlsx") for path in extras))
        self.assertTrue(removed.issubset(self.original))
        self.assertFalse((removed | extras).intersection(pieces))
        for key in self.sequence[:3]:
            self.assertEqual(pieces[key], self.original[key])
        for key, value in pieces.items():
            if key.endswith(".rels"):
                base = posixpath.dirname(posixpath.dirname(key))
                for ref in etree.fromstring(value):
                    if ref.get("TargetMode") != "External":
                        target = posixpath.normpath(posixpath.join(base, ref.get("Target"))).lstrip("/")
                        self.assertIn(target, pieces, key)
        for entry in etree.fromstring(pieces["[Content_Types].xml"]):
            if entry.get("PartName"):
                self.assertIn(entry.get("PartName").lstrip("/"), pieces)

    def test_pure_reorder_keeps_every_raw_slide_digest(self):
        self.run_step("init")
        self.plan(order=[4, 3, 2, 1])
        self.run_step("build")
        self.run_step("verify")
        edited = read_parts(self.delivery)
        self.assertEqual(true_order(edited), self.sequence[::-1])
        for key in self.sequence:
            self.assertEqual(hashlib.sha256(edited[key]).hexdigest(), hashlib.sha256(self.original[key]).hexdigest())
        for key, blob in self.original.items():
            if key.startswith(("ppt/notesSlides/", "ppt/theme/", "ppt/slideMasters/", "ppt/slideLayouts/")):
                self.assertEqual(edited[key], blob, key)

    def test_invalid_permutations_and_removed_target_do_not_publish(self):
        self.run_step("init")
        instructions = (
            ([], [1, 1, 2, 4], []), ([], [1, 2, 3], []), ([2], [1, 2, 4], []),
            ([5], [], []), ([1, 2, 3, 4], [], []), ([2], [], [self.change]),
            ([], [0, 1, 2, 3], []), ([], [1, 2, 3, 5], []), ([1, 1], [], []),
        )
        for remove, order, edits in instructions:
            with self.subTest(remove=remove, order=order, targets=edits):
                self.plan(remove=remove, order=order, edits=edits)
                self.run_step("build", False)
                self.assertFalse(self.delivery.exists())

    def test_whitespace_only_tampering_breaks_the_untouched_slide_lock(self):
        self.run_step("init")
        self.plan(edits=[self.change])
        self.run_step("build")
        touched = read_parts(self.delivery)
        key = self.sequence[2]
        touched[key] += b"\n "
        self.assertEqual(etree.tostring(etree.fromstring(touched[key])),
                         etree.tostring(etree.fromstring(self.original[key])))
        pack(self.delivery, touched)
        self.run_step("verify", False)

    def test_altered_baseline_is_rejected_before_editing(self):
        self.run_step("init")
        self.plan(edits=[self.change])
        modified = read_parts(self.frozen)
        key = self.sequence[0]
        modified[key] = modified[key].replace(b"SPAD", b"LAI")
        self.assertNotEqual(modified[key], self.original[key])
        pack(self.frozen, modified)
        self.run_step("build", False)
        self.assertFalse(self.delivery.exists())
