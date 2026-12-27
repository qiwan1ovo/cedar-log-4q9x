"""Six independent fault injections against the public CLI. No network or external image service."""
import sys
sys.dont_write_bytecode = True

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1]


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def put(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def read(path):
    return json.loads(path.read_bytes())


class Case:
    def __init__(self, parent):
        self.src, self.work, self.out = [Path(parent) / n for n in ("input", "work", "output")]
        self.src.mkdir()
        self.work.mkdir()
        self.image = Image.new("RGB", (264, 120), "#ebefe7")
        pen = ImageDraw.Draw(self.image)
        pen.rectangle((6, 6, 257, 113), outline="black", width=2)
        pen.line((22, 91, 110, 73, 146, 97, 239, 61), fill="#25634e", width=4)
        pen.text((60, 30), "CO2", fill="black")
        self.image.save(self.src / "original.png")
        self.plan = {"labels": [{"label_id": "gas", "source_text": "CO2", "expected_text": "CO₂",
                                 "box": [45, 18, 140, 53], "font_size": 21}]}
        put(self.work / "labels.plan.json", self.plan)

    def call(self, *args, fail=False):
        run = subprocess.run([sys.executable, "-B", str(ROOT / "engine/lamina_type.py"), *args,
                              "--source", str(self.src), "--scratch", str(self.work),
                              "--publish", str(self.out)], capture_output=True, text=True, encoding="utf-8",
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
        require(run.returncode == int(fail) and "Traceback" not in run.stderr,
                f"{args} returned {run.returncode}: {run.stderr}")
        return run.stderr


def prompt_and_secrets(case):
    put(case.src / "capability_scope.json", {"requested_language_mode": "en"})
    (case.src / "task.md").write_bytes("按中文要求修改图中文字。".encode())
    (case.src / "environment").mkdir()
    (case.src / "environment/resources.yaml").write_bytes(
        b"model: crop-editor\ntype: EDIT\napi_key: literal-9876\napi_key_env: FIELD_EDIT_KEY\n")
    case.call("inspect")
    info = (case.work / "case_brief.md").read_text(encoding="utf-8")
    require("literal-9876" not in info and "FIELD_EDIT_KEY" in info and "crop-editor" in info,
            "Resource redaction leaked a key or hid a pointer")
    require(read(case.work / "labels.starter.json")["target_language"] == "en", "Language drift")


def contaminated_background(case):
    Image.new("RGB", (132, 60), "#f8f8f8").save(case.work / "clean.png")
    case.call("deliver", "--clean", "clean.png")
    with Image.open(case.out / "figure.png") as edited:
        delta = ImageChops.difference(edited, case.image)
    require(delta.getbbox() is not None, "The requested change disappeared")
    delta.paste((0, 0, 0), case.plan["labels"][0]["box"])
    require(delta.getbbox() is None, "Background drift escaped the mask")
    result = read(case.out / "result.json")
    check = read(case.out / "labels_check.json")["checks"][0]
    require(result["status"] == "needs_review" and result["contract_valid"] and result["all_present"] and
            not (result["all_verified"] or result["visual_verified"] or check["match"]) and
            check["actual_text"] is None and check["verification_basis"] == "unread" and
            check["status"] == "unverified", "A masked render certified unread lettering")
    case.call("audit-only", "--candidate", "rendered.png")
    form = read(case.work / "readback.template.json")
    row = form["rows"]["gas"]
    require(row["observed_text"] is None and "expected_text" not in row and row["zoom_sha256"],
            "Blind template leaked an answer or omitted its strip")
    row["observed_text"] = "CO₂"
    put(case.work / "readback.json", form)
    case.call("deliver", "--candidate", "rendered.png")
    verified = read(case.out / "result.json")
    require(verified["status"] == "completed" and verified["visual_verified"] and
            verified["all_verified"] and verified["verification_basis"] == "visual_readback",
            "A clean render with independent final evidence failed")
    # With no plan or readings, neither a changed image nor a copy is verified.
    (case.work / "readback.json").unlink()
    (case.work / "labels.plan.json").unlink()
    case.image.save(case.work / "unedited.png")
    case.call("deliver", "--candidate", "unedited.png")
    require(read(case.out / "result.json")["status"] == "needs_review",
            "An unmodified original copy must not pass verification")
    bare = case.image.copy()
    ImageDraw.Draw(bare).text((60, 30), "CO2*", fill="black")
    bare.save(case.work / "edited.png")
    case.call("deliver", "--candidate", "edited.png")
    bare_res = read(case.out / "result.json")
    require(bare_res["status"] == "needs_review" and bare_res["contract_valid"] and
            bare_res["all_present"] and not (bare_res["all_verified"] or bare_res["visual_verified"]) and
            bare_res["verification_basis"] == "unread",
            "A changed canvas with no observations passed verification")


def wrong_glyph_and_stale_proof(case):
    case.call("render", "--uniform-bg")
    case.call("audit")
    audit = read(case.work / "figure_audit.json")
    for manifest, basis in (({"figure_sha256": audit["figure_sha256"], "checks": ["CO2"]}, "visual_readback"),
                            ({"candidate_sha256": "a"*64, "rows": {"gas": "CO₂"}}, "stale_readback"),
                            ({"figure_sha256": "b"*64, "rows": {"gas": "CO₂"}}, "stale_readback"),
                            ({"rows": {"gas": {"verified": True}}}, "unread")):
        put(case.work / "readback.json", manifest)
        case.call("deliver", "--verified")
        result = read(case.out / "result.json")
        check = read(case.out / "labels_check.json")["checks"][0]
        require(result["status"] == "needs_review" and result["contract_valid"] and
                not (result["all_verified"] or result["visual_verified"] or result["verified_count"]) and
                result["warnings"] and result["uncertainty"] and check["verification_basis"] == basis,
                "An incorrect, stale or missing reading passed verification")
    put(case.work / "readback.json", {"figure_sha256": audit["figure_sha256"], "rows": {"gas": "CO₂"}})
    case.call("deliver")
    require(read(case.out / "result.json")["status"] == "completed", "A valid reading failed recovery")


def redraw(case):
    ImageChops.invert(case.image).save(case.work / "edited.png")
    case.call("deliver", fail=True)
    require(read(case.work / "figure_audit.json")["grid_corr"] < .65 and not case.out.exists(),
            "A structural redraw reached publication")


def broken_canvas(case):
    edited = case.work / "edited.png"
    case.call("deliver", fail=True)
    edited.write_bytes(b"broken")
    case.call("deliver", fail=True)
    case.image.resize((300, 120)).save(edited)
    case.call("deliver", fail=True)
    require(read(case.work / "figure_audit.json")["aspect_drift"] > .05 and not case.out.exists(),
            "A damaged or stretched image reached publication")


def missing_and_unsafe_file(case):
    case.call("render", "--uniform-bg")
    for rules in ({"required_files": ["absent.txt"]}, {"figure": "../escape.png"}):
        put(case.src / "case.json", {"output_contract": rules})
        case.call("finalize", fail=True)
    require(not case.out.exists() and not (case.out.parent / "escape.png").exists(),
            "Unsafe contract escaped the output root")


if __name__ == "__main__":
    probes = [prompt_and_secrets, contaminated_background, wrong_glyph_and_stale_proof,
              redraw, broken_canvas, missing_and_unsafe_file]
    failed = 0
    for probe in probes:
        try:
            with TemporaryDirectory(dir=ROOT / "checks") as folder:
                probe(Case(folder))
            print("PASS", probe.__name__)
        except Exception as error:
            failed += 1
            print("FAIL", probe.__name__, error)
    print(f"{len(probes) - failed}/{len(probes)} offline probes passed")
    sys.exit(int(bool(failed)))
