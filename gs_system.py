"""Gameshelf: Autostart, debug info, screenshots, file picker."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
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


def screenshots(g: dict, limit=60) -> list[str]:
    out: list[Path] = []
    ids = set()
    if g.get("steam_appid") and g["source"] == "steam":
        ids.add(str(g["steam_appid"]))
    try:
        exe, _ = steam_launch("")
        ids.add(str(shortcut_appid(exe, g["title"])))   # Game Mode shortcut made by Gameshelf
    except Exception:  # noqa: BLE001
        pass
    for u in steam_users():
        for i in ids:
            d = u / "760/remote" / i / "screenshots"
            if d.is_dir():
                out += [p for p in d.glob("*") if p.suffix.lower() in SHOT_EXT]
    if g["source"] == "rom":
        ex = json.loads(g.get("extra") or "{}")
        want = {norm(g["title"]), norm(clean_rom_title(ex.get("rom_name", "")))} - {""}
        for d in EMU_SHOT_DIRS:
            if not d.is_dir():
                continue
            for p in d.rglob("*"):
                if p.suffix.lower() in SHOT_EXT and p.is_file():
                    hay = norm(p.stem) + " " + norm(p.parent.name)
                    if any(w and w in hay for w in want):
                        out.append(p)
    out = sorted(set(out), key=lambda p: -p.stat().st_mtime)[:limit]
    return [str(p) for p in out]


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
