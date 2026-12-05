"""Gameshelf: Emulators: health check and fixes, widescreen/HD settings."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import struct
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (DATA_DIR, flatpaks, HOME, http_get, load_config, PLATFORMS, reset_flatpaks, retroarch_core)
from gs_db import (set_extra)
from gs_identify import (iso_read_file)
from gs_steam import (running_cmdlines)
from gs_online import (DB_REF)

if TYPE_CHECKING:
    from gs_db import DB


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


# ---------- widescreen & HD in emulators ----------
EMU_DISPLAY = {   # emulator: (name, config files to try, flatpak id, consoles)
    "pcsx2": ("PCSX2", [".var/app/net.pcsx2.PCSX2/config/PCSX2/inis/PCSX2.ini", ".config/PCSX2/inis/PCSX2.ini"], "net.pcsx2.PCSX2", ["ps2"]),
    "duckstation": ("DuckStation", [".var/app/org.duckstation.DuckStation/config/duckstation/settings.ini",
                                    ".local/share/duckstation/settings.ini"], "org.duckstation.DuckStation", ["ps1"]),
    "dolphin": ("Dolphin", [".var/app/org.DolphinEmu.dolphin-emu/config/dolphin-emu/GFX.ini", ".config/dolphin-emu/GFX.ini"],
                "org.DolphinEmu.dolphin-emu", ["gc", "wii"]),
}


def ini_get(text: str, section: str, key: str) -> str | None:
    sec = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
        elif sec == section and "=" in s and s.split("=", 1)[0].strip().lower() == key.lower():
            return s.split("=", 1)[1].strip()
    return None


def ini_set(text: str, section: str, key: str, value: str) -> str:
    lines, sec, done, last_in_sec = text.splitlines(), None, False, None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
            if sec == section:
                last_in_sec = i
        elif sec == section:
            if s:
                last_in_sec = i
            if "=" in s and s.split("=", 1)[0].strip().lower() == key.lower():
                lines[i] = f"{key} = {value}"
                done = True
                break
    if not done:
        if last_in_sec is None:
            lines += ["", f"[{section}]", f"{key} = {value}"]
        else:
            lines.insert(last_in_sec + 1, f"{key} = {value}")
    return "\n".join(lines) + "\n"


def emu_display_state() -> list[dict]:
    out = []
    emus = " ".join(load_config().get("emulators", {}).values()).lower()
    for k, (name, files, fpid, consoles) in EMU_DISPLAY.items():
        f = next((HOME / x for x in files if (HOME / x).exists()), None)
        used = fpid.lower() in emus or k in emus
        if not f and not used:
            continue
        t = f.read_text(errors="ignore") if f else ""
        if k == "pcsx2":
            ws, sc = ini_get(t, "EmuCore", "EnableWideScreenPatches"), ini_get(t, "EmuCore/GS", "upscale_multiplier")
        elif k == "duckstation":
            ws, sc = ini_get(t, "GPU", "WidescreenHack"), ini_get(t, "GPU", "ResolutionScale")
        else:
            ws, sc = ini_get(t, "Settings", "wideScreenHack"), ini_get(t, "Settings", "InternalResolution")
        try:
            scale = int(float(sc)) if sc else 1
        except ValueError:
            scale = 1
        out.append({"emu": k, "name": name, "consoles": [PLATFORMS[c][0] for c in consoles], "found": bool(f),
                    "widescreen": (ws or "").lower() == "true", "scale": scale})
    return out


def set_emu_display(emu: str, widescreen: bool, scale: int):
    if emu not in EMU_DISPLAY:
        raise RuntimeError("Unknown emulator")
    name, files, fpid, _ = EMU_DISPLAY[emu]
    if any(fpid.lower() in c.lower() or f"/{emu}" in c.lower() for c in running_cmdlines()):
        raise RuntimeError(f"Close {name} first, then try again.")
    f = next((HOME / x for x in files if (HOME / x).exists()), None)
    if not f:
        raise RuntimeError(f"Start {name} once so it creates its settings, then try again.")
    scale = max(1, min(8, int(scale)))
    t = f.read_text(errors="ignore")
    bak = f.with_name(f.name + ".gameshelf-bak")
    if not bak.exists():
        bak.write_text(t)
    if emu == "pcsx2":
        t = ini_set(t, "EmuCore", "EnableWideScreenPatches", "true" if widescreen else "false")
        t = ini_set(t, "EmuCore", "EnableNoInterlacingPatches", "true" if widescreen else "false")
        t = ini_set(t, "EmuCore/GS", "upscale_multiplier", str(scale))
    elif emu == "duckstation":
        t = ini_set(t, "GPU", "WidescreenHack", "true" if widescreen else "false")
        t = ini_set(t, "Display", "AspectRatio", "16:9" if widescreen else "Auto (Game Native)")
        t = ini_set(t, "GPU", "ResolutionScale", str(scale))
        t = ini_set(t, "GPU", "PGXPEnable", "true" if scale > 1 else ini_get(t, "GPU", "PGXPEnable") or "false")
    else:
        t = ini_set(t, "Settings", "wideScreenHack", "True" if widescreen else "False")
        t = ini_set(t, "Settings", "AspectRatio", "1" if widescreen else "0")
        t = ini_set(t, "Settings", "InternalResolution", str(scale))
    f.write_text(t)
    return emu_display_state()


def ps2_game_settings_file(g: dict) -> Path | None:
    """PCSX2 per-game settings file: gamesettings/<SERIAL>_<CRC>.ini (CRC = XOR of the boot ELF's 32-bit words)."""
    L = json.loads(g.get("launch") or "{}")
    rom = Path(L.get("file") or "")
    if rom.suffix.lower() not in (".iso", ".bin", ".img") or not rom.exists():
        return None
    cnf = iso_read_file(rom, "SYSTEM.CNF", 4096) or b""
    m = re.search(rb"BOOT2\s*=\s*cdrom0?:\\?\\?([A-Z0-9_.]+)", cnf, re.I)
    if not m:
        return None
    elf_name = m.group(1).decode()
    elf = iso_read_file(rom, elf_name, 64 * 1024 * 1024)
    if not elf:
        return None
    n = len(elf) // 4
    crc = 0
    for w in struct.unpack_from(f"<{n}I", elf):
        crc ^= w
    serial = re.sub(r"^([A-Z]{4})_(\d{3})\.(\d{2}).*", r"\1-\2\3", elf_name.upper())
    for base in (".var/app/net.pcsx2.PCSX2/config/PCSX2", ".config/PCSX2"):
        if (HOME / base).is_dir():
            return HOME / base / "gamesettings" / f"{serial}_{crc:08X}.ini"
    return None


def set_ps2_game_widescreen(g: dict, mode: str) -> str:
    f = ps2_game_settings_file(g)
    if not f:
        raise RuntimeError("This works for PS2 games stored as .iso files, with PCSX2 set up.")
    t = f.read_text(errors="ignore") if f.exists() else ""
    if mode == "default":
        lines = [ln for ln in t.splitlines() if not re.match(r"\s*(EnableWideScreenPatches|EnableNoInterlacingPatches)\s*=", ln)]
        t = "\n".join(lines) + "\n"
    else:
        on = "true" if mode == "on" else "false"
        t = ini_set(t, "EmuCore", "EnableWideScreenPatches", on)
        t = ini_set(t, "EmuCore", "EnableNoInterlacingPatches", on)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(t)
    set_extra(DB_REF[0], g["id"], ps2_widescreen=mode)
    return mode
