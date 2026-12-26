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


import csv
import json
import subprocess
import tempfile
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
ENTRY = KIT / "engine" / "furrow_cells.py"


def write(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def example(root):
    raw, work, out = (root / name for name in ("input", "work", "output"))
    raw.mkdir()
    required = ["cleaned.csv", "row_lineage.csv", "cell_lineage.csv", "report.md"]
    write(raw / "case.json", {"case_id": "WHEAT-07", "output_contract": {"required_files": required}})
    (raw / "task.md").write_bytes("检查小麦苗期光强及测量温度。".encode())
    (raw / "wheat.csv").write_bytes(("plot,batch,light,temp,date\n"
                                     "001,A,1.20×10⁻³ mW,25 ± 1 °C,04/05/24\n"
                                     "002,A,<LOD,0,2024-10-03\n"
                                     "003,A,0,18,2024-10-04\n").encode())
    for phase in ("init", "build", "verify"):
        if phase == "build":
            path = work / "clean_spec.json"
            spec = json.loads(path.read_bytes())
            spec.update(key=["plot"], measures={"light": {"from_unit": "mW", "to_unit": "W",
                        "lod": "0.0005", "sentinels": [0]}, "temp": {"from_unit": "°C", "to_unit": "K"}})
            write(path, spec)
        subprocess.run([sys.executable, "-B", ENTRY, phase, "--source", raw, "--scratch", work,
                        "--publish", out], check=True)
    result = json.loads((out / "result.json").read_bytes())
    assert result["status"] == "completed" and result["case_id"] == "WHEAT-07", result
    with (out / "cleaned.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["temp_spread"] == "1" and rows[0]["date"] == "04/05/24"
    assert rows[1]["light_bound"] and not rows[1]["light"] and rows[2]["light"] == "0"
    assert result["warnings"] and rows[0]["plot"] == "001"
    # A disposable strip chart of actual values leaves censored readings blank.
    bars = "".join(f'<rect x="{20+i*50}" y="5" width="20" height="{float(row["light"])*1e7:.3f}"/>'
                   for i, row in enumerate(rows) if row["light"])
    (root / "review.svg").write_bytes(
        ('<svg xmlns="\x68ttp://www.w3.org/2000/svg" width="180" height="60">' + bars + '</svg>').encode())
    second = root / "second"
    subprocess.run([sys.executable, "-B", out / "reproduce.py", "--kit-home", KIT, "--source", raw,
                    "--scratch", root / "replay", "--publish", second], check=True)
    assert json.loads((second / "result.json").read_bytes())["status"] == "completed"
    for name in required:
        assert (out / name).read_bytes() == (second / name).read_bytes(), name


if __name__ == "__main__":
    with crop_workspace() as directory:
        example(Path(directory))
    print("WHEAT-07 passed, including clean-room replay.")

if __name__ == "__main__":
    print("PASS")
