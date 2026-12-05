"""Gameshelf: Duplicates, non-games, drop-in folder, emulator display, co-op, profiles, cloud saves, recap, planner, health check, sharing."""

from __future__ import annotations

from datetime import date as _date, datetime, timedelta as _td
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time
from typing import TYPE_CHECKING

from gs_util import (
    ACTIVE_PROFILE,
    clean_rom_title,
    DATA_DIR,
    HOME,
    http_get,
    load_config,
    log,
    norm,
    PLATFORMS,
    PROFILE_FIELDS,
    update_config,
    which_any,
)
from gs_identify import (iso_read_file)
from gs_sources import (steam_store_cache)
from gs_tools import (BACKUP_DIR, PlaytimeWatcher, running_cmdlines)
from gs_system import (emulator_health)
from gs_view import (grouped, IMAGE_TYPES, public)
from gs_insights import (game_paths, notify, path_bytes, set_extra)
from gs_features import (fmtm)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher
    from gs_sources import Library


# =========================================================================== #
# 1.9: duplicates, non-games, drop-in folder, emulator widescreen/HD, co-op tags,
#      profiles, cloud save copies, weekly recap
# =========================================================================== #
def _trash(p: Path) -> bool:
    gio = shutil.which("gio")
    if gio:
        return subprocess.call([gio, "trash", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    try:
        shutil.rmtree(p) if p.is_dir() else p.unlink()
        return True
    except OSError:
        return False


# ---------- duplicates ----------
def find_duplicates(db: "DB") -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for g in db.all("installed=1"):
        if g["source"] not in ("rom", "folder", "manual"):
            continue
        ex = json.loads(g.get("extra") or "{}")
        if ex.get("dup_ok"):
            continue
        if g["source"] == "rom":
            name = (ex.get("rom_id") or {}).get("name") or g["title"]
            key = f"rom:{ex.get('pid', '')}:{norm(clean_rom_title(name))}"
        else:
            key = "pc:" + norm((ex.get("original") or {}).get("title") or g["title"])
        groups.setdefault(key, []).append(g)
    out = []
    for key, lst in groups.items():
        if len(lst) < 2:
            continue
        items = []
        for g in lst:
            ex = json.loads(g.get("extra") or "{}")
            size = (ex.get("size") or {}).get("bytes")
            if size is None:
                size = sum(path_bytes(p) for p in game_paths(g))
            items.append({"id": g["id"], "title": g["title"], "path": g.get("path"), "bytes": size, "source": g["source"],
                          "store": g["store"], "playtime": g.get("playtime") or 0, "last_played": g.get("last_played") or 0,
                          "hidden": bool(g.get("hidden")), "cover": public(g)["cover"],
                          "name": Path(g.get("path") or "").name, "identified": bool((ex.get("rom_id") or {}).get("name"))})
        keep = max(items, key=lambda x: (x["playtime"], x["last_played"], x["identified"], not x["hidden"], -len(x["name"])))
        out.append({"key": key, "title": keep["title"], "items": items, "keep": keep["id"],
                    "extra_bytes": sum(x["bytes"] for x in items if x["id"] != keep["id"])})
    return sorted(out, key=lambda x: -x["extra_bytes"])


def duplicate_action(db: "DB", ids: list[str], action: str) -> dict:
    allowed = {x["id"] for grp in find_duplicates(db) for x in grp["items"]}
    shared = PlaytimeWatcher.shared_dirs(db.all("installed=1"))
    done = failed = freed = 0
    for gid in ids:
        g = db.get(gid)
        if not g or gid not in allowed:
            failed += 1
            continue
        if action == "hide":
            db.update(gid, hidden=1)
            done += 1
        elif action == "keep":
            set_extra(db, gid, dup_ok=True)
            done += 1
        elif action == "trash":
            paths = game_paths(g)
            if not paths or any(str(p).lower().rstrip("/") + "/" in shared or Path(p) == HOME for p in paths):
                failed += 1           # never throw away a folder that holds other games
                continue
            size = sum(path_bytes(p) for p in paths)
            if all(_trash(p) for p in paths):
                with db.lock:
                    db.c.execute("DELETE FROM games WHERE id=?", (gid,))
                    db.c.commit()
                freed += size
                done += 1
            else:
                failed += 1
    return {"done": done, "failed": failed, "freed": freed, "trash": bool(shutil.which("gio"))}


# ---------- things that aren't games ----------
NON_GAME_RE = re.compile(
    r"(?i)^(?:epic games(?: store| launcher)?|ea(?: app| desktop)?|origin|ubisoft connect|uplay|battle\.?net|gog galaxy(?: \d)?|"
    r"itch(?:\.io)?(?: app)?|amazon games(?: app)?|rockstar games launcher|xbox app|steamworks common redistributables|"
    r"steam linux runtime.*|proton(?: \d.*| experimental| easyanticheat runtime| battleye runtime)?|borderless gaming|lossless scaling|"
    r"wallpaper engine.*|soundpad|special k|reshade|ds4windows|vortex|mod organizer.*|nexus mods app|playnite|"
    r"heroic(?: games launcher)?|lutris|bottles|game ?jolt client|steamvr|ludusavi|protonup-qt|"
    r"retroarch|pcsx2|dolphin(?: emulator)?|duckstation|ppsspp|rpcs3|xemu|xenia(?: canary)?|cemu|ryujinx|yuzu|"
    r"melonds|mgba|flycast|azahar|lime3ds|shadps4|vita3k|es-de|emulationstation.*|emudeck|retrodeck)$"
    r"|\b(?:soundtrack|original soundtrack|ost|artbook|art book|dedicated server|sdk|benchmark|mod tools|level editor|"
    r"redistributables?|demo launcher)\b|\beditor$")


def is_non_game(g: dict) -> bool:
    if NON_GAME_RE.search(g["title"].strip()):
        return True
    if g["source"] == "steam" and g.get("steam_appid"):
        t = (steam_store_cache().get(str(g["steam_appid"])) or {}).get("type")
        return t in (3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15)     # not games, demos (1), mods (2) or betas (13)
    return False


def hide_non_games(db: "DB") -> int:
    if load_config().get("auto_hide_nongames") is False:
        return 0
    n = 0
    for g in db.all("hidden=0"):
        ex = json.loads(g.get("extra") or "{}")
        if ex.get("nongame_checked"):
            continue
        hide = is_non_game(g)
        set_extra(db, g["id"], nongame_checked=True, **({"auto_hidden": True} if hide else {}))
        if hide:
            db.update(g["id"], hidden=1)
            n += 1
    if n:
        log(f"hid {n} launchers/tools that aren't games")
    return n


# ---------- drop-in folder ----------
UNIQUE_EXT = {".z64": "n64", ".n64": "n64", ".v64": "n64", ".gba": "gba", ".gb": "gb", ".gbc": "gbc", ".nes": "nes",
              ".sfc": "snes", ".smc": "snes", ".nds": "nds", ".3ds": "3ds", ".cci": "3ds", ".cia": "3ds", ".xci": "switch",
              ".nsp": "switch", ".nsz": "switch", ".xcz": "switch", ".gen": "genesis", ".md": "genesis", ".smd": "genesis",
              ".gdi": "dreamcast", ".cdi": "dreamcast", ".wbfs": "wii", ".gcm": "gc", ".gcz": "gc", ".wad": "wii", ".nup": "switch2"}
DISC_EXT = {".iso", ".bin", ".img", ".cue", ".chd", ".rvz", ".cso", ".pbp", ".m3u", ".ciso"}


def detect_console(p: Path) -> str | None:
    ext = p.suffix.lower()
    if ext in UNIQUE_EXT:
        return UNIQUE_EXT[ext]
    try:
        if ext == ".cue":
            m = re.search(r'FILE\s+"([^"]+)"', p.read_text(errors="ignore"), re.I)
            return detect_console(p.parent / m.group(1)) or "ps1" if m and (p.parent / m.group(1)).exists() else "ps1"
        if ext == ".m3u":
            first = next((ln.strip() for ln in p.read_text(errors="ignore").splitlines() if ln.strip() and not ln.startswith("#")), "")
            return detect_console(p.parent / first) if first and (p.parent / first).exists() else None
        with open(p, "rb") as f:
            head = f.read(0x80)
            if ext == ".rvz" or head[:4] == b"RVZ\x01" or head[:4] == b"WIA\x01":
                f.seek(0x58)
                dh = f.read(0x40)
                head = dh
            if head[0x1C:0x20] == b"\xC2\x33\x9F\x3D":
                return "gc"
            if head[0x18:0x1C] == b"\x5D\x1C\x9E\xA3":
                return "wii"
            if ext == ".chd" and head[:8] == b"MComprHD":
                f.seek(0x30)
                meta_off = struct.unpack(">Q", f.read(8))[0]
                f.seek(meta_off)
                tag = f.read(4)
                return {b"CHGD": "dreamcast", b"DVD ": "ps2", b"CHCD": "ps1", b"CHTR": "ps1", b"CHT2": "ps1"}.get(tag)
            if ext == ".pbp":
                return "psp"
            if ext == ".cso":
                return "ps2" if p.stat().st_size > 1_200_000_000 else "psp"
            for off, kind in ((0x10000, "xiso"), (0x18310000, "xbox"), (0xFDA0000, "x360"), (0x2090000, "x360")):
                f.seek(off)
                if f.read(20) == b"MICROSOFT*XBOX*MEDIA":
                    if kind != "xiso":
                        return kind
                    root = struct.unpack("<I", f.read(4))[0]
                    f.seek(off - 0x10000 + root * 2048)
                    d = f.read(65536).lower()
                    return "x360" if b"default.xex" in d else "xbox"
        if iso_read_file(p, "PS3_DISC.SFB", 64):
            return "ps3"
        if iso_read_file(p, "UMD_DATA.BIN", 64):
            return "psp"
        cnf = iso_read_file(p, "SYSTEM.CNF", 4096) or b""
        if b"BOOT2" in cnf:
            return "ps2"
        if b"BOOT" in cnf:
            return "ps1"
    except (OSError, struct.error):
        return None
    return None


class DropFolder:
    def __init__(self, db: "DB", lib: "Library", launcher: "Launcher"):
        self.db, self.lib, self.launcher, self.seen, self.failed = db, lib, launcher, {}, {}

    @staticmethod
    def folder() -> Path | None:
        d = load_config().get("drop") or {}
        if not d.get("enabled"):
            return None
        p = Path(os.path.expanduser(d.get("path") or str(HOME / "Games" / "Drop Here")))
        p.mkdir(parents=True, exist_ok=True)
        return p

    def rom_folder(self, pid: str) -> Path | None:
        for f in load_config().get("folders", []):
            if f.get("type") == "roms" and f.get("platform") == pid:
                return Path(os.path.expanduser(f["path"]))
        return None

    def tick(self):
        root = self.folder()
        if not root:
            return
        added = []
        for p in sorted(root.iterdir()):
            if p.name.startswith(".") or not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in UNIQUE_EXT and ext not in DISC_EXT and ext not in (".zip", ".7z"):
                continue
            st = p.stat()
            sig = (st.st_size, st.st_mtime)
            if self.seen.get(p) != sig or time.time() - st.st_mtime < 15:      # still downloading/copying
                self.seen[p] = sig
                continue
            self.seen.pop(p, None)
            if self.failed.get(p) == sig:          # already told you about this one
                continue
            try:
                added.append(self.handle(p))
            except Exception as e:  # noqa: BLE001
                self.failed[p] = sig
                log("drop folder:", p.name, e)
                self.launcher.note(f"Couldn't add {p.name}: {e}")
                notify("Gameshelf couldn't add a game", f"{p.name}: {e}")
        added = [a for a in added if a]
        if added:
            self.lib.scan()
            self.launcher.note("Added " + ", ".join(added[:3]) + (f" and {len(added) - 3} more" if len(added) > 3 else ""))
            notify("Gameshelf added new games", "\n".join(added[:5]))

    def handle(self, p: Path) -> str | None:
        import tempfile
        if p.suffix.lower() in (".zip", ".7z"):
            with tempfile.TemporaryDirectory(dir=p.parent, prefix=".gameshelf-") as tmp:
                out = Path(tmp)
                if p.suffix.lower() == ".zip":
                    import zipfile
                    with zipfile.ZipFile(p) as z:
                        if any(n.startswith("/") or ".." in Path(n).parts for n in z.namelist()):
                            raise RuntimeError("unsafe archive")
                        z.extractall(out)
                else:
                    sz = shutil.which("7z") or shutil.which("7za")
                    if not sz:
                        raise RuntimeError("7z isn't installed, so .7z files can't be opened")
                    if subprocess.call([sz, "x", "-y", f"-o{out}", str(p)], stdout=subprocess.DEVNULL) != 0:
                        raise RuntimeError("couldn't unpack it")
                files = [f for f in out.rglob("*") if f.is_file()]
                main = sorted([f for f in files if f.suffix.lower() in (".cue", ".m3u", ".gdi")] or
                              [f for f in files if f.suffix.lower() in UNIQUE_EXT or f.suffix.lower() in DISC_EXT],
                              key=lambda f: -f.stat().st_size)
                if not main:
                    raise RuntimeError("no game file inside")
                pid = detect_console(main[0])
                dest = self.rom_folder(pid) if pid else None
                if not dest:
                    raise RuntimeError(f"no {PLATFORMS[pid][0] if pid else 'matching'} ROM folder is set up in Settings → Game folders"
                                       if pid else "couldn't tell which console it's for")
                if len(files) == 1:
                    target = dest / files[0].name
                    if target.exists():
                        raise RuntimeError(f"{target.name} is already in {dest.name}")
                    shutil.move(str(files[0]), target)
                else:
                    target = dest / p.stem
                    if target.exists():
                        raise RuntimeError(f"{p.stem} is already in {dest.name}")
                    src = main[0].parent
                    target.mkdir(parents=True)
                    for child in src.iterdir():           # move what's inside, not the temporary folder itself
                        shutil.move(str(child), target / child.name)
            _trash(p)
            return f"{clean_rom_title(p.stem)} ({PLATFORMS[pid][0]})"
        pid = detect_console(p)
        dest = self.rom_folder(pid) if pid else None
        if not dest:
            raise RuntimeError(f"no {PLATFORMS[pid][0]} ROM folder is set up in Settings → Game folders" if pid
                               else "couldn't tell which console it's for")
        if p.suffix.lower() == ".cue":       # bring its .bin tracks along, in their own folder
            tracks = [p.parent / m for m in re.findall(r'FILE\s+"([^"]+)"', p.read_text(errors="ignore"), re.I)]
            target = dest / p.stem
            target.mkdir(parents=True, exist_ok=False)
            for t in [p, *tracks]:
                if t.exists():
                    shutil.move(str(t), target / t.name)
        else:
            target = dest / p.name
            if target.exists():
                raise RuntimeError(f"{p.name} is already in {dest.name}")
            shutil.move(str(p), target)
        return f"{clean_rom_title(p.stem)} ({PLATFORMS[pid][0]})"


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


DB_REF: list = [None]


# ---------- co-op & age info from Steam ----------
def steam_features(d: dict) -> dict:
    cats = {c.get("id") for c in d.get("categories") or []}
    feats = []
    if 39 in cats or (24 in cats and 9 in cats):
        feats.append("local_coop")
    if 37 in cats or (24 in cats and 39 not in cats and 9 not in cats):
        feats.append("local_pvp")
    if 38 in cats or 48 in cats:
        feats.append("online_coop")
    if 28 in cats:
        feats.append("controller")
    genres = {x.get("description", "").lower() for x in d.get("genres") or []}
    desc = set((d.get("content_descriptors") or {}).get("ids") or [])
    try:
        age = int(d.get("required_age") or 0)
    except (TypeError, ValueError):
        age = 0
    mature = age >= 16 or bool(desc & {1, 3, 4, 5}) or bool(genres & {"violent", "gore", "sexual content", "nudity"})
    return {"features": feats, "age": age, "mature": mature, "t": int(time.time())}


def game_features(ex: dict) -> list[str]:
    f = set((ex.get("steamf") or {}).get("features") or [])
    for k, on in (ex.get("features_manual") or {}).items():
        f.add(k) if on else f.discard(k)
    return sorted(f)


def is_mature(g: dict, ex: dict | None = None) -> bool:
    ex = ex if ex is not None else json.loads(g.get("extra") or "{}")
    if ex.get("kids_ok"):
        return False
    if ex.get("kids_hidden"):
        return True
    return bool((ex.get("steamf") or {}).get("mature"))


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
    for it in items:
        r = rows.get(it["id"]) or {}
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


# ---------- cloud copies of save backups (rclone) ----------
CLOUD_REMOTE = "gameshelf-cloud"
CLOUD_STATE = {"state": "", "msg": "", "t": 0.0}


def rclone_bin() -> str | None:
    p = shutil.which("rclone")
    if p:
        return p
    local = DATA_DIR / "bin" / "rclone"
    return str(local) if local.exists() else None


def ensure_rclone() -> str:
    p = rclone_bin()
    if p:
        return p
    import io
    import zipfile
    data = http_get("https://downloads.rclone.org/rclone-current-linux-amd64.zip", timeout=300, raw=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.endswith("/rclone"))
        (DATA_DIR / "bin").mkdir(parents=True, exist_ok=True)
        (DATA_DIR / "bin" / "rclone").write_bytes(z.read(name))
    os.chmod(DATA_DIR / "bin" / "rclone", 0o755)
    return str(DATA_DIR / "bin" / "rclone")


def cloud_info() -> dict:
    c = load_config().get("cloud") or {}
    rc = rclone_bin()
    connected = False
    if rc:
        try:
            connected = f"{CLOUD_REMOTE}:" in subprocess.run([rc, "listremotes"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"provider": c.get("provider"), "connected": connected, "last": c.get("last"), "auto": c.get("auto", True),
            "job": CLOUD_STATE if time.time() - CLOUD_STATE["t"] < 900 else None, "rclone": bool(rc)}


def cloud_connect(provider: str):
    if provider not in ("drive", "dropbox", "onedrive"):
        raise RuntimeError("Pick Google Drive, Dropbox or OneDrive")
    CLOUD_STATE.update(state="connecting", msg="Opening your browser to sign in…", t=time.time())

    def run():
        try:
            rc = ensure_rclone()
            subprocess.call([rc, "config", "delete", CLOUD_REMOTE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            r = subprocess.run([rc, "config", "create", CLOUD_REMOTE, provider], capture_output=True, text=True, timeout=600,
                               stdin=subprocess.DEVNULL)
            if r.returncode == 0 and cloud_info()["connected"]:
                update_config(cloud={**(load_config().get("cloud") or {}), "provider": provider, "auto": True})
                CLOUD_STATE.update(state="done", msg="Connected", t=time.time())
                cloud_upload(wait=True)
            else:
                CLOUD_STATE.update(state="failed", msg=(r.stderr or r.stdout)[-300:] or "Sign-in didn't finish", t=time.time())
        except Exception as e:  # noqa: BLE001
            CLOUD_STATE.update(state="failed", msg=str(e), t=time.time())
    threading.Thread(target=run, daemon=True).start()
    return cloud_info()


_CLOUD_TIMER: list = [None]


def cloud_upload(wait=False, delay=0):
    """Copy ~/Games/Save Backups to the cloud (only new/changed files move)."""
    if not cloud_info()["connected"] or not BACKUP_DIR.exists():
        return {"ok": False}

    def run():
        CLOUD_STATE.update(state="uploading", msg="Uploading save backups…", t=time.time())
        r = subprocess.run([rclone_bin(), "copy", str(BACKUP_DIR), f"{CLOUD_REMOTE}:Gameshelf Save Backups", "--transfers", "4"],
                           capture_output=True, text=True, timeout=3600)
        if r.returncode == 0:
            update_config(cloud={**(load_config().get("cloud") or {}), "last": int(time.time())})
            CLOUD_STATE.update(state="done", msg="Save backups are in the cloud", t=time.time())
        else:
            CLOUD_STATE.update(state="failed", msg=r.stderr[-300:], t=time.time())
            log("cloud upload failed:", r.stderr[-300:])
    if delay:
        if _CLOUD_TIMER[0]:
            _CLOUD_TIMER[0].cancel()
        _CLOUD_TIMER[0] = threading.Timer(delay, run)
        _CLOUD_TIMER[0].daemon = True
        _CLOUD_TIMER[0].start()
    elif wait:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


# ---------- weekly recap ----------
def weekly_recap(db: "DB", force=False) -> dict | None:
    now = datetime.now()
    week = now.strftime("%G-W%V")
    cfg = load_config()
    if not force and (cfg.get("recap") is False or now.weekday() != 6 or now.hour < 18 or cfg.get("recap_last") == week):
        return None
    monday = (_date.today() - _td(days=_date.today().weekday())).isoformat()
    with db.lock:
        rows = db.c.execute("SELECT game_id, SUM(minutes) FROM play_log WHERE day>=? GROUP BY game_id ORDER BY 2 DESC", (monday,)).fetchall()
    total = sum(m for _, m in rows)
    top = db.get(rows[0][0]) if rows else None
    sales = [w for w in db.wish_all() if w.get("price") is not None and w.get("retail") and w["price"] < w["retail"] - 0.01]
    news = [g for g in db.all("hidden=0") if (((json.loads(g.get("extra") or "{}").get("news") or {}).get("items") or [{}])[0].get("date") or 0)
            > time.time() - 7 * 86400]
    lines = []
    if total:
        lines.append(f"You played {fmtm(total)} this week" + (f", mostly {top['title']}" if top else "") +
                     (f" ({len(rows)} games)" if len(rows) > 1 else "") + ".")
    else:
        lines.append("No games played this week.")
    if sales:
        lines.append(f"{len(sales)} game{'s' if len(sales) > 1 else ''} on your wishlist {'are' if len(sales) > 1 else 'is'} on sale: "
                     + ", ".join(w["title"] for w in sales[:3]) + ("…" if len(sales) > 3 else ""))
    if news:
        lines.append(f"News for {len(news)} of your games: " + ", ".join(g["title"] for g in news[:3]) + ("…" if len(news) > 3 else ""))
    recap = {"title": "Your week in games", "lines": lines, "minutes": total, "week": week}
    if not force:
        update_config(recap_last=week)
        notify(recap["title"], "\n".join(lines))
    return recap



# =========================================================================== #
# 1.10: backlog planner, library health check, shareable collection page
# =========================================================================== #
def weekly_minutes(db: "DB") -> tuple[int, bool]:
    """Your usual play time per week (last 4 weeks), and whether it's a guess."""
    today = _date.today()
    with db.lock:
        first = db.c.execute("SELECT MIN(day) FROM play_log").fetchone()[0]
        total = db.c.execute("SELECT SUM(minutes) FROM play_log WHERE day>=?", ((today - _td(days=27)).isoformat(),)).fetchone()[0] or 0
    if not first:
        return 300, True
    days = min(28, (today - _date.fromisoformat(first)).days + 1)
    if days < 7 or total < 60:
        return 300, True
    return max(60, round(total / days * 7)), False


def plan_ids() -> list[str]:
    return list((load_config().get("plans") or {}).get(ACTIVE_PROFILE[0], []))


def plan_save(ids: list[str]):
    plans = load_config().get("plans") or {}
    plans[ACTIVE_PROFILE[0]] = list(dict.fromkeys(ids))
    update_config(plans=plans)


def plan_get(db: "DB") -> dict:
    weekly, guess = weekly_minutes(db)
    items, cum = [], 0
    for gid in plan_ids():
        g = db.get(gid)
        if not g:
            continue
        ov = overlay_profile(db, [public(g)])
        if not ov:
            continue
        pg = ov[0]
        ex = json.loads(g.get("extra") or "{}")
        est = round(float(ex["plan_hours"]) * 60) if ex.get("plan_hours") else (round(ex["hltb"]["main"] * 60) if (ex.get("hltb") or {}).get("main") else None)
        played = pg.get("playtime") or 0
        rem = max(0, est - played) if est else None
        if rem is not None:
            cum += rem
        items.append({**{k: pg.get(k) for k in ("id", "title", "cover", "platform", "store", "installed", "status", "last_played")},
                      "played": played, "est": est, "est_custom": bool(ex.get("plan_hours")), "remaining": rem,
                      "progress": min(0.99, played / est) if est else None,
                      "done_by": (_date.today() + _td(days=round(cum / weekly * 7))).isoformat() if rem is not None else None,
                      "hltb_id": (ex.get("hltb") or {}).get("id")})
    return {"items": items, "weekly": weekly, "weekly_guess": guess, "total_remaining": cum,
            "unknown": sum(1 for i in items if i["est"] is None)}


# ---------- health check ----------
def health_check(db: "DB") -> dict:
    issues = []
    games = db.all("installed=1 AND hidden=0")
    missing, crashed, nocover, exe_games = [], [], [], []
    for g in games:
        L = json.loads(g.get("launch") or "{}")
        ex = json.loads(g.get("extra") or "{}")
        f = L.get("file")
        if g["source"] in ("folder", "manual", "rom") and L.get("type") in ("file", "rom") and f and not Path(f).exists():
            missing.append(g)
        if f and f.lower().endswith((".exe", ".msi", ".bat")):
            exe_games.append(g)
        le = ex.get("last_exit") or {}
        if le.get("code") not in (0, None) and (le.get("seconds") or 999) < 60 and le.get("time", 0) >= (g.get("last_played") or 0) - 120:
            crashed.append(g)
        if not g.get("cover") and g.get("meta") in ("notfound", "done"):
            nocover.append(g)
    brief = lambda lst: [{"id": g["id"], "title": g["title"], "path": json.loads(g.get("launch") or "{}").get("file") or g.get("path")} for g in lst]   # noqa: E731
    if missing:
        drives = {Path(json.loads(g.get("launch") or "{}").get("file", "/")).parts[1:3] for g in missing}
        issues.append({"kind": "missing", "level": "error", "title": f"{len(missing)} game file{'s are' if len(missing) > 1 else ' is'} missing",
                       "detail": "Gameshelf can't find the file these games start from. If they're on a drive that isn't plugged in, "
                                 "plug it in and rescan. Otherwise point Gameshelf to the file, or hide the game." + (" " if len(drives) else ""),
                       "games": brief(missing), "actions": ["locate", "hide"]})
    for e in emulator_health(db):
        if not e["ok"]:
            issues.append({"kind": "emulator", "level": "warn" if all("BIOS" in p or "ignore" in p for p in e["problems"]) else "error",
                           "title": f"{e['name']}: " + e["problems"][0].split(". ")[0], "detail": " · ".join(e["problems"][1:]),
                           "games": [], "fixes": e["fixes"], "platform": e["platform"], "count": e["games"]})
    if exe_games and not which_any("umu-run"):
        issues.append({"kind": "umu", "level": "error", "title": "umu-run isn't installed",
                       "detail": f"{len(exe_games)} Windows games need it to start. Bazzite includes it: run 'ujust update' or reinstall umu-launcher.",
                       "games": brief(exe_games[:8])})
    if crashed:
        issues.append({"kind": "crashed", "level": "warn", "title": f"{len(crashed)} game{'s' if len(crashed) > 1 else ''} closed with an error last time",
                       "detail": "Troubleshoot reads their logs and suggests a fix.", "games": brief(crashed), "actions": ["troubleshoot"]})
    if nocover:
        issues.append({"kind": "cover", "level": "info", "title": f"{len(nocover)} game{'s have' if len(nocover) > 1 else ' has'} no cover",
                       "detail": "Pick one with Change cover.", "games": brief(nocover[:40]), "actions": ["cover"]})
    upd = [g for g in games if (lambda x: x.get("gh_latest") and x.get("gh_latest") != x.get("gh_tag"))(json.loads(g.get("extra") or "{}"))]
    if upd:
        issues.append({"kind": "update", "level": "info", "title": f"{len(upd)} recomp{'s have' if len(upd) > 1 else ' has'} an update",
                       "detail": "Open the game and click Update.", "games": brief(upd), "actions": ["open"]})
    return {"issues": issues, "checked": len(games), "t": int(time.time())}


# ---------- shareable collection page ----------
def _thumb_data_uri(path: str, width=220) -> str | None:
    """A small JPEG of a local cover, so the page stays a single, light file."""
    import base64
    import tempfile
    p = Path(path)
    if not p.is_file():
        return None
    try:
        from PIL import Image          # noqa: F401
        import io
        im = Image.open(p).convert("RGB")
        im.thumbnail((width, width * 2))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:  # noqa: BLE001
        pass
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "t.jpg"
        for cmd in ([shutil.which("magick"), str(p), "-resize", f"{width}x", "-quality", "78", str(out)],
                    [shutil.which("convert"), str(p), "-resize", f"{width}x", "-quality", "78", str(out)],
                    [shutil.which("ffmpeg"), "-loglevel", "error", "-y", "-i", str(p), "-vf", f"scale={width}:-2", "-q:v", "5", str(out)]):
            if cmd[0] and subprocess.call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20) == 0 and out.exists():
                return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()
    if p.stat().st_size < 150_000:
        return f"data:{IMAGE_TYPES.get(p.suffix.lower(), 'image/jpeg')};base64," + base64.b64encode(p.read_bytes()).decode()
    return None


def build_share_page(db: "DB", opts: dict) -> dict:
    scope = opts.get("scope") or "installed"
    show_hours, show_ratings = opts.get("hours", True), opts.get("ratings", True)
    name = (opts.get("name") or active_profile().get("name") or "My").strip()[:40]
    pool = [g for g in db.all("hidden=0") if scope == "all" or g.get("installed")]
    rows = []
    for k, lst in grouped(pool).items():
        g = lst[0]
        ex = json.loads(g.get("extra") or "{}")
        if ex.get("share_hide"):
            continue
        ov = overlay_profile(db, [public(g)])
        if not ov:
            continue
        pg = ov[0]
        cover = None
        if g.get("cover") and not str(g["cover"]).startswith("http"):
            cover = _thumb_data_uri(g["cover"])
        if not cover and g.get("steam_appid"):
            cover = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{g['steam_appid']}/library_600x900.jpg"
        if not cover and str(g.get("cover") or "").startswith("http"):
            cover = g["cover"]
        rows.append({"t": pg["title"], "p": pg.get("platform") or "PC", "s": pg.get("store") or "", "c": cover,
                     "h": round((pg.get("playtime") or 0) / 60, 1) if show_hours else None,
                     "r": (pg.get("rating") or 0) if show_ratings else 0, "y": pg.get("year"),
                     "f": bool(pg.get("favorite")), "st": pg.get("status") or ""})
    rows.sort(key=lambda r: r["t"].lower())
    stats = {"games": len(rows), "platforms": len({r["p"] for r in rows}), "hours": round(sum(r["h"] or 0 for r in rows)) if show_hours else None}
    data = json.dumps({"name": name, "games": rows, "stats": stats, "made": _date.today().isoformat()}).replace("</", "<\\/")
    html = SHARE_TEMPLATE.replace("__DATA__", data).replace("__TITLE__", html_escape(f"{name}'s games" if name != "My" else "My games"))
    out = Path(os.path.expanduser(opts.get("path") or str(HOME / "Games" / "My Gameshelf.html")))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return {"path": str(out), "games": len(rows), "bytes": out.stat().st_size}


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


SHARE_TEMPLATE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>
:root{--bg:#0a0c10;--panel:#11141b;--panel2:#171b24;--line:#232937;--text:#e9ecf3;--mute:#8a93a6;--accent:#ff7a45;--accent2:#ffb38f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
header{padding:42px 28px 22px;background:radial-gradient(1200px 300px at 20% -10%,#ff7a4533,transparent),radial-gradient(900px 300px at 90% 0,#7a5cff22,transparent)}
.brand{display:flex;align-items:center;gap:10px;color:var(--mute);font-weight:700;font-size:13px;letter-spacing:.5px;text-transform:uppercase}
.brand i{width:20px;height:20px;border-radius:6px;background:conic-gradient(from 200deg,var(--accent),#ffcf6b,#ff4f7b,var(--accent))}
h1{font-size:clamp(30px,5vw,48px);margin:12px 0 18px;letter-spacing:-.5px}
.stats{display:flex;gap:28px;flex-wrap:wrap}.stats b{display:block;font-size:26px}.stats span{color:var(--mute);font-size:13px}
.bar{position:sticky;top:0;z-index:5;background:#0a0c10ee;backdrop-filter:blur(10px);padding:12px 28px;border-bottom:1px solid var(--line);display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.bar input{flex:1;min-width:200px;background:var(--panel2);border:1px solid var(--line);border-radius:11px;padding:10px 13px;color:var(--text);font:inherit;outline:none}
.chip{padding:7px 12px;border-radius:20px;background:var(--panel2);color:#c9cfdb;font-size:13px;cursor:pointer;user-select:none;white-space:nowrap}
.chip.on{background:#ff7a4530;color:var(--accent2)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:18px 14px;padding:22px 28px 60px}
.card{min-width:0}.poster{aspect-ratio:2/3;border-radius:11px;overflow:hidden;background:var(--panel2);position:relative;box-shadow:0 8px 24px #0006}
.poster img{width:100%;height:100%;object-fit:cover;display:block}
.ph{position:absolute;inset:0;display:flex;align-items:flex-end;padding:10px;font-weight:800;font-size:14px;line-height:1.15;background:linear-gradient(160deg,#2a3550,#120f1c)}
.fav{position:absolute;top:7px;right:7px;background:#000a;color:#ffcf6b;border-radius:20px;padding:1px 7px;font-size:12px}
.name{font-weight:650;font-size:13.5px;margin-top:7px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{color:var(--mute);font-size:12px;display:flex;justify-content:space-between;gap:6px}.stars{color:#ffcf6b;letter-spacing:1px}
footer{color:var(--mute);font-size:12px;text-align:center;padding:0 0 40px}.empty{color:var(--mute);padding:40px 28px}
</style></head><body>
<header><div class="brand"><i></i>Gameshelf</div><h1 id="h"></h1><div class="stats" id="st"></div></header>
<div class="bar"><input id="q" placeholder="Search games…"><span id="chips" style="display:flex;gap:6px;flex-wrap:wrap"></span></div>
<div class="grid" id="g"></div><footer id="ft"></footer>
<script>
const D=__DATA__;const $=s=>document.querySelector(s),esc=s=>(s??"").toString().replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let plat=null;$("#h").textContent=D.name==="My"?"My games":D.name+"'s games";
$("#st").innerHTML=`<div><b>${D.stats.games}</b><span>games</span></div><div><b>${D.stats.platforms}</b><span>platforms</span></div>`+(D.stats.hours!=null?`<div><b>${D.stats.hours.toLocaleString()}</b><span>hours played</span></div>`:"");
const counts={};D.games.forEach(g=>counts[g.p]=(counts[g.p]||0)+1);
function chips(){$("#chips").innerHTML=[["","All"],...Object.entries(counts).sort((a,b)=>b[1]-a[1]).map(([p,n])=>[p,`${p} · ${n}`])].map(([p,l])=>`<span class="chip ${(plat||"")===p?"on":""}" data-p="${esc(p)}">${esc(l)}</span>`).join("");
  document.querySelectorAll(".chip").forEach(c=>c.onclick=()=>{plat=c.dataset.p||null;chips();draw()})}
function draw(){const q=$("#q").value.trim().toLowerCase();const list=D.games.filter(g=>(!plat||g.p===plat)&&(!q||g.t.toLowerCase().includes(q)));
  $("#g").innerHTML=list.map(g=>`<div class="card"><div class="poster">${g.c?`<img loading="lazy" src="${esc(g.c)}" alt="" onerror="const d=document.createElement('div');d.className='ph';d.textContent=this.dataset.t;this.replaceWith(d)" data-t="${esc(g.t)}">`:`<div class="ph">${esc(g.t)}</div>`}${g.f?'<span class="fav">★</span>':""}</div>
   <div class="name" title="${esc(g.t)}">${esc(g.t)}</div><div class="sub"><span>${esc(g.p)}${g.y?" · "+g.y:""}</span><span>${g.r?`<span class="stars">${"★".repeat(g.r)}</span>`:g.h?g.h+" h":""}</span></div></div>`).join("")||'<div class="empty">No games match.</div>'}
$("#q").oninput=draw;chips();draw();$("#ft").textContent=`Made with Gameshelf · ${new Date(D.made+"T12:00").toLocaleDateString(undefined,{year:"numeric",month:"long",day:"numeric"})}`;
</script></body></html>"""
