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
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET


KIT = Path(__file__).resolve().parents[1]
NS = "h\x74tp://www.w3.org/2000/svg"


def png_patch():
    """Four green squares for an offline colour card, independent of optional libraries."""
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    head = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    pixels = b"\0\x24\x66\x44\x6c\xa4\x69\0\xc8\xd6\xa1\xa2\xb8\x77"
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


def main():
    with crop_workspace() as directory:
        source, work, out = [Path(directory) / d for d in ("raw", "scratch", "publish")]
        source.mkdir()
        data = {
            "case.json": {"case_id": "稻田-07", "output_contract": {"required_files": ["rice.svg", "report.md"]}},
            "task.md": "统一水稻处理图，保留 SPAD 单位和试验编号。",
            "style.json": {"fill": "#6ca469", "stroke_width": 1.5, "background": "#ffffff", "radius": 5},
            "assets_map.json": {"assets": {"leaf": "leaf.svg"}, "required_counts": {"leaf": 1}},
            "terms.csv": "原词,定稿\nRice leaf,Flag leaf\n",
            "leaf.svg": f'<svg xmlns="{NS}" viewBox="0 0 30 24"><ellipse cx="15" cy="12" rx="14" '
                        'ry="8" fill="#246644"/></svg>',
            "rice.svg": f'<svg xmlns="{NS}" viewBox="0 0 340 90" width="340" height="90">'
                        '<rect data-asset="leaf" x="15" y="12" width="30" height="24"/>'
                        '<text x="60" y="30" font-size="14">Rice leaf · SPAD 32</text>'
                        '<rect x="15" y="55" width="310" height="20" stroke="#17543b"/></svg>'}
        for name, content in data.items():
            value = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, allow_nan=False)
            (source / name).write_bytes(value.encode("utf-8"))
        (source / "palette.png").write_bytes(png_patch())
        for action in ("init", "build", "verify"):
            subprocess.run([sys.executable, "-B", KIT / "engine" / "canopy_ink.py", action,
                            "--source", source, "--scratch", work, "--publish", out], check=True, timeout=90)
        result = json.loads((out / "result.json").read_bytes())
        tree = ET.parse(out / "rice.svg")
        if (result["status"] != "completed" or "Flag leaf" not in "".join(tree.getroot().itertext())
                or result["pieces"]["rice.svg"]["asset_counts"] != {"leaf": 1}
                or not (out / "reproduce.py").is_file()):
            raise RuntimeError("The rice trial proof did not meet the declared contract")
        print("canopy-ink smoke OK, status=completed, warnings=" + str(len(result["warnings"])))


if __name__ == "__main__":
    main()

if __name__ == "__main__":
    print("PASS")
