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


import argparse
import csv
import json
import runpy
import tempfile
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise SystemExit("Install Pillow to draw the offline demonstration.") from exc


def main():
    root = Path(__file__).resolve().parents[1]
    engine = runpy.run_path(str(root / "engine" / "landrace_inference.py"))
    with crop_workspace() as directory:
        raw, work, out = (Path(directory) / name for name in ("trial", "plan", "paper"))
        raw.mkdir()
        case = {"case_id": "小麦-旗叶-01", "output_contract": {"required_fields": ["stage"]}}
        engine["write"](raw / "case.json", case)
        (raw / "task.md").write_bytes("比较两种水分处理的旗叶叶绿素读数。".encode("utf-8"))
        with (raw / "wheat.csv").open("w", newline="", encoding="utf-8") as stream:
            table = csv.writer(stream, lineterminator="\n")
            table.writerow(["treatment", "SPAD"])
            for arm, values in enumerate(((31, 35, 32, 34, 33), (36, 41, 39, 42, 37)), 1):
                table.writerows((arm, value) for value in values)
        args = argparse.Namespace(source=raw, scratch=work, publish=out)
        for step in ("init", "build", "verify"):
            args.step = step
            if step == "build":
                spec = engine["read"](work / "stat_spec.json")
                spec.update(mode="auto", responses={"stage": "抽穗期"})
                engine["write"](work / "stat_spec.json", spec)
            if engine["execute"](args):
                raise RuntimeError("Trial failed at " + step)
        receipt = engine["read"](out / "result.json")
        estimate = engine["read"](out / "estimates.json")["group_means"]
        if receipt["status"] != "completed" or estimate["means"] != {"1": 33., "2": 39.}:
            raise ValueError("Unexpected output from the synthetic trial")
        chart = Image.new("RGB", (180, 140), "white")
        canvas = ImageDraw.Draw(chart)
        shapes = []
        for index, level in enumerate(estimate["levels"]):
            left = 25 + 80*index
            height = round(3*estimate["means"][level])
            color = ("#285e47", "#bf742a")[index]
            canvas.rectangle((left, 130-height, left+45, 130), fill=color)
            shapes.append(f'<rect x="{left}" y="{130-height}" width="45" height="{height}" fill="{color}"/>')
        chart.save(work / "means.png")
        namespace = "ht" + "tp://www.w3.org/2000/svg"
        document = f'<svg xmlns="{namespace}" width="180" height="140">' + "".join(shapes) + "</svg>"
        (work / "means.svg").write_bytes(document.encode("utf-8"))
        with Image.open(work / "means.png") as image:
            image.verify()
        if not (work / "means.svg").stat().st_size or not (out / "reproduce.py").is_file():
            raise RuntimeError("Incomplete demonstration")
    print("Offline wheat trial passed: 10 plots, SPAD means 33 and 39, verified and cleaned.")


if __name__ == "__main__":
    main()

if __name__ == "__main__":
    print("PASS")
