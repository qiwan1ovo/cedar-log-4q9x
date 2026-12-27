"""Twelve offline adversarial checks against the public CLI and the saved package."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import traceback
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Pt

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "engine"))
from panicle_talk import main
from source_reader import pdf


def check(ok, detail):
    if not ok:
        raise AssertionError(detail)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


TRIAL = "Control reached 8 mg. Treated reached 12 mg."


def slide(quote=TRIAL, title="The treated group had a larger response", **kwargs):
    body = dict(kind="findings", title=title, page=1, quote=quote,
                notes="Walk the audience through the comparison and its limits.")
    return {**body, **kwargs}


def plan(*slides, **kwargs):
    return dict(title="Response under controlled conditions", cover_notes="We begin with the research question.",
                slides=list(slides), **kwargs)


class Run:
    def __init__(self, root):
        self.root = root
        self.src, self.work, self.out = (root / k for k in ("input", "work", "output"))
        self.src.mkdir()
        self.work.mkdir()

    def paper(self, text=TRIAL, name="study.txt"):
        (self.src / name).write_text(text, encoding="utf-8")

    def command(self, cmd, *args, error=None):
        stream = StringIO()
        with redirect_stdout(stream):
            code = main([cmd, "--source", str(self.src), "--scratch", str(self.work),
                         "--publish", str(self.out), "--render-mode", "wireframe", *args])
        result = json.loads(stream.getvalue())
        issues = " | ".join(result.get("issues", []))
        if error is not None:
            check(code != 0 and result["status"] == "partial" and result["contract_valid"] is False,
                  f"{cmd} accepted invalid input: {error}")
            check(re.search(error, issues, re.I), f"{cmd} failed for the wrong reason: {issues}")
        elif cmd == "inspect":
            check(code == 0 and result["status"] == "inspected", result)
        else:
            check(code == 0 and result["status"] == "completed" and result["contract_valid"] is True, result)
        return result

    def build(self, *slides, error=None, **kwargs):
        write(self.work / "deck_plan.json", plan(*slides, **kwargs))
        return self.command("build", error=error)

    def finalize(self, values, error=None):
        path = self.work / "values.json"
        write(path, values)
        return self.command("finalize", "--finalize-values", str(path), error=error)


def empty(run):
    result = run.command("inspect")
    check(result["pages"] == result["figures"] == 0, result)
    check(not list(run.src.iterdir()) and not run.out.exists(), "inspect wrote outside scratch")
    for name in ("talk_digest.md", "paper_pages.json", "talk.starter.json"):
        check((run.work / name).stat().st_size > 0, name)


def citations(run):
    quote = "Earlier trials found a response (Smith et al., 2020; Chen et al., 2022; Patel, 2024)."
    run.paper(quote + "\n" + TRIAL)
    run.build(slide(quote, "Independent teams observed the same pattern", role="prior",
                    attribution=["Smith", "Chen", "Patel"]),
              slide(bullets=["Control reached 8 mg", "Treated reached 12 mg"],
                    notes="See Slide 2, Fig. 3 and Table 1 before Step 2. The trial ended in 2024."))
    check(run.command("verify")["page_count"] == 3, "cover and body count")


def scope_control(run):
    quote = "聚合物试验显示，本方法显著提升性能，但更大规模放大尚未测试。"
    run.paper(quote)
    run.build(slide(quote, "本方法显著提升性能", summary="聚合物实验支持这一结论",
                    bullets=["分 3 个方面讨论", "先看图 2 中的比较"],
                    notes={"explain": "先解释试样的制备方式。", "caveat": "更大规模放大尚未测试。"}))
    run.command("verify")


def provenance(run):
    run.paper(TRIAL + "\fOther observations on the second page.")
    run.build(slide())
    run.build(slide("An invented result."), error="quote")
    run.build(slide(page=2), error="quote")
    run.build(slide(page=3), error="physical page")
    for key in ("page", "quote"):
        broken = slide()
        del broken[key]
        run.build(broken, error=key)


def quantities(run):
    quote = "Drying took 45 min. Output was 6.4 t/ha. The change was -3.2%."
    run.paper(quote)
    run.build(slide(quote, "Drying took 45 min", bullets=["Output was 6.4 t/ha", "Change: -3.2%"]))
    for bad in [dict(title="Drying took 46 min"), dict(summary="The change was +3.2%"),
                dict(bullets=["Drying took 45 h"]), dict(bullets=["Output was 6.4 kg/ha"])]:
        run.build(slide(quote, **bad), error="unsupported value or unit")


def swaps(run):
    run.paper()
    run.build(slide(title="Control reached 12 mg"), error="subject/value swap")
    run.build(slide(kind="chart", chart=dict(type="column", unit="mg",
              categories=["Control", "Treated"], values=[12, 8])), error="subject/value swap")
    rows = "Group,Mass (mg)\nControl,8\nTreated,12"
    run.paper(rows, "measurements.csv")
    table = dict(headers=["Group", "Mass (mg)"], rows=[["Control", 8], ["Treated", 12]])
    run.build(slide(rows, kind="table", source="measurements.csv", table=table))
    table["rows"] = [["Control", 12], ["Treated", 8]]
    run.build(slide(rows, kind="table", source="measurements.csv", table=table), error="subject/value swap")


def reversed_scope(run):
    for quote, title in [
        ("超过 50 mL 放大尚未测试。", "放大已完成验证"),
        ("A single device reached 12 mg.", "The mean device response reached 12 mg"),
        ("单样本的电导为 12 mS。", "样本平均电导为 12 mS"),
        ("The response showed no significant difference.", "The response improved significantly"),
    ]:
        run.paper(quote)
        run.build(slide(quote, title), error="reversed limitation")


def calculation(value=4, base=8):
    return dict(name="Difference", value=value, unit="mg", formula="a - b",
                operands=dict(a=dict(value=12, unit="mg"), b=dict(value=base, unit="mg")))


def derived(run):
    run.paper()
    gain = dict(calculation(), name="Relative gain", value=50, unit="%", formula="(a - b) / b * 100")
    run.build(slide(title="A gain of 4 mg represents a 50% increase", calculations=[calculation(), gain]))
    run.command("verify")
    evidence = read(run.out / "evidence_map.json")["slides"][0]["calculations"]
    check([float(c["recomputed"]) for c in evidence] == [4, 50], evidence)
    for item in evidence:
        for operand in item["operands"].values():
            check(operand["page"] == 1 and operand["quote"] == TRIAL, operand)


def forged(run):
    run.paper()
    run.build(slide(calculations=[calculation(value=9)]), error="recomputed")
    run.build(slide(calculations=[calculation(value=5, base=7)]), error="unsupported value")
    run.build(slide(title="The response doubled", calculations=[calculation()]), error="1.95")
    run.build(slide(calculations=[dict(calculation(), formula="abs(a - b) ** 1")]), error="unsupported arithmetic")


def change_part(data, pattern, edit):
    """Replace exactly one member, retaining all unrelated entries and their bytes."""
    stream = BytesIO()
    with ZipFile(BytesIO(data)) as old, ZipFile(stream, "w", ZIP_DEFLATED) as new:
        selected, = [k for k in old.namelist() if re.fullmatch(pattern, k)]
        for key in old.namelist():
            blob = old.read(key)
            new.writestr(key, edit(blob) if key == selected else blob)
    return stream.getvalue()


def xml_change(tag, value, attr=None):
    def edit(blob):
        root = etree.fromstring(blob)
        element = root.find(tag)
        check(element is not None, tag)
        if attr:
            element.set(attr, value)
        else:
            element.text = value
        return etree.tostring(root)
    return edit


def native(run):
    quote = "Control: 8 mg and 10 mg. Treated: 12 mg and 14 mg."
    with pdf.open() as doc:
        p = doc.new_page(width=510, height=360)
        p.insert_text((35, 40), quote)
        p.draw_rect((45, 65, 295, 195), color=(.2, .3, .4), width=1.5)
        p.draw_polyline([(50, 180), (140, 145), (240, 75)], color=(.05, .48, .43), width=4)
        p.insert_text((40, 220), "Fig. 1. Response curves.")
        doc.save(run.src / "trial.pdf")
    info = run.command("inspect")
    check(info["figures"] >= 1, "vector figure was missed")
    chart = dict(type="column", categories=["Control", "Treated"], unit="mg",
                 series=[dict(name="Early", values=[8, 12]), dict(name="Late", values=[10, 14])])
    table = dict(headers=["Group", "Early (mg)", "Late (mg)"], rows=[["Control", 8, 10], ["Treated", 12, 14]])
    run.build(slide(quote, "The response rises along the curve", kind="figure", layout_mode="split",
                    figure=dict(crop_box=[40, 60, 300, 200], caption_anchor="Fig. 1")),
              slide(quote, "Treated samples lead at both times", kind="chart", chart=chart),
              slide(quote, "Both groups gain mass", kind="table", table=table))
    run.command("verify")
    meta = read(run.out / "evidence_map.json")["slides"][0]["figure"]
    crop = (run.work / "crops/slide-002.png").read_bytes()
    check(meta["dpi"] == 300 and meta["sha256"] == sha256(crop).hexdigest(), meta)
    deck = run.out / "talk.pptx"
    clean = deck.read_bytes()

    def workbook(data):
        return change_part(data, r"xl/worksheets/sheet1.xml", xml_change(".//{*}c[@r='C3']/{*}v", "92"))

    for part, edit, problem in [
        (r"ppt/embeddings/.*\.xlsx", workbook, "Chart workbook differs"),
        (r"ppt/charts/chart1.xml", xml_change(".//{*}val//{*}pt/{*}v", "92"), "Chart data cache"),
        (r"ppt/slides/slide4.xml", xml_change(".//{*}tc//{*}t[.='12']", "92"), "Table cell changed"),
        (r"ppt/slides/slide4.xml", xml_change(".//{*}lnT", "0", "w"), "Three-line table rule"),
    ]:
        deck.write_bytes(change_part(clean, part, edit))
        run.command("verify", error=problem)
    deck.write_bytes(clean)
    run.command("verify")


def template(run):
    run.paper()
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(780), Pt(480)
    sample = deck.slides.add_slide(deck.slide_layouts[0])
    sample.shapes.title.text = "DELETE THIS SAMPLE"
    sample.notes_slide.notes_text_frame.text = "Original template notes"
    ribbon = sample.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, Pt(410), Pt(780), Pt(70))
    ribbon._element.xpath(".//p:cNvPr")[0].set("id", "900")
    deck.slide_master._element.cSld.spTree.append(ribbon._element)
    original = run.src / "lab.pptx"
    deck.save(original)
    run.build(slide(), template="lab.pptx")
    run.command("verify")
    audit = read(run.out / "slide_audit.json")
    check(audit["template_locked"] and audit["min_contrast"] >= 4.5, audit)
    path = run.out / "talk.pptx"
    with ZipFile(original) as source, ZipFile(path) as result:
        for name in source.namelist():
            if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/notesMasters/", "ppt/theme/")):
                check(source.read(name) == result.read(name), name)
    saved = Presentation(path)
    for page in saved.slides:
        for shape in page.shapes:
            check(shape.top + shape.height <= Pt(410), f"Footer obscured by {shape.name}")
            check(shape.width * shape.height < .90 * saved.slide_width * saved.slide_height, "Opaque overlay")
            check("DELETE THIS SAMPLE" not in getattr(shape, "text", ""), "Sample text survived")


def contract(run):
    run.paper()
    rules = dict(required_files=["slides/final.pptx", "result.json", "views/slide-02.png"],
                 required_fields=["rating"], result_schema=dict(type="object",
                 properties={"rating": {"type": "integer", "minimum": 1}}, required=["rating"]))
    write(run.src / "case.json", dict(case_id=1037, output_contract=rules))
    pending = run.build(slide(), error="rating")
    check(pending["output_contract_check"]["needs_agent_mapping"] == ["rating"], pending)
    run.finalize({"rating": "high"}, error="integer")
    run.finalize({"rating": 5})
    receipt = read(run.out / "result.json")
    check(receipt["case_id"] == 1037 and receipt["rating"] == 5, receipt)
    check((run.out / "views/slide-02.png").read_bytes() == (run.out / "previews/slide-002.png").read_bytes(),
          "custom preview points at wrong page")
    snapshot = lambda: {p.relative_to(run.out): p.read_bytes() for p in run.out.rglob("*") if p.is_file()}
    clean = snapshot()
    run.finalize({"rating": 5})
    check(clean == snapshot(), "finalize was not idempotent")
    for key in ("status", "case_id", "artifacts"):
        run.finalize({key: "forged"}, error="system fields")
    check(clean == snapshot(), "failed finalize overwrote publication")
    run.command("verify")
    (run.out / "speaker_notes.md").write_bytes(b"edited")
    run.command("verify", error="Artifact changed")
    run.build(slide(), deck="../escaped.pptx", error="Unsafe relative path|pattern")
    check(not list(run.root.rglob("escaped.pptx")), "escaped path was written")


PROBES = [empty, citations, scope_control, provenance, quantities, swaps, reversed_scope, derived,
          forged, native, template, contract]


if __name__ == "__main__":
    passed = 0
    for i, probe in enumerate(PROBES, 1):
        try:
            with TemporaryDirectory(dir=BASE, prefix=".probe-") as folder:
                probe(Run(Path(folder)))
        except Exception:
            print(f"[{i:02}] FAIL {probe.__name__}")
            traceback.print_exc()
        else:
            print(f"[{i:02}] PASS {probe.__name__}")
            passed += 1
    print(f"TOOL PROBES: {passed}/{len(PROBES)} passed")
    raise SystemExit(int(passed != len(PROBES)))

