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


import json
import subprocess
import tempfile
from pathlib import Path


def smoke():
    kit = Path(__file__).resolve().parents[1]
    engine = kit / "engine" / "harvest_trace.py"
    with crop_workspace() as temp:
        base = Path(temp)
        source, work, out = (base / folder for folder in ("trial", "analysis", "article"))
        source.mkdir()
        case = {"case_id": "旱稻-苗期-01", "study": {
            "observations": {"file": "rice.csv", "table": None},
            "identity": "plot_id", "arm": "treatment", "reading": "SPAD", "unit": "SPAD",
            "tests": [{"method": "paired_t", "before": "baseline", "after": "SPAD"},
                      {"method": "wilcoxon", "before": "baseline", "after": "SPAD"}],
            "plot_test": "wilcoxon", "quality": "qc"}}
        (source / "case.json").write_bytes(json.dumps(case, ensure_ascii=False).encode("utf-8"))
        (source / "task.md").write_bytes("按稻田小区核对两时点叶绿素读数。".encode("utf-8"))
        (source / "rice.csv").write_bytes(
            b"plot_id,treatment,baseline,SPAD,qc\n001,wet,24,27,pass\n002,wet,25,27,pass\n"
            b"003,wet,21,21,pass\n004,dry,22,27,pass\n005,dry,25,29,pass\n006,dry,NA,32,pass\n")
        roots = ["--source", source, "--scratch", work, "--publish", out]
        for stage in ("init", "build", "verify"):
            subprocess.run([sys.executable, "-B", engine, stage, *roots], check=True)
        result = json.loads((out / "result.json").read_bytes())
        members = json.loads((out / "members.json").read_bytes())
        if result["status"] != "completed" or result["N"] != 5:
            raise RuntimeError("Unexpected primary result")
        if members["wilcoxon"] != ["001", "002", "004", "005"]:
            raise RuntimeError("Zero or incomplete pair reached the plot")
        for name in ("response.svg", "response.png"):
            if not (out / name).is_file() or (out / name).stat().st_size < 100:
                raise RuntimeError("Install the figure dependencies for the full smoke check")
        second = base / "again"
        subprocess.run([sys.executable, "-B", out / "reproduce.py", "--kit-home", kit,
                        "--source", source, "--scratch", base / "replay", "--publish", second], check=True)
        if (out / "contrasts.json").read_bytes() != (second / "contrasts.json").read_bytes():
            raise RuntimeError("The replay changed the estimates")
    print("Harvest Trace OK. Five complete pairs, four signed ranks, figures and replay verified.")


if __name__ == "__main__":
    smoke()

if __name__ == "__main__":
    print("PASS")
