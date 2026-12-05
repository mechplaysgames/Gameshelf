"""Gameshelf: achievements - Steam's (read from Steam's own files on this PC, no account or key needed) and
RetroAchievements' for emulated games (needs your RetroAchievements username + web API key)."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING

from gs_db import set_extra
from gs_steam import read_kv, steam_roots, steam_users
from gs_util import http_get, load_config, log, norm, report, similar, warn

if TYPE_CHECKING:
    from gs_db import DB

ICON_URL = "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/{appid}/{icon}"


# ---------- Steam ----------
def _stats_dirs() -> list[Path]:
    return [d for d in (r / "appcache/stats" for r in steam_roots()) if d.is_dir()]


def _user_ids() -> list[str]:
    """Steam account ids as the stats files name them (the short account id)."""
    return [u.name for u in steam_users()]


def _english(x) -> str:
    if isinstance(x, dict):
        return str(x.get("english") or next((v for k, v in x.items() if k != "token"), "") or "")
    return str(x or "")


def steam_achievements(appid: str) -> dict | None:
    """{'got', 'total', 'last', 'list': [{name, desc, icon, unlocked, time, hidden}]} or None (no achievements)."""
    appid = str(appid)
    best = None
    for d in _stats_dirs():
        schema = d / f"UserGameStatsSchema_{appid}.bin"
        if not schema.exists():
            continue
        try:
            sch = read_kv(schema.read_bytes())[0].get(appid) or {}
        except (ValueError, IndexError, OSError):
            continue
        users = [d / f"UserGameStats_{u}_{appid}.bin" for u in _user_ids()] + sorted(d.glob(f"UserGameStats_*_{appid}.bin"))
        for uf in dict.fromkeys(users):
            try:
                us = (read_kv(uf.read_bytes())[0].get("cache") or {}) if uf.exists() else {}
            except (ValueError, IndexError, OSError):
                us = {}
            items = []
            for sid, st in (sch.get("stats") or {}).items():
                if str(st.get("type")) not in ("ACHIEVEMENTS", "4") or not isinstance(st.get("bits"), dict):
                    continue
                mine = us.get(sid) or {}
                bits = int(mine.get("data") or 0)
                times = mine.get("AchievementTimes") or {}
                for b, a in sorted(st["bits"].items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
                    disp = a.get("display") or {}
                    got = bool(bits >> int(b) & 1) if b.isdigit() else False
                    icon = disp.get("icon") if got else (disp.get("icon_gray") or disp.get("icon"))
                    items.append({"name": _english(disp.get("name")) or a.get("name", ""), "desc": _english(disp.get("desc")),
                                  "hidden": bool(int(disp.get("hidden") or 0)), "unlocked": got,
                                  "time": int(times.get(b) or 0) if got else 0,
                                  "icon": ICON_URL.format(appid=appid, icon=icon) if icon else None})
            if not items:
                continue
            got = sum(1 for i in items if i["unlocked"])
            res = {"got": got, "total": len(items), "last": max((i["time"] for i in items), default=0), "list": items}
            if best is None or got > best["got"]:
                best = res
    return best


def steam_summaries() -> dict[str, dict]:
    """{appid: {'got', 'total', 'last'}} for every Steam game with achievements on this PC."""
    out = {}
    for d in _stats_dirs():
        for f in d.glob("UserGameStatsSchema_*.bin"):
            m = re.search(r"_(\d+)\.bin$", f.name)
            if not m:
                continue
            a = steam_achievements(m.group(1))
            if a:
                out[m.group(1)] = {k: a[k] for k in ("got", "total", "last")}
    return out


# ---------- RetroAchievements ----------
RA_API = "https://retroachievements.org/API/"
RA_CONSOLES = {   # our console ids -> RetroAchievements' console names (norm()'d)
    "nes": "nes famicom", "snes": "snes super famicom", "n64": "nintendo 64", "gb": "game boy", "gbc": "game boy color",
    "gba": "game boy advance", "nds": "nintendo ds", "gc": "gamecube", "wii": "wii", "ps1": "playstation",
    "ps2": "playstation 2", "psp": "playstation portable", "genesis": "genesis mega drive", "dreamcast": "dreamcast",
    "3ds": "nintendo 3ds",
}


def ra_creds() -> tuple[str, str] | None:
    c = load_config()
    u, k = (c.get("ra_user") or "").strip(), (c.get("ra_key") or "").strip()
    return (u, k) if u and k else None


def ra_get(endpoint: str, **params):
    creds = ra_creds()
    if not creds:
        raise RuntimeError("Add your RetroAchievements username and web API key in Settings → Sources")
    q = urllib.parse.urlencode({"u": creds[0], "y": creds[1], **params})
    return http_get(f"{RA_API}{endpoint}?{q}", timeout=20)


def ra_progress() -> list[dict]:
    """Every game you've earned RetroAchievements in."""
    out, offset = [], 0
    while True:
        page = ra_get("API_GetUserCompletionProgress.php", c=500, o=offset)
        res = page.get("Results") or []
        out += res
        offset += len(res)
        if not res or offset >= int(page.get("Total") or 0):
            return out


def ra_match(g: dict, progress: list[dict]) -> dict | None:
    """The RetroAchievements game for one of your ROMs: same console, closest name."""
    ex = json.loads(g.get("extra") or "{}")
    console = RA_CONSOLES.get(ex.get("pid", ""))
    if not console:
        return None
    best, score = None, 0.0
    for p in progress:
        if norm(p.get("ConsoleName", "")) != console:
            continue
        s = similar(g["title"], re.sub(r"\s*\|.*$", "", p.get("Title", "")))     # RA writes 'Name | Alt Name'
        if s > score:
            best, score = p, s
    return best if score >= 0.88 else None


def ra_game(ra_id: int) -> dict:
    d = ra_get("API_GetGameInfoAndUserProgress.php", g=int(ra_id))
    items = []
    for a in (d.get("Achievements") or {}).values():
        earned = a.get("DateEarnedHardcore") or a.get("DateEarned")
        t = 0
        if earned:
            try:
                t = int(time.mktime(time.strptime(earned[:19], "%Y-%m-%d %H:%M:%S")))
            except ValueError:
                t = 0
        badge = a.get("BadgeName")
        items.append({"name": a.get("Title", ""), "desc": a.get("Description", ""), "hidden": False, "unlocked": bool(earned),
                      "time": t, "icon": f"https://media.retroachievements.org/Badge/{badge}{'' if earned else '_lock'}.png" if badge else None,
                      "points": a.get("Points")})
    items.sort(key=lambda i: int(i.get("points") or 0))
    got = sum(1 for i in items if i["unlocked"])
    return {"got": got, "total": len(items), "last": max((i["time"] for i in items), default=0), "list": items,
            "source": "RetroAchievements", "url": f"https://retroachievements.org/game/{int(ra_id)}"}


# ---------- both ----------
def game_achievements(g: dict) -> dict | None:
    """Achievements for one game's page."""
    if g["source"] == "steam" and g.get("steam_appid"):
        a = steam_achievements(g["steam_appid"])
        if a:
            a["source"] = "Steam"
            a["url"] = f"https://steamcommunity.com/stats/{g['steam_appid']}/achievements"
        return a
    ra = (json.loads(g.get("extra") or "{}").get("ach") or {}).get("ra_id")
    if ra and ra_creds():
        try:
            return ra_game(ra)
        except Exception as e:  # noqa: BLE001
            report("RetroAchievements game:", e)
    return None


def refresh_achievements(db: "DB") -> int:
    """Store each game's progress (got / total) so the library can show trophies and the 'almost there' shelf."""
    changed = 0
    by_appid = {}
    for g in db.all("source='steam'"):
        if g.get("steam_appid"):
            by_appid.setdefault(str(g["steam_appid"]), []).append(g)
    try:
        summaries = steam_summaries()
    except Exception as e:  # noqa: BLE001
        report("steam achievements:", e)
        summaries = {}
    for appid, s in summaries.items():
        for g in by_appid.get(appid, []):
            cur = json.loads(g.get("extra") or "{}").get("ach") or {}
            new = {"got": s["got"], "total": s["total"], "last": s["last"], "src": "steam"}
            if {k: cur.get(k) for k in new} != new:
                set_extra(db, g["id"], ach=new)
                changed += 1
    if ra_creds():
        try:
            progress = ra_progress()
        except Exception as e:  # noqa: BLE001
            warn("ra-progress", "RetroAchievements progress failed (check your username and key):", repr(e))
            progress = []
        for g in db.all("source='rom'") if progress else []:
            p = ra_match(g, progress)
            if not p:
                continue
            cur = json.loads(g.get("extra") or "{}").get("ach") or {}
            new = {"got": int(p.get("NumAwarded") or 0), "total": int(p.get("MaxPossible") or 0), "src": "ra",
                   "ra_id": int(p.get("GameID") or 0), "last": cur.get("last", 0)}
            if {k: cur.get(k) for k in new} != new:
                set_extra(db, g["id"], ach=new)
                changed += 1
    if changed:
        log(f"achievements updated for {changed} game(s)")
    return changed


def ra_test() -> str:
    """Check the RetroAchievements username + key."""
    d = ra_get("API_GetUserProfile.php")
    if not isinstance(d, dict) or not d.get("User"):
        raise RuntimeError("RetroAchievements didn't recognise that username / key")
    return f"Connected as {d['User']}"

