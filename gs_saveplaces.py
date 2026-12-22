"""Gameshelf: where emulators beyond DuckStation, PCSX2 and RPCS3 keep a game's saves (used by the save vault, gs_vault).

- Dolphin: GameCube saves as single files (GC/USA/Card A/01-GALE-….gci) or whole memory cards (.raw); Wii saves in the
  Wii's own storage (Wii/title/00010000/<game code>)
- PPSSPP: PSP/SAVEDATA/<disc ID>… folders
- Ryujinx: bis/user/save/<number>/ folders; each one says inside which game it belongs to
- RetroArch, mGBA and melonDS: files named after the game file (Zelda (USA).srm)

A "system" is a console together with how its emulator stores saves: "gc", "wii", "psp", "switch", "retroarch", "beside".
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import struct
from pathlib import Path

from gs_archive import actual
from gs_util import HOME, log

VAR = HOME / ".var/app"
EMULATORS = {          # what to look for in the command: (name, Flatpak id)
    "dolphin": ("Dolphin", "org.DolphinEmu.dolphin-emu"), "ppsspp": ("PPSSPP", "org.ppsspp.PPSSPP"),
    "ryujinx": ("Ryujinx", "io.github.ryubing.Ryujinx"), "retroarch": ("RetroArch", "org.libretro.RetroArch"),
    "mgba": ("mGBA", "io.mgba.mGBA"), "melonds": ("melonDS", "net.kuribo64.melonDS"),
}
SAVE_FILES = {".srm", ".sav", ".rtc", ".eep", ".fla", ".sra", ".mpk", ".dsv", ".mcr", ".mcd", ".nv", ".bkr", ".brm", ".sa1", ".sa2"}


def emulator(platform: str, cfg: dict | None = None) -> dict | None:
    """{id, kind: flatpak|native, exe} of the emulator this console uses, if it's one this file knows."""
    from gs_emu import emulator_command  # noqa: PLC0415
    try:
        toks = shlex.split(emulator_command(platform, cfg))
    except ValueError:
        return None
    if not toks:
        return None
    if toks[0] == "flatpak":
        app = next((t for t in toks[2:] if not t.startswith("-")), "")
        hit = next((k for k, v in EMULATORS.items() if v[1].lower() == app.lower() or k in app.lower()), None)
        return {"id": hit, "kind": "flatpak", "app": app, "exe": None} if hit else None
    name = os.path.basename(toks[0]).lower()
    hit = next((k for k in EMULATORS if k in name), None)
    return {"id": hit, "kind": "native", "app": None, "exe": shutil.which(toks[0]) or toks[0]} if hit else None


def system_of(platform: str | None, cfg: dict | None = None) -> str | None:
    e = emulator(platform, cfg) if platform else None
    if not e:
        return None
    if e["id"] == "dolphin":
        return platform if platform in ("gc", "wii") else None
    return {"ppsspp": "psp", "ryujinx": "switch", "retroarch": "retroarch", "mgba": "beside", "melonds": "beside"}[e["id"]]


# =========================================================================== #
# Which game is it
# =========================================================================== #
def dolphin_id(path: str) -> str:
    """The six-character game code (GALE01) from a GameCube or Wii disc image."""
    p = Path(path)
    try:
        with open(p, "rb") as f:
            magic = f.read(4)
            at = {b"RVZ\x01": 0x58, b"WIA\x01": 0x58, b"CISO": 0x8000, b"WBFS": 0x200}.get(magic, 0)
            f.seek(at)
            code = f.read(6)
    except OSError:
        return ""
    return code.decode() if re.fullmatch(rb"[A-Z0-9]{6}", code) else ""


def psp_id(path: str) -> str:
    from gs_identify import disc_serial  # noqa: PLC0415
    p = Path(path)
    try:
        if p.suffix.lower() == ".pbp":
            from gs_emu import _sfo  # noqa: PLC0415
            with open(p, "rb") as f:
                head = f.read(16)
                if head[:4] != b"\0PBP":
                    return ""
                start, end = struct.unpack_from("<II", head, 8)
                f.seek(start)
                return str(_sfo(f.read(min(end - start, 1 << 20))).get("DISC_ID") or "")
        return (disc_serial(p, "psp") or "").replace("-", "")
    except (OSError, struct.error, ValueError, IndexError):
        return ""


def game_id(system: str, g: dict, launch: dict) -> str:
    f = actual(launch.get("file") or "")
    if system in ("gc", "wii"):
        return dolphin_id(f)
    if system == "psp":
        return psp_id(f)
    if system == "switch":
        m = re.search(r"\[(0100[0-9A-F]{12})\]", launch.get("file") or "", re.I)
        return m.group(1).upper() if m else ""
    return ""


def stems(launch: dict) -> set[str]:
    """What save files of this game are called (without the ending)."""
    out = set()
    for f in [launch.get("file"), *(launch.get("discs") or [])]:
        if f:
            out |= {Path(f).stem.lower(), Path(actual(f)).stem.lower()}
    return out


def owns(system: str, item: str, launch: dict, gid: str) -> bool:
    """Is this save this game's own, going by its name? (`item`: the last part of its key)"""
    if system == "gc":
        return bool(gid) and bool(re.match(rf"[0-9A-Z]{{2}}-{re.escape(gid[:4])}-", item, re.I))
    if system == "wii":
        return bool(gid) and item.lower() == gid[:4].encode().hex()
    if system == "psp":
        return bool(gid) and item.upper().startswith(gid.upper())
    if system in ("retroarch", "beside"):
        low = item.lower()
        return any(low.startswith(s + ".") for s in stems(launch)) and Path(low).suffix in SAVE_FILES
    return False                              # Switch: the folder's name is only a number (see switch_game)


def shared(system: str, key: str) -> bool:
    return system == "gc" and key.lower().endswith(".raw")


# =========================================================================== #
# Where the saves are
# =========================================================================== #
def _conf(path: Path) -> dict[str, str]:
    """RetroArch's `key = "value"` settings."""
    try:
        return {m.group(1): m.group(2) for m in re.finditer(r'^\s*(\w+)\s*=\s*"?(.*?)"?\s*$', path.read_text(errors="replace"), re.M)}
    except OSError:
        return {}


def _first(*dirs: Path) -> Path:
    return next((d for d in dirs if d.is_dir()), dirs[0])


def _dolphin(e: dict) -> tuple[Path, dict]:
    """(its data folder, its settings)"""
    from gs_emu import ini_read  # noqa: PLC0415
    if e["kind"] == "flatpak":
        data, conf = VAR / e["app"] / "data/dolphin-emu", VAR / e["app"] / "config/dolphin-emu"
    else:
        exe = Path(e["exe"])
        if (exe.parent / "portable.txt").exists():
            data = conf = exe.parent / "User"
        elif (HOME / ".dolphin-emu").is_dir():
            data = conf = HOME / ".dolphin-emu"
        else:
            data, conf = HOME / ".local/share/dolphin-emu", HOME / ".config/dolphin-emu"
    ini = next((c for c in (conf / "Dolphin.ini", data / "Config/Dolphin.ini") if c.exists()), None)
    return data, ini_read(ini) if ini else {}


def places(system: str, platform: str, launch: dict, cfg: dict | None = None) -> tuple[dict[str, Path], list[tuple[str, Path]]]:
    """({key: folder}, [(key/name, path)]): the save folders and every save in them that could be this game's."""
    e = emulator(platform, cfg)
    if not e:
        return {}, []
    try:
        return {"gc": _gc, "wii": _wii, "psp": _psp, "switch": _switch, "retroarch": _retroarch, "beside": _beside}[system](e, launch, platform)
    except OSError as err:
        log("save vault: couldn't read the save folder:", repr(err))
        return {}, []


def _under(key: str, root: Path, want, depth: int = 3) -> list[tuple[str, Path]]:
    """Files below a folder that `want` says yes to."""
    out, stack = [], [(root, 0)]
    while stack:
        d, n = stack.pop()
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.name.startswith("."):
                continue
            if p.is_dir() and n < depth:
                stack.append((p, n + 1))
            elif p.is_file() and want(p):
                out.append((f"{key}/{p.relative_to(root).as_posix()}", p))
    return sorted(out)


def _gc(e, launch, platform):
    data, ini = _dolphin(e)
    core = ini.get("Core", {})
    roots, items = {"gc": data / "GC"}, []
    raw_on = {s for s in "AB" if core.get(f"Slot{s}") == "1"}              # 1: a whole memory card, 8: single files (the default)
    items += _under("gc", data / "GC", lambda p: p.suffix.lower() == ".gci"
                    or (p.suffix.lower() == ".raw" and any(p.name.startswith(f"MemoryCard{s}") for s in raw_on)))
    for s in "AB":
        if core.get(f"GCIFolder{s}Path"):
            roots[f"gc-folder{s.lower()}"] = d = Path(core[f"GCIFolder{s}Path"])
            items += _under(f"gc-folder{s.lower()}", d, lambda p: p.suffix.lower() == ".gci")
        if s in raw_on and core.get(f"Memcard{s}Path"):
            c = Path(core[f"Memcard{s}Path"])
            roots[f"gc-card{s.lower()}"] = c.parent
            base = re.sub(r"\.(USA|EUR|JAP|JPN|DEV)$", "", c.stem, flags=re.I)        # Dolphin keeps one per region
            items += [(f"gc-card{s.lower()}/{p.name}", p) for p in sorted(c.parent.glob("*.raw")) if p.is_file() and p.stem.startswith(base)]
    return roots, items


def _wii(e, launch, platform):
    data, ini = _dolphin(e)
    nand = Path(ini.get("General", {}).get("NANDRootPath") or data / "Wii")
    root = nand / "title/00010000"
    return {"wii": root}, [(f"wii/{p.name}", p) for p in sorted(root.iterdir()) if (p / "data").is_dir()] if root.is_dir() else []


def _psp(e, launch, platform):
    if e["kind"] == "flatpak":
        base = VAR / e["app"] / "config/ppsspp"
    else:
        base = _first(HOME / ".config/ppsspp", Path(e["exe"]).parent / "memstick")
    moved = next((f for f in (base / "PSP/SYSTEM/memstick_dir.txt", base / "memstick_dir.txt") if f.exists()), None)
    if moved and moved.read_text(errors="replace").strip():
        base = Path(moved.read_text(errors="replace").strip())
    root = base / "PSP/SAVEDATA"
    return {"psp": root}, [(f"psp/{p.name}", p) for p in sorted(root.iterdir()) if p.is_dir() and not p.name.startswith(".")] if root.is_dir() else []


def _ryujinx(e) -> Path:
    if e["kind"] == "flatpak":
        return VAR / e["app"] / "config/Ryujinx"
    portable = Path(e["exe"]).parent / "portable"
    return portable if portable.is_dir() else HOME / ".config/Ryujinx"


def switch_game(folder: Path) -> str:
    """The game a Switch save folder belongs to: its ID is the first thing in the folder's ExtraData file."""
    for n in ("ExtraData0", "ExtraData1"):
        try:
            with open(folder / n, "rb") as f:
                b = f.read(8)
            if len(b) == 8 and any(b):
                return f"{struct.unpack('<Q', b)[0]:016X}"
        except OSError:
            pass
    return ""


def _switch(e, launch, platform):
    root = _ryujinx(e) / "bis/user/save"
    return {"switch": root}, [(f"switch/{p.name}", p) for p in sorted(root.iterdir())
                              if p.is_dir() and re.fullmatch(r"[0-9a-f]{16}", p.name, re.I)] if root.is_dir() else []


def _retroarch(e, launch, platform):
    base = VAR / e["app"] / "config/retroarch" if e["kind"] == "flatpak" else HOME / ".config/retroarch"
    exe = Path(e["exe"] or "/")
    if e["kind"] == "native" and exe.suffix.lower() == ".appimage" and Path(f"{exe}.home/.config/retroarch").is_dir():
        base = Path(f"{exe}.home/.config/retroarch")
    c = _conf(base / "retroarch.cfg")
    d = c.get("savefile_directory", "default")
    if d == "" or c.get("savefiles_in_content_dir") == "true":
        return _next_to_game("retroarch", launch)
    root = base / "saves" if d == "default" else Path(os.path.expanduser(d.replace(":", str(base), 1) if d.startswith(":") else d))
    return {"retroarch": root}, _under("retroarch", root, lambda p: p.suffix.lower() in SAVE_FILES)


def _beside(e, launch, platform):
    if e["id"] == "mgba":
        base = VAR / e["app"] / "config/mgba" if e["kind"] == "flatpak" else HOME / ".config/mgba"
        m = re.search(r"^savegamePath=(.+)$", _text(base / "config.ini"), re.M)
    else:
        base = VAR / e["app"] / "config/melonDS" if e["kind"] == "flatpak" else HOME / ".config/melonDS"
        m = re.search(r"""^SaveFilePath\s*=\s*["'](.+?)["']\s*$""", _text(base / "melonDS.toml"), re.M) \
            or re.search(r"^SaveFilePath=(.+)$", _text(base / "melonDS.ini"), re.M)
    if m:
        root = Path(os.path.normpath(base / os.path.expanduser(m.group(1).strip())))
        return {"beside": root}, _under("beside", root, lambda p: p.suffix.lower() in SAVE_FILES, depth=0)
    return _next_to_game("beside", launch)


def _text(p: Path) -> str:
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def _next_to_game(key: str, launch: dict) -> tuple[dict[str, Path], list[tuple[str, Path]]]:
    f = launch.get("file") or ""
    if not f:
        return {}, []
    roots = {key: Path(f).parent}
    if actual(f) != f:
        roots[f"{key}-unpacked"] = Path(actual(f)).parent
    return roots, [(f"{k}/{p.name}", p) for k, d in roots.items() if d.is_dir() for p in sorted(d.iterdir())
                   if p.is_file() and owns("beside", p.name, launch, "")]
