"""Gameshelf: getting going again when the library file (library.db) is damaged. The damaged file is kept."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from gs_backup import BACKUP_DIR, restore_backup
from gs_db import DB
from gs_util import DATA_DIR, DB_FILE, log

SIDE_FILES = ("-wal", "-shm")            # SQLite's own files next to the library


def damage(e: BaseException) -> bool:
    """Does this error mean the library file itself is damaged? (Not: in use, no permission, drive full…)"""
    return isinstance(e, sqlite3.DatabaseError) and any(s in str(e).lower() for s in ("malformed", "not a database"))


def check(path: Path) -> str | None:
    """What's wrong with a library file, or None if it's fine or isn't there."""
    if not path.exists():
        return None
    wal = path.with_name(path.name + "-wal")
    if path.stat().st_size == 0 and not (wal.exists() and wal.stat().st_size):
        return "it's empty"
    try:
        c = sqlite3.connect(path, timeout=15)
        try:
            bad = c.execute("PRAGMA quick_check(1)").fetchone()[0]
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        return str(e) if damage(e) else None              # (anything else is for whoever opens it next to report)
    return None if bad == "ok" else str(bad)


def _copy_all(old: Path, new: DB) -> bool:
    """Copy every row of a damaged library into a new one. False if any of them can't be read any more."""
    try:
        c = sqlite3.connect(f"file:{quote(str(old))}?mode=ro", uri=True, timeout=15)
        try:
            tables = [r[0] for r in new.c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            there = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "games" not in there:
                return False
            for t in tables:
                if t not in there:
                    continue
                known = {r[1] for r in new.c.execute(f"PRAGMA table_info({t})")}
                cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})") if r[1] in known]
                new.c.executemany(f"INSERT OR REPLACE INTO {t}({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                                  c.execute(f"SELECT {','.join(cols)} FROM {t} NOT INDEXED"))
            if not new.c.execute("SELECT 1 FROM games LIMIT 1").fetchone():
                return False                                 # nothing in it: the weekly backup knows more
            for r in new.c.execute("SELECT launch, extra, locked, collections FROM games"):
                for v in r:
                    json.loads(v or "{}")                    # (readable, but not what Gameshelf wrote: ValueError)
            new.c.commit()
            return True
        finally:
            c.close()
    except (sqlite3.Error, ValueError, OverflowError) as e:
        log("the damaged library can't be read completely:", e)
        new.c.rollback()
        return False


def _set_aside(path: Path) -> Path:
    """Keep a copy of the damaged library. It stays in place itself, until the new one takes over from it."""
    aside = path.with_name(f"{path.name}.damaged-{time.strftime('%Y-%m-%d_%H%M%S')}")
    for end in ("", *SIDE_FILES):
        f = path.with_name(path.name + end)
        if f.exists():
            shutil.copy2(f, aside.with_name(aside.name + end))
    return aside


def recover(path: Path, why: str) -> str:
    """Put a working library in place of a damaged one: the same one rebuilt if everything in it can still be read,
    else what the newest weekly backup has. Returns what happened, for you to read."""
    log(f"the library is damaged ({why})")
    fresh = path.with_name(path.name + ".new")

    def clean(f):
        for end in ("", *SIDE_FILES):
            f.with_name(f.name + end).unlink(missing_ok=True)
    clean(fresh)
    aside = _set_aside(path)
    new = DB(fresh)
    try:
        if _copy_all(aside, new):
            msg = "Your library file was damaged. Gameshelf repaired it, and could still read everything in it."
        else:
            msg = ("Your library file was damaged and there was no backup of it yet, so Gameshelf started a new one. "
                   "Your games are found again by themselves.")
            for f in sorted(BACKUP_DIR.glob("gameshelf-*.gsbackup"), reverse=True):
                try:
                    created = restore_backup(new, f.read_bytes(), same_pc=True)["created"]
                except Exception as e:  # noqa: BLE001 - that one is damaged as well: try the one before it
                    log(f"couldn't use {f.name}:", repr(e))
                    continue
                day = time.strftime("%Y-%m-%d", time.localtime(created or f.stat().st_mtime))
                msg = (f"Your library file was damaged, so Gameshelf restored its weekly backup from {day}. "
                       "Play time and changes since then are missing.")
                break
    except BaseException:
        new.c.close()
        clean(fresh)
        clean(aside)                         # the damaged one is still in place: no pile of copies if this keeps failing
        raise
    new.c.close()                            # (this also empties its -wal into it)
    for end in SIDE_FILES:
        path.with_name(path.name + end).unlink(missing_ok=True)       # they belong to the damaged one
    os.replace(fresh, path)
    clean(fresh)
    log(msg, f"The damaged file is kept as {aside.name}")
    return msg


def open_library(in_use: Callable[[], bool] = lambda: False, path: Path = DB_FILE) -> tuple[DB, str | None]:
    """The library, and what to tell you if it had to be recovered first. in_use: is another Gameshelf running?
    (Its library isn't swapped underneath it.)"""
    msg = None
    if check(path):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "library.lock", "w") as lock:             # two that start at the same time
            fcntl.flock(lock, fcntl.LOCK_EX)
            why = check(path)
            if why and not in_use():
                msg = recover(path, why)
    return DB(path), msg
