"""Gameshelf: How games are grouped (versions) and shaped for the UI."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gs_db import (can_erase, removed_info)
from gs_util import (alt_titles, is_port, norm)
from gs_online import (game_features, is_mature)
from gs_installs import (guess_repo)

if TYPE_CHECKING:
    from gs_launch import Launcher


IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
               ".ico": "image/x-icon", ".svg": "image/svg+xml"}


# "Ultimate Edition", "Gold Edition"... (plain "Edition", GOTY, Definitive etc. are already dropped by norm())
EDITION_RE = re.compile(r"\b(ultimate|gold|special|collector'?s|limited|premium|standard|digital deluxe|legendary|royal|"
                        r"extended|complete|deluxe)\s+edition\b", re.I)


def group_keys(g: dict) -> set[str]:
    ex = json.loads(g.get("extra") or "{}")
    if ex.get("link_group"):          # you linked this one to other versions yourself
        linked = {"link:" + str(ex["link_group"])}
    else:
        linked = set()
    if ex.get("version_split"):       # you said it's not the same game as the others: only your own links count
        return linked | {"id:" + g["id"]}
    keys = set(linked)
    if g.get("steam_appid") and g["source"] in ("steam", "heroic", "lutris") or (g.get("steam_appid") and not is_port(g)):
        keys.add("steam:" + str(g["steam_appid"]))
    if ex.get("lr_match"):
        keys.add("t:" + norm(ex["lr_match"].split("|", 1)[1]))
    if (ex.get("original") or {}).get("title") and len(norm(ex["original"]["title"])) >= 6:
        keys.add("t:" + norm(ex["original"]["title"]))
    titles = [g["title"]] + (alt_titles(g) if g["source"] in ("folder", "manual") else [])
    for t in titles:
        n = norm(t)
        if len(n) >= 6:
            keys.add("t:" + n)
        elif len(n) >= 3 and g["source"] in ("steam", "heroic", "lutris", "rom", "folder", "manual"):
            keys.add("x:" + n)        # short names (ELEX, Thief, Oni) only match exactly the same short name
        ne = norm(EDITION_RE.sub(" ", t))
        if ne != n and len(ne) >= 6:
            keys.add("t:" + ne)       # 'Dragon Age: Origins - Ultimate Edition' is also 'Dragon Age: Origins'
        m = re.match(r"^\s*([A-Za-z0-9]{2,5})\s+-\s+(.+)$", t)       # 'CTR - Crash Team Racing'
        if m and m.group(1).isupper() and len(norm(m.group(2))) >= 10:
            keys.add("t:" + norm(m.group(2)))
    return keys or {"id:" + g["id"]}


def version_rank(g: dict) -> tuple:
    """Which copy of a game gets the card: installed first, then recomp/port > PC store > emulated ROM."""
    pref = {"folder": 0, "manual": 1, "steam": 2, "heroic": 3, "lutris": 4, "rom": 5}.get(g["source"], 6)
    return (0 if g.get("installed") else 1, pref, -(g.get("last_played") or 0))


def grouped(games: list[dict]) -> dict[str, list[dict]]:
    """Union games that share any key (Steam id, box-art match, cleaned-up title)."""
    parent = list(range(len(games)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner: dict[str, int] = {}
    for i, g in enumerate(games):
        for k in group_keys(g):
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[dict]] = {}
    for i, g in enumerate(games):
        groups.setdefault(find(i), []).append(g)
    out = {}
    for lst in groups.values():
        lst.sort(key=version_rank)
        out["g:" + lst[0]["id"]] = lst
    return out


def version_label(g: dict) -> str:
    if g["source"] == "rom":
        return f"{g.get('platform')} (original, emulated)"
    if g["source"] == "folder":
        return f"{g.get('store')} (PC version)"
    return g.get("store") or g["source"]


def img_tag(path: str, fallback) -> str:
    """Part of a picture's address that changes whenever the picture does: a new cover is saved under the same file
    name, and the window keeps pictures for a day, so the address has to change or the old cover stays on screen."""
    try:
        st = os.stat(path)
    except OSError:
        return str(fallback)
    return f"{st.st_mtime_ns // 1000000:x}{st.st_size:x}"


_SYSTEMS: dict = {"t": 0.0, "by": {}}


def system_for(platform: str | None) -> str | None:
    """How a console's saves are kept (None: Gameshelf doesn't know that emulator). Asked for every game in the list,
    so the answer is remembered for a few seconds."""
    if not platform:
        return None
    if time.time() - _SYSTEMS["t"] > 5:
        _SYSTEMS.update(t=time.time(), by={})
    if platform not in _SYSTEMS["by"]:
        import gs_saveplaces  # noqa: PLC0415
        _SYSTEMS["by"][platform] = gs_saveplaces.system_of(platform) or (platform if platform in ("ps1", "ps2", "ps3") else None)
    return _SYSTEMS["by"][platform]


def public(g: dict, full=False) -> dict:
    v = int(time.time()) // 3600
    out = {k: g.get(k) for k in ("id", "source", "store", "title", "platform", "installed", "favorite", "hidden",
                                 "playtime", "last_played", "added_at", "genres", "release", "meta", "status")}
    out["collections"] = json.loads(g.get("collections") or "[]")
    ym = re.search(r"(19[5-9]\d|20\d\d)", g.get("release") or "")
    out["year"] = int(ym.group(1)) if ym else None
    _ex = json.loads(g.get("extra") or "{}")
    out["discs"] = _ex.get("discs")
    out["serial"] = (_ex.get("rom_id") or {}).get("serial")
    out["original"] = _ex.get("original")
    out["project"] = (_ex.get("folder_id") or {}).get("project")
    out["protondb"] = (_ex.get("protondb") or {}).get("tier")
    out["size"] = (_ex.get("size") or {}).get("bytes")
    out["rating"] = _ex.get("rating") or 0
    ach = _ex.get("ach") or {}
    out["ach_got"], out["ach_total"] = int(ach.get("got") or 0), int(ach.get("total") or 0)
    out["notes"] = _ex.get("notes") or ""
    out["fixes"] = {k: v for k, v in (_ex.get("fixes") or {}).items() if v}
    nw = ((_ex.get("news") or {}).get("items") or [{}])[0]
    out["news_date"] = nw.get("date") or 0
    out["hltb_main"] = (_ex.get("hltb") or {}).get("main")
    out["features"] = game_features(_ex)
    out["features_manual"] = _ex.get("features_manual") or {}
    out["mature"] = is_mature(g, _ex)
    out["auto_hidden"] = bool(_ex.get("auto_hidden"))
    out["removed"] = (removed_info(g, _ex) or {}).get("time") or 0      # taken out of the library, stats kept
    out["port"] = is_port(g)                                    # couch mode: the recomps shelf
    out["kids_ok"], out["kids_hidden"] = bool(_ex.get("kids_ok")), bool(_ex.get("kids_hidden"))
    out["ps2_widescreen"] = _ex.get("ps2_widescreen") or "default"
    out["share_hide"] = bool(_ex.get("share_hide"))
    out["protondb_tier"] = (_ex.get("protondb") or {}).get("tier")
    recs = _ex.get("recordings") or []
    out["parts"] = len(recs)                                   # couch mode: "Your series"
    out["last_recorded"] = recs[-1].get("time") if recs else None
    out["record_on"] = bool((_ex.get("record") or {}).get("on"))
    from gs_controllers import support_of  # noqa: PLC0415
    out["controller"] = support_of(g, _ex)                      # full / partial / none / None
    out["controller_mode"] = _ex.get("controller_mode") or "auto"
    try:
        _L = json.loads(g.get("launch") or "{}")
    except ValueError:
        _L = {}
    # emulated games: their saves are kept in Gameshelf's save vault (gs_vault), not by Ludusavi
    _plat = _L.get("platform") if _L.get("type") == "rom" else None
    out["save_vault"] = system_for(_plat)
    out["emu_settings"] = _plat if _plat in ("ps1", "ps2", "ps3") else None       # consoles with their own settings here
    ex0 = json.loads(g.get("extra") or "{}")
    out["update_available"] = bool(ex0.get("gh_latest") and ex0.get("gh_latest") != ex0.get("gh_tag"))
    for kind in ("cover", "hero", "logo"):
        val = g.get(kind)
        out[kind] = (f"/img?id={urllib.parse.quote(g['id'])}&k={kind}&v={img_tag(val, v)}" if val and not str(val).startswith("http")
                     else val)
    if full:
        extra = json.loads(g.get("extra") or "{}")
        out.update({k: g.get(k) for k in ("description", "developer", "publisher", "path", "steam_appid", "locked")})
        out["launch"] = json.loads(g.get("launch") or "{}")
        out["can_erase"] = can_erase(g)
        out["candidates"] = extra.get("candidates", [])
        out["args"] = extra.get("args", "")
        out["prefix"] = extra.get("prefix", "")
        out["proton"] = extra.get("proton", "")
        out["proton_auto"] = extra.get("proton_auto") or {}
        out["perf"] = extra.get("perf") or {}
        out["backup"] = extra.get("backup", True)
        out["gh_repo"] = extra.get("gh_repo") or (guess_repo(Path(g.get("path") or "").name) if g["source"] == "folder" else None)
        out["gh_tag"] = extra.get("gh_tag")
        out["gh_latest"] = extra.get("gh_latest")
        out["ludusavi_name"] = extra.get("ludusavi_name", "")
        out["last_exit"] = extra.get("last_exit")
        out["header"] = extra.get("header")
    return out


STARTING = 120      # how long a game may take to appear after Play when Steam, Heroic or Lutris starts it


def seen_games(launcher: "Launcher") -> list[str]:
    """Games that are really running, not only just launched."""
    ids = [gid for gid, p in list(launcher.running.items()) if p.poll() is None]
    w = getattr(launcher, "watcher", None)
    if w:
        ids += [gid for gid, t in list(w.active.items()) if time.time() - t < 60 and gid not in ids]
    return ids


def starting_game(launcher: "Launcher") -> str | None:
    """The game Play was pressed for that hasn't been seen running yet. After STARTING seconds it isn't coming."""
    wait = STARTING if getattr(launcher, "last_launch_store", False) else 8
    return getattr(launcher, "last_launch_id", None) if time.time() - getattr(launcher, "last_launch", 0) < wait else None


def running_games(launcher: "Launcher") -> list[str]:
    ids = seen_games(launcher)
    if time.time() - getattr(launcher, "last_launch", 0) < 8:      # just launched: game window may not be up yet
        ids.append(getattr(launcher, "last_launch_id", ""))
    return list(dict.fromkeys(i for i in ids if i))
