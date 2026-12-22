"""Gameshelf: upgrade steps that run once when you update from an older version.

Each step fixes up the library for something that changed in that version. Steps run oldest first, each one
on its own: if one fails it's logged and the rest still run, so an update can never stop Gameshelf starting.
Anything you set by hand (a "locked" field) is always left alone.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from gs_db import set_extra
from gs_launch import vtuple
from gs_playtime import PlaytimeWatcher
from gs_sources import import_lutris
from gs_steam import STEAM_STORE_CACHE
from gs_util import ART_DIR, CACHE_DIR, is_port, log, report

if TYPE_CHECKING:
    from gs_db import DB


def _json(s, default):
    try:
        v = json.loads(s or "")
        return v if isinstance(v, type(default)) else default
    except (TypeError, ValueError):
        return default


def _locked(g: dict) -> set:
    return set(_json(g.get("locked"), []))


def _extra(g: dict) -> dict:
    return _json(g.get("extra"), {})


def _auto_art(v) -> bool:
    """Art Gameshelf downloaded itself (as opposed to Steam's own or a file you picked)."""
    return bool(v) and "/gameshelf/img/" in str(v)


def redo_automatic_matches(db: DB):
    """1.2.2 fixed bad Steam / box-art matches: redo automatic matches."""
    for g in db.all("source IN ('folder','manual','rom')"):
        locked, ex = _locked(g), _extra(g)
        for k in ("lr_match", "lr_match_done", "art_source"):
            ex.pop(k, None)
        ex["force_refresh"] = "cover" not in locked
        upd = {"meta": "pending", "extra": json.dumps(ex)}
        if "steam_appid" not in locked:
            upd["steam_appid"] = None
        for k in ("cover", "hero", "logo"):
            if k not in locked and _auto_art(g.get(k)):
                upd[k] = None      # fetched again with the new rules
        for k in ("description", "developer", "publisher", "release", "genres"):
            if k not in locked:
                upd[k] = None
        db.update(g["id"], **upd)


def identify_roms_by_contents(db: DB):
    """1.4.0 can identify ROMs from their contents: look at every ROM once."""
    with db.lock:
        db.c.execute("UPDATE games SET meta='pending' WHERE source='rom'")
        db.c.commit()


def identify_folders_by_files(db: DB):
    """1.5.0 reads games' own files to identify them."""
    for g in db.all("source IN ('folder','manual')"):
        locked, ex = _locked(g), _extra(g)
        ex.pop("folder_id_done", None)
        ex["force_refresh"] = "cover" not in locked
        upd = {"meta": "pending", "extra": json.dumps(ex)}
        if "steam_appid" not in locked:
            upd["steam_appid"] = None
        db.update(g["id"], **upd)


def drop_stale_banners(db: DB):
    """1.5.1: some folder games showed an old match's Steam banner as their cover."""
    for g in db.all("source IN ('folder','manual')"):
        if "cover" in _locked(g):
            continue
        ex = _extra(g)
        stale_hdr = ex.pop("header", None)
        upd = {"extra": json.dumps(ex)}
        if stale_hdr and str(g.get("cover") or "").endswith(("_header.jpg", "_header.png")):
            upd.update(cover=None, meta="pending")
        db.update(g["id"], **upd)


def rematch_sequels(db: DB):
    """1.5.2: sequels were sometimes matched to the original game's box art."""
    for g in db.all("source IN ('folder','manual','rom')"):
        ex = _extra(g)
        if not ex.get("lr_match") or "cover" in _locked(g):
            continue
        for k in ("lr_match", "lr_match_done"):
            ex.pop(k, None)
        ex["force_refresh"] = True
        upd = {"extra": json.dumps(ex), "meta": "pending"}
        if _auto_art(g.get("cover")):
            upd["cover"] = None
        db.update(g["id"], **upd)


def find_recomp_originals(db: DB):
    """1.6.0 finds the console game each recomp / PC port plays (for its art)."""
    for g in db.all("source IN ('folder','manual')"):
        if not is_port(g):
            continue
        locked, ex = _locked(g), _extra(g)
        for k in ("folder_id_done", "lr_match", "lr_match_done", "original"):
            ex.pop(k, None)
        ex["force_refresh"] = "cover" not in locked
        upd = {"extra": json.dumps(ex), "meta": "pending"}
        if "cover" not in locked and _auto_art(g.get("cover")):
            upd["cover"] = None
        db.update(g["id"], **upd)


def rename_recomps(db: DB):
    """1.7.0 / 1.8.1 / 1.9.1: name recomps after the game they play (earlier versions skipped or undid some)."""
    for g in db.all("source IN ('folder','manual')"):
        if is_port(g) and "title" not in _locked(g):
            set_extra(db, g["id"], folder_id_done=False)
            db.update(g["id"], meta="pending")


def reset_shared_folder_playtime(db: DB):
    """1.8.2: games whose 'folder' was a whole library folder (Lutris Jak II = PS2 Games) were credited with
    other games' play time. Reset them to what their launcher says."""
    shared = PlaytimeWatcher.shared_dirs(db.all("installed=1"))
    truth = {g["id"]: g for g in import_lutris(set())}
    for g in db.all("installed=1 AND source='lutris'"):
        if (g.get("path") or "").lower().rstrip("/") + "/" in shared and g["id"] in truth:
            t = truth[g["id"]]
            with db.lock:
                db.c.execute("UPDATE games SET playtime=?, last_played=?, path=COALESCE(?, path) WHERE id=?",
                             (t.get("playtime", 0), t.get("last_played", 0), t.get("path"), g["id"]))
                db.c.execute("DELETE FROM play_log WHERE game_id=?", (g["id"],))
                db.c.execute("DELETE FROM play_log_profile WHERE game_id=?", (g["id"],))
                db.c.commit()
            log("reset play time for", g["title"], "to", t.get("playtime", 0), "min")


def move_art_out_of_cache(db: DB):
    """1.12.6: covers and Steam info moved from ~/.cache (which cleanup tools empty) to ~/.local/share/gameshelf."""
    old_img, new_img = CACHE_DIR / "img", ART_DIR
    if old_img.is_dir():
        new_img.mkdir(parents=True, exist_ok=True)
        for f in old_img.iterdir():
            if f.is_file() and not (new_img / f.name).exists():
                shutil.move(str(f), new_img / f.name)
        shutil.rmtree(old_img, ignore_errors=True)
    old_store = CACHE_DIR / "steam_store.json"
    if old_store.exists() and not STEAM_STORE_CACHE.exists():
        shutil.move(str(old_store), STEAM_STORE_CACHE)
    a, b = str(old_img) + "/", str(new_img) + "/"
    with db.lock:
        for col in ("cover", "hero", "logo", "extra"):
            db.c.execute(f"UPDATE games SET {col}=replace({col}, ?, ?) WHERE instr({col}, ?) > 0", (a, b, a))  # noqa: S608
        db.c.commit()


def reidentify_coverless_folders(db: DB):
    """1.13.1: Gameshelf knows more recomps/ports now: look again at folder games that never got a cover."""
    for g in db.all("source IN ('folder','manual') AND (cover IS NULL OR cover='')"):
        set_extra(db, g["id"], folder_id_done=False, force_refresh=True)
        db.update(g["id"], meta="pending")


def drop_misread_disc_ids(db: DB) -> tuple[int, bool]:
    """1.24.0: a PS2 disc ID learned from PCSX2's log could belong to the game played before it (the log didn't say
    which disc). Drop learned IDs that another game's own disc image also has - they're learned again, correctly,
    the next time the game is played. Returns (how many were dropped, whether every disc file could be looked at)."""
    from gs_emu import read_disc_id  # noqa: PLC0415
    games = []
    for g in db.all("source IN ('rom','manual')"):
        try:
            L = json.loads(g.get("launch") or "{}")
            ex = json.loads(g.get("extra") or "{}")
        except ValueError:
            continue
        if L.get("type") == "rom" and L.get("platform") == "ps2" and (ex.get("disc") or {}).get("serial"):
            games.append((g, L, ex))
    readable = {}
    for g, L, _ex in games:
        try:
            did = read_disc_id("ps2", L.get("file") or "")
        except Exception:  # noqa: BLE001
            did = None
        readable[g["id"]] = (did or {}).get("serial")
    dropped = 0
    for g, _L, ex in games:
        ser = ex["disc"]["serial"]
        if readable[g["id"]]:
            continue                       # read from its own image: right by definition
        if any(other["id"] != g["id"] and readable[other["id"]] == ser for other, _l, _e in games):
            ex.pop("disc", None)
            db.update(g["id"], extra=json.dumps(ex))
            dropped += 1
            log(f"disc ID of {g['title']} was another game's ({ser}) - it'll be read again next time you play it")
    complete = all(Path(L.get("file") or "").exists() for _g, L, _e in games)
    return dropped, complete


# (version, step) — oldest first. A step runs when you update from a version older than its own.
STEPS = [
    ((1, 2, 2), redo_automatic_matches),
    ((1, 4, 0), identify_roms_by_contents),
    ((1, 5, 0), identify_folders_by_files),
    ((1, 5, 1), drop_stale_banners),
    ((1, 5, 2), rematch_sequels),
    ((1, 6, 0), find_recomp_originals),
    ((1, 7, 0), rename_recomps),
    ((1, 8, 1), rename_recomps),
    ((1, 8, 2), reset_shared_folder_playtime),
    ((1, 9, 1), rename_recomps),
    ((1, 12, 6), move_art_out_of_cache),
    ((1, 13, 1), reidentify_coverless_folders),
]
# drop_misread_disc_ids reads disc images, so it runs once after the first scan instead (drives are mounted by then)


def migrate(db: DB, from_version: str | None, to_version: str) -> list[str]:
    """Bring the library up to date after an update. Returns the names of the steps that ran."""
    if from_version == to_version:
        return []
    # a new version may find art the old one couldn't
    with db.lock:
        db.c.execute("UPDATE games SET meta='pending' WHERE meta IN ('notfound','error')")
        db.c.commit()
    old = vtuple(from_version or "0")
    ran, done = [], set()
    for ver, step in STEPS:
        if old >= ver or step in done:      # rename_recomps is listed for 3 versions but only needs to run once
            continue
        try:
            step(db)
            ran.append(step.__name__)
        except Exception as e:  # noqa: BLE001  one broken step mustn't stop the others (or Gameshelf starting)
            report(f"upgrade step {step.__name__} ({'.'.join(map(str, ver))}) failed:", e)
        done.add(step)
    if ran:
        log(f"upgraded library from {from_version or 'new install'} to {to_version}:", ", ".join(ran))
    return ran
