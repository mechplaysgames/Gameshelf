"""Gameshelf: Working out what a ROM or game folder really is."""

from __future__ import annotations

import json
import os
import re
import struct
import zlib
import threading
import time
import urllib.request
from pathlib import Path

import gs_archive
from gs_util import (CACHE_DIR, camel_split, clean_rom_title, EXE_SKIP, http_get, norm, report)


# =========================================================================== #
# ROM identification: disc serials (PS1/PS2/PSP) and cartridge checksums
# =========================================================================== #
LRDB = "https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/"
DISC_DB = {"ps1": "Sony - PlayStation.dat", "ps2": "Sony - PlayStation 2.dat", "psp": "Sony - PlayStation Portable.dat"}
CART_DB = {"gba": "Nintendo - Game Boy Advance", "gb": "Nintendo - Game Boy", "gbc": "Nintendo - Game Boy Color",
           "n64": "Nintendo - Nintendo 64", "snes": "Nintendo - Super Nintendo Entertainment System",
           "nes": "Nintendo - Nintendo Entertainment System", "genesis": "Sega - Mega Drive - Genesis",
           "nds": "Nintendo - Nintendo DS"}
_DATS: dict[str, list[dict]] = {}
_DAT_LOCK = threading.Lock()


def load_dat(path: str) -> list[dict]:
    """Parse a clrmamepro .dat from libretro-database (cached for 30 days)."""
    with _DAT_LOCK:
        if path in _DATS:
            return _DATS[path]
        cache = CACHE_DIR / "romdb" / (re.sub(r"[^A-Za-z0-9]+", "_", path) + ".dat")
        text = ""
        if cache.exists() and time.time() - cache.stat().st_mtime < 30 * 86400:
            text = cache.read_text(errors="ignore")
        else:
            try:
                text = http_get(LRDB + urllib.parse.quote(path), timeout=90, raw=True).decode("utf-8", "ignore")
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(text)
            except Exception as e:  # noqa: BLE001
                report("rom database download failed:", path, e)
                text = cache.read_text(errors="ignore") if cache.exists() else ""
        games = []
        for block in re.split(r"\n(?=game \()", text):
            if not block.startswith("game ("):
                continue
            d = {k: v for k, v in re.findall(r'^\t(\w+) "((?:[^"\\]|\\.)*)"', block, re.M)}
            crc = re.search(r"\bcrc ([0-9A-Fa-f]{8})", block)
            if crc:
                d["crc"] = crc.group(1).upper()
            d["name"] = d.get("name") or d.get("comment") or ""
            if d["name"]:
                games.append(d)
        if games:                # (offline: try again next time, not only after a restart)
            _DATS[path] = games
        return games


def iso_read_file(path: Path, want: str, max_bytes=65536) -> bytes | None:
    """Read a small file from the root of an ISO9660 image (.iso, or raw 2352-byte .bin)."""
    with open(path, "rb") as f:
        layout = None
        for size, off in ((2048, 0), (2352, 24), (2352, 16)):
            f.seek(16 * size + off + 1)
            if f.read(5) == b"CD001":
                layout = (size, off)
                break
        if not layout:
            return None
        size, off = layout

        def sector(lba, n=1):
            out = b""
            for i in range(n):
                f.seek((lba + i) * size + off)
                out += f.read(2048)
            return out
        pvd = sector(16)
        root_lba = struct.unpack_from("<I", pvd, 156 + 2)[0]
        root_len = struct.unpack_from("<I", pvd, 156 + 10)[0]
        data = sector(root_lba, max(1, min(16, (root_len + 2047) // 2048)))
        i = 0
        while i < len(data):
            ln = data[i]
            if ln == 0:
                i = (i // 2048 + 1) * 2048
                continue
            lba = struct.unpack_from("<I", data, i + 2)[0]
            flen = struct.unpack_from("<I", data, i + 10)[0]
            nlen = data[i + 32]
            name = data[i + 33:i + 33 + nlen].decode("ascii", "ignore").split(";")[0].upper()
            if name == want.upper():
                return sector(lba, max(1, (min(flen, max_bytes) + 2047) // 2048))[:min(flen, max_bytes)]
            i += ln
    return None


def disc_serial(rom: Path, pid: str) -> str | None:
    p = rom
    if p.suffix.lower() == ".cue":       # read the first track's .bin
        m = re.search(r'FILE\s+"([^"]+)"', p.read_text(errors="ignore"), re.I)
        p = p.parent / m.group(1) if m else p
    if p.suffix.lower() not in (".iso", ".bin", ".img"):
        return None                     # .chd / .cso are compressed: we can't peek inside
    try:
        if pid == "psp":
            umd = iso_read_file(p, "UMD_DATA.BIN", 64)
            m = re.match(rb"([A-Z]{4})-?(\d{5})", umd or b"")
            return f"{m.group(1).decode()}-{m.group(2).decode()}" if m else None
        cnf = iso_read_file(p, "SYSTEM.CNF", 4096)
        m = re.search(rb"([A-Z]{4})[_-](\d{3})\.?(\d{2})", cnf or b"")
        return f"{m.group(1).decode()}-{m.group(2).decode()}{m.group(3).decode()}" if m else None
    except (OSError, struct.error):
        return None


def file_crc32(path: Path, limit=256 * 1024 * 1024) -> str | None:
    if path.stat().st_size > limit:
        return None
    crc = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            crc = zlib.crc32(chunk, crc)
    return f"{crc & 0xFFFFFFFF:08X}"


def identify_rom(g: dict) -> dict | None:
    """Exact game for a ROM file: {'name': 'Max Payne (USA)', 'serial': ..., 'description': ...}."""
    ex = json.loads(g.get("extra") or "{}")
    pid = ex.get("pid")
    L = json.loads(g.get("launch") or "{}")
    rom = Path(L.get("file") or "")
    if not pid or not rom.is_file():
        return None
    if pid in DISC_DB:
        serial = disc_serial(rom, pid)
        if serial:
            for d in load_dat(DISC_DB[pid]):
                if d.get("serial", "").upper().replace("_", "-") == serial:
                    return {**d, "serial": serial}
            return {"serial": serial}
        return None
    if pid in CART_DB and rom.suffix.lower() != ".7z":
        crc = gs_archive.cartridge_crc(rom, pid) if rom.suffix.lower() == ".zip" else file_crc32(rom)
        if crc:
            for d in load_dat(f"no-intro/{CART_DB[pid]}.dat"):
                if d.get("crc") == crc:
                    return d
    return None


# =========================================================================== #
# Folder games: read the game's own files to find out what it really is
# =========================================================================== #
GENERIC_PRODUCT = re.compile(r"bootstrap|anti-?cheat|installer|setup|crash|bugsplat|\.net|launcher helper|redistributable|"
                             r"^unity|unreal|^launcher$|^game$|updater|\beos\b|vcredist|directx|steamworks|dotnet|^main$|operating system|"
                             r"microsoft|uninstall|unins|^config|settings", re.I)
FAKE_STEAM_IDS = {"480", "218620", "0"}     # Spacewar & co: placeholders used by modified copies


def pe_version_info(path: Path) -> dict:
    """ProductName / FileDescription / CompanyName from a Windows .exe (reads only its resource section)."""
    try:
        with open(path, "rb") as f:
            h = f.read(4096)
            if h[:2] != b"MZ":
                return {}
            pe = struct.unpack_from("<I", h, 0x3C)[0]
            f.seek(pe)
            hdr = f.read(512)
            if hdr[:4] != b"PE\0\0":
                return {}
            nsec = struct.unpack_from("<H", hdr, 6)[0]
            opt = struct.unpack_from("<H", hdr, 20)[0]
            f.seek(pe + 24 + opt)
            secs = f.read(40 * nsec)
            data = b""
            for i in range(nsec):
                if secs[i * 40:i * 40 + 8].rstrip(b"\0") == b".rsrc":
                    size, ptr = struct.unpack_from("<II", secs, i * 40 + 16)
                    f.seek(ptr)
                    data = f.read(min(size, 32 << 20))
                    break
    except (OSError, struct.error):
        return {}
    out = {}
    for key in ("ProductName", "FileDescription", "CompanyName"):
        k = key.encode("utf-16-le") + b"\0\0"
        i = data.find(k)
        if i < 0:
            continue
        j = i + len(k)
        while j < len(data) - 1 and data[j:j + 2] == b"\0\0":
            j += 2
        e = j
        while e < len(data) - 1 and data[e:e + 2] != b"\0\0":
            e += 2
        v = data[j:e].decode("utf-16-le", "ignore").strip().replace("\u00ae", "").replace("\u2122", "")
        if v:
            out[key] = v
    return out


def clean_company(c: str) -> str:
    c = re.sub(r"\b(co\.?,?|ltd\.?|inc\.?|llc|gmbh|corp\.?|corporation|limited|s\.a\.|games?|studios?|entertainment)\b", " ", c or "", flags=re.I)
    return " ".join(re.sub(r"[^A-Za-z0-9 ]+", " ", c).split()).lower()


PLATFORM_HINTS = [   # words in a recomp's description -> libretro box-art collection
    (r"playstation 2|\bps2\b", "Sony - PlayStation 2"), (r"playstation 3|\bps3\b", "Sony - PlayStation 3"),
    (r"playstation portable|\bpsp\b", "Sony - PlayStation Portable"), (r"playstation|\bps1\b|\bpsx\b", "Sony - PlayStation"),
    (r"gamecube|\.gcm\b|\bG[A-Z0-9]{3}[0-9]{2}\b", "Nintendo - GameCube"), (r"nintendo 64|\bn64\b|\.z64\b", "Nintendo - Nintendo 64"),
    (r"game ?boy advance|\bgba\b", "Nintendo - Game Boy Advance"), (r"super nintendo|\bsnes\b|super famicom", "Nintendo - Super Nintendo Entertainment System"),
    (r"nintendo ds\b|\bnds\b|\bDS (?:pokemon|games?)\b", "Nintendo - Nintendo DS"), (r"xbox 360", "Microsoft - Xbox 360"),
    (r"\bxbox\b", "Microsoft - Xbox"), (r"dreamcast", "Sega - Dreamcast"), (r"\bwii\b", "Nintendo - Wii"),
]
KNOWN_PORTS = {   # well-known projects whose files don't name the game
    "opengoal": ("Jak and Daxter: The Precursor Legacy", "Sony - PlayStation 2"), "shipwright": ("The Legend of Zelda: Ocarina of Time", "Nintendo - Nintendo 64"),
    "soh": ("The Legend of Zelda: Ocarina of Time", "Nintendo - Nintendo 64"), "2ship": ("The Legend of Zelda: Majora's Mask", "Nintendo - Nintendo 64"),
    "zelda64recomp": ("The Legend of Zelda: Majora's Mask", "Nintendo - Nintendo 64"), "starship": ("Star Fox 64", "Nintendo - Nintendo 64"),
    "spaghettikart": ("Mario Kart 64", "Nintendo - Nintendo 64"), "ghostship": ("Super Mario 64", "Nintendo - Nintendo 64"),
    "sm64": ("Super Mario 64", "Nintendo - Nintendo 64"), "paperboat": ("Paper Mario", "Nintendo - Nintendo 64"),
    "banjorecomp": ("Banjo-Kazooie", "Nintendo - Nintendo 64"), "dk64recomp": ("Donkey Kong 64", "Nintendo - Nintendo 64"),
    "perfectdark": ("Perfect Dark", "Nintendo - Nintendo 64"), "sonicunleashedrecomp": ("Sonic Unleashed", "Microsoft - Xbox 360"),
    "unleashedrecomp": ("Sonic Unleashed", "Microsoft - Xbox 360"), "sotn": ("Castlevania: Symphony of the Night", "Sony - PlayStation"),
    "ctrnative": ("Crash Team Racing", "Sony - PlayStation"), "darkwatch": ("Darkwatch", "Sony - PlayStation 2"),
    "dragonageorigins": ("Dragon Age: Origins", "Microsoft - Xbox 360"), "daorecomp": ("Dragon Age: Origins", "Microsoft - Xbox 360"), "earthbound": ("EarthBound", "Nintendo - Super Nintendo Entertainment System"),
    "pokemongen1": ("Pokemon - Red Version", "Nintendo - Game Boy"), "gen1recomp": ("Pokemon - Red Version", "Nintendo - Game Boy"),
    "pokered": ("Pokemon - Red Version", "Nintendo - Game Boy"), "pokemongen2": ("Pokemon - Crystal Version", "Nintendo - Game Boy Color"),
    "gen2recomp": ("Pokemon - Crystal Version", "Nintendo - Game Boy Color"), "pokecrystal": ("Pokemon - Crystal Version", "Nintendo - Game Boy Color"),
}
_T = r"[*_]*(?P<t>[A-Z0-9][^*_,(\n]{2,70}?)[*_]*"
_E = r"(?=\s*(?:\(|,|\.\s|\.$| for | version| disc| rom|: [a-z]|\n|$))"
_ORIG_PATTERNS = [
    r"(?i:cop(?:y|ies) of):?\s+(?:the )?" + _T + _E,
    r"(?i:your)\s+" + _T + r"(?= (?i:disc image|rom|cartridge))",
    r"(?i:re-?compil(?:ation|ed)(?: runtime)? of)\s+(?:the )?" + _T + _E,
    r"(?i:ports? of)\s+(?:the )?(?:(?:PS\d|Xbox|Xbox 360|GameCube|N64|original) version of )?" + _T + _E,
    r"^[#*_ ]*" + _T + r"(?: \([^)\n]*\))?,? (?i:running natively)",
    r"(?i:native)\s+" + _T + r" (?i:for (?:windows|linux|pc))",
    _T + r" \((?i:native)",
    r"(?:\*\*|\*|_)(?P<t>[A-Z0-9][^*_\n]{2,70}?)(?:\*\*|\*|_) \((?P<p>[^,)\n]+)",   # *Title* (PS2, ...)
    r"^#\s+" + _T + r"\s+(?:[-–—]|for)\s+.*(?i:native|recomp|port|linux|windows|\bpc\b)",
]
_BAD_ORIG = re.compile(r"(?i)\b(release|version|files?|bios|image|launcher|data|assets|disc|rom)\s*$|^(?:the )?game$|^(?:your|own|this|it)\b")
ROM_EXT_SYSTEM = {".z64": "Nintendo - Nintendo 64", ".n64": "Nintendo - Nintendo 64", ".v64": "Nintendo - Nintendo 64",
                  ".gba": "Nintendo - Game Boy Advance", ".sfc": "Nintendo - Super Nintendo Entertainment System",
                  ".smc": "Nintendo - Super Nintendo Entertainment System", ".nds": "Nintendo - Nintendo DS",
                  ".iso": None, ".bin": None, ".cue": None, ".chd": None, ".rvz": "Nintendo - GameCube"}


ORIG_ALIASES = {"slycooper": "Sly Cooper and the Thievius Raccoonus", "papermario64": "Paper Mario",
                "pokemonblack": "Pokemon Black Version", "pokemonemerald": "Pokemon Emerald Version",
                "crashteamracing": "CTR - Crash Team Racing", "dragonageorigins": "Dragon Age: Origins"}


def _platform_in(text: str) -> str | None:
    return next((sysname for pat, sysname in PLATFORM_HINTS if text and re.search(pat, text, re.I)), None)


def identify_original(folder: Path) -> dict | None:
    o = _identify_original(folder)
    if o:
        o.setdefault("name", o["title"])
        o["title"] = ORIG_ALIASES.get(norm(o["title"]), o["title"])
    return o


def _identify_original(folder: Path) -> dict | None:
    """Which game a recomp / port plays: {'title': 'Ratchet & Clank', 'system': 'Sony - PlayStation 2'}."""
    texts = []
    rl = folder / "recomplauncher.json"
    if rl.exists():
        try:
            d = json.loads(rl.read_text(errors="ignore"))
            labels = [i.get("label", "") for i in d.get("inputs", []) if isinstance(i, dict)] + [(d.get("game") or {}).get("label", "")]
            texts += [l for l in labels if l]
        except (json.JSONDecodeError, OSError, AttributeError):
            pass
    for f in list(folder.glob("*.desktop"))[:2]:
        try:
            texts += re.findall(r"^(?:GenericName|Comment)=(.+)$", f.read_text(errors="ignore"), re.M)
        except OSError:
            pass
    for f in sorted([*folder.glob("README*"), *folder.glob("readme*"), *folder.glob("usr/README*"), *folder.glob("usr/bin/README*")])[:3]:
        try:
            lines = [l for l in f.read_text(errors="ignore").splitlines() if l.strip() and not l.lstrip().startswith(("<", "!", "[!", "|", "> [!"))]
            texts.append("\n".join(l.lstrip("> ") for l in lines[:16]))
        except OSError:
            pass
    blob = "\n".join(texts)
    for text in texts:
        for i, pat in enumerate(_ORIG_PATTERNS):
            for m in re.finditer(pat, text, re.M):
                t = re.sub(r"[*_`]+", "", m.group("t")).strip(" -:,!")
                t = re.sub(r"(?i)\s+(?:games?|rom|port)$", "", t).strip()
                bare = re.sub(r"(?i)\b(original|microsoft|sony|nintendo|sega|version|edition|the)\b", " ", t)
                bare = re.sub(r"(?i)playstation ?\d?|xbox(?: 360)?|gamecube|nintendo 64|n64|ps\d|dreamcast|wii|switch(?: 2)?|game ?boy(?: advance)?|\bds\b", " ", bare)
                if len(t) < 3 or _BAD_ORIG.search(t) or len(re.sub(r"[^a-z0-9]", "", bare.lower())) < 3:
                    continue                      # e.g. 'Original Xbox' is a console, not a game
                after = text[m.start(): m.end() + 60]
                sysname = _platform_in(m.groupdict().get("p") or "") or _platform_in(after)
                if i == 7 and not _platform_in(m.group("p")):
                    continue                              # *emphasis* only counts when a console follows
                multi = i == 0 and "copies" in m.group(0).lower() and bool(re.match(r"[*_]*\s*(?:,|and\b)\s*[A-Z0-9]", text[m.end():m.end() + 12]))
                return {"title": t, "system": sysname or _platform_in(blob), "multi": multi}
    for f in sorted(folder.iterdir()) if folder.is_dir() else []:   # the original's ROM / disc image sitting in the folder
        if f.is_file() and f.suffix.lower() in ROM_EXT_SYSTEM and f.stat().st_size > 1_000_000:
            t = clean_rom_title(f.stem)
            if len(norm(t)) >= 4:
                return {"title": t, "system": ROM_EXT_SYSTEM[f.suffix.lower()] or _platform_in(blob)}
    key = re.sub(r"[^a-z0-9]", "", folder.name.lower())
    for k, (t, sysname) in KNOWN_PORTS.items():
        if k in key:
            return {"title": t, "system": sysname}
    return None


def project_name(folder: Path) -> str | None:
    """A recomp's own name: 'FrightWorks: Night of 100 Frights', 'Savage Wind', 'SuperSaga'."""
    rl = folder / "recomplauncher.json"
    if rl.exists():
        try:
            n = json.loads(rl.read_text(errors="ignore")).get("name")
            if n:
                return n
        except (json.JSONDecodeError, OSError):
            pass
    for f in list(folder.glob("*.desktop"))[:1]:
        m = re.search(r"^Name=(.+)$", f.read_text(errors="ignore"), re.M)
        if m:
            n = m.group(1).strip()
            return camel_split(n) if " " not in n and re.search(r"[a-z][A-Z]", n) else n
    return None


def identify_folder(g: dict) -> dict:
    """Names, developer and Steam id found inside a game's folder."""
    folder = Path(g.get("path") or "")
    if not folder.is_dir():
        return {}
    out: dict = {"names": []}

    def walk(pattern, depth=3):
        for root, dirs, files in os.walk(folder):
            if len(Path(root).relative_to(folder).parts) >= depth:
                dirs[:] = []
            for fn in files:
                if re.fullmatch(pattern, fn, re.I):
                    yield Path(root) / fn
    for f in walk(r"steam_appid\.txt", 6):
        v = f.read_text(errors="ignore").strip()
        if v.isdigit() and v not in FAKE_STEAM_IDS:
            out["steam_appid"] = v
            break
    for f in walk(r"goggame-\d+\.info", 2):
        try:
            d = json.loads(f.read_text(errors="ignore"))
            if d.get("name"):
                out["gog_name"] = d["name"]
                out["names"].append(d["name"])
                break
        except (json.JSONDecodeError, OSError):
            pass
    for f in folder.glob("*_Data/app.info"):
        lines = [l.strip() for l in f.read_text(errors="ignore").splitlines() if l.strip()]
        if len(lines) >= 2:
            out["company"] = lines[0]
            out["names"].append(lines[1])
    exes = []
    L = json.loads(g.get("launch") or "{}")
    if str(L.get("file", "")).lower().endswith(".exe"):
        exes.append(Path(L["file"]))
    exes += [p for p in folder.glob("*.exe") if p not in exes and not EXE_SKIP.search(p.stem)]
    for exe in exes[:4]:
        v = pe_version_info(exe)
        for key in ("ProductName", "FileDescription"):
            name = re.sub(r"\s*_\s*", " ", v.get(key, "")).strip()
            if name and not GENERIC_PRODUCT.search(name) and len(name) >= 3:
                out["names"].append(name)
                if v.get("CompanyName") and not GENERIC_PRODUCT.search(v["CompanyName"]) and "epic games" not in v["CompanyName"].lower():
                    out.setdefault("company", v["CompanyName"])
                break
    pn = project_name(folder)
    if pn:
        out["names"].insert(0, pn)
        out["project"] = pn
    orig = identify_original(folder)
    if orig:
        out["original"] = orig
    seen, names = set(), []
    for n in out["names"]:
        if norm(n) and norm(n) not in seen:
            seen.add(norm(n)); names.append(n)
    out["names"] = names
    return out
