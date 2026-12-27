import sys; sys.dont_write_bytecode = True

import hashlib
import json
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path


def smoke():
    folder = Path(tempfile.gettempdir()) / f"crop_{secrets.token_hex(6)}"
    if folder.is_symlink() or folder.exists():
        raise FileExistsError(folder)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        kit = Path(__file__).resolve().parents[1]
        raw, work, out = (folder / name for name in ("trial", "work", "published"))
        raw.mkdir()
        (raw / "case.json").write_bytes(b'{"case_id":"WHEAT-154","output_contract":{"allowed_files":[]}}')
        (raw / "task.md").write_bytes(b"Chart SPAD measurements in wheat at anthesis.")
        source = raw / "wheat.csv"
        source.write_bytes(b"cultivar_code,SPAD\n001,31.2\n001,34.5\n001,32.2\n002,38.1\n002,39.5\n002,39.1\n")
        for verb in ("inspect", "init", "build", "verify", "finalize"):
            subprocess.run([sys.executable, "-B", kit / "engine" / "plotgrain.py", verb,
                            "--source", raw, "--scratch", work, "--publish", out], check=True)
        result = json.loads((out / "result.json").read_bytes())
        if result["status"] != "completed" or not result["contract_valid"] or result["N"] != 6:
            raise ValueError("Wheat print contract failed")
        for ext in ("svg", "png", "pdf", "caption.txt", "points.json"):
            path = out / ("crop." + ext)
            if hashlib.sha256(path.read_bytes()).hexdigest() != result["artifacts"][path.name]:
                raise ValueError("Changed field print " + path.name)
        data = json.loads((out / "crop.points.json").read_bytes())
        if data["source_sha256"] != hashlib.sha256(source.read_bytes()).hexdigest():
            raise ValueError("Source digest mismatch")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print("PASS — verified wheat plot, three print formats and caption")


if __name__ == "__main__":
    smoke()
