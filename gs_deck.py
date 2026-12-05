"""Gameshelf: Steam Deck edition: EmuDeck/SteamOS paths and the Game Mode app tile."""

from __future__ import annotations

from pathlib import Path
import itertools
import os
import re
import shutil

from gs_util import (
    battery_saver_on,
    DATA_DIR,
    edition,
    flatpaks,
    HERE,
    HOME,
    in_game_mode,
    load_config,
    on_battery,
    on_deck_hardware,
    PLATFORMS,
    update_config,
    VERSION,
)
from gs_sources import (steam_roots)
from gs_tools import (is_gameshelf_tile, read_kv, shortcut_appid, steam_launch, steam_running, write_kv)


# =========================================================================== #
# ---------- EmuDeck / SteamOS ----------
EMUDECK_DIRS = {"psx": "ps1", "ps1": "ps1", "ps2": "ps2", "ps3": "ps3", "psp": "psp", "nes": "nes", "snes": "snes", "sfc": "snes",
                "n64": "n64", "gb": "gb", "gbc": "gbc", "gba": "gba", "nds": "nds", "n3ds": "3ds", "3ds": "3ds", "gc": "gc",
                "gamecube": "gc", "wii": "wii", "switch": "switch", "genesis": "genesis", "megadrive": "genesis",
                "dreamcast": "dreamcast", "xbox": "xbox", "xbox360": "x360"}


def emulation_roots() -> list[Path]:
    """EmuDeck/RetroDECK folders on the internal drive and on SD cards / external drives."""
    roots = [HOME / "Emulation", HOME / "retrodeck"]
    media = Path("/run/media")
    if media.is_dir():
        roots += list(media.glob("*/Emulation")) + list(media.glob("*/*/Emulation")) + list(media.glob("*/retrodeck")) + list(media.glob("*/*/retrodeck"))
    return [r for r in dict.fromkeys(roots) if r.is_dir()]


def emudeck_rom_folders() -> list[dict]:
    out = []
    for root in emulation_roots():
        for d in sorted((root / "roms").glob("*")) if (root / "roms").is_dir() else []:
            pid = EMUDECK_DIRS.get(d.name.lower())
            if not pid or pid not in PLATFORMS or not d.is_dir():
                continue
            exts = set(PLATFORMS[pid][2]) | {".zip", ".7z", ".chd", ".m3u"}
            has = any(f.is_file() and f.suffix.lower() in exts for f in itertools.islice(d.rglob("*"), 4000))
            if has:
                out.append({"path": str(d), "type": "roms", "platform": pid})
    return out


APPIMAGE_EMUS = [   # (console, file-name pattern in ~/Applications, command)
    ("ps2", r"pcsx2", '"{app}" -batch -fullscreen -- {rom}'), ("ps3", r"rpcs3", '"{app}" --no-gui {rom}'),
    ("ps1", r"duckstation", '"{app}" -batch -fullscreen {rom}'), ("switch", r"ryujinx|ryubing", '"{app}" {rom}'),
    ("3ds", r"azahar|lime3ds|citra", '"{app}" {rom}'), ("xbox", r"xemu", '"{app}" -full-screen -dvd_path {rom}'),
    ("x360", r"xenia", '"{app}" {rom}'), ("psp", r"ppsspp", '"{app}" {rom}'), ("nds", r"melonds", '"{app}" -f {rom}'),
    ("gc", r"dolphin", '"{app}" -b -e {rom}'), ("wii", r"dolphin", '"{app}" -b -e {rom}'),
]


def appimage_emulators() -> dict[str, str]:
    found = {}
    for d in (HOME / "Applications", HOME / "AppImages", HOME / "Emulation/tools"):
        for f in sorted(d.glob("*.AppImage")) if d.is_dir() else []:
            for pid, pat, tmpl in APPIMAGE_EMUS:
                if pid not in found and re.search(pat, f.name, re.I):
                    found[pid] = tmpl.replace("{app}", str(f))
    return found


def chromium_available() -> bool:
    if any(shutil.which(x) for x in ("chromium-browser", "chromium", "google-chrome-stable", "google-chrome", "brave-browser", "microsoft-edge")):
        return True
    return bool({"org.chromium.Chromium", "com.google.Chrome", "io.github.ungoogled_software.ungoogled_chromium",
                 "com.brave.Browser", "com.microsoft.Edge"} & flatpaks())


# ---------- Game Mode app (a Steam shortcut for Gameshelf itself) ----------
def deck_art_dir() -> Path:
    for d in (HERE / "deck", DATA_DIR / "deck-art"):
        if d.is_dir():
            return d
    return HERE / "deck"


def add_gameshelf_to_steam() -> dict:
    """Adds 'Gameshelf' to Steam (Library → Non-Steam) with artwork, so it opens fullscreen from Game Mode."""
    if steam_running():
        raise RuntimeError("steam-running")
    users = []
    for root in steam_roots():
        users += [d for d in (root / "userdata").glob("*") if d.name.isdigit() and d.name != "0" and (d / "config").is_dir()]
    if not users:
        raise RuntimeError("Couldn't find your Steam user folder. Open Steam once, then try again.")
    exe, launch = steam_launch("open --couch --wait")
    uid = shortcut_appid(exe, "Gameshelf")
    art = deck_art_dir()
    entry = {"appid": uid, "AppName": "Gameshelf", "Exe": exe, "StartDir": f'"{HOME}"',
             "icon": str(art / "icon.png") if (art / "icon.png").exists() else "", "ShortcutPath": "",
             "LaunchOptions": launch, "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0,
             "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0, "FlatpakAppID": "",
             "tags": {"0": "Gameshelf app"}}
    for u in users:
        cfgdir = u / "config"
        f = cfgdir / "shortcuts.vdf"
        existing = {}
        if f.exists():
            try:
                existing = read_kv(f.read_bytes())[0].get("shortcuts", {})
            except Exception:  # noqa: BLE001
                raise RuntimeError("Couldn't read Steam's shortcut list, so nothing was changed") from None
            bak = cfgdir / "shortcuts.vdf.gameshelf-backup"
            if not bak.exists():
                shutil.copy2(f, bak)
        keep = [v for v in existing.values() if isinstance(v, dict) and not is_gameshelf_tile(v)]
        f.write_bytes(write_kv({"shortcuts": {str(i): v for i, v in enumerate(keep + [entry])}}))
        grid = cfgdir / "grid"
        grid.mkdir(exist_ok=True)
        for src, name in (("capsule.png", f"{uid}p.png"), ("wide.png", f"{uid}.png"), ("hero.png", f"{uid}_hero.png"), ("logo.png", f"{uid}_logo.png")):
            if (art / src).exists():
                shutil.copy2(art / src, grid / name)
    update_config(deck_shortcut=True)
    return {"users": len(users), "appid": uid}


def deck_setup(apply_folders=True) -> dict:
    """First-run defaults for the Steam Deck edition (also used by the installer)."""
    cfg = load_config()
    done = {}
    if apply_folders:
        have = {os.path.realpath(os.path.expanduser(f.get("path", ""))) for f in cfg.get("folders", [])}
        new = [f for f in emudeck_rom_folders() if os.path.realpath(f["path"]) not in have]
        if new:
            update_config(folders=cfg.get("folders", []) + new)
            done["rom_folders"] = len(new)
    emus = dict(cfg.get("emulators") or {})
    added = 0
    for pid, tmpl in appimage_emulators().items():
        if not emus.get(pid):
            emus[pid] = tmpl
            added += 1
    if added:
        update_config(emulators=emus)
        done["emulators"] = added
    if cfg.get("battery_saver") is None:
        update_config(battery_saver=True)
    pd = dict(cfg.get("perf_defaults") or {})
    if pd.get("gamescope"):          # Game Mode already runs inside gamescope
        pd["gamescope"] = False
        update_config(perf_defaults=pd)
    update_config(deck_init=VERSION)
    return done


def deck_status() -> dict:
    cfg = load_config()
    return {"edition": edition(), "deck_hardware": on_deck_hardware(), "game_mode": in_game_mode(), "on_battery": on_battery(),
            "battery_saver": battery_saver_on(), "shortcut": bool(cfg.get("deck_shortcut")), "chromium": chromium_available(),
            "emulation_roots": [str(r) for r in emulation_roots()], "emudeck_folders": emudeck_rom_folders(),
            "appimage_emulators": appimage_emulators(), "steam_running": steam_running()}
