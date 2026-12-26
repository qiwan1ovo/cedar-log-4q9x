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
import io
import os
import runpy
from unittest.mock import patch

import json
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ENGINE = Path(__file__).resolve().parents[1] / "engine" / "plotgrain.py"
TILLERING = ("cultivar_code,SPAD\n1,30.25\n2,42.25\n3,40.75\n"
             "1,32.25\n2,43.50\n3,41.75\n")


def unpack(file):
    return json.loads(file.read_bytes())


def run_engine(entry, step, raw, work, out):
    """Run the real CLI with fresh script globals, sharing only cached library imports."""
    args = [str(entry), step, "--source", str(raw), "--scratch", str(work), "--publish", str(out)]
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", args), patch.dict(os.environ), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        try:
            runpy.run_path(str(entry), run_name="__main__")
        except SystemExit as stop:
            return subprocess.CompletedProcess(args, stop.code, stdout.getvalue(), stderr.getvalue())
    raise AssertionError("The engine did not report a CLI exit status")


class EncodingCounterexamples(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        scratch = Path(stack.enter_context(crop_workspace()))
        home = scratch
        self.raw, self.work, self.out = (home / n for n in ("trial", "plan", "article"))
        self.raw.mkdir()
        (self.raw / "case.json").write_bytes(b'{"case_id":"rice-002","output_contract":{}}')
        (self.raw / "task.md").write_bytes(b"Compare greenhouse observations without imputation.")

    def invoke(self, step, expected=0):
        proc = run_engine(ENGINE, step, self.raw, self.work, self.out)
        result = self.out / "result.json"
        self.assertEqual(proc.returncode, expected,
                         (step, proc.stderr, result.read_bytes() if result.is_file() else b""))
        self.assertEqual(unpack(result)["status"],
                         "completed" if step == "verify" and not expected else "partial")

    def specify(self, **changes):
        file = self.work / "viz_spec.json"
        lock = unpack(file)
        plot = lock["plots"][0]
        plot.update(changes)
        file.write_bytes(json.dumps(lock, ensure_ascii=False).encode("utf-8"))
        return plot

    def test_sqlite_quoted_table_and_uri_characters(self):
        db = self.raw / "wheat #2.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute('CREATE TABLE "试验""plot" (cultivar_code TEXT, SPAD REAL)')
            conn.executemany('INSERT INTO "试验""plot" VALUES (?, ?)',
                             [(line[0], float(line[2:])) for line in TILLERING.splitlines()[1:]])
            conn.commit()
        mode = db.stat().st_mode
        db.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        self.addCleanup(db.chmod, mode)
        before = {f.name: f.read_bytes() for f in self.raw.iterdir()}
        self.invoke("init")
        chart = self.specify(mode="strip", horizontal="cultivar_code", vertical="SPAD",
                             split=None, whiskers="none", N=6)
        self.assertEqual(chart["feed"], {"file": db.name, "relation": '试验"plot'})
        self.invoke("build")
        self.invoke("verify")
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.raw.iterdir()})

    def test_cultivar_integers_are_not_time_points(self):
        (self.raw / "plots.csv").write_bytes(TILLERING.encode())
        self.invoke("init")
        self.specify(mode="trend", horizontal="cultivar_code", vertical="SPAD",
                     split=None, whiskers="none", N=6)
        self.invoke("build", 2)
        self.assertFalse(list(self.out.rglob("*.png")))

    def test_scatter_counts_complete_triplets_and_keeps_real_zero(self):
        (self.raw / "water.tsv").write_bytes(
            b"soil_moisture\tcanopy_delta\tregime\n"
            b"0.12\t-0.3\tdry\n0.16\t0\tdry\n0.18\t0.3\tdry\n"
            b"0.33\t1.7\twet\n0.35\t2.1\twet\n0.38\t2.3\twet\n"
            b"\t0.2\tdry\n0.15\t\tdry\n0.19\t0.4\t\n")
        self.invoke("init")
        self.specify(mode="scatter", horizontal="soil_moisture", vertical="canopy_delta",
                     split="regime", whiskers="none", N=7, xlabel="Soil moisture (fraction)",
                     ylabel="Canopy temperature change (K)")
        self.invoke("build", 2)
        chart = self.specify(N=6)
        self.invoke("build")
        self.invoke("verify")
        audit = unpack(self.out / (chart["stem"] + ".points.json"))
        self.assertEqual(audit["N"], 6)
        self.assertEqual(len(audit["excluded"]), 3)

    def test_matching_new_source_and_new_figures_fail_original_lock(self):
        source = self.raw / "plots.csv"
        source.write_bytes(TILLERING.encode())
        self.invoke("init")
        self.invoke("build")
        original = self.work
        self.work = original.with_name("second-plan")
        source.write_bytes(TILLERING.replace("42.25", "52.25").encode())
        self.invoke("init")
        self.invoke("build")
        self.invoke("verify")
        self.work = original
        self.invoke("verify", 1)
