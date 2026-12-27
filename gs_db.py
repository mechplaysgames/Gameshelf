"""Gameshelf: The SQLite library database."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import date as _date

from gs_util import (ACTIVE_PROFILE, DB_FILE)


# =========================================================================== #
# Database
# =========================================================================== #
FIELDS = ["id", "source", "store", "title", "platform", "installed", "launch", "cover", "hero", "logo",
          "description", "developer", "publisher", "release", "genres", "favorite", "hidden", "playtime",
          "last_played", "added_at", "meta", "locked", "path", "steam_appid", "extra", "status", "collections"]


class DB:
    quiet = 0      # changes the UI doesn't need to redraw for (see set_extra)

    def rev(self) -> int:
        """Goes up whenever something the library grid shows changes."""
        return self.c.total_changes - self.quiet

    def __init__(self, path=DB_FILE):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.c = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("PRAGMA journal_size_limit=1048576")   # the write-ahead log is trimmed back to 1 MB after use
        self.c.execute("""CREATE TABLE IF NOT EXISTS games(
            id TEXT PRIMARY KEY, source TEXT, store TEXT, title TEXT, platform TEXT, installed INTEGER,
            launch TEXT, cover TEXT, hero TEXT, logo TEXT, description TEXT, developer TEXT, publisher TEXT,
            release TEXT, genres TEXT, favorite INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0,
            playtime INTEGER DEFAULT 0, last_played INTEGER DEFAULT 0, added_at INTEGER, meta TEXT DEFAULT 'pending',
            locked TEXT DEFAULT '[]', path TEXT, steam_appid TEXT, extra TEXT DEFAULT '{}')""")
        cols = {r[1] for r in self.c.execute("PRAGMA table_info(games)")}
        for col, typ in (("status", "TEXT DEFAULT ''"), ("collections", "TEXT DEFAULT '[]'")):
            if col not in cols:
                self.c.execute(f"ALTER TABLE games ADD COLUMN {col} {typ}")
        self.c.execute("CREATE TABLE IF NOT EXISTS play_log(day TEXT, game_id TEXT, minutes INTEGER, PRIMARY KEY(day, game_id))")
        # the part of play_log that belongs to a profile other than the main one
        self.c.execute("CREATE TABLE IF NOT EXISTS play_log_profile(profile TEXT, day TEXT, game_id TEXT, minutes INTEGER, "
                       "PRIMARY KEY(profile, day, game_id))")
        # when you played (start/end times): screenshots taken meanwhile belong to that game
        self.c.execute("CREATE TABLE IF NOT EXISTS sessions(game_id TEXT, start INTEGER, end INTEGER)")
        self.c.execute("CREATE INDEX IF NOT EXISTS sessions_game ON sessions(game_id, end)")
        self.c.execute("""CREATE TABLE IF NOT EXISTS profile_data(profile TEXT, game_id TEXT, favorite INTEGER DEFAULT 0, status TEXT DEFAULT '',
            rating INTEGER DEFAULT 0, notes TEXT DEFAULT '', collections TEXT DEFAULT '[]', playtime INTEGER DEFAULT 0,
            last_played INTEGER DEFAULT 0, PRIMARY KEY(profile, game_id))""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS wishlist(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, steam_appid TEXT,
            cs_id TEXT, thumb TEXT, target REAL, price REAL, retail REAL, lowest REAL, store TEXT, deal TEXT,
            notified REAL, checked INTEGER, added INTEGER)""")
        self.c.commit()

    # ---- wishlist
    def wish_all(self):
        with self.lock:
            return [dict(r) for r in self.c.execute("SELECT * FROM wishlist ORDER BY added DESC")]

    def wish_add(self, w: dict):
        with self.lock:
            self.c.execute("INSERT INTO wishlist(title, steam_appid, cs_id, thumb, target, added) VALUES(?,?,?,?,?,?)",
                           (w.get("title"), w.get("steam_appid") or None, w.get("cs_id") or None, w.get("thumb"),
                            w.get("target"), int(time.time())))
            self.c.commit()

    def wish_update(self, wid, **kw):
        kw = {k: v for k, v in kw.items() if k in ("title", "target", "price", "retail", "lowest", "store", "deal", "notified", "checked")}
        if kw:
            with self.lock:
                self.c.execute(f"UPDATE wishlist SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), wid))
                self.c.commit()

    def wish_del(self, wid):
        with self.lock:
            self.c.execute("DELETE FROM wishlist WHERE id=?", (wid,))
            self.c.commit()

    def all(self, where="1", args=()):
        with self.lock:
            return [dict(r) for r in self.c.execute(f"SELECT * FROM games WHERE {where}", args)]

    def get(self, gid):
        with self.lock:
            r = self.c.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
            return dict(r) if r else None

    def update(self, gid, count_play: bool = True, **kw):
        """count_play=False: the play time was carried over or restored, not played just now, so today doesn't get it."""
        if not kw:
            return
        with self.lock:
            delta = 0
            if "playtime" in kw and count_play:     # log new play time by day for the stats page
                r = self.c.execute("SELECT playtime FROM games WHERE id=?", (gid,)).fetchone()
                delta = int(kw["playtime"] or 0) - int((r[0] if r else 0) or 0)
                if r and 0 < delta <= 16 * 60:
                    self.c.execute("INSERT INTO play_log(day, game_id, minutes) VALUES(?,?,?) ON CONFLICT(day, game_id) "
                                   "DO UPDATE SET minutes=minutes+excluded.minutes", (_date.today().isoformat(), gid, delta))
                    if ACTIVE_PROFILE[0] != "main":
                        self.c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (ACTIVE_PROFILE[0], gid))
                        self.c.execute("UPDATE profile_data SET playtime=playtime+?, last_played=? WHERE profile=? AND game_id=?",
                                       (delta, int(time.time()), ACTIVE_PROFILE[0], gid))
                        self.c.execute("INSERT INTO play_log_profile(profile, day, game_id, minutes) VALUES(?,?,?,?) "
                                       "ON CONFLICT(profile, day, game_id) DO UPDATE SET minutes=minutes+excluded.minutes",
                                       (ACTIVE_PROFILE[0], _date.today().isoformat(), gid, delta))
            if "last_played" in kw and "playtime" not in kw and ACTIVE_PROFILE[0] != "main" and (kw["last_played"] or 0) > time.time() - 120:
                self.c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (ACTIVE_PROFILE[0], gid))
                self.c.execute("UPDATE profile_data SET last_played=? WHERE profile=? AND game_id=?", (kw["last_played"], ACTIVE_PROFILE[0], gid))
            lp = kw.get("last_played") or 0
            if lp > time.time() - 120:      # being played right now (or just finished): extend or start a session
                start = lp - (delta * 60 if 0 < delta <= 16 * 60 else 0)
                r = self.c.execute("SELECT rowid, end FROM sessions WHERE game_id=? ORDER BY end DESC LIMIT 1", (gid,)).fetchone()
                if r and r[1] >= start - 300:
                    self.c.execute("UPDATE sessions SET end=max(end, ?) WHERE rowid=?", (lp, r[0]))
                else:
                    self.c.execute("INSERT INTO sessions(game_id, start, end) VALUES(?,?,?)", (gid, int(start), int(lp)))
            sets = ", ".join(f"{k}=?" for k in kw)
            self.c.execute(f"UPDATE games SET {sets} WHERE id=?", (*kw.values(), gid))
            self.c.commit()

    def play_rows(self, profile: str | None = None) -> list[tuple[str, str, int]]:
        """(day, game id, minutes) this profile played. The main profile's part is everything the others didn't play."""
        profile = profile or ACTIVE_PROFILE[0]
        with self.lock:
            if profile != "main":
                return [tuple(r) for r in self.c.execute("SELECT day, game_id, minutes FROM play_log_profile WHERE profile=?", (profile,))]
            others = {(r[0], r[1]): r[2] for r in self.c.execute("SELECT day, game_id, SUM(minutes) FROM play_log_profile GROUP BY day, game_id")}
            rows = self.c.execute("SELECT day, game_id, minutes FROM play_log").fetchall()
        return [(d, g, m - others.get((d, g), 0)) for d, g, m in rows if m > others.get((d, g), 0)]

    def insert(self, g: dict):
        with self.lock:
            cols = [f for f in FIELDS if f in g]
            self.c.execute(f"INSERT OR IGNORE INTO games ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           [g[c] for c in cols])
            self.c.commit()

    def delete(self, gid):
        with self.lock:
            self.c.execute("DELETE FROM games WHERE id=?", (gid,))
            self.c.commit()

    def has_user_data(self, g: dict) -> bool:
        """Anything you set on this game yourself, in any profile: a rescan never drops a game that has some."""
        if (g.get("favorite") or g.get("status") or (g.get("playtime") or 0) > 0
                or json.loads(g.get("collections") or "[]") or json.loads(g.get("locked") or "[]")):
            return True
        try:
            ex = json.loads(g.get("extra") or "{}")
        except ValueError:
            ex = {}
        if any(ex.get(k) for k in USER_SET_EXTRA):
            return True
        with self.lock:
            return bool(self.c.execute(
                "SELECT 1 FROM profile_data WHERE game_id=? AND (favorite OR status!='' OR rating OR notes!='' "
                "OR collections NOT IN ('', '[]') OR playtime>0) LIMIT 1", (g["id"],)).fetchone())


# your own settings kept in a game's extra info (launch options, notes, fixes...)
USER_SET_EXTRA = ("rating", "notes", "plan_hours", "fixes", "perf", "proton", "args", "prefix", "kids_ok", "kids_hidden",
                  "ps2_widescreen", "dup_ok", "share_hide", "features_manual", "link_group", "version_split", "record", "recordings", "controller_mode", "removed")


def removed_info(g: dict, ex: dict | None = None) -> dict | None:
    """{"time", "installed"} for a game you removed but kept the stats of, or None. Such a game is also hidden, so it's out
    of every list without each of them having to know about it; only the stats pages still count it. "installed" is whether
    it was on this PC when you removed it."""
    if not g.get("hidden"):
        return None
    if ex is None:
        try:
            ex = json.loads(g.get("extra") or "{}")
        except ValueError:
            return None
    r = ex.get("removed")
    return r if isinstance(r, dict) else None


def set_removed(db: "DB", gid: str, on: bool, hidden: bool = False):
    """Take a game out of the library and keep its stats, or put it back (hidden: as a hidden game, which it was before)."""
    with db.lock:
        g = db.get(gid)
        if not g:
            return
        if on:
            if not removed_info(g):
                set_extra(db, gid, removed={"time": int(time.time()), "installed": int(bool(g.get("installed")))})
            db.update(gid, hidden=1)
        else:
            merge_extra(db, gid, {"removed": 1}, {})
            if not hidden:
                set_extra(db, gid, auto_hidden=False)       # your choice wins over hiding launchers and tools by itself
            db.update(gid, hidden=int(hidden))


def erase_game(db: "DB", gid: str):
    """Forget a game and everything counted for it."""
    with db.lock:
        for t in ("play_log", "play_log_profile", "profile_data", "sessions"):
            db.c.execute(f"DELETE FROM {t} WHERE game_id=?", (gid,))
        db.delete(gid)


def can_erase(g: dict) -> bool:
    """Only a removed game that a rescan wouldn't just add again."""
    return bool(removed_info(g)) and (g.get("source") == "manual" or (not g.get("installed") and g.get("source") not in ("steam", "heroic")))


# info background jobs fill in that the library grid doesn't show (only a game's own page does)
QUIET_KEYS = {"steamf", "hltb", "news", "size", "launches", "disc_check", "save_lookup", "saves_empty"}


def merge_extra(db: "DB", gid: str, before: dict, after: dict):
    """Save what changed between two versions of a game's extra data, and leave the rest as it is now: something slow
    (a download, a look-up) may have started from data that others have added to since."""
    with db.lock:
        r = db.c.execute("SELECT extra FROM games WHERE id=?", (gid,)).fetchone()
        if not r:
            return
        now = json.loads(r[0] or "{}")
        new = dict(now)
        for k in {*before, *after}:
            if k not in after:
                new.pop(k, None)
            elif k not in before or before[k] != after[k]:
                new[k] = after[k]
        if new != now:
            db.c.execute("UPDATE games SET extra=? WHERE id=?", (json.dumps(new), gid))
            db.c.commit()


def set_extra(db: "DB", gid: str, **kv):
    """Change a few keys of a game's extra data without overwriting what other threads wrote meanwhile."""
    with db.lock:
        r = db.c.execute("SELECT extra FROM games WHERE id=?", (gid,)).fetchone()
        if not r:
            return
        ex = json.loads(r[0] or "{}")
        ex.update(kv)
        before = db.c.total_changes
        db.c.execute("UPDATE games SET extra=? WHERE id=?", (json.dumps(ex), gid))
        db.c.commit()
        if kv and set(kv) <= QUIET_KEYS:
            db.quiet += db.c.total_changes - before      # don't make open windows redraw for these
