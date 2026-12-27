import sys
sys.dont_write_bytecode = True

import contextlib
import io
import json
import os
import runpy
import shutil
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.opc.constants import CONTENT_TYPE as PPTX_CT
from pptx.util import Inches, Pt

BASE = Path(__file__).resolve().parents[1]
ENTRY = BASE / "engine" / "scion_revision.py"
ENGINE = runpy.run_path(str(ENTRY))
OFFICE = bool(shutil.which("soffice") or shutil.which("libreoffice"))


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def read_json(path):
    return json.loads(path.read_bytes())


def make_sample_template(path, width_in=10.0, height_in=7.5):
    """Create a 4:3 PPTX/POTX template with a low-contrast accent title, footer placeholder and retired sample page."""
    deck = Presentation()
    deck.slide_width = Inches(width_in)
    deck.slide_height = Inches(height_in)
    # Add a retired sample slide with sample text, sample notes and sample-only media
    sample = deck.slides.add_slide(deck.slide_layouts[0])
    sample.shapes.title.text = "SAMPLE DECK PLACEHOLDER"
    sample.notes_slide.notes_text_frame.text = "Retired draft presenter script."
    pic_buf = io.BytesIO()
    Image.new("RGB", (80, 40), "#AA4422").save(pic_buf, format="PNG")
    sample.shapes.add_picture(pic_buf, Inches(1), Inches(4))

    stream = io.BytesIO()
    deck.save(stream)
    with zipfile.ZipFile(stream, "r") as zf:
        parts = {n: zf.read(n) for n in zf.namelist()}

    # Inject a low-contrast steel-blue title color (#4F81BD on #FFFFFF, ~4.18:1) in layout 1 title style
    layout2 = parts["ppt/slideLayouts/slideLayout2.xml"]
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    lroot = ET.fromstring(layout2)
    # Also ensure layout 2 contains a footer placeholder so we can verify footer preservation
    sp_tree = lroot.find(P + "cSld/" + P + "spTree")
    footer_xml = (
        f'<p:sp xmlns:p="{P[1:-1]}" xmlns:a="{A[1:-1]}">'
        f'<p:nvSpPr><p:cNvPr id="99" name="Footer Placeholder"/><p:cNvSpPr/><p:nvPr><p:ph type="ftr" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="685800" y="6350000"/><a:ext cx="4572000" cy="365125"/></a:xfrm></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Seminar Footer</a:t></a:r></a:p></p:txBody></p:sp>'
    )
    sp_tree.append(ET.fromstring(footer_xml.encode("utf-8")))
    parts["ppt/slideLayouts/slideLayout2.xml"] = ET.tostring(lroot, encoding="UTF-8", xml_declaration=True)

    # Set theme dk1 to #4F81BD on white to exercise template low-contrast tolerance
    theme = parts["ppt/theme/theme1.xml"]
    parts["ppt/theme/theme1.xml"] = theme.replace(b'lastClr="000000"', b'lastClr="4F81BD"')

    if path.suffix.lower() == ".potx":
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            PPTX_CT.PML_PRESENTATION_MAIN.encode(), PPTX_CT.PML_TEMPLATE_MAIN.encode()
        )
        # Drop body placeholder from notesMaster to verify robust note-placeholder recovery
        nm = "ppt/notesMasters/notesMaster1.xml"
        if nm in parts:
            nroot = ET.fromstring(parts[nm])
            for sp in list(nroot.findall(".//" + P + "sp")):
                if sp.find(".//" + P + "ph[@type='body']") is not None:
                    sp.getparent().remove(sp)
            parts[nm] = ET.tostring(nroot, encoding="UTF-8", xml_declaration=True)

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for k, v in parts.items():
            zf.writestr(k, v)
    path.write_bytes(out_buf.getvalue())
    return parts


def make_wide_png(path, w=720, h=270):
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (w, h), "#1F4E78")
    img.save(path, format="PNG")


def make_sample_pdf(path):
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    with fitz.open() as doc:
        p1 = doc.new_page()
        p1.insert_text((72, 72), "Section 1 Introduction\nEncoder-V2 reached 94.2% precision on Panel C (n=150).")
        p2 = doc.new_page()
        p2.insert_text((72, 72), "Section 2 Ablation\nLatency dropped 3.4x while AUC reached 0.94.")
        doc.set_toc([[1, "Introduction", 1], [1, "Ablation", 2]])
        doc.save(path)


class TemplateAndFigures(unittest.TestCase):
    def invoke(self, raw, work, out, verb, *extra, office=False):
        args = [str(ENTRY), verb, "--input", str(raw), "--work", str(work), "--output", str(out), *extra]
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
        lookup = shutil.which

        def maybe_no_office(name, *a, **kw):
            if not office and name in ("soffice", "libreoffice"):
                return None
            return lookup(name, *a, **kw)

        with patch.object(sys, "argv", args), patch.object(shutil, "which", maybe_no_office), \
                contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            rc = ENGINE["main"]()
        return rc, stdout_buf.getvalue(), stderr_buf.getvalue()

    def _run_template_flow(self, ext, use_office=False):
        with ENGINE["delivery"].crop_workspace() as root:
            raw, work, out = (Path(root) / n for n in ("input", "work", "output"))
            raw.mkdir()
            tpl_name = "artifacts/seminar_theme" + ext
            (raw / "artifacts").mkdir(parents=True, exist_ok=True)
            orig_tpl = make_sample_template(raw / tpl_name, 10.0, 7.5)
            make_wide_png(raw / "artifacts/latency_curve.png", 720, 270)
            make_sample_pdf(raw / "paper.pdf")
            write_json(raw / "artifacts/slide-workorder.json", {
                "mode": "create", "target_slide_count": 4, "audience": "peer reviewers",
                "duration_minutes": 5, "template_path": tpl_name,
            })
            (raw / "task.md").write_text("Build a 4-slide seminar presentation using the supplied template.", encoding="utf-8")
            write_json(raw / "case.json", {
                "case_id": "TPL-CHECK-101",
                "output_contract": [
                    "case_id", "status", "editable_source", "content_map", "compliance_checks", "exceptions"
                ] + (["export_artifact"] if use_office else []),
            })

            rc, _, err = self.invoke(raw, work, out, "inspect")
            self.assertEqual(rc, 0, err)
            inv = read_json(work / "object_inventory.json")
            self.assertEqual(inv["materials"]["pdfs"][0]["pages"], 2)
            self.assertEqual(inv["materials"]["images"][0]["width"], 720)
            self.assertAlmostEqual(inv["materials"]["images"][0]["aspect_ratio"], 720 / 270, places=2)
            self.assertEqual(inv["materials"]["workorder_summary"]["audience"], "peer reviewers")

            long_bullets = [
                "Cross-modal encoder reduces tail latency across three benchmark queues without dropping top-1 accuracy.",
                "Quantized weights preserve calibration across 150 multi-sensor evaluation samples under noisy capture.",
                "Ablation isolates routing overhead from token pruning and verifies reproducible memory bounds.",
                "Error analysis highlights cold-start degradation on rare domain shifts outside training coverage.",
                "Follow-up multi-center evaluation is scheduled to test generalization across independent labs.",
            ]
            plan = {
                "draft": None,
                "template": tpl_name,
                "deliver": "presentation.pptx",
                "budget": {"minutes": 5, "audience": "peer reviewers", "target_slides": 4},
                "add": [
                    {
                        "role": "cover",
                        "title": "Cross-Modal Retrieval Cuts Latency 3.4x",
                        "lines": ["Peer Review Seminar", "Empirical Benchmark Study"],
                        "notes": "Introduce the research question.\nHighlight the three-part talk structure.",
                    },
                    {
                        "role": "method",
                        "layout": 1,
                        "title": "Five validated findings fit cleanly inside the 4:3 template",
                        "lines": long_bullets,
                        "notes": "Walk through each finding concisely.\nMention cold-start limitations explicitly.",
                    },
                    {
                        "role": "result",
                        "title": "Latency frontier image preserves exact original aspect ratio",
                        "figure": {"path": "artifacts/latency_curve.png", "caption": "Fig. 2: Latency frontier (720x270)."},
                        "lines": ["3.4x speedup at p95.", "Zero accuracy drop on Panel C."],
                        "credit": "Source: Section 2, Fig. 2",
                        "notes": "Explain Fig. 2 axes and sample scope.",
                    },
                    {
                        "role": "limitations",
                        "title": "Validated gains versus remaining deployment limits",
                        "columns": [
                            {"heading": "Strengths", "lines": ["3.4x lower latency.", "AUC reaches 0.94."]},
                            {"heading": "Limitations", "lines": ["Single-center cohort.", "Requires INT8 kernels."]},
                        ],
                        "notes": "Close with balanced limitations.",
                    },
                ],
            }
            write_json(work / "patch_spec.json", plan)
            rc, _, err = self.invoke(raw, work, out, "build", office=use_office)
            self.assertEqual(rc, 0, err)
            result = read_json(out / "result.json")
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["contract_valid"])
            self.assertEqual(result["editable_source"], "presentation.pptx")
            self.assertTrue(result["compliance_checks"]["bounds_passed"])

            deck_path = out / "presentation.pptx"
            with zipfile.ZipFile(deck_path) as zf:
                names = zf.namelist()
                # Sample slide text & retired sample image must be completely absent
                self.assertFalse(any(b"SAMPLE DECK PLACEHOLDER" in zf.read(n) for n in names if n.endswith(".xml")))
                self.assertIn(PPTX_CT.PML_PRESENTATION_MAIN.encode(), zf.read("[Content_Types].xml"))
                for protected in ("ppt/slideMasters/slideMaster1.xml", "ppt/slideLayouts/slideLayout2.xml", "ppt/theme/theme1.xml"):
                    self.assertEqual(zf.read(protected), orig_tpl[protected])

            pres = Presentation(str(deck_path))
            self.assertEqual((pres.slide_width, pres.slide_height), (Inches(10), Inches(7.5)))
            self.assertEqual(len(pres.slides), 4)
            # Footer placeholder on slide 2's inherited layout (layout 1) must be preserved
            from pptx.enum.shapes import PP_PLACEHOLDER as PH
            self.assertTrue(any(ph.placeholder_format.type == PH.FOOTER for ph in pres.slides[1].slide_layout.placeholders))
            # Multi-line speaker notes intact on slide 1 & 2
            self.assertIn("\n", pres.slides[0].notes_slide.notes_text_frame.text)
            self.assertIn("cold-start limitations", pres.slides[1].notes_slide.notes_text_frame.text)
            # Figure on slide 3 preserves aspect ratio (720/270 = 2.667) within 2%
            pic = next(s for s in pres.slides[2].shapes if s.shape_type == 13)
            actual_ratio = pic.width / pic.height
            self.assertAlmostEqual(actual_ratio, 720 / 270, delta=0.06)
            # No visible shape overflows the 4:3 canvas
            for slide in pres.slides:
                for sh in slide.shapes:
                    if None in (sh.left, sh.top, sh.width, sh.height):
                        continue
                    self.assertGreaterEqual(sh.left, -25400)
                    self.assertGreaterEqual(sh.top, -25400)
                    self.assertLessEqual(sh.left + sh.width, pres.slide_width + 25400)
                    self.assertLessEqual(sh.top + sh.height, pres.slide_height + 25400)
            # Speaker notes & deck plan delivered
            self.assertTrue((out / "speaker_notes.md").is_file())
            self.assertTrue((out / "deck_plan.json").is_file())
            if use_office:
                self.assertEqual(result["export_artifact"], "slides.pdf")
                self.assertTrue((out / "slides.pdf").read_bytes().startswith(b"%PDF-"))
                with contextlib.redirect_stdout(sys.stderr):
                    try:
                        import pymupdf as fitz
                    except ImportError:
                        import fitz
                with fitz.open(str(out / "slides.pdf")) as pdf:
                    self.assertEqual(len(pdf), 4)
                    self.assertIn("Cross-Modal Retrieval", pdf[0].get_text())
                    self.assertIn("Validated gains", pdf[-1].get_text())

    def test_four_by_three_pptx_template_low_contrast_and_figures(self):
        self._run_template_flow(".pptx", use_office=OFFICE)

    def test_four_by_three_potx_template_with_missing_notes_body(self):
        self._run_template_flow(".potx", use_office=False)


if __name__ == "__main__":
    unittest.main()
