"""Gameshelf: Autostart, debug info, screenshots, emulator health, file picker."""

from __future__ import annotations

from pathlib import Path
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

from gs_util import (
    APP,
    clean_rom_title,
    DATA_DIR,
    flatpaks,
    HOME,
    http_get,
    load_config,
    LOG_FILE,
    norm,
    PLATFORMS,
    reset_flatpaks,
    retroarch_core,
    VERSION,
    which_any,
)
from gs_sources import (steam_roots)
from gs_tools import (gameshelf_cmd, ludusavi_cmd, perf_tools, shortcut_appid, steam_launch)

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
def debug_info(db: "DB", gid: str | None, launcher: "Launcher") -> str:
    lines = [f"Gameshelf {VERSION}", f"Python {sys.version.split()[0]}"]
    try:
        osr = dict(l.split("=", 1) for l in Path("/etc/os-release").read_text().splitlines() if "=" in l)
        lines.append("OS: " + osr.get("PRETTY_NAME", "?").strip('"'))
    except OSError:
        pass
    lines.append("Tools: " + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in {**perf_tools(), "umu-run": which_any("umu-run"),
                                                                                    "ludusavi": ludusavi_cmd()}.items()))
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
    for root in steam_roots():
        for u in (root / "userdata").glob("*"):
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
# Emulator health check
# =========================================================================== #
EMU_FLATPAK = {"ps1": "org.duckstation.DuckStation", "ps2": "net.pcsx2.PCSX2", "gc": "org.DolphinEmu.dolphin-emu",
               "wii": "org.DolphinEmu.dolphin-emu", "gba": "io.mgba.mGBA", "gb": "io.mgba.mGBA", "gbc": "io.mgba.mGBA",
               "psp": "org.ppsspp.PPSSPP", "xbox": "app.xemu.xemu", "nds": "net.kuribo64.melonDS",
               "dreamcast": "org.flycast.Flycast", "ps3": "net.rpcs3.RPCS3", "switch": "io.github.ryubing.Ryujinx",
               "snes": "org.libretro.RetroArch", "n64": "org.libretro.RetroArch", "nes": "org.libretro.RetroArch",
               "genesis": "org.libretro.RetroArch"}
BIOS_NEEDED = {
    "ps1": ([HOME / ".var/app/org.duckstation.DuckStation/config/duckstation/bios", HOME / ".local/share/duckstation/bios"],
            "a PlayStation BIOS (e.g. scph5501.bin)"),
    "ps2": ([HOME / ".var/app/net.pcsx2.PCSX2/config/PCSX2/bios", HOME / ".config/PCSX2/bios"], "a PS2 BIOS"),
    "xbox": ([HOME / ".var/app/app.xemu.xemu/data/xemu/xemu"], "the Xbox BIOS, MCPX boot ROM and HDD image"),
    "switch": ([HOME / ".config/Ryujinx/system", HOME / ".var/app/io.github.ryubing.Ryujinx/config/Ryujinx/system"], "prod.keys"),
}
CORE_URL = "https://buildbot.libretro.com/nightly/linux/x86_64/latest/{core}_libretro.so.zip"


def emulator_health(db: "DB") -> list[dict]:
    cfg = load_config()
    used = {}
    for g in db.all("source='rom' AND installed=1 AND hidden=0"):
        pid = json.loads(g.get("extra") or "{}").get("pid")
        if pid:
            used[pid] = used.get(pid, 0) + 1
    fp = flatpaks()
    out = []
    for pid, n in sorted(used.items(), key=lambda x: -x[1]):
        name = PLATFORMS[pid][0]
        tmpl = cfg["emulators"].get(pid, "")
        item = {"platform": pid, "name": name, "games": n, "problems": [], "fixes": []}
        if not tmpl:
            item["problems"].append("No emulator set")
            if EMU_FLATPAK.get(pid) and EMU_FLATPAK[pid] not in fp:
                item["fixes"].append({"kind": "flatpak", "id": EMU_FLATPAK[pid], "label": f"Install {EMU_FLATPAK[pid].split('.')[-1]}"})
        else:
            parts = shlex.split(tmpl)
            if parts[:2] == ["flatpak", "run"] and len(parts) > 2:
                if parts[2] not in fp:
                    item["problems"].append(f"{parts[2]} isn't installed")
                    item["fixes"].append({"kind": "flatpak", "id": parts[2], "label": f"Install {parts[2].split('.')[-1]}"})
            elif parts and not shutil.which(parts[0]):
                item["problems"].append(f"'{parts[0]}' wasn't found")
            for core in re.findall(r"\{core:([^}]+)\}", tmpl):
                if not Path(retroarch_core(core)).is_absolute():
                    item["problems"].append(f"RetroArch core '{core}' is missing")
                    item["fixes"].append({"kind": "core", "id": core, "label": f"Download {core} core"})
        if pid in BIOS_NEEDED:
            dirs, what = BIOS_NEEDED[pid]
            have = any(d.is_dir() and any(f.is_file() and f.stat().st_size > 1000 for f in d.rglob("*")) for d in dirs)
            # EmuDeck / RetroDECK / ES-DE keep BIOS files in one shared folder
            shared = [HOME / "Emulation/bios", HOME / "retrodeck/bios", HOME / ".var/app/net.retrodeck.retrodeck/data/bios"]
            pat = {"ps1": r"^(scph|psxonpsp|ps1_rom|openbios)", "ps2": r"(scph|ps2|bios).*\.(bin|rom0)$|^ps2",
                   "xbox": r"^(mcpx|complex|cromwell|xbox)", "switch": r"^prod\.keys$"}[pid]
            have = have or any(d.is_dir() and any(re.search(pat, f.name, re.I) for f in d.rglob("*") if f.is_file()) for d in shared)
            if pid == "switch":
                have = any((d / "prod.keys").exists() for d in dirs) or have
            if not have and (tmpl or pid in ("ps1", "ps2")):
                existing = next((d for d in dirs if d.parent.is_dir()), dirs[0])
                item["problems"].append(f"Couldn't find {what}. If its games already run, you can ignore this.")
                item["fixes"].append({"kind": "folder", "id": str(existing), "label": "Open BIOS folder"})
        item["ok"] = not item["problems"]
        out.append(item)
    return out


def fix_emulator(kind: str, ident: str) -> str:
    if kind == "flatpak":
        configured = set(re.findall(r"flatpak run (?:--\S+ )*([A-Za-z0-9._-]+)", " ".join(load_config()["emulators"].values())))
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+", ident) or ident not in set(EMU_FLATPAK.values()) | configured:
            raise RuntimeError("Unknown emulator")
        subprocess.Popen(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", ident],
                         stdout=open(DATA_DIR / "emulator-install.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
        reset_flatpaks()

        return f"Installing {ident} — this takes a minute or two"
    if kind == "core":
        import io
        import zipfile
        if not re.fullmatch(r"[a-z0-9_]+", ident):
            raise RuntimeError("Bad core name")
        dest = (HOME / ".var/app/org.libretro.RetroArch/config/retroarch/cores") if "org.libretro.RetroArch" in flatpaks() \
            else (HOME / ".config/retroarch/cores")
        dest.mkdir(parents=True, exist_ok=True)
        data = http_get(CORE_URL.format(core=ident), timeout=120, raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = f"{ident}_libretro.so"
            if name not in z.namelist():
                raise RuntimeError("Core download looked wrong")
            (dest / name).write_bytes(z.read(name))
        return f"Installed the {ident} core"
    if kind == "folder":
        p = Path(ident)
        if not str(p.resolve()).startswith(str(HOME)):
            raise RuntimeError("Bad folder")
        p.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(p)])
        return "Opened the folder - put your BIOS files there"
    raise RuntimeError("Unknown fix")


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
