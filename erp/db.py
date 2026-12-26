"""Database connection, the demo date, and the working copy of the data."""
import pathlib
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, timedelta

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "breakwater.db"      # the original simulated history, never changed by the app
WORKING = ROOT / "working.db"        # the copy the app reads and writes
TODAY = date(2026, 12, 25)           # the demo company's "today": the last day of its history


def today():
    return TODAY.isoformat()


def days_from_today(n):
    return (TODAY + timedelta(days=n)).isoformat()


class MissingData(Exception):
    """The original history is not there, so nothing may be copied from it."""


def existing(path, mode):
    """Open a database that must already exist. mode: 'ro' to read only, 'rw' to read and write."""
    return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=10)


def version(path, mode):
    """The table design number, or None if the main tables are not there."""
    con = existing(path, mode)
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'items'").fetchone():
            return None
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


def build_history():
    """Create the original history if it is not there yet. It is too big to keep on GitHub, and is always built the same."""
    if SOURCE.exists() and SOURCE.stat().st_size:
        return
    print("First run: simulating five years of company history. This takes a few seconds.", flush=True)
    made = subprocess.run([sys.executable, ROOT / "generate_data.py"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if made.returncode:
        raise MissingData("Could not create breakwater.db. Check that this folder can be written to.\n" + made.stderr.strip()[-300:])


def check_source():
    if not SOURCE.exists() or not SOURCE.stat().st_size:
        raise MissingData("breakwater.db is missing or empty. Run: python3 generate_data.py")
    try:
        found = version(SOURCE, "ro")
    except sqlite3.DatabaseError:
        found = None
    if found is None:
        raise MissingData("breakwater.db is damaged. Your saved work in working.db was not touched. Run: python3 generate_data.py")
    return found


def reset():
    """Copy the original history over the working copy. SQLite's own backup is safe while pages are being read."""
    check_source()
    source, working = existing(SOURCE, "ro"), sqlite3.connect(WORKING, timeout=10, isolation_level=None)
    try:
        working.execute("BEGIN IMMEDIATE")      # if another program is using the file, stop after 10 seconds instead of waiting forever
        working.execute("ROLLBACK")
        source.backup(working)
    finally:
        source.close()
        working.close()


def ready():
    """Is there a working copy with the same table design as the original?"""
    wanted = check_source()
    if not WORKING.exists() or not WORKING.stat().st_size:
        return False
    return version(WORKING, "rw") == wanted     # read and write, so SQLite can undo a reset that was cut short


def connect(path=None):
    path = pathlib.Path(path or WORKING)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def transaction(con):
    """All of a business action is saved, or none of it."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")
