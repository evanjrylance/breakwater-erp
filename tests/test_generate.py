"""The data generator, run on a short history inside a throwaway copy of the project."""
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parent.parent


class Generator(unittest.TestCase):
    def test_a_different_history_is_written_only_to_its_folder(self):
        """python3 generate_data.py SEED FOLDER must never touch the project's own breakwater.db."""
        with tempfile.TemporaryDirectory() as folder:
            home, out = pathlib.Path(folder, "project"), pathlib.Path(folder, "elsewhere")
            home.mkdir(); out.mkdir()
            shutil.copytree(ROOT / "data", home / "data"); shutil.copy(ROOT / "schema.sql", home)
            code, changed = re.subn(r"(?m)^START, END = date\([\d, ]+\)", "START, END = date(2026, 9, 1)", (ROOT / "generate_data.py").read_text(encoding="utf-8"))
            self.assertEqual(changed, 1)                                    # four months instead of five years, to be quick
            (home / "generate_data.py").write_text(code, encoding="utf-8")
            (home / "breakwater.db").write_bytes(b"the original history")
            files = lambda: {str(p.relative_to(home)): hash(p.read_bytes()) for p in home.rglob("*") if p.is_file()}
            before = files()

            def orders(seed):
                subprocess.run([sys.executable, home / "generate_data.py", str(seed), out], cwd=home, check=True, capture_output=True, timeout=50)
                self.assertEqual(files(), before)
                with closing(sqlite3.connect(out / "breakwater.db")) as con:
                    return con.execute("SELECT * FROM sales_order_lines ORDER BY so_id, line_no").fetchall()
            first = orders(7)
            self.assertEqual({p.name for p in out.iterdir()}, {"breakwater.db", "csv_export"})
            self.assertGreater(len(first), 100)
            self.assertEqual(len((out / "csv_export" / "sales_order_lines.csv").read_text(encoding="utf-8").splitlines()), len(first) + 1)
            self.assertNotEqual(first, orders(8))                           # another seed, another history


if __name__ == "__main__":
    unittest.main()
