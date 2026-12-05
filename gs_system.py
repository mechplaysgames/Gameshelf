"""Gameshelf: Autostart, debug info, screenshots, file picker."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import time
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (APP, clean_rom_title, HOME, LOG_FILE, norm, VERSION, which_any)
from gs_steam import (
    gameshelf_cmd,
    owned_steam_appids,
    shortcut_appid,
    steam_launch,
    steam_libraries,
    steam_roots,
    steam_users,
)
from gs_tuning import (perf_tools)
from gs_saves import (ludusavi_cmd)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher


# =========================================================================== #
# Start in the background at login
# =========================================================================== #
AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "autostart" / "gameshelf-background.desktop"


def set_autostart(on: bool):
    if on:
        AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
        AUTOSTART.write_text(f"""[Desktop Entry]
Type=Application
Name=Gameshelf (background)
Comment=Keeps Gameshelf ready: instant window, playtime tracking and updates
Exec={gameshelf_cmd()} background
Icon=gameshelf
NoDisplay=true
X-KDE-autostart-after=panel
X-GNOME-Autostart-enabled=true
""")
    elif AUTOSTART.exists():
        AUTOSTART.unlink()


# =========================================================================== #
# Debug info (for bug reports)
# =========================================================================== #
def steam_report() -> list[str]:
    """Where Gameshelf looks for Steam and what it finds there (for finding out why Steam games go missing)."""
    out = ["", "--- Steam ---"]
    for c in (HOME / ".local/share/Steam", HOME / ".steam/steam", HOME / ".steam/root",
              HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        try:
            kind = "link -> " + str(c.resolve()) if c.is_symlink() else ("folder" if c.is_dir() else "missing")
            lc = c / "appcache/librarycache"
            n = sum(1 for d in lc.iterdir() if d.name.isdigit()) if lc.is_dir() else None
            acf = len(list((c / "steamapps").glob("appmanifest_*.acf"))) if (c / "steamapps").is_dir() else None
            out.append(f"{c}: {kind}; steamapps={'yes' if (c / 'steamapps').is_dir() else 'no'} ({acf} installed); "
                       f"librarycache={'missing' if n is None else f'{n} games'}")
        except OSError as e:
            out.append(f"{c}: can't read ({e})")
    roots = steam_roots()
    out.append("used: " + (", ".join(map(str, roots)) or "none") + f"; owned games found: {len(owned_steam_appids())}; "
               f"libraries: {', '.join(map(str, steam_libraries())) or 'none'}")
    return out


def debug_info(db: "DB", gid: str | None, launcher: "Launcher") -> str:
    lines = [f"Gameshelf {VERSION}", f"Python {sys.version.split()[0]}"]
    try:
        osr = dict(l.split("=", 1) for l in Path("/etc/os-release").read_text().splitlines() if "=" in l)
        lines.append("OS: " + osr.get("PRETTY_NAME", "?").strip('"'))
    except OSError:
        pass
    lines.append("Tools: " + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in {**perf_tools(), "umu-run": which_any("umu-run"),
                                                                                    "ludusavi": ludusavi_cmd()}.items()))
    lines += steam_report()
    if gid:
        g = db.get(gid)
        if g:
            ex = json.loads(g.get("extra") or "{}")
            lines += ["", f"Game: {g['title']}  [{g['id']}]", f"Source: {g['store']} / {g['platform']}  installed={g['installed']}",
                      f"Launch: {g.get('launch')}", f"Steam appid: {g.get('steam_appid')}  art: {ex.get('art_source')}  match: {ex.get('lr_match')}"]
            for k in ("proton", "proton_auto", "perf", "fixes", "prefix", "args", "last_exit", "gh_repo", "gh_tag"):
                if ex.get(k):
                    lines.append(f"{k}: {json.dumps(ex[k])}")
            try:
                cmd, env, cwd = launcher.build(g, dry=True)
                lines.append("Would run: " + " ".join(shlex.quote(c) for c in cmd) + (f"   (in {cwd})" if cwd else ""))
            except Exception as e:  # noqa: BLE001
                lines.append(f"Can't build launch command: {e}")
            lp = Path((ex.get("last_exit") or {}).get("log") or "")
            if lp.is_file():
                tail = lp.read_text(errors="ignore").splitlines()[-60:]
                lines += ["", "--- last launch log (end) ---", *tail]
    tail = LOG_FILE.read_text(errors="ignore").splitlines()[-25:] if LOG_FILE.exists() else []
    lines += ["", "--- Gameshelf log (end) ---", *tail]
    return "\n".join(lines)


# =========================================================================== #
# Screenshots (Steam / Game Mode, emulators)
# =========================================================================== #
EMU_SHOT_DIRS = [
    HOME / ".var/app/net.pcsx2.PCSX2/config/PCSX2/snaps", HOME / ".config/PCSX2/snaps",
    HOME / ".var/app/org.duckstation.DuckStation/config/duckstation/screenshots", HOME / ".local/share/duckstation/screenshots",
    HOME / ".var/app/org.DolphinEmu.dolphin-emu/data/dolphin-emu/ScreenShots", HOME / ".local/share/dolphin-emu/ScreenShots",
    HOME / ".var/app/org.libretro.RetroArch/config/retroarch/screenshots", HOME / ".config/retroarch/screenshots",
    HOME / ".var/app/io.mgba.mGBA/config/mgba", HOME / ".var/app/app.xemu.xemu/data/xemu/xemu",
    HOME / ".var/app/org.ppsspp.PPSSPP/config/ppsspp/PSP/SCREENSHOT",
]
SHOT_EXT = (".png", ".jpg", ".jpeg", ".webp")


# folders where screenshots land with no game name in them (Spectacle, Print Screen, gamescope):
# they're matched to a game by when you were playing it
TIME_SHOT_DIRS = [HOME / "Pictures/Screenshots", HOME / "Pictures", HOME / "Pictures/Gamescope", HOME / "Videos/Screenshots"]
_SHOTS: dict = {"t": 0.0, "map": {}}


def steam_shot_ids(g: dict) -> set[str]:
    """Steam keeps screenshots under the game's id; for non-Steam games (Game Mode shortcuts) that's a 64-bit id."""
    ids = set()
    if g.get("steam_appid") and g["source"] == "steam":
        ids.add(str(g["steam_appid"]))
    try:
        exe, _ = steam_launch("")
        short = shortcut_appid(exe, g["title"])
        ids |= {str(short), str((short << 32) | 0x02000000)}
    except Exception:  # noqa: BLE001
        pass
    return ids


def all_screenshots(db: "DB", fresh: bool = False) -> dict[str, list[str]]:
    """{game id: [screenshot paths, newest first]} for the whole library (rebuilt at most once a minute)."""
    if not fresh and time.time() - _SHOTS["t"] < 60:
        return _SHOTS["map"]
    games = db.all("hidden=0")
    out: dict[str, set] = {}
    by_steam = {}
    for g in games:
        for i in steam_shot_ids(g):
            by_steam.setdefault(i, g["id"])
    for u in steam_users():                         # Steam / Game Mode screenshots
        remote = u / "760/remote"
        if remote.is_dir():
            for d in remote.iterdir():
                gid = by_steam.get(d.name)
                if gid and (d / "screenshots").is_dir():
                    out.setdefault(gid, set()).update(p for p in (d / "screenshots").glob("*") if p.suffix.lower() in SHOT_EXT)
    roms = []
    for g in games:
        if g["source"] == "rom":
            ex = json.loads(g.get("extra") or "{}")
            want = {norm(g["title"]), norm(clean_rom_title(ex.get("rom_name", "")))} - {""}
            roms.append((g["id"], [w for w in want if len(w) >= 4]))
    for d in EMU_SHOT_DIRS:                         # emulators name screenshots after the game
        if not d.is_dir():
            continue
        for p in d.rglob("*"):
            if p.suffix.lower() in SHOT_EXT and p.is_file():
                hay = norm(p.stem) + " " + norm(p.parent.name)
                for gid, want in roms:
                    if any(w in hay for w in want):
                        out.setdefault(gid, set()).add(p)
                        break
    with db.lock:                                   # everything else: taken while you were playing
        sessions = db.c.execute("SELECT game_id, start, end FROM sessions ORDER BY start").fetchall()
    if sessions:
        for d in TIME_SHOT_DIRS:
            if not d.is_dir():
                continue
            for p in d.iterdir():
                if p.suffix.lower() not in SHOT_EXT or not p.is_file():
                    continue
                t = p.stat().st_mtime
                hit = next((s[0] for s in sessions if s[1] - 60 <= t <= s[2] + 180), None)
                if hit:
                    out.setdefault(hit, set()).add(p)
    res = {gid: [str(p) for p in sorted(ps, key=lambda p: -p.stat().st_mtime)] for gid, ps in out.items() if ps}
    _SHOTS.update(t=time.time(), map=res)
    return res


def screenshots(db: "DB", g: dict, limit=200) -> list[str]:
    return all_screenshots(db).get(g["id"], [])[:limit]


# =========================================================================== #
# Native file picker (runs on the desktop, so the web UI gets real paths)
# =========================================================================== #
def pick_path(kind: str, start: str = "") -> str | None:
    start = os.path.expanduser(start or str(HOME / "Games"))
    if shutil.which("kdialog"):
        args = ["kdialog", "--title", APP]
        args += ["--getexistingdirectory", start] if kind == "dir" else ["--getopenfilename", start]
        if kind == "image":
            args += ["Images (*.png *.jpg *.jpeg *.webp)"]
    elif shutil.which("zenity"):
        args = ["zenity", "--file-selection", "--title", APP] + (["--directory"] if kind == "dir" else [])
    else:
        return None
    r = subprocess.run(args, capture_output=True, text=True)
    return r.stdout.strip() or None
