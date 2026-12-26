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


import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

path = Path(__file__).resolve().parents[1] / "engine" / "analysis_inputs.py"
spec = importlib.util.spec_from_file_location("analysis_inputs", path)
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)


class TrialInputs(unittest.TestCase):
    def test_readonly_plot_selection_and_wal_guard(self):
        with crop_workspace() as tmp:
            db = Path(tmp) / "plots.sqlite"
            with closing(sqlite3.connect(db)) as con:
                con.executescript("CREATE TABLE plots(id TEXT, yield_g REAL);"
                                  "INSERT INTO plots VALUES('001', 20), ('002', NULL);")
            before = db.read_bytes()
            header, rows = inputs.select_rows(
                db, "WITH crop AS (SELECT * FROM plots) SELECT id, round(yield_g) AS mass FROM crop ORDER BY id")
            self.assertEqual((header, rows), (["id", "mass"], [(1, ["001", "20.0"]), (2, ["002", ""])]))
            for sql in ("DELETE FROM plots", "WITH a AS (SELECT 1) DELETE FROM plots",
                        "SELECT * FROM sqlite_master", "SELECT random() FROM plots",
                        "SELECT 1; DROP TABLE plots", "SELECT id, id FROM plots"):
                with self.subTest(sql=sql), self.assertRaises(ValueError):
                    inputs.select_rows(db, sql)
            self.assertEqual(db.read_bytes(), before)
            db.with_name(db.name + "-wal").write_bytes(b"pending")
            with self.assertRaisesRegex(ValueError, "WAL"):
                inputs.select_rows(db, "SELECT * FROM plots")

    def test_derived_dry_mass_no_imputation(self):
        header, rows = inputs.derive(["mass g", "area"], [
            (7, ["0", "2"]), (8, ["9", "1"]), (9, ["1", "0"]),
            (10, ["−999", "1"]), (11, ["NA", "3"]), (12, ["inf", "1"])],
            {"yield_g": "col('mass g') / area", "root": "sqrt(yield_g)"})
        self.assertEqual(header[-2:], ["yield_g", "root"])
        self.assertEqual([(n, row[-1]) for n, row in rows],
                         [(7, "0.0"), (8, "3.0"), (9, ""), (10, ""), (11, ""), (12, "")])
        for expr in ("mass.real", "mass[0]", "sum([mass])", "missing + 2", "open('x')", "lambda: mass"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                inputs.derive(["mass"], [(1, ["2"])], {"new": expr})
