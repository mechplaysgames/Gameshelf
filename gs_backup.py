"""Gameshelf: backup & restore - everything you've set yourself, in one file you can restore here or on another
PC / Steam Deck. Games are matched by Steam id or by name + system when file paths differ; games that aren't on
this machine yet are remembered and restored when they show up."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

from gs_db import removed_info
from gs_util import ART_DIR, DATA_DIR, VERSION, load_config, log, norm, update_config, write_atomic

if TYPE_CHECKING:
    from gs_db import DB

FORMAT = 1
BACKUP_DIR = DATA_DIR / "backups"
PENDING = DATA_DIR / "restore_pending.json"
# your own settings and choices kept in a game's extra info
PERSONAL_EXTRA = ("rating", "notes", "plan_hours", "fixes", "perf", "proton", "args", "kids_ok", "kids_hidden",
                  "ps2_widescreen", "dup_ok", "share_hide", "auto_hidden", "features_manual", "gh_repo", "link_group", "version_split", "record", "recordings", "controller_mode", "pt_offset", "removed")
# ...and what only means something on this PC: used when its own library has to be recovered, never on another PC
LOCAL_EXTRA = ("prefix", "prefix_shared", "ludusavi_name", "backup", "gh_tag", "vault_items")
LOCKABLE = ("title", "description", "developer", "publisher", "release", "genres", "steam_appid")
ART = ("cover", "hero", "logo")
ROW_TABLES = ("play_log", "play_log_profile", "profile_data")
# settings that belong to this machine (paths, emulators...) and aren't restored onto another one
DEVICE_SETTINGS = {"folders", "emulators", "meta_version", "deck_init", "deck_shortcut", "library_created", "wineprefix",
                   "token", "update_repo", "test_updates", "skip_version", "disc_ids_checked", "prefix_verbs", "prefix_per_game_since",
                   # signing in to a cloud and pairing a phone happen on each PC. (Bringing "cloud" along could also start
                   # uploading over the backups of your other PC before you've said what to do with them.)
                   "cloud", "phone", "active_profile"}


def _game_key(g: dict) -> list[str]:
    """Ways to recognise the same game on another machine, best first."""
    keys = [f"id:{g['id']}"]
    if removed_info(g):         # a removed copy only ever is itself: another copy you still have is a game of its own
        return keys
    if g.get("steam_appid"):
        keys.append(f"steam:{g['steam_appid']}")
    keys.append(f"name:{g.get('source')}:{(g.get('platform') or '').lower()}:{norm(g.get('title') or '')}")
    return keys


def _personal(g: dict) -> dict | None:
    """What you've set on a game, or None if nothing."""
    try:
        ex = json.loads(g.get("extra") or "{}")
        locked = json.loads(g.get("locked") or "[]") or []
        cols = json.loads(g.get("collections") or "[]") or []
    except ValueError:
        return None
    mine = {k: ex[k] for k in PERSONAL_EXTRA if k in ex}
    here = {k: ex[k] for k in LOCAL_EXTRA if ex.get(k) is not None}
    out = {"favorite": g.get("favorite") or 0, "hidden": g.get("hidden") or 0, "status": g.get("status") or "",
           "collections": cols, "playtime": g.get("playtime") or 0, "last_played": g.get("last_played") or 0,
           "locked": {k: g.get(k) for k in locked if k in LOCKABLE}, "extra": mine, "here": here}
    art = [k for k in ART if k in locked and g.get(k)]
    if not (out["favorite"] or out["hidden"] or out["status"] or cols or out["playtime"] or out["locked"] or mine or here or art):
        return None
    out["art"] = art
    return out


def make_backup(db: "DB") -> bytes:
    """A .gsbackup file (zip): backup.json plus the covers you picked."""
    buf = io.BytesIO()
    games = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for g in db.all():
            p = _personal(g)
            if not p:
                continue
            files = {}
            for k in p.pop("art"):
                f = Path(str(g[k]))
                if f.is_file() and f.stat().st_size < 30_000_000:
                    name = f"art/{hashlib.sha1((g['id'] + k).encode()).hexdigest()[:16]}{f.suffix.lower()}"
                    z.write(f, name)
                    files[k] = name
            games.append({"id": g["id"], "title": g["title"], "source": g["source"], "store": g.get("store"), "platform": g.get("platform"),
                          "steam_appid": g.get("steam_appid"), "keys": _game_key(g), "art": files, **p})
        with db.lock:
            play_log = [dict(r) for r in db.c.execute("SELECT * FROM play_log")]
            play_prof = [dict(r) for r in db.c.execute("SELECT * FROM play_log_profile")]
            prof = [dict(r) for r in db.c.execute("SELECT * FROM profile_data")]
        cfg = {k: v for k, v in load_config().items() if k not in DEVICE_SETTINGS}
        data = {"format": FORMAT, "version": VERSION, "created": int(time.time()), "device": socket.gethostname(),
                "settings": cfg, "games": games, "play_log": play_log, "play_log_profile": play_prof, "profile_data": prof, "wishlist": db.wish_all()}
        z.writestr("backup.json", json.dumps(data, indent=1))
    return buf.getvalue()


def _index(db: "DB") -> dict[str, str]:
    idx = {}
    for g in db.all():
        for k in _game_key(g):
            idx.setdefault(k, g["id"])
    return idx


def _apply_game(db: "DB", gid: str, b: dict, z: zipfile.ZipFile | None):
    from gs_db import merge_extra, set_extra  # noqa: PLC0415
    g = db.get(gid)
    if not g:
        return
    try:
        locked = set(json.loads(g.get("locked") or "[]") or [])
    except ValueError:
        locked = set()
    upd = {"favorite": int(bool(b.get("favorite") or g.get("favorite"))), "hidden": int(bool(b.get("hidden"))),
           "playtime": max(g.get("playtime") or 0, b.get("playtime") or 0),
           "last_played": max(g.get("last_played") or 0, b.get("last_played") or 0)}
    if "pt_offset" in (b.get("extra") or {}):       # you corrected it before the backup: that number is the right one
        upd["playtime"] = b.get("playtime") or 0
    elif "pt_offset" in json.loads(g.get("extra") or "{}"):
        upd["playtime"] = g.get("playtime") or 0
    if b.get("status"):
        upd["status"] = b["status"]
    if b.get("collections"):
        try:
            mine = json.loads(g.get("collections") or "[]") or []
        except ValueError:
            mine = []
        upd["collections"] = json.dumps(list(dict.fromkeys([*mine, *b["collections"]])))
    for k, v in (b.get("locked") or {}).items():
        if k in LOCKABLE and v not in (None, ""):
            upd[k] = v
            locked.add(k)
    for k, name in (b.get("art") or {}).items():
        if z is not None and k in ART and name in z.namelist():
            ART_DIR.mkdir(parents=True, exist_ok=True)
            dest = ART_DIR / ("restored_" + Path(name).name)
            dest.write_bytes(z.read(name))
            upd[k] = str(dest)
            locked.add(k)
    upd["locked"] = json.dumps(sorted(locked))
    db.update(gid, count_play=False, **upd)
    if not (b.get("extra") or {}).get("removed"):
        merge_extra(db, gid, {"removed": 1}, {})          # it was still in your library then
    if b.get("extra"):
        set_extra(db, gid, **{k: v for k, v in b["extra"].items() if k in PERSONAL_EXTRA})
    if b.get("same_pc"):
        from gs_tuning import keep_used_prefix  # noqa: PLC0415
        set_extra(db, gid, **{k: v for k, v in (b.get("here") or {}).items() if k in LOCAL_EXTRA})
        keep_used_prefix(db, gid)


def _apply_rows(db: "DB", b: dict, ids: dict[str, str]):
    """Play history and other profiles' data from a backup, for these games ({id in the backup: id here})."""
    with db.lock:
        for r in b.get("play_log") or []:
            gid = ids.get(r.get("game_id"))
            if gid:
                db.c.execute("INSERT INTO play_log(day, game_id, minutes) VALUES(?,?,?) ON CONFLICT(day, game_id) "
                             "DO UPDATE SET minutes=max(minutes, excluded.minutes)", (r["day"], gid, r.get("minutes") or 0))
        for r in b.get("play_log_profile") or []:
            gid = ids.get(r.get("game_id"))
            if gid:
                db.c.execute("INSERT INTO play_log_profile(profile, day, game_id, minutes) VALUES(?,?,?,?) ON CONFLICT(profile, day, game_id) "
                             "DO UPDATE SET minutes=max(minutes, excluded.minutes)", (r["profile"], r["day"], gid, r.get("minutes") or 0))
        for r in b.get("profile_data") or []:
            gid = ids.get(r.get("game_id"))
            if gid:
                db.c.execute("""INSERT INTO profile_data(profile, game_id, favorite, status, rating, notes, collections, playtime, last_played)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(profile, game_id) DO UPDATE SET favorite=excluded.favorite,
                    status=excluded.status, rating=excluded.rating, notes=excluded.notes, collections=excluded.collections,
                    playtime=max(playtime, excluded.playtime), last_played=max(last_played, excluded.last_played)""",
                             (r["profile"], gid, r.get("favorite") or 0, r.get("status") or "", r.get("rating") or 0,
                              r.get("notes") or "", r.get("collections") or "[]", r.get("playtime") or 0, r.get("last_played") or 0))
        db.c.commit()


def restore_backup(db: "DB", data: bytes, same_pc: bool = False) -> dict:
    """Restore a .gsbackup file. Returns what was done. same_pc: this PC's own backup, because its library got damaged.
    Then what only means something on this PC comes back too, and the settings (another file) stay as they are."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        b = json.loads(z.read("backup.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise ValueError("That isn't a Gameshelf backup file") from None
    if not isinstance(b, dict) or b.get("format") != FORMAT:
        raise ValueError("That backup is from a newer Gameshelf - update Gameshelf first")
    idx = _index(db)
    ids, matched, pending = {}, 0, []
    for g in b.get("games") or []:
        g = {**g, "same_pc": same_pc}
        gid = next((idx[k] for k in g.get("keys") or [] if k in idx), None)
        if not gid and g.get("hidden") and (g.get("extra") or {}).get("removed") and g.get("id"):
            # you removed it and kept its stats: it isn't coming to this PC, so there's nothing to wait for
            gid = g["id"]
            db.insert({"id": gid, "source": g.get("source"), "store": g.get("store") or "", "title": g.get("title") or "", "platform": g.get("platform"),
                       "installed": 0, "launch": "{}", "steam_appid": g.get("steam_appid"), "added_at": int(time.time())})
        if gid:
            _apply_game(db, gid, g, z)
            ids[g["id"]] = gid
            matched += 1
        else:
            # keep the picked art with the pending entry so it can be applied later
            arts = {}
            for k, name in (g.get("art") or {}).items():
                if name in z.namelist():
                    ART_DIR.mkdir(parents=True, exist_ok=True)
                    dest = ART_DIR / ("restored_" + Path(name).name)
                    dest.write_bytes(z.read(name))
                    arts[k] = str(dest)
            g["art_files"] = arts
            # its play history and what other profiles set on it wait with it
            g["rows"] = {t: [r for r in b.get(t) or [] if r.get("game_id") == g["id"]] for t in ROW_TABLES}
            pending.append(g)
    # games that only another profile set something on
    known = {g["id"] for g in b.get("games") or []}
    for old in dict.fromkeys(r.get("game_id") for t in ROW_TABLES for r in b.get(t) or []):
        if old and old not in known:
            if f"id:{old}" in idx:
                ids[old] = old
            else:
                pending.append({"id": old, "keys": [f"id:{old}"], "rows_only": True,
                                "rows": {t: [r for r in b.get(t) or [] if r.get("game_id") == old] for t in ROW_TABLES}})
    _apply_rows(db, b, ids)
    have = {(w.get("steam_appid") or "", norm(w.get("title") or "")) for w in db.wish_all()}
    wish = 0
    for w in b.get("wishlist") or []:
        if (w.get("steam_appid") or "", norm(w.get("title") or "")) not in have:
            db.wish_add(w)
            wish += 1
    settings = {k: v for k, v in (b.get("settings") or {}).items() if k not in DEVICE_SETTINGS}
    if settings and not same_pc:
        update_config(**settings)
    old = _load_pending()
    if pending or any(p.get("id") in ids for p in old):       # what this backup just restored no longer waits from an older one
        old = [p for p in old if p.get("id") not in ids]
        keep = {json.dumps(p.get("keys")): p for p in old + pending}
        write_atomic(PENDING, json.dumps(list(keep.values())))
    log(f"restored backup from {b.get('device')} ({time.strftime('%Y-%m-%d', time.localtime(b.get('created', 0)))}): "
        f"{matched} games, {len(pending)} waiting to be installed, {wish} wishlist items")
    return {"games": matched, "waiting": len(pending), "wishlist": wish, "settings": len(settings),
            "from": b.get("device"), "created": b.get("created")}


def _load_pending() -> list[dict]:
    try:
        return json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return []


def apply_pending(db: "DB") -> int:
    """Restore games from a backup that weren't on this machine then, once they show up (after a scan)."""
    todo = _load_pending()
    if not todo:
        return 0
    idx = _index(db)
    left, done = [], 0
    for g in todo:
        gid = next((idx[k] for k in g.get("keys") or [] if k in idx), None)
        if not gid:
            left.append(g)
            continue
        art = {k: v for k, v in (g.get("art_files") or {}).items() if Path(v).is_file()}
        if not g.get("rows_only"):
            _apply_game(db, gid, {**g, "art": {}}, None)
        _apply_rows(db, g.get("rows") or {}, {g["id"]: gid})
        if art:
            cur = db.get(gid)
            locked = set(json.loads(cur.get("locked") or "[]") or []) | set(art)
            db.update(gid, locked=json.dumps(sorted(locked)), **art)
        done += 1
    if left:
        write_atomic(PENDING, json.dumps(left))
    else:
        PENDING.unlink(missing_ok=True)
    if done:
        log(f"restored {done} game(s) from your backup now that they're here")
    return done


def auto_backup(db: "DB", keep: int = 4) -> Path | None:
    """A weekly backup in ~/.local/share/gameshelf/backups (the newest few are kept)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    olds = sorted(BACKUP_DIR.glob("gameshelf-*.gsbackup"))
    if olds and time.time() - olds[-1].stat().st_mtime < 7 * 86400:
        return None
    f = BACKUP_DIR / time.strftime("gameshelf-%Y-%m-%d.gsbackup")
    write_atomic(f, make_backup(db))
    for o in sorted(BACKUP_DIR.glob("gameshelf-*.gsbackup"))[:-keep]:
        o.unlink(missing_ok=True)
    return f
