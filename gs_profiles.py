"""Gameshelf: Profiles (kids mode) and per-profile favorites, ratings and playtime."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import TYPE_CHECKING

from gs_util import (ACTIVE_PROFILE, load_config, PROFILE_FIELDS, update_config)

if TYPE_CHECKING:
    from gs_db import DB


# ---------- profiles ----------


def profiles() -> list[dict]:
    ps = load_config().get("profiles") or []
    if not any(p.get("id") == "main" for p in ps):
        ps = [{"id": "main", "name": "Me", "color": "#ff7a45", "kids": False}, *ps]
    return ps


def active_profile() -> dict:
    return next((p for p in profiles() if p["id"] == ACTIVE_PROFILE[0]), profiles()[0])


def profile_rows(db: "DB", pid: str) -> dict[str, dict]:
    with db.lock:
        return {r["game_id"]: dict(r) for r in db.c.execute("SELECT * FROM profile_data WHERE profile=?", (pid,))}


def profile_write(db: "DB", gid: str, **kw):
    pid = ACTIVE_PROFILE[0]
    kw = {k: v for k, v in kw.items() if k in PROFILE_FIELDS}
    if not kw or pid == "main":
        return
    with db.lock:
        db.c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (pid, gid))
        db.c.execute(f"UPDATE profile_data SET {', '.join(k + '=?' for k in kw)} WHERE profile=? AND game_id=?", (*kw.values(), pid, gid))
        db.c.commit()


def overlay_profile(db: "DB", items: list[dict]) -> list[dict]:
    """Show the active profile's own favorites, statuses, ratings, notes and play time; hide mature games for kids."""
    p = active_profile()
    if p["id"] == "main":
        return items
    rows = profile_rows(db, p["id"])
    out = []
    groups: dict[str, int] = {}       # this profile's play time over all versions of a game
    for it in items:
        if it.get("group") and "group_playtime" in it:
            groups[it["group"]] = groups.get(it["group"], 0) + ((rows.get(it["id"]) or {}).get("playtime") or 0)
    for it in items:
        r = rows.get(it["id"]) or {}
        if "group_playtime" in it:
            it = {**it, "group_playtime": groups.get(it.get("group"), r.get("playtime") or 0)}
        it = {**it, "favorite": r.get("favorite") or 0, "status": r.get("status") or "", "rating": r.get("rating") or 0,
              "notes": r.get("notes") or "", "collections": json.loads(r.get("collections") or "[]"),
              "playtime": r.get("playtime") or 0, "last_played": r.get("last_played") or 0, "total_playtime": it.get("playtime")}
        if p.get("kids") and it.get("mature"):
            continue
        out.append(it)
    return out


def switch_profile(pid: str, pin: str | None = None):
    target = next((p for p in profiles() if p["id"] == pid), None)
    if not target:
        raise RuntimeError("No such profile")
    cur = active_profile()
    h = load_config().get("profile_pin")
    if cur.get("kids") and not target.get("kids") and h and hashlib.sha256((pin or "").encode()).hexdigest() != h:
        raise RuntimeError("That PIN isn't right")
    ACTIVE_PROFILE[0] = pid
    update_config(active_profile=pid)
    return {"active": pid}


def save_profiles(items: list[dict], pin: str | None):
    if active_profile().get("kids"):
        raise RuntimeError("Leave the kids profile first")
    clean = []
    for p in items:
        pid = p.get("id") or ("p" + secrets.token_hex(3))
        clean.append({"id": pid, "name": (p.get("name") or "Player")[:24], "color": p.get("color") or "#7aa2ff",
                      "kids": bool(p.get("kids")) and pid != "main"})
    if not any(p["id"] == "main" for p in clean):
        clean.insert(0, profiles()[0])
    upd = {"profiles": clean}
    if pin:
        if not re.fullmatch(r"\d{4,8}", pin):
            raise RuntimeError("The PIN should be 4 to 8 digits")
        upd["profile_pin"] = hashlib.sha256(pin.encode()).hexdigest()
    if any(p["kids"] for p in clean) and not (pin or load_config().get("profile_pin")):
        raise RuntimeError("Set a PIN so kids can't switch out of their profile")
    update_config(**upd)
    if ACTIVE_PROFILE[0] not in {p["id"] for p in clean}:
        ACTIVE_PROFILE[0] = "main"
        update_config(active_profile="main")
    return {"profiles": clean, "active": ACTIVE_PROFILE[0], "has_pin": bool(load_config().get("profile_pin"))}
