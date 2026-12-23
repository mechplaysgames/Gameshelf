"""Gameshelf: Steam: its shortcut file (non-Steam games in Game Mode), library folders, whether it's running."""

from __future__ import annotations

import json
import re
import shutil
import struct
import zlib
import sys
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (DATA_DIR, HERE, HOME, http_get, load_config, parse_vdf_text, report, warn, write_atomic)

if TYPE_CHECKING:
    from gs_db import DB


def steam_roots() -> list[Path]:
    out, seen = [], set()
    for c in (HOME / ".local/share/Steam", HOME / ".steam/steam", HOME / ".steam/root",
              HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        if (c / "steamapps").is_dir():
            r = c.resolve()
            if r not in seen:
                seen.add(r); out.append(c)
    return out


def steam_users() -> list[Path]:
    """Every Steam account folder on this PC (userdata/<id>), across all Steam installs."""
    return [d for root in steam_roots() for d in (root / "userdata").glob("*") if d.name.isdigit() and d.name != "0"]


def steam_user_configs() -> list[Path]:
    """Account folders that have a config folder (where shortcuts.vdf and grid art live)."""
    users = [u for u in steam_users() if (u / "config").is_dir()]
    if not users:
        raise RuntimeError("Couldn't find your Steam user folder. Open Steam once, then try again.")
    return users


def steam_art(root: Path, appid: str) -> dict:
    out = {}
    lc = root / "appcache/librarycache"
    names = {"cover": ("library_600x900", "library_capsule"), "hero": ("library_hero",), "logo": ("logo",),
             "header": ("header", "library_header")}
    d = lc / appid
    for kind, bases in names.items():
        cands = []
        for base in bases:
            if d.is_dir():
                cands += [p for p in d.rglob(f"{base}*") if p.suffix.lower() in (".jpg", ".png") and "blur" not in p.name]
            cands += [p for p in (lc / f"{appid}_{base}.jpg", lc / f"{appid}_{base}.png") if p.exists()]
        if cands:
            out[kind] = str(sorted(cands, key=lambda p: "_2x" not in p.name)[0])
    return out


def steam_playtimes(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for lc in (root / "userdata").glob("*/config/localconfig.vdf"):
        try:
            d = parse_vdf_text(lc.read_text(errors="ignore"))
            apps = d["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
        except (KeyError, OSError):
            continue
        for appid, v in apps.items():
            if isinstance(v, dict):
                pt, lp = int(v.get("Playtime", 0) or 0), int(v.get("LastPlayed", 0) or 0)
                old = out.get(appid, (0, 0))
                out[appid] = (max(pt, old[0]), max(lp, old[1]))
    return out


STEAM_STORE_CACHE = DATA_DIR / "steam_store.json"     # names/types of the games you own (not in ~/.cache: see ART_DIR)


def steam_store_cache() -> dict:
    try:
        return json.loads(STEAM_STORE_CACHE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def owned_steam_appids() -> set[str]:
    """Every app in your Steam library has a folder of cached artwork, installed or not."""
    out = set()
    for root in steam_roots():
        lc = root / "appcache/librarycache"
        if lc.is_dir():
            for d in lc.iterdir():
                if d.name.isdigit():
                    out.add(d.name)
                else:
                    m = re.match(r"^(\d+)_library_600x900", d.name)   # older flat layout
                    if m:
                        out.add(m.group(1))
    return out


def fill_steam_store_cache(appids: list[str]) -> int:
    """Look up names/types for many apps at once (Steam's public store service, no key needed)."""
    cache = steam_store_cache()
    todo = [a for a in appids if a not in cache or time.time() - cache[a].get("t", 0) > 60 * 86400]
    done = 0
    for i in range(0, len(todo), 100):
        batch = todo[i:i + 100]
        q = json.dumps({"ids": [{"appid": int(a)} for a in batch],
                        "context": {"language": "english", "country_code": "US"}, "data_request": {}})
        try:
            r = http_get("https://api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json=" + urllib.parse.quote(q),
                         timeout=30)
        except Exception as e:  # noqa: BLE001
            report("steam store lookup failed:", e)
            break
        for it in (r.get("response") or {}).get("store_items", []):
            a = str(it.get("id"))
            cache[a] = {"name": it.get("name") or "", "type": it.get("type"), "ok": it.get("success") == 1, "t": int(time.time())}
            done += 1
        time.sleep(1.5)
    if done:
        STEAM_STORE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        STEAM_STORE_CACHE.write_text(json.dumps(cache))
    return done


def steam_schema_name(root: Path, appid: str) -> str | None:
    """Fallback name for games no longer on the store, from Steam's achievement schema."""
    p = root / "appcache/stats" / f"UserGameStatsSchema_{appid}.bin"
    if not p.exists():
        return None
    try:
        m = re.search(rb"gamename\x00([^\x00]{2,120})\x00", p.read_bytes()[:4096])
        n = m.group(1).decode("utf-8", "ignore") if m else None
        return None if not n or n.startswith("ValveTestApp") else n
    except OSError:
        return None


# =========================================================================== #
# 1. Steam Game Mode shortcuts (non-Steam games, with artwork)
# =========================================================================== #
def running_cmdlines() -> list[str]:
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                c = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore").lower().strip()
                if c:
                    out.append(c)
            except OSError:
                pass
    return out


def write_kv(d: dict) -> bytes:
    out = bytearray()
    for k, v in d.items():
        kb = str(k).encode("utf-8") + b"\0"
        if isinstance(v, dict):
            out += b"\x00" + kb + write_kv(v)
        elif isinstance(v, int):
            out += b"\x02" + kb + struct.pack("<i", v - (1 << 32) if v >= (1 << 31) else v)
        else:
            out += b"\x01" + kb + str(v).encode("utf-8") + b"\0"
    return bytes(out) + b"\x08"


def read_kv(data: bytes, i: int = 0):
    out = {}
    while i < len(data):
        t = data[i]; i += 1
        if t in (0x08, 0x0B):
            return out, i
        j = data.index(b"\0", i); key = data[i:j].decode("utf-8", "replace"); i = j + 1
        if t == 0x00:
            out[key], i = read_kv(data, i)
        elif t == 0x01:
            j = data.index(b"\0", i); out[key] = data[i:j].decode("utf-8", "replace"); i = j + 1
        elif t == 0x02:
            out[key] = struct.unpack_from("<i", data, i)[0]; i += 4
        elif t == 0x03:
            out[key] = struct.unpack_from("<f", data, i)[0]; i += 4
        elif t == 0x07:
            out[key] = struct.unpack_from("<Q", data, i)[0]; i += 8
        else:
            raise ValueError(f"unknown KV type {t}")
    return out, i


def read_shortcuts(f: Path) -> dict:
    """The non-Steam games in a shortcuts.vdf. Raises if there's something in it that isn't the list."""
    d = read_kv(f.read_bytes())[0]
    got = next((v for k, v in d.items() if k.lower() == "shortcuts"), None if d else {})
    if not isinstance(got, dict):
        raise ValueError("no shortcut list in it")
    return got


def shortcut_appid(exe: str, name: str) -> int:
    return (zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF) | 0x80000000


def steam_running() -> bool:
    for c in running_cmdlines():
        if re.search(r"(^|/)steam(\.sh)?( |$)|steamwebhelper|ubuntu12_32/steam", c):
            return True
    return False


def steam_launch(args: str) -> tuple[str, str]:
    """(Exe, LaunchOptions) for a Steam shortcut that runs `gameshelf <args>`.
    Steam wants a single program path in Exe, so without the ~/.local/bin wrapper Exe is Python
    and the script goes in the launch options."""
    w = HOME / ".local/bin/gameshelf"
    if w.exists():
        return f'"{w}"', args
    return f'"{sys.executable}"', f'"{HERE / "gameshelf.py"}" {args}'


def is_gameshelf_tile(v: dict) -> bool:
    """The 'Gameshelf' shortcut itself (from Steam sync or the Steam Deck setup)."""
    tags = set((v.get("tags") or {}).values())
    return v.get("AppName") == "Gameshelf" and bool(tags & {"Gameshelf", "Gameshelf app"} or
                                                    "gameshelf" in (str(v.get("Exe", "")) + str(v.get("LaunchOptions", ""))).lower())


def gameshelf_cmd() -> str:
    w = HOME / ".local/bin/gameshelf"
    return str(w) if w.exists() else f"{sys.executable} {HERE / 'gameshelf.py'}"


def sync_steam(db: "DB", dry=False, auto=False) -> dict:
    if not dry and steam_running():
        if auto:
            return {"skipped": "steam running"}
        raise RuntimeError("Close Steam first (Steam menu → Exit) — it overwrites its shortcut list while running. Then click Sync again.")
    cfg = load_config()
    sc = cfg.get("steam_sync") or {}
    srcs = set(sc.get("sources") or [])
    users = steam_user_configs()
    games = [g for g in db.all("installed=1 AND hidden=0") if g["source"] in srcs]
    seen_names: dict[str, int] = {}
    for g in games:
        n = seen_names.get(g["title"].lower(), 0)
        seen_names[g["title"].lower()] = n + 1
        if n:
            g["title"] = f"{g['title']} ({g.get('platform') or g.get('store')})" if n == 1 else f"{g['title']} ({n + 1})"
    entries = []
    for g in games:
        name = g["title"]
        exe, opts = steam_launch(f'launch "{g["id"]}"')
        e = {"appid": 0, "AppName": name, "Exe": exe, "StartDir": f'"{HOME}"', "icon": "",
             "ShortcutPath": "", "LaunchOptions": opts, "IsHidden": 0, "AllowDesktopConfig": 1,
             "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0,
             "LastPlayTime": 0, "FlatpakAppID": "", "tags": {"0": "Gameshelf", "1": g.get("platform") or "PC"}}
        uid = shortcut_appid(exe, name)
        e["appid"] = uid
        entries.append((e, g, uid))
    if sc.get("add_gameshelf", True):
        exe, opts = steam_launch("open --couch --wait")
        e = {"appid": 0, "AppName": "Gameshelf", "Exe": exe, "StartDir": f'"{HOME}"',
             "icon": str(HOME / ".local/share/icons/hicolor/scalable/apps/gameshelf.svg"), "ShortcutPath": "",
             "LaunchOptions": opts, "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0,
             "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0, "FlatpakAppID": "",
             "tags": {"0": "Gameshelf"}}
        uid = shortcut_appid(exe, "Gameshelf")
        e["appid"] = uid
        entries.append((e, None, uid))
    if dry:
        return {"games": len(entries), "users": len(users)}
    for u in users:
        cfgdir = u / "config"
        f = cfgdir / "shortcuts.vdf"
        existing = {}
        if f.exists():
            try:
                existing = read_shortcuts(f)
            except Exception as e:  # noqa: BLE001
                # never write over shortcuts we couldn't read: that would delete your other non-Steam games
                warn("shortcuts-unreadable", f"couldn't read {f}:", repr(e))
                raise RuntimeError("Couldn't read Steam's shortcut list, so nothing was changed. "
                                   "Open Steam once (then close it) and try again.") from None
            shutil.copy2(f, cfgdir / "shortcuts.vdf.gameshelf-backup")
        # keep everything that isn't ours
        keep = [v for v in existing.values() if isinstance(v, dict) and "Gameshelf" not in (v.get("tags") or {}).values()]
        mine = [e for e, _, _ in entries]
        if any(is_gameshelf_tile(v) for v in keep):    # the Steam Deck tile is already there: don't add a second one
            mine = [e for e in mine if e["AppName"] != "Gameshelf" or e["tags"].get("1")]
        allv = keep + mine
        write_atomic(f, write_kv({"shortcuts": {str(i): v for i, v in enumerate(allv)}}))
        grid = cfgdir / "grid"
        grid.mkdir(exist_ok=True)
        for e, g, uid in entries:
            if not g:
                continue
            extra = json.loads(g.get("extra") or "{}")
            for key, suffix in (("cover", "p"), ("hero", "_hero"), ("logo", "_logo")):
                src = g.get(key)
                if src and Path(src).exists():
                    shutil.copy2(src, grid / f"{uid}{suffix}{Path(src).suffix.lower() or '.jpg'}")
            wide = extra.get("header") if extra.get("header") and Path(str(extra.get("header"))).exists() else g.get("hero")
            if wide and Path(wide).exists():
                shutil.copy2(wide, grid / f"{uid}{Path(wide).suffix.lower() or '.jpg'}")
    return {"games": len(entries), "users": len(users), "steam_running": False}


# ---------- leftovers ----------
def steam_library_dirs(root: Path) -> list[Path]:
    """The extra Steam library folders (other drives, SD card) set up in this Steam install."""
    try:
        return [Path(v["path"]) / "steamapps" for v in parse_vdf_text((root / "steamapps/libraryfolders.vdf").read_text(errors="ignore"))
                .get("libraryfolders", {}).values() if isinstance(v, dict) and v.get("path")]
    except OSError:
        return []


def steam_libraries() -> list[Path]:
    """Every steamapps folder: each Steam install's own plus its extra library folders."""
    libs = [p for root in steam_roots() for p in [root / "steamapps", *steam_library_dirs(root)]]
    return list(dict.fromkeys(p for p in libs if p.is_dir()))
