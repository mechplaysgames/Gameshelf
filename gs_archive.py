"""Gameshelf: zipped ROMs (.zip and .7z) - what game is inside, and unpacking it for emulators that can't open archives.

RetroArch and mGBA open zipped cartridge games themselves, so those get the archive as it is (their saves keep the names
and places they always had). Everything else gets an unpacked copy, made the first time you play and kept for the next.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import zipfile
import zlib
from pathlib import Path

from gs_util import BIOS_RE, DATA_DIR, log, PLATFORMS

ARCHIVES = (".zip", ".7z")
UNPACKED = DATA_DIR / "unpacked"            # (not in ~/.cache: some emulators put saves next to the game)
INFO = ".gameshelf-unpacked.json"
LISTINGS = DATA_DIR / "archives.json"
CARTRIDGES = {"nes", "snes", "n64", "gb", "gbc", "gba", "genesis"}
MAX_GAMES = 30                              # more games than this in one archive: it's a collection, not a game
_LOCK = threading.Lock()
_BUSY: dict[str, threading.Lock] = {}


def is_archive(p: str | Path) -> bool:
    return Path(p).suffix.lower() in ARCHIVES


def sevenzip() -> str | None:
    return next((x for x in map(shutil.which, ("7z", "7zz", "7za", "7zr")) if x), None)


# =========================================================================== #
# What's inside
# =========================================================================== #
def _list_zip(p: Path) -> list[list]:
    with zipfile.ZipFile(p) as z:
        return [[i.filename, i.file_size, f"{i.CRC:08X}"] for i in z.infolist() if not i.is_dir()]


def _list_7z(p: Path) -> list[list] | None:
    """[[name, size, crc]], or None when this PC has nothing that can read .7z files."""
    exe = sevenzip()
    if not exe:
        return None
    r = subprocess.run([exe, "l", "-slt", "-ba", "-p", "--", str(p)], capture_output=True, text=True, errors="replace",
                       timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise OSError(f"7z couldn't read it ({r.returncode})")
    out = []
    for block in re.split(r"\n\s*\n", r.stdout):
        f = dict(ln.split(" = ", 1) for ln in block.splitlines() if " = " in ln)
        if f.get("Path") and not f.get("Attributes", "").startswith("D"):
            out.append([f["Path"], int(f.get("Size") or 0), (f.get("CRC") or "").upper()])
    return out


class Listings:
    """What's inside each archive, remembered between scans (a folder can hold thousands of them)."""

    def __init__(self, path: Path = LISTINGS):
        self.path, self.new = path, {}
        try:
            self.old = json.loads(path.read_text())
        except (OSError, ValueError):
            self.old = {}
        self.dirty = False

    def files(self, p: Path) -> list[list] | None:
        """The files inside; [] if it can't be opened; None if a tool for it is missing."""
        st = p.stat()
        sig = [st.st_size, int(st.st_mtime)]
        hit = self.old.get(str(p))
        if not hit or hit["sig"] != sig:
            try:
                files = _list_zip(p) if p.suffix.lower() == ".zip" else _list_7z(p)
            except (OSError, ValueError, zipfile.BadZipFile, subprocess.TimeoutExpired, NotImplementedError) as e:
                log("zipped ROM: couldn't look inside", p.name, "-", repr(e))
                files = []
            if files is None:
                return None
            # only what matters is kept: a disc's few files, not a texture pack's thousands
            hit = {"sig": sig, "files": files if len(files) <= 200 else []}
            self.dirty = True
        self.new[str(p)] = hit
        return hit["files"]

    def save(self):
        if not self.dirty:
            return
        keep = {k: v for k, v in self.old.items() if k not in self.new and Path(k).exists()}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({**keep, **self.new}))
            os.replace(tmp, self.path)
        except OSError as e:
            log("zipped ROMs: couldn't remember what's inside:", repr(e))


def games_in(files: list[list], platform: str) -> list[list]:
    """The files inside that are this console's games (a .cue counts, its .bin tracks don't)."""
    exts = PLATFORMS[platform][2]
    hits = [f for f in files if Path(f[0]).suffix.lower() in exts and not BIOS_RE.match(Path(f[0]).name)
            and not any(part.startswith((".", "__MACOSX")) for part in Path(f[0]).parts)]
    sheets = [f for f in hits if Path(f[0]).suffix.lower() in (".cue", ".m3u", ".gdi")]
    if sheets:
        hits = [f for f in hits if f in sheets or Path(f[0]).suffix.lower() not in (".bin", ".iso", ".img")]
    return hits


def is_game(p: Path, platform: str, listings: Listings) -> bool:
    files = listings.files(p)
    if files is None:             # no 7z on this PC: show it, and say what's missing when it's played
        return True
    hits = games_in(files, platform)
    if len(hits) > MAX_GAMES:
        log(f"zipped ROM: {p.name} holds {len(hits)} games - unpack a collection like that yourself")
        return False
    return bool(hits)


def cartridge_crc(p: Path, platform: str) -> str | None:
    """The checksum of the one game inside a .zip (it's stored there: nothing needs unpacking)."""
    if p.suffix.lower() != ".zip":
        return None
    try:
        hits = games_in(_list_zip(p), platform)
    except (OSError, zipfile.BadZipFile):
        return None
    return hits[0][2] if len(hits) == 1 else None


# =========================================================================== #
# Unpacking
# =========================================================================== #
def opens_archives(platform: str, command: str) -> bool:
    """Can this console's emulator open the archive itself? (cartridge games in RetroArch and mGBA)"""
    return platform in CARTRIDGES and bool(re.search(r"retroarch|mgba", command or "", re.I))


def folder_for(p: str | Path) -> Path:
    p = Path(p)
    return UNPACKED / f"{re.sub(r'[^A-Za-z0-9._-]+', '_', p.stem)[:60]}-{hashlib.sha1(str(p).encode()).hexdigest()[:10]}"


def _info(d: Path) -> dict:
    try:
        return json.loads((d / INFO).read_text())
    except (OSError, ValueError):
        return {}


def unpacked(p: str | Path) -> Path | None:
    """The game file of an unpacked copy that's still good, or None."""
    d = folder_for(p)
    i = _info(d)
    if not i.get("main") or not (d / i["main"]).is_file():
        return None
    try:
        st = Path(p).stat()
        if i.get("sig") != [st.st_size, int(st.st_mtime)]:
            return None                     # the archive was replaced since
    except OSError:
        pass
    if any(not (d / n).is_file() for n in i.get("files", [])):
        return None
    return d / i["main"]


def actual(p: str) -> str:
    """The file an emulator was really given for this game: the unpacked copy of an archive, or the file itself."""
    return str(unpacked(p) or p) if p and is_archive(p) else p


def _best(files: list[Path], platform: str) -> Path:
    exts = PLATFORMS[platform][2]
    return min(files, key=lambda f: (exts.index(f.suffix.lower()), "[!]" not in f.name, not re.search(r"\((USA|World)", f.name),
                                     int(m.group(1)) if (m := re.search(r"(?:dis[ck]|cd)\s*(\d+)", f.name, re.I)) else 0,      # disc 1 first
                                     -f.stat().st_size, f.name))


def _extract(p: Path, dest: Path):
    if p.suffix.lower() == ".zip":
        with zipfile.ZipFile(p) as z:
            for n in z.namelist():
                if n.startswith(("/", "\\")) or ".." in Path(n.replace("\\", "/")).parts:
                    raise RuntimeError(f"{p.name} has an unsafe file name in it, so it wasn't unpacked")
            try:
                z.extractall(dest)
                return
            except NotImplementedError:      # a newer zip method: 7z may know it
                pass
            except (zipfile.BadZipFile, zlib.error, EOFError) as e:
                raise RuntimeError(f"{p.name} is damaged: {e}") from e
            except RuntimeError as e:        # what zipfile raises for a password
                raise RuntimeError(f"{p.name} needs a password, so Gameshelf can't unpack it") from e
    exe = sevenzip()
    if not exe:
        raise RuntimeError(f"Gameshelf needs 7z to unpack {p.name}. Install the 7zip package, or unpack the file yourself.")
    r = subprocess.run([exe, "x", "-y", "-p", f"-o{dest}", "--", str(p)], capture_output=True, text=True, errors="replace",
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"{p.name} couldn't be unpacked: it's damaged or needs a password")
    root = dest.resolve()
    for f in dest.rglob("*"):
        if f.is_symlink() or root not in f.resolve().parents:
            raise RuntimeError(f"{p.name} has an unsafe file in it, so it wasn't unpacked")


def prepare(p: str | Path, platform: str, note=lambda msg: None) -> Path:
    """The unpacked game file, unpacking it first if needed. Raises RuntimeError in plain words when it can't."""
    p = Path(p)
    with _LOCK:
        lock = _BUSY.setdefault(str(p), threading.Lock())
    with lock:
        ready = unpacked(p)
        if ready:
            return ready
        if not p.is_file():
            raise RuntimeError(f"Can't find {p}")
        try:
            listed = _list_zip(p) if p.suffix.lower() == ".zip" else _list_7z(p)
        except (OSError, zipfile.BadZipFile, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"{p.name} is damaged: it can't be opened") from e
        size = sum(f[1] for f in listed or [])
        UNPACKED.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(UNPACKED).free
        if size + (1 << 30) > free and size > (50 << 20):
            raise RuntimeError(f"Unpacking {p.name} needs {size / 1e9:.1f} GB, and only {free / 1e9:.1f} GB is free on your home drive")
        note(f"Unpacking {p.stem} - only the first time")
        t = time.monotonic()
        d = folder_for(p)
        tmp = UNPACKED / f".{d.name}.{secrets.token_hex(3)}"
        tmp.mkdir()
        try:
            try:
                _extract(p, tmp)
            except OSError as e:
                raise RuntimeError(f"{p.name} couldn't be unpacked: {e.strerror or e}") from e
            files = [f for f in tmp.rglob("*") if f.is_file()]
            names = {str(f.relative_to(tmp)) for f in files}
            hits = [tmp / n for n, *_ in games_in([[n, 0, ""] for n in sorted(names)], platform)]
            if not hits:
                raise RuntimeError(f"There's no {PLATFORMS[platform][0]} game inside {p.name}")
            discs = [f for f in hits if re.search(r"(?:dis[ck]|cd)\s*\d", f.name, re.I)]
            lists = [f for f in hits if f.suffix.lower() == ".m3u"]
            if len(discs) > 1 and not lists and ".m3u" in PLATFORMS[platform][2]:
                kind = _best(discs, platform).suffix
                main = tmp / f"{p.stem}.m3u"
                main.write_text("\n".join(str(f.relative_to(tmp)) for f in sorted(discs) if f.suffix == kind) + "\n")
                files.append(main)
            else:
                main = _best(lists or hits, platform)
                if len(files) == 1 and main.stem != p.stem:       # one file: name it like the archive, so saves match it
                    new = main.with_name(p.stem + main.suffix)
                    main.rename(new)
                    main, files = new, [new]
            st = p.stat()
            (tmp / INFO).write_text(json.dumps({"from": str(p), "sig": [st.st_size, int(st.st_mtime)], "main": str(main.relative_to(tmp)),
                                                "files": sorted(str(f.relative_to(tmp)) for f in files)}))
            if d.exists():                    # an older copy: anything an emulator added there (saves) moves over
                mine = set(_info(d).get("files", [])) | {INFO}
                for f in [x for x in d.rglob("*") if x.is_file() and str(x.relative_to(d)) not in mine]:
                    to = tmp / f.relative_to(d)
                    to.parent.mkdir(parents=True, exist_ok=True)
                    if not to.exists():
                        shutil.move(str(f), to)
                shutil.rmtree(d)
            os.replace(tmp, d)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        log(f"unpacked {p.name} in {time.monotonic() - t:.1f} s")
        return unpacked(p) or d / main.relative_to(tmp)


def copies() -> list[dict]:
    """Unpacked copies that hold nothing but what was unpacked (safe to throw away: they're made again when needed)."""
    out = []
    for d in UNPACKED.iterdir() if UNPACKED.is_dir() else []:
        i = _info(d) if d.is_dir() and not d.name.startswith(".") else {}
        if not i:
            continue
        extra = {str(f.relative_to(d)) for f in d.rglob("*") if f.is_file()} - set(i.get("files", [])) - {INFO}
        if not extra:
            out.append({"path": str(d), "title": Path(i["from"]).stem, "from": i["from"]})
    return out
