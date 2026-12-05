#!/usr/bin/env python3
"""
Gameshelf - one library for every game on your PC.

Finds games automatically from Steam, Heroic (Epic / GOG / Amazon), Lutris, your own game
folders (Windows .exe games, native Linux games, AppImages, recomps) and ROM folders, then
fills in covers, artwork and info. Click Play and it launches the right way for each one.

  gameshelf            open the library window (starts the background service if needed)
  gameshelf serve      run the background service in the foreground (for debugging)
  gameshelf scan       rescan all sources once and exit
"""

from __future__ import annotations

import difflib
import hashlib
import itertools
import html as htmlmod
import json
import os
import re
import secrets
import shlex
import shutil
import sqlite3
import struct
import subprocess
import zlib
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date as _date, datetime, timedelta as _td
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.11.0"
UPDATE_REPO = "mechplaysgames/Gameshelf"
APP = "Gameshelf"
HOME = Path.home()
HERE = Path(__file__).resolve().parent
CONF_DIR = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "gameshelf"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local/share")) / "gameshelf"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "gameshelf"
CONFIG_FILE = CONF_DIR / "config.json"
DB_FILE = DATA_DIR / "library.db"
LOG_FILE = DATA_DIR / "gameshelf.log"
PORT = int(os.environ.get("GAMESHELF_PORT", "8766"))
UA = f"Gameshelf/{VERSION} (personal game library; +https://github.com)"


def log(*a):
    msg = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(msg, flush=True)


# =========================================================================== #
# Small helpers
# =========================================================================== #
def norm(s: str) -> str:
    """Normalise a title for matching: lower-case, no symbols/editions/articles."""
    s = re.sub(r"'s\b", "", s.lower()).replace("'", "").replace("&", " and ")
    s = re.sub(r"[™®©]", "", s)
    s = re.sub(r"\((?:[^)]*)\)|\[(?:[^\]]*)\]", " ", s)
    s = re.sub(r"\b(the|a|an)\b", " ", s)
    s = re.sub(r"\b(game of the year|goty|definitive|complete|deluxe|remastered|enhanced|director'?s cut|"
               r"edition|hd|anniversary|recomp|recompiled|decomp|pc port|port|native|remix|public|reloaded|nuworld)\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


ROMAN = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12, "xiii": 13}


def sequel_numbers(t: str) -> set[int]:
    """{2} for 'Blitz: The League II' / 'Spyro 2', {} for 'Blitz: The League'. Years and big numbers are ignored."""
    t = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", t.lower())        # not '(Disc 2)', '(Rev 1)' ...
    out = set()
    for w in re.findall(r"[a-z0-9]+", t):
        if w in ROMAN:
            out.add(ROMAN[w])
        elif w.isdigit() and 2 <= int(w) <= 20:
            out.add(int(w))
    return out


def similar(a: str, b: str) -> float:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if sequel_numbers(a) != sequel_numbers(b):
        return min(0.5, difflib.SequenceMatcher(None, na, nb).ratio())   # Blitz 1 is never Blitz 2
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def clean_rom_title(stem: str) -> str:
    """'Legend of Zelda, The - Breath of the Wild (World) (En,Ja) (Rev 3)' -> 'The Legend of Zelda - Breath of the Wild'"""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", stem).strip()
    t = re.sub(r"\.(xiso|dec)$", "", t, flags=re.I)
    m = re.match(r"^(.*?), (The|A|An)\b(.*)$", t)
    if m:
        t = f"{m.group(2)} {m.group(1)}{m.group(3)}"
    return t.replace("_", " ").strip(" -") or stem


def pretty_folder(name: str) -> str:
    """'blitz-theleague-recomp' -> 'Blitz Theleague Recomp'; leaves normal names alone."""
    if "-" in name and " " not in name or "_" in name and " " not in name:
        name = re.sub(r"^gh-[^-]+-", "", name)  # github-style 'gh-user-repo'
        return " ".join(w if w.isupper() else w.capitalize() for w in re.split(r"[-_]+", name) if w)
    return name[:1].upper() + name[1:] if name.islower() else name


ABBREV = {"crashwoc": "Crash Bandicoot The Wrath of Cortex", "bfd": "Bad Fur Day", "nyc": "New York City", "dao": "Dragon Age Origins", "ctr": "Crash Team Racing",
          "woc": "The Wrath of Cortex", "sotn": "Symphony of the Night", "rac": "Ratchet & Clank", "ts2": "TimeSplitters 2",
          "recvx": "Resident Evil Code Veronica X", "cvx": "Code Veronica X", "bdffhd": "Bravely Default Flying Fairy HD",
          "mobw": "Maiden of Black Water", "no100f": "Night of 100 Frights", "lotf": "Lords of the Fallen",
          "gta": "Grand Theft Auto", "re": "Resident Evil", "mgs": "Metal Gear Solid", "ff": "Final Fantasy",
          "kh": "Kingdom Hearts", "oot": "Ocarina of Time", "mm": "Majora's Mask", "sm64": "Super Mario 64",
          "bk": "Banjo-Kazooie", "dk64": "Donkey Kong 64", "pd": "Perfect Dark", "ge": "GoldenEye 007"}


def camel_split(s: str) -> str:
    """'ConkerBFDReloaded' -> 'Conker BFD Reloaded'"""
    s = re.sub(r"[_\-.]+", " ", s)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return " ".join(s.split())


def expand_abbrev(s: str) -> str:
    return " ".join(ABBREV.get(w.lower(), w) for w in s.split())


PORT_RE = re.compile(r"recomp|decomp|\bport\b|\bnative\b|reloaded|\bremix\b|nuworld|\bpc port\b", re.I)


def is_port(g: dict) -> bool:
    """Recomps / decomps / PC ports of console games (their art should come from the original game)."""
    if g.get("source") not in ("folder", "manual"):
        return False
    ex = json.loads(g.get("extra") or "{}")
    hay = " ".join([g.get("title") or "", g.get("store") or "", ex.get("group") or "", g.get("path") or ""])
    return bool(PORT_RE.search(hay))


def alt_titles(g: dict) -> list[str]:
    """Different spellings of a game's name to try when searching for art and info."""
    out = [g["title"]]
    L = json.loads(g.get("launch") or "{}")
    f = L.get("file")
    if g.get("source") == "folder" and f:
        stem = Path(f).stem
        if stem.lower() not in ("apprun", "run", "play", "start", "launcher", "game", "main") and not stem.lower().startswith(("run", "play")):
            out.append(camel_split(re.sub(r"(-x86_64|_amd64|\.x86_64|-linux|_linux|\d+\.\d+(\.\d+)*)", "", stem, flags=re.I)))
        par = Path(f).parent.name
        if Path(f).parent != Path(g.get("path") or "") and par.lower() not in ("usr", "bin", "bin64", "game", "data", "x64", "win64",
                                                                               "binaries", "app", "files", "build", "release"):
            out.append(camel_split(par))
    out += [expand_abbrev(t) for t in list(out)]
    out += [re.sub(r"\bthe(?=[a-z]{4,}\b)", "the ", t, flags=re.I) for t in list(out) if re.search(r"\bthe[a-z]{4,}\b", t, re.I)]
    seen, res = set(), []
    for t in out:
        t = re.sub(r"\b(recomp|recompiled|decomp|native|port|pc port|public|remix|enhanced|windows|linux|steamdeck|reloaded)\b", "", t, flags=re.I)
        t = " ".join(t.split()).strip(" -")
        if len(t) >= 3 and norm(t) and norm(t) not in seen:
            seen.add(norm(t)); res.append(t)
    return res[:5]


def parse_vdf_text(text: str) -> dict:
    """Valve text KeyValues (.vdf / .acf) -> dict."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    pos = 0

    def block():
        nonlocal pos
        out = {}
        while pos < len(tokens):
            s, brace = tokens[pos]
            if brace == "}":
                pos += 1
                return out
            key = s; pos += 1
            if pos >= len(tokens):
                break
            s2, b2 = tokens[pos]
            if b2 == "{":
                pos += 1
                out[key] = block()
            else:
                out[key] = s2.replace('\\\\', '\\'); pos += 1
        return out
    return block()


def http_get(url: str, timeout=15, raw=False, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data)


def which_any(*names):
    for n in names:
        p = shutil.which(n) or (str(HOME / ".local/bin" / n) if (HOME / ".local/bin" / n).exists() else None)
        if p:
            return p
    return None


_FLATPAKS: set[str] | None = None


def flatpaks() -> set[str]:
    global _FLATPAKS
    if _FLATPAKS is None:
        _FLATPAKS = set()
        if shutil.which("flatpak"):
            try:
                out = subprocess.run(["flatpak", "list", "--app", "--columns=application"],
                                     capture_output=True, text=True, timeout=15).stdout
                _FLATPAKS = {l.strip() for l in out.splitlines() if l.strip()}
            except Exception:  # noqa: BLE001
                pass
    return _FLATPAKS


# =========================================================================== #
# Platforms & emulators
# =========================================================================== #
PLATFORMS = {
    # id: (display name, folder-name regex, extensions in priority order, libretro thumbnail system)
    "ps1": ("PlayStation", r"\b(ps1|psx|playstation( ?1)?)\b(?! ?[2-9])", [".m3u", ".chd", ".cue", ".pbp", ".iso", ".bin"], "Sony - PlayStation"),
    "ps2": ("PlayStation 2", r"\b(ps2|playstation ?2)\b", [".chd", ".iso", ".cso", ".gz", ".bin"], "Sony - PlayStation 2"),
    "ps3": ("PlayStation 3", r"\b(ps3|playstation ?3)\b", [".iso", ".pkg"], "Sony - PlayStation 3"),
    "psp": ("PSP", r"\b(psp)\b", [".iso", ".cso", ".pbp", ".chd"], "Sony - PlayStation Portable"),
    "nes": ("NES", r"\b(nes|famicom)\b", [".nes"], "Nintendo - Nintendo Entertainment System"),
    "snes": ("Super Nintendo", r"\b(snes|super nintendo|super famicom)\b", [".sfc", ".smc"], "Nintendo - Super Nintendo Entertainment System"),
    "n64": ("Nintendo 64", r"\b(n64|nintendo ?64)\b", [".z64", ".n64", ".v64"], "Nintendo - Nintendo 64"),
    "gb": ("Game Boy", r"\b(gb|game ?boy)\b(?! ?(color|advance))", [".gb"], "Nintendo - Game Boy"),
    "gbc": ("Game Boy Color", r"\b(gbc|game ?boy ?colou?r)\b", [".gbc"], "Nintendo - Game Boy Color"),
    "gba": ("Game Boy Advance", r"\b(gba|game ?boy ?advance)\b", [".gba"], "Nintendo - Game Boy Advance"),
    "nds": ("Nintendo DS", r"\b(nds|ds)\b", [".nds"], "Nintendo - Nintendo DS"),
    "3ds": ("Nintendo 3DS", r"\b(3ds)\b", [".3ds", ".cci", ".cia"], "Nintendo - Nintendo 3DS"),
    "gc": ("GameCube", r"\b(gc|gamecube|game ?cube)\b", [".rvz", ".ciso", ".iso", ".gcm", ".gcz"], "Nintendo - GameCube"),
    "wii": ("Wii", r"\b(wii)\b(?! ?u)", [".rvz", ".wbfs", ".iso", ".wad"], "Nintendo - Wii"),
    "switch2": ("Switch 2", r"\bswitch ?2\b", [".nup", ".xci", ".nsp"], ""),
    "switch": ("Nintendo Switch", r"\bswitch\b(?! ?2)", [".xci", ".nsp", ".nsz", ".xcz"], ""),
    "genesis": ("Genesis", r"\b(genesis|mega ?drive)\b", [".md", ".gen", ".smd", ".bin"], "Sega - Mega Drive - Genesis"),
    "dreamcast": ("Dreamcast", r"\b(dreamcast|dc)\b", [".chd", ".gdi", ".cdi"], "Sega - Dreamcast"),
    "x360": ("Xbox 360", r"\bxbox ?360\b", [".iso", ".xex", ".zar"], "Microsoft - Xbox 360"),
    "xbox": ("Xbox", r"\bxbox\b(?! ?(360|one|series))", [".iso"], "Microsoft - Xbox"),
}
BIOS_RE = re.compile(r"^(scph\d+|.*bios.*|ps[123]?bios|dc_boot|dc_flash|syscard\d|gba_bios)\.", re.I)


def default_emulators() -> dict[str, str]:
    """Pick sensible emulator commands from what's installed. {rom} is replaced with the game file."""
    fp = flatpaks()
    ra_core = lambda core: f'flatpak run org.libretro.RetroArch -L "{{core:{core}}}" {{rom}}'  # noqa: E731
    have_ra = "org.libretro.RetroArch" in fp or shutil.which("retroarch")
    cmd = {}

    def pick(pid, *options):
        for cond, c in options:
            if cond:
                cmd[pid] = c
                return
        cmd[pid] = ""

    pick("ps1", ("org.duckstation.DuckStation" in fp, "flatpak run org.duckstation.DuckStation -fullscreen {rom}"),
         (shutil.which("duckstation-qt"), "duckstation-qt -fullscreen {rom}"), (have_ra, ra_core("swanstation")))
    pick("ps2", ("net.pcsx2.PCSX2" in fp, "flatpak run net.pcsx2.PCSX2 -fullscreen -- {rom}"),
         (shutil.which("pcsx2-qt"), "pcsx2-qt -fullscreen -- {rom}"))
    pick("ps3", (shutil.which("rpcs3"), "rpcs3 --no-gui {rom}"), ("net.rpcs3.RPCS3" in fp, "flatpak run net.rpcs3.RPCS3 --no-gui {rom}"))
    pick("psp", ("org.ppsspp.PPSSPP" in fp, "flatpak run org.ppsspp.PPSSPP {rom}"), (have_ra, ra_core("ppsspp")))
    pick("nes", (have_ra, ra_core("mesen")))
    pick("snes", (have_ra, ra_core("snes9x")))
    pick("n64", (have_ra, ra_core("mupen64plus_next")))
    pick("gb", ("io.mgba.mGBA" in fp, "flatpak run io.mgba.mGBA -f {rom}"), (have_ra, ra_core("gambatte")))
    pick("gbc", ("io.mgba.mGBA" in fp, "flatpak run io.mgba.mGBA -f {rom}"), (have_ra, ra_core("gambatte")))
    pick("gba", ("io.mgba.mGBA" in fp, "flatpak run io.mgba.mGBA -f {rom}"), (have_ra, ra_core("mgba")))
    pick("nds", ("net.kuribo64.melonDS" in fp, "flatpak run net.kuribo64.melonDS -f {rom}"), (have_ra, ra_core("melondsds")))
    pick("3ds", ("org.azahar_emu.Azahar" in fp, "flatpak run org.azahar_emu.Azahar {rom}"), (shutil.which("azahar"), "azahar {rom}"))
    pick("gc", ("org.DolphinEmu.dolphin-emu" in fp, "flatpak run org.DolphinEmu.dolphin-emu -b -e {rom}"),
         (shutil.which("dolphin-emu"), "dolphin-emu -b -e {rom}"))
    cmd["wii"] = cmd["gc"]
    pick("switch", (shutil.which("ryujinx"), "ryujinx {rom}"), ("io.github.ryubing.Ryujinx" in fp, "flatpak run io.github.ryubing.Ryujinx {rom}"))
    pick("switch2")
    pick("genesis", (have_ra, ra_core("genesis_plus_gx")))
    pick("dreamcast", ("org.flycast.Flycast" in fp, "flatpak run org.flycast.Flycast {rom}"), (have_ra, ra_core("flycast")))
    pick("xbox", ("app.xemu.xemu" in fp, "flatpak run app.xemu.xemu -full-screen -dvd_path {rom}"))
    pick("x360")
    return cmd


def retroarch_core(name: str) -> str:
    for d in (HOME / ".var/app/org.libretro.RetroArch/config/retroarch/cores", HOME / ".config/retroarch/cores",
              Path("/usr/lib/libretro"), Path("/usr/lib64/libretro")):
        p = d / f"{name}_libretro.so"
        if p.exists():
            return str(p)
    return f"{name}_libretro.so"


# =========================================================================== #
# Config
# =========================================================================== #
def detect_folders() -> list[dict]:
    """Look in ~/Games for game folders and ROM folders."""
    out = []
    root = HOME / "Games"
    if not root.is_dir():
        return out
    skip = {"steam games", "steamlibrary", "heroic", "gog", "umu", "prefixes", "lutris", "epic", "compatdata"}
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith(".") or d.name.lower() in skip:
            continue
        low = d.name.lower().replace("_", " ").replace("-", " ")
        plat = next((pid for pid, p in PLATFORMS.items() if re.search(p[1], low)), None)
        if plat:
            out.append({"path": str(d), "type": "roms", "platform": plat})
        elif find_launch_candidates(d, max_depth=0):
            out.append({"path": str(d), "type": "game"})       # the folder itself is one game
        else:
            out.append({"path": str(d), "type": "games"})      # each sub-folder is a game
    return out


def load_config() -> dict:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text())
        except json.JSONDecodeError:
            log("config.json unreadable - starting fresh")
    changed = False
    defaults = {"sources": {"steam": True, "heroic": True, "lutris": True, "folders": True},
                "folders": None, "emulators": None, "steamgriddb_key": "",
                "proton": "GE-Proton", "wineprefix": str(HOME / "Games/umu/umu-default"),
                "show_uninstalled": False, "auto_update": True, "update_repo": UPDATE_REPO,
                "perf_defaults": {"mangohud": False, "gamemode": True}, "backup_before_launch": True,
                "steam_sync": {"enabled": False, "sources": ["folder", "rom", "manual", "heroic", "lutris"], "add_gameshelf": True},
                "autostart": True}
    for k, v in defaults.items():
        if k not in cfg:
            cfg[k] = v; changed = True
    if cfg["folders"] is None:
        cfg["folders"] = detect_folders(); changed = True
    if cfg["emulators"] is None:
        cfg["emulators"] = default_emulators(); changed = True
    for pid in PLATFORMS:
        cfg["emulators"].setdefault(pid, "")
    if changed:
        save_config(cfg)
    return cfg


CONFIG_LOCK = threading.RLock()


def update_config(**kw) -> dict:
    """Change some settings without overwriting changes made at the same time elsewhere."""
    with CONFIG_LOCK:
        cfg = load_config()
        cfg.update(kw)
        save_config(cfg)
        return cfg


def save_config(cfg):
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    os.replace(tmp, CONFIG_FILE)


# =========================================================================== #
# Database
# =========================================================================== #
FIELDS = ["id", "source", "store", "title", "platform", "installed", "launch", "cover", "hero", "logo",
          "description", "developer", "publisher", "release", "genres", "favorite", "hidden", "playtime",
          "last_played", "added_at", "meta", "locked", "path", "steam_appid", "extra", "status", "collections"]


class DB:
    def __init__(self, path=DB_FILE):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.c = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("""CREATE TABLE IF NOT EXISTS games(
            id TEXT PRIMARY KEY, source TEXT, store TEXT, title TEXT, platform TEXT, installed INTEGER,
            launch TEXT, cover TEXT, hero TEXT, logo TEXT, description TEXT, developer TEXT, publisher TEXT,
            release TEXT, genres TEXT, favorite INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0,
            playtime INTEGER DEFAULT 0, last_played INTEGER DEFAULT 0, added_at INTEGER, meta TEXT DEFAULT 'pending',
            locked TEXT DEFAULT '[]', path TEXT, steam_appid TEXT, extra TEXT DEFAULT '{}')""")
        cols = {r[1] for r in self.c.execute("PRAGMA table_info(games)")}
        for col, typ in (("status", "TEXT DEFAULT ''"), ("collections", "TEXT DEFAULT '[]'")):
            if col not in cols:
                self.c.execute(f"ALTER TABLE games ADD COLUMN {col} {typ}")
        self.c.execute("CREATE TABLE IF NOT EXISTS play_log(day TEXT, game_id TEXT, minutes INTEGER, PRIMARY KEY(day, game_id))")
        self.c.execute("""CREATE TABLE IF NOT EXISTS profile_data(profile TEXT, game_id TEXT, favorite INTEGER DEFAULT 0, status TEXT DEFAULT '',
            rating INTEGER DEFAULT 0, notes TEXT DEFAULT '', collections TEXT DEFAULT '[]', playtime INTEGER DEFAULT 0,
            last_played INTEGER DEFAULT 0, PRIMARY KEY(profile, game_id))""")
        self.c.execute("""CREATE TABLE IF NOT EXISTS wishlist(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, steam_appid TEXT,
            cs_id TEXT, thumb TEXT, target REAL, price REAL, retail REAL, lowest REAL, store TEXT, deal TEXT,
            notified REAL, checked INTEGER, added INTEGER)""")
        self.c.commit()

    # ---- wishlist
    def wish_all(self):
        with self.lock:
            return [dict(r) for r in self.c.execute("SELECT * FROM wishlist ORDER BY added DESC")]

    def wish_add(self, w: dict):
        with self.lock:
            self.c.execute("INSERT INTO wishlist(title, steam_appid, cs_id, thumb, target, added) VALUES(?,?,?,?,?,?)",
                           (w.get("title"), w.get("steam_appid") or None, w.get("cs_id") or None, w.get("thumb"),
                            w.get("target"), int(time.time())))
            self.c.commit()

    def wish_update(self, wid, **kw):
        kw = {k: v for k, v in kw.items() if k in ("title", "target", "price", "retail", "lowest", "store", "deal", "notified", "checked")}
        if kw:
            with self.lock:
                self.c.execute(f"UPDATE wishlist SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), wid))
                self.c.commit()

    def wish_del(self, wid):
        with self.lock:
            self.c.execute("DELETE FROM wishlist WHERE id=?", (wid,))
            self.c.commit()

    def all(self, where="1", args=()):
        with self.lock:
            return [dict(r) for r in self.c.execute(f"SELECT * FROM games WHERE {where}", args)]

    def get(self, gid):
        with self.lock:
            r = self.c.execute("SELECT * FROM games WHERE id=?", (gid,)).fetchone()
            return dict(r) if r else None

    def update(self, gid, **kw):
        if not kw:
            return
        with self.lock:
            if "playtime" in kw:     # log new play time by day for the stats page
                r = self.c.execute("SELECT playtime FROM games WHERE id=?", (gid,)).fetchone()
                delta = int(kw["playtime"] or 0) - int((r[0] if r else 0) or 0)
                if r and 0 < delta <= 16 * 60:
                    self.c.execute("INSERT INTO play_log(day, game_id, minutes) VALUES(?,?,?) ON CONFLICT(day, game_id) "
                                   "DO UPDATE SET minutes=minutes+excluded.minutes", (_date.today().isoformat(), gid, delta))
                    if ACTIVE_PROFILE[0] != "main":
                        self.c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (ACTIVE_PROFILE[0], gid))
                        self.c.execute("UPDATE profile_data SET playtime=playtime+?, last_played=? WHERE profile=? AND game_id=?",
                                       (delta, int(time.time()), ACTIVE_PROFILE[0], gid))
            if "last_played" in kw and "playtime" not in kw and ACTIVE_PROFILE[0] != "main" and (kw["last_played"] or 0) > time.time() - 120:
                self.c.execute("INSERT OR IGNORE INTO profile_data(profile, game_id) VALUES(?,?)", (ACTIVE_PROFILE[0], gid))
                self.c.execute("UPDATE profile_data SET last_played=? WHERE profile=? AND game_id=?", (kw["last_played"], ACTIVE_PROFILE[0], gid))
            sets = ", ".join(f"{k}=?" for k in kw)
            self.c.execute(f"UPDATE games SET {sets} WHERE id=?", (*kw.values(), gid))
            self.c.commit()

    def insert(self, g: dict):
        with self.lock:
            cols = [f for f in FIELDS if f in g]
            self.c.execute(f"INSERT OR IGNORE INTO games ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           [g[c] for c in cols])
            self.c.commit()

    def delete(self, gid):
        with self.lock:
            self.c.execute("DELETE FROM games WHERE id=?", (gid,))
            self.c.commit()


# =========================================================================== #
# Importers  - each returns a list of game dicts
# =========================================================================== #
def G(source, key, title, **kw) -> dict:
    g = {"id": f"{source}:{key}", "source": source, "store": kw.pop("store", source), "title": title,
         "platform": kw.pop("platform", "PC"), "installed": 1, "launch": None}
    g.update(kw)
    if isinstance(g.get("launch"), dict):
        g["launch"] = json.dumps(g["launch"])
    return g


# ---- Steam ---------------------------------------------------------------- #
STEAM_TOOLS = re.compile(r"^(proton\b|steam linux runtime|steamworks|steamvr|.*redistributable)", re.I)


def steam_roots() -> list[Path]:
    out, seen = [], set()
    for c in (HOME / ".local/share/Steam", HOME / ".steam/steam", HOME / ".steam/root",
              HOME / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        if (c / "steamapps").is_dir():
            r = c.resolve()
            if r not in seen:
                seen.add(r); out.append(c)
    return out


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


STEAM_STORE_CACHE = CACHE_DIR / "steam_store.json"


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
            log("steam store lookup failed:", e)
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


def import_steam() -> list[dict]:
    games, seen = [], set()
    for root in steam_roots():
        libs = [root / "steamapps"]
        lf = root / "steamapps/libraryfolders.vdf"
        if lf.exists():
            try:
                for v in parse_vdf_text(lf.read_text(errors="ignore")).get("libraryfolders", {}).values():
                    if isinstance(v, dict) and v.get("path"):
                        libs.append(Path(v["path"]) / "steamapps")
            except OSError:
                pass
        times = steam_playtimes(root)
        for lib in libs:
            for acf in lib.glob("appmanifest_*.acf"):
                try:
                    st = parse_vdf_text(acf.read_text(errors="ignore")).get("AppState", {})
                except OSError:
                    continue
                appid, name = st.get("appid"), st.get("name", "")
                if not appid or appid in seen or STEAM_TOOLS.match(name):
                    continue
                seen.add(appid)
                art = steam_art(root, appid)
                pt, lp = times.get(appid, (0, 0))
                games.append(G("steam", appid, name, store="Steam", steam_appid=appid,
                               launch={"type": "url", "url": f"steam://rungameid/{appid}"},
                               path=str(lib / "common" / st.get("installdir", "")),
                               cover=art.get("cover"), hero=art.get("hero"), logo=art.get("logo"),
                               playtime=pt, last_played=lp, extra=json.dumps({"header": art.get("header")})))
        # games you own but haven't installed
        store = steam_store_cache()
        for appid in sorted(owned_steam_appids() - seen):
            info = store.get(appid)
            if info and info.get("ok"):
                if info.get("type") != 0 or not info.get("name"):
                    continue                  # DLC, soundtracks, videos, software...
                name = info["name"]
            else:
                name = steam_schema_name(root, appid)   # delisted games: only if Steam knows its achievements
                if not name or info is None:
                    continue
            if STEAM_TOOLS.match(name):
                continue
            art = steam_art(root, appid)
            if not art.get("cover") and not art.get("header"):
                continue
            seen.add(appid)
            pt, lp = times.get(appid, (0, 0))
            games.append(G("steam", appid, name, store="Steam", steam_appid=appid, installed=0,
                           launch={"type": "url", "url": f"steam://install/{appid}"},
                           cover=art.get("cover"), hero=art.get("hero"), logo=art.get("logo"),
                           playtime=pt, last_played=lp, extra=json.dumps({"header": art.get("header")})))
    return games


# ---- Heroic (Epic / GOG / Amazon / sideloaded) ------------------------------ #
def heroic_roots() -> list[tuple[Path, bool]]:
    out = []
    for p, is_flatpak in ((HOME / ".config/heroic", False),
                          (HOME / ".var/app/com.heroicgameslauncher.hgl/config/heroic", True)):
        if p.is_dir():
            out.append((p, is_flatpak))
    return out


def _jload(p: Path, default=None):
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def heroic_cmd(url: str, flatpak: bool) -> list[str]:
    if flatpak:
        return ["flatpak", "run", "com.heroicgameslauncher.hgl", "--no-gui", "--no-sandbox", url]
    if shutil.which("heroic"):
        return ["heroic", "--no-gui", "--no-sandbox", url]
    return ["xdg-open", url]


def import_heroic() -> list[dict]:
    games = []
    for root, fp in heroic_roots():
        played = _jload(root / "store/timestamp.json", {}) or {}

        def ptime(app):
            t = played.get(app) or {}
            lp = 0
            if t.get("lastPlayed"):
                try:
                    lp = int(datetime.fromisoformat(t["lastPlayed"].replace("Z", "+00:00")).timestamp())
                except ValueError:
                    pass
            return int(t.get("totalPlayed") or 0), lp

        installed = {
            "legendary": set((_jload(root / "legendaryConfig/legendary/installed.json", {}) or {}).keys())
            | set((_jload(HOME / ".config/legendary/installed.json", {}) or {}).keys()),
            "gog": {x.get("appName") for x in (_jload(root / "gog_store/installed.json", {}) or {}).get("installed", [])},
            "nile": {x.get("id") for x in (_jload(root / "nile_config/nile/installed.json", []) or []) if isinstance(x, dict)},
        }
        libs = [("legendary", "Epic", root / "store_cache/legendary_library.json", "library"),
                ("gog", "GOG", root / "store_cache/gog_library.json", "games"),
                ("nile", "Amazon", root / "store_cache/nile_library.json", "library"),
                ("sideload", "Heroic", root / "sideload_apps/library.json", "games")]
        for runner, store, path, key in libs:
            data = _jload(path, {}) or {}
            items = data.get(key) if isinstance(data, dict) else data
            for it in items or []:
                if not isinstance(it, dict):
                    continue
                app = it.get("app_name") or it.get("appName")
                title = it.get("title") or app
                if not app or (it.get("install") or {}).get("is_dlc") or re.search(r"redistributable", title or "", re.I):
                    continue
                is_inst = runner == "sideload" or app in installed.get(runner, set()) or bool(it.get("is_installed"))
                extra = it.get("extra") or {}
                about = extra.get("about") or {}
                desc = about.get("shortDescription") or about.get("description") or it.get("description") or ""
                pt, lp = ptime(app)
                url = f"heroic://launch?appName={urllib.parse.quote(app)}&runner={runner}"
                games.append(G("heroic", f"{runner}:{app}", title, store=store, installed=1 if is_inst else 0,
                               launch={"type": "cmd", "cmd": heroic_cmd(url, fp)} if is_inst else
                               {"type": "cmd", "cmd": ["flatpak", "run", "com.heroicgameslauncher.hgl"] if fp else ["heroic"]},
                               cover=it.get("art_square") or it.get("art_cover"), hero=it.get("art_background") or it.get("art_cover"),
                               logo=it.get("art_logo"), description=strip_html(desc)[:1500] or None,
                               developer=it.get("developer") or None, playtime=pt, last_played=lp,
                               platform="PC", path=(it.get("install") or {}).get("install_path")))
    return games


# ---- Lutris ------------------------------------------------------------- #
LUTRIS_PLATFORMS = {"Nintendo GameCube": "GameCube", "Nintendo Wii": "Wii", "Sega Genesis": "Genesis",
                    "Sega Mega Drive": "Genesis", "Sega Dreamcast": "Dreamcast", "Sony PlayStation": "PlayStation",
                    "Sony PlayStation 2": "PlayStation 2", "Sony PlayStation 3": "PlayStation 3", "Sony PSP": "PSP",
                    "Nintendo Game Boy Advance": "Game Boy Advance", "Nintendo SNES": "Super Nintendo",
                    "Nintendo NES": "NES", "Nintendo DS": "Nintendo DS", "Microsoft Xbox": "Xbox", "Microsoft Xbox 360": "Xbox 360"}


def import_lutris(steam_titles: set[str]) -> list[dict]:
    games = []
    for data_dir, fp in ((HOME / ".local/share/lutris", False), (HOME / ".var/app/net.lutris.Lutris/data/lutris", True)):
        db = data_dir / "pga.db"
        if not db.exists():
            continue
        try:
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            rows = [dict(r) for r in c.execute("SELECT * FROM games WHERE installed=1")]
            c.close()
        except sqlite3.Error as e:
            log("lutris read error:", e)
            continue
        cache_dirs = [data_dir, HOME / ".cache/lutris", HOME / ".var/app/net.lutris.Lutris/cache/lutris"]
        for r in rows:
            if r.get("runner") == "steam" and norm(r["name"]) in steam_titles:
                continue  # already listed from Steam itself
            slug = r.get("slug") or ""

            def art(sub):
                for d in cache_dirs:
                    for ext in (".jpg", ".png"):
                        p = d / sub / f"{slug}{ext}"
                        if p.exists():
                            return str(p)
                return None
            gfile = lutris_game_file(r.get("configpath"), fp)
            url = f"lutris:rungameid/{r['id']}"
            cmd = ["flatpak", "run", "net.lutris.Lutris", url] if fp else (["lutris", url] if shutil.which("lutris") else ["xdg-open", url])
            plat = r.get("platform") or "PC"
            plat = "PC" if plat in ("Linux", "Windows", "MS-DOS") else LUTRIS_PLATFORMS.get(plat, re.sub(r"^Sony ", "", plat))
            games.append(G("lutris", f"{'fp' if fp else 'n'}:{r['id']}", r["name"], store="Lutris", platform=plat,
                           launch={"type": "cmd", "cmd": cmd}, cover=art("coverart"), hero=art("banners"),
                           playtime=int(float(r.get("playtime") or 0) * 60), last_played=int(r.get("lastplayed") or 0),
                           release=str(r["year"]) if r.get("year") else None, path=gfile or r.get("directory")))
    return games


def lutris_game_file(configpath: str | None, flatpak: bool) -> str | None:
    """The disc image / exe a Lutris game runs, from its config: far more specific than its 'directory'."""
    if not configpath:
        return None
    dirs = [HOME / ".var/app/net.lutris.Lutris/config/lutris/games", HOME / ".var/app/net.lutris.Lutris/data/lutris/games"] if flatpak \
        else [HOME / ".config/lutris/games", HOME / ".local/share/lutris/games"]
    for d in dirs:
        f = d / f"{configpath}.yml"
        if f.exists():
            try:
                m = re.search(r"^\s+(?:main_file|exe|iso|rom|disc|path):\s*['\"]?(.+?)['\"]?\s*$", f.read_text(errors="ignore"), re.M)
            except OSError:
                return None
            if m and Path(os.path.expanduser(m.group(1))).is_file():
                return os.path.expanduser(m.group(1))
    return None


# ---- Your own folders -------------------------------------------------------- #
EXE_SKIP = re.compile(r"(unins|uninstall|crash|setup|redist|vcredist|dxweb|dxsetup|oalinst|dotnet|ndp\d|"
                      r"ubisoftconnect|easyanticheat|eac_|updater|bssndrpt|capabilit|install|clean|rebuild|"
                      r"test_|config|settings|dxwebsetup|physx|ue4prereq|prereq|helper|server|benchmark|"
                      r"apprun-hooks|\.so\b)", re.I)
SKIP_DIRS = {"_commonredist", "~common redist", "_redist", "redist", "redistributables", "directx", "support",
             "easyanticheat", "battleye", ".pad", "__pycache__", "node_modules", ".git", "logs", "saves", "screenshots",
             "apprun-hooks", "lib", "lib64", "libs", "plugins", "mods", "bin32", "engine", "gamelauncher"}


def _kind(p: Path) -> str | None:
    n = p.name.lower()
    if n.endswith(".exe"):
        return "exe"
    if n.endswith(".appimage"):
        return "appimage"
    if n.endswith(".sh"):
        return "sh"
    if n.endswith((".x86_64", ".x86")) or "." not in n or n == "apprun":
        try:
            if os.access(p, os.X_OK):
                with open(p, "rb") as f:
                    if f.read(4) == b"\x7fELF":
                        return "elf"
        except OSError:
            pass
    return None


def find_launch_candidates(folder: Path, max_depth=2) -> list[dict]:
    """Every runnable file in a game folder, best guess first."""
    out = []
    base = folder.name
    try:
        for root, dirs, files in os.walk(folder):
            rel_depth = len(Path(root).relative_to(folder).parts)
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".") and rel_depth < max_depth]
            for f in files:
                p = Path(root) / f
                k = _kind(p)
                if not k:
                    continue
                stem = p.stem.lower()
                if EXE_SKIP.search(stem) and not re.match(r"^(play|run|launch|start)", stem):
                    continue
                score = {"elf": 50, "appimage": 55, "sh": 30, "exe": 20}[k]
                if k == "sh" and re.match(r"^(play|run|launch|start)", stem):
                    score += 35
                if stem in ("apprun",):
                    score += 10
                if re.match(r"^play[ _]", stem):
                    score += 10  # 'Play Bloodborne.exe' style launchers
                score += int(similar(p.stem, base) * 40)
                score -= rel_depth * 12
                try:
                    score += min(10, p.stat().st_size // (20 * 1024 * 1024))
                except OSError:
                    pass
                out.append({"path": str(p), "kind": k, "score": score})
    except OSError:
        pass
    return sorted(out, key=lambda x: -x["score"])


def import_folder_games(folder_cfgs) -> list[dict]:
    games = []
    for fc in folder_cfgs:
        root = Path(os.path.expanduser(fc["path"]))
        if not root.is_dir() or fc.get("type") == "roms":
            continue
        dirs = [root] if fc.get("type") == "game" else [d for d in sorted(root.iterdir())
                                                        if d.is_dir() and not d.name.startswith((".", "_"))]
        for d in dirs:
            cands = find_launch_candidates(d)
            if not cands:
                continue
            best = cands[0]
            title = pretty_folder(d.name)
            stem = Path(best["path"]).stem
            if (d.name.islower() and re.fullmatch(r"[a-z0-9]+", d.name)) and re.search(r"[a-z][A-Z]", stem):
                title = camel_split(stem)   # 'conkerbfdreloaded' folder + 'ConkerBFDReloaded' program
            games.append(G("folder", str(d), title, store=root.name if fc.get("type") != "game" else "Your games",
                           launch={"type": "file", "file": best["path"]}, path=str(d),
                           extra=json.dumps({"candidates": [c["path"] for c in cands[:12]], "group": root.name})))
    return games


def import_roms(folder_cfgs) -> list[dict]:
    games = []
    for fc in folder_cfgs:
        if fc.get("type") != "roms":
            continue
        root = Path(os.path.expanduser(fc["path"]))
        pid = fc.get("platform")
        if not root.is_dir() or pid not in PLATFORMS:
            continue
        pname, _, exts, _ = PLATFORMS[pid]
        groups: dict[str, list[Path]] = {}
        disc_re = re.compile(r"\s*[\(\[]\s*(?:dis[ck]|cd)\s*\d+(?:\s*of\s*\d+)?\s*[\)\]]", re.I)
        for p in root.rglob("*"):
            rel = p.relative_to(root)
            if len(rel.parts) > 3 or any(part.startswith(".") for part in rel.parts) or not p.is_file():
                continue
            if p.suffix.lower() not in exts or BIOS_RE.match(p.name):
                continue
            key = rel.parts[0] if len(rel.parts) > 1 else disc_re.sub("", p.stem) + "\0disc"  # 'Game (Disc 1).cue' + 'Game (Disc 2).cue' -> one game
            groups.setdefault(key, []).append(p)
        for key, files in sorted(groups.items()):
            cues = {f.with_suffix("").name.lower() for f in files if f.suffix.lower() in (".cue", ".m3u", ".gdi")}
            files = [f for f in files if not (f.suffix.lower() == ".bin" and (cues or len(files) > 1))]
            if not files:
                continue
            rank = {e: i for i, e in enumerate(exts)}
            # one preferred file per disc (e.g. the .cue rather than its .bin)
            per_disc: dict[int, Path] = {}
            for f in sorted(files, key=lambda f: (rank.get(f.suffix.lower(), 99), -f.stat().st_size)):
                m = re.search(r"(?:dis[ck]|cd)\s*(\d+)", f.stem, re.I)
                per_disc.setdefault(int(m.group(1)) if m else 0, f)
            discs = [per_disc[k] for k in sorted(per_disc)] if len(per_disc) > 1 and 0 not in per_disc else []
            best = discs[0] if discs else sorted(files, key=lambda f: (rank.get(f.suffix.lower(), 99), -f.stat().st_size))[0]
            key = key.replace("\0disc", "")
            name_src = disc_re.sub("", best.stem) if discs else (best.stem if best.parent == root else (best.stem if len(files) == 1 else Path(key).name))
            if re.search(r"\[[0-9a-f]{16}\]", name_src, re.I):  # switch-style "[titleid][v123]"
                name_src = re.sub(r"\[[^\]]*\]", "", name_src)
            launch = {"type": "rom", "platform": pid, "file": str(best)}
            if discs:
                launch["discs"] = [str(d) for d in discs]
            games.append(G("rom", f"{pid}:{best}", clean_rom_title(name_src), store="Emulated", platform=pname,
                           launch=launch, path=str(best),
                           extra=json.dumps({"rom_name": disc_re.sub("", best.stem) if discs else best.stem, "pid": pid,
                                             "discs": len(discs) or None})))
    return games


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", htmlmod.unescape(s)).strip()


# =========================================================================== #
# Library sync
# =========================================================================== #
class Library:
    def __init__(self, db: DB):
        self.db = db
        self.scan_lock = threading.Lock()
        self.status = {"scanning": False, "last_scan": 0, "counts": {}, "errors": []}

    def scan(self):
        if not self.scan_lock.acquire(blocking=False):
            return
        try:
            self.status["scanning"] = True
            cfg = load_config()
            found: dict[str, list[dict]] = {}
            errors = []

            def run(name, fn, *a):
                try:
                    found[name] = fn(*a)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{name}: {e}")
                    log(f"scan {name} failed:", e)

            src = cfg["sources"]
            if src.get("steam", True):
                run("steam", import_steam)
            steam_titles = {norm(g["title"]) for g in found.get("steam", [])}
            if src.get("heroic", True):
                run("heroic", import_heroic)
            if src.get("lutris", True):
                run("lutris", import_lutris, steam_titles)
            if src.get("folders", True):
                run("folder", import_folder_games, cfg["folders"])
                run("rom", import_roms, cfg["folders"])
            self.merge(found)
            if not cfg.get("library_created"):
                update_config(library_created=int(time.time()) + 600)
            if (cfg.get("steam_sync") or {}).get("enabled"):
                try:
                    sync_steam(self.db, auto=True)
                except Exception as e:  # noqa: BLE001
                    log("steam sync skipped:", e)
            self.status.update(scanning=False, last_scan=int(time.time()), errors=errors,
                               counts={k: len(v) for k, v in found.items()})
            log("scan done:", self.status["counts"])
        finally:
            self.status["scanning"] = False
            self.scan_lock.release()

    def merge(self, found: dict[str, list[dict]]):
        now = int(time.time())
        for source, games in found.items():
            existing = {g["id"]: g for g in self.db.all("source=?", (source,))}
            seen = set()
            for g in games:
                seen.add(g["id"])
                old = existing.get(g["id"])
                if not old:
                    g.setdefault("added_at", now)
                    self.db.insert(g)
                    continue
                locked = set(json.loads(old.get("locked") or "[]"))
                upd = {}
                _oex = json.loads(old.get("extra") or "{}")
                identified = bool((_oex.get("rom_id") or {}).get("name") or (_oex.get("folder_id") or {}).get("title"))
                for k in ("title", "installed", "launch", "path", "store", "platform", "steam_appid"):
                    if k == "title" and identified:
                        continue
                    if k in g and k not in locked and g[k] != old.get(k):
                        upd[k] = g[k]
                for k in ("cover", "hero", "logo", "description", "developer", "release"):
                    if g.get(k) and k not in locked and not old.get(k):
                        upd[k] = g[k]
                if g.get("playtime", 0) > (old.get("playtime") or 0):
                    upd["playtime"] = g["playtime"]
                if g.get("last_played", 0) > (old.get("last_played") or 0):
                    upd["last_played"] = g["last_played"]
                if "extra" in g:
                    ex = json.loads(old.get("extra") or "{}")
                    new_ex = json.loads(g["extra"])
                    if ex.get("rom_id", {}).get("name"):
                        new_ex.pop("rom_name", None)
                    ex.update(new_ex)
                    upd["extra"] = json.dumps(ex)
                self.db.update(g["id"], **upd)
            gone = [gid for gid in existing if gid not in seen]
            if not games and len(existing) > 3:
                log(f"scan: {source} returned nothing (was {len(existing)}) - keeping the library as it was")
                continue
            def ident(x):
                xe = json.loads(x.get("extra") or "{}")
                return (xe.get("pid") or source, norm(clean_rom_title(x["title"])))
            fresh = {ident(g): g["id"] for g in games}       # what this scan found
            for gid in gone:
                old = existing[gid]
                has_user_data = (old.get("favorite") or old.get("status") or (old.get("playtime") or 0) > 0
                                 or json.loads(old.get("collections") or "[]") or json.loads(old.get("locked") or "[]"))
                op = Path(old.get("path") or "")
                really_gone = source in ("rom", "folder") and old.get("path") and op.parent.is_dir() and not op.exists()
                if really_gone:
                    succ = fresh.get(ident(old))
                    succ = succ if succ != gid and self.db.get(succ or "") else None
                    if succ:      # the file was renamed or moved: carry play time, favorite, status etc. over
                        new = self.db.get(succ)
                        upd = {k: old[k] for k in ("favorite", "status", "collections", "last_played") if old.get(k) and not new.get(k)}
                        if (old.get("playtime") or 0) > (new.get("playtime") or 0):
                            upd["playtime"] = old["playtime"]
                        oex, nex = json.loads(old.get("extra") or "{}"), json.loads(new.get("extra") or "{}")
                        for k in ("rating", "notes", "fixes", "perf", "features_manual", "kids_ok", "kids_hidden"):
                            if oex.get(k) and not nex.get(k):
                                nex[k] = oex[k]
                        upd["extra"] = json.dumps(nex)
                        with self.db.lock:
                            self.db.c.execute("UPDATE play_log SET game_id=? WHERE game_id=? AND NOT EXISTS "
                                              "(SELECT 1 FROM play_log p2 WHERE p2.game_id=? AND p2.day=play_log.day)", (succ, gid, succ))
                            self.db.c.execute("UPDATE OR IGNORE profile_data SET game_id=? WHERE game_id=?", (succ, gid))
                            self.db.c.commit()
                        self.db.update(succ, **upd)
                        self.db.delete(gid)
                        continue
                    if not has_user_data:
                        self.db.delete(gid)      # the file is gone for good (its folder is still there)
                        continue
                if has_user_data or source == "rom":
                    if old.get("installed"):
                        self.db.update(gid, installed=0)   # keep your status, playtime, etc. in case it comes back
                else:
                    self.db.delete(gid)


# =========================================================================== #
# Metadata: covers, artwork, descriptions
# =========================================================================== #
class Metadata(threading.Thread):
    """Fills in missing covers / art / info in the background, politely."""

    def __init__(self, db: DB):
        super().__init__(daemon=True)
        self.db = db
        self.wake = threading.Event()
        self.libretro_index: dict[str, list[str]] = {}
        self.current = ""

    # ---------- image cache ----------
    def fetch_image(self, url: str, gid: str, kind: str) -> str | None:
        if not url:
            return None
        if not url.startswith("http"):
            return url if Path(url).exists() else None
        d = CACHE_DIR / "img"
        d.mkdir(parents=True, exist_ok=True)
        ext = ".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"
        dest = d / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[:80] + f"_{kind}{ext}")
        try:
            data = http_get(url, timeout=20, raw=True)
            if len(data) < 1000:
                return None
            dest.write_bytes(data)
            return str(dest)
        except Exception:  # noqa: BLE001
            return None

    # ---------- Steam store ----------
    def steam_search(self, title: str) -> list[dict]:
        q = urllib.parse.quote(re.sub(r"[™®©]", "", title))
        try:
            d = http_get(f"https://store.steampowered.com/api/storesearch/?term={q}&cc=us&l=english", timeout=12)
        except Exception:  # noqa: BLE001
            return []
        return [i for i in d.get("items", []) if i.get("type") in ("app", "game", None)]

    def steam_match(self, title: str) -> str | None:
        n = norm(title)
        if len(n) < 6:            # 'ctr', 'dao' ... far too ambiguous to search Steam with
            return None
        need = 1.0 if " " not in n else 0.92
        best, score = None, 0.0
        for it in self.steam_search(title)[:10]:
            s = similar(title, it.get("name", ""))
            if s > score:
                best, score = str(it.get("id")), s
        return best if score >= need else None

    def steam_match_by_developer(self, name: str, company: str) -> tuple[str, str] | None:
        """'MOUSE' + 'Fumi Games' -> ('2416450', 'MOUSE: P.I. For Hire'): a store title that starts with the
        game's own name AND is made by the same developer."""
        cc = clean_company(company)
        if not cc or len(norm(name)) < 3:
            return None
        hits = [it for it in self.steam_search(name)[:8] if norm(it.get("name", "")).startswith(norm(name))]
        for it in hits[:3]:
            d = self.steam_details(str(it["id"]))
            time.sleep(1.0)
            devs = [clean_company(x) for x in (d.get("developers") or []) + (d.get("publishers") or [])]
            if any(x and (x == cc or x in cc or cc in x or similar(x, cc) >= 0.8) for x in devs):
                return str(it["id"]), d.get("name") or it.get("name")
        return None

    def steam_details(self, appid: str) -> dict:
        try:
            d = http_get(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english", timeout=15)
            return (d.get(str(appid)) or {}).get("data") or {}
        except Exception:  # noqa: BLE001
            return {}

    # ---------- libretro thumbnails (ROMs) ----------
    LR_SYSTEMS_FOR_PC_PORTS = ["Sony - PlayStation 2", "Sony - PlayStation", "Nintendo - Nintendo 64", "Nintendo - GameCube",
                               "Microsoft - Xbox", "Nintendo - Super Nintendo Entertainment System", "Nintendo - Game Boy Advance",
                               "Sega - Dreamcast", "Nintendo - Wii", "Sony - PlayStation 3", "Microsoft - Xbox 360",
                               "Nintendo - Nintendo DS", "Sony - PlayStation Portable"]

    @staticmethod
    def lr_repo(system: str) -> str:
        return system.replace(" ", "_")

    def libretro_names(self, system: str) -> list[str]:
        """File names in the libretro box-art collection (via its GitHub mirror), cached for 2 weeks."""
        if system in self.libretro_index:
            return self.libretro_index[system]
        cache = CACHE_DIR / "libretro" / (re.sub(r"[^A-Za-z0-9]+", "_", system) + ".json")
        names = []
        if cache.exists() and time.time() - cache.stat().st_mtime < 14 * 86400:
            names = json.loads(cache.read_text())
        else:
            try:
                api = f"https://api.github.com/repos/libretro-thumbnails/{self.lr_repo(system)}/git/trees"
                root = http_get(f"{api}/master", timeout=20, headers={"Accept": "application/vnd.github+json"})
                sha = next(t["sha"] for t in root["tree"] if t["path"] == "Named_Boxarts")
                sub = http_get(f"{api}/{sha}", timeout=60, headers={"Accept": "application/vnd.github+json"})
                names = sorted(t["path"][:-4] for t in sub["tree"] if t["path"].lower().endswith(".png"))
                if names:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(names))
            except Exception as e:  # noqa: BLE001
                log("libretro index failed for", system, e)
                if cache.exists():
                    names = json.loads(cache.read_text())
        self.libretro_index[system] = names
        return names

    def libretro_find(self, system: str, candidates: list[str], exact_first: str = "") -> str | None:
        names = self.libretro_names(system)
        if not names:
            return None
        if exact_first:
            want = re.sub(r'[&*/:`<>?\\|"]', "_", exact_first)
            if want in names:
                return want
        best, score = None, 0.0
        for cand in candidates:
            base = norm(clean_rom_title(cand))
            if not base or len(base) < 5:
                continue
            single = " " not in base
            for n in names:
                nn = norm(clean_rom_title(n.replace(" _ ", " & ")))   # libretro writes '&' as '_'
                if not nn or nn[:2] != base[:2]:
                    continue
                if sequel_numbers(clean_rom_title(cand)) != sequel_numbers(clean_rom_title(n)):
                    continue                      # never match a different entry in a series
                raw = difflib.SequenceMatcher(None, base, nn).ratio()
                if raw < 0.9 and len(base) >= 10 and (nn.startswith(base + " ")
                                                      or (base.startswith(nn + " ") and len(nn) >= 0.75 * len(base))):
                    raw = 0.9          # 'Fatal Frame II' -> 'Fatal Frame II - Crimson Butterfly'
                if raw < 0.9 or (single and nn != base):
                    continue
                sc = raw + (0.03 if "(USA" in n else 0) - (0.02 if "(Rev" in n or "Demo" in n or "Beta" in n else 0)
                if sc > score:
                    best, score = n, sc
        return best

    def libretro_art(self, system: str, rom_name: str, title: str, extra_titles=()) -> dict:
        match = self.libretro_find(system, [rom_name, title, *extra_titles], exact_first=rom_name)
        if not match:
            return {}
        q = urllib.parse.quote
        b = f"https://raw.githubusercontent.com/libretro-thumbnails/{self.lr_repo(system)}/master"
        return {"cover": f"{b}/Named_Boxarts/{q(match)}.png", "hero": f"{b}/Named_Snaps/{q(match)}.png",
                "logo": f"{b}/Named_Logos/{q(match)}.png", "hero2": f"{b}/Named_Titles/{q(match)}.png",
                "match": f"{system}|{clean_rom_title(match).lower()}"}

    # ---------- SteamGridDB (optional, needs key) ----------
    def sgdb(self, key: str, title: str) -> dict:
        hdr = {"Authorization": f"Bearer {key}"}
        try:
            s = http_get(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(title)}", headers=hdr)
            hits = s.get("data") or []
            if not hits:
                return {}
            gid = max(hits[:5], key=lambda h: similar(title, h.get("name", "")))["id"]
            out = {}
            for kind, path in (("cover", f"grids/game/{gid}?dimensions=600x900"), ("hero", f"heroes/game/{gid}"),
                               ("logo", f"logos/game/{gid}")):
                d = http_get(f"https://www.steamgriddb.com/api/v2/{path}", headers=hdr).get("data") or []
                if d:
                    out[kind] = d[0]["url"]
            return out
        except Exception:  # noqa: BLE001
            return {}

    # ---------- Wikipedia (descriptions for anything) ----------
    def wikipedia(self, titles: list[str], platform: str) -> dict:
        """Description + box art from the game's Wikipedia article."""
        for title in titles[:3]:
            try:
                q = urllib.parse.quote(f"{title} {platform if platform != 'PC' else ''} video game")
                s = http_get(f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=5")
                for hit in s.get("query", {}).get("search", []):
                    if similar(title, re.sub(r"\s*\(.*\)$", "", hit["title"])) < 0.88:
                        continue
                    d = http_get("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(hit["title"].replace(" ", "_")))
                    ext = d.get("extract", "")
                    if not re.search(r"\b(video )?game\b", (d.get("description", "") + " " + ext), re.I):
                        continue
                    img = (d.get("originalimage") or d.get("thumbnail") or {}).get("source")
                    out = {"description": ext}
                    if img and not img.lower().split("?")[0].endswith(".svg"):
                        out["cover"] = img
                    return out
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        return {}

    # ---------- main per-game routine ----------
    def enrich(self, g: dict, force=False):
        cfg = load_config()
        locked = set(json.loads(g.get("locked") or "[]"))
        extra = json.loads(g.get("extra") or "{}")
        orig_title = g["title"]
        info: dict = {}
        art: dict = {}
        is_rom = g["source"] == "rom"
        need_art = force or not g.get("cover") or (g["source"] in ("rom", "folder") and not extra.get("lr_match_done"))
        extra["lr_match_done"] = True
        need_info = force or (not g.get("description") and bool(g.get("installed")))
        if not g.get("installed") and not force:
            # owned-but-not-installed store games: keep the store's own artwork links, no lookups
            self.db.update(g["id"], meta="done" if g.get("cover") else "notfound")
            return

        port = is_port(g)
        if g["source"] in ("folder", "manual") and not extra.get("folder_id_done"):
            extra["folder_id_done"] = True
            try:
                fid = identify_folder(g)
            except Exception as e:  # noqa: BLE001
                fid = {}
                log("folder id failed for", g["title"], e)
            new_title = None
            if fid.get("steam_appid") and "steam_appid" not in locked:
                # check the id really is this game (some modified copies use other games' ids)
                fill_steam_store_cache([fid["steam_appid"]])
                sname = (steam_store_cache().get(fid["steam_appid"]) or {}).get("name", "")
                if sname and max([similar(sname, n) for n in [g["title"], *fid.get("names", [])]] + [0]) >= 0.5:
                    g["steam_appid"] = fid["steam_appid"]
                    info["steam_appid"] = fid["steam_appid"]
                    new_title = sname
            if not new_title and not port and fid.get("company") and "steam_appid" not in locked:
                for n in [*fid.get("names", []), g["title"]][:3]:
                    hit = self.steam_match_by_developer(n, fid["company"])
                    if hit:
                        g["steam_appid"], new_title = hit
                        info["steam_appid"] = hit[0]
                        break
            orig = fid.get("original") or {}
            if not new_title and port and orig.get("name") and not orig.get("multi"):
                new_title = f"{orig['name']} (PC Port)"     # 'rac-rs' -> 'Ratchet & Clank (PC Port)'
            if not new_title:
                new_title = fid.get("gog_name")
            if not new_title:
                for n in fid.get("names", []):
                    # only take a name from the files if it tells us more than the folder name does
                    if norm(n) not in norm(g["title"]) and len(n) <= 80:
                        new_title = n
                        break
            if fid.get("company") and "developer" not in locked and not g.get("developer"):
                info["developer"] = fid["company"]
            extra["folder_id"] = {k: fid.get(k) for k in ("names", "company", "steam_appid", "gog_name", "original", "project") if fid.get(k)}
            if fid.get("original"):
                extra["original"] = fid["original"]
            if new_title and "title" not in locked:
                extra["folder_id"]["title"] = new_title      # also when it already has this name: stops scans renaming it back
            if new_title and "title" not in locked and new_title.strip().casefold() != g["title"].strip().casefold():
                info["title"] = new_title
                g["title"] = new_title          # search art/info under the real name
                need_art = need_info = True
        titles = alt_titles(g)
        appid = g.get("steam_appid")
        if not appid and not is_rom and not port and (need_art or need_info):
            for t in titles[:3]:
                appid = self.steam_match(t)
                time.sleep(1.2)
                if appid:
                    break
        if appid:
            info["steam_appid"] = appid
            if need_info or not g.get("genres"):
                d = self.steam_details(appid)
                time.sleep(1.2)
                if d:
                    extra["steamf"] = steam_features(d)
                    info["description"] = d.get("short_description") or strip_html(d.get("about_the_game", ""))[:800]
                    info["developer"] = ", ".join(d.get("developers") or []) or None
                    info["publisher"] = ", ".join(d.get("publishers") or []) or None
                    info["release"] = (d.get("release_date") or {}).get("date") or None
                    info["genres"] = ", ".join(x.get("description", "") for x in d.get("genres") or []) or None
                    extra["header"] = d.get("header_image") or extra.get("header")
            cdn = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}"
            art.setdefault("cover", f"{cdn}/library_600x900_2x.jpg")
            art.setdefault("hero", f"{cdn}/library_hero.jpg")
            art.setdefault("logo", f"{cdn}/logo.png")
        if is_rom and not extra.get("rom_id_done"):
            try:
                ident = identify_rom(g)
            except Exception as e:  # noqa: BLE001
                ident = None
                log("rom id failed for", g["title"], e)
            extra["rom_id_done"] = True
            if ident:
                extra["rom_id"] = {k: ident.get(k) for k in ("name", "serial") if ident.get(k)}
                if ident.get("name"):
                    extra["rom_name"] = ident["name"]       # exact name -> exact box art match
                    if "title" not in locked:
                        info["title"] = clean_rom_title(ident["name"])
                for k_src, k_dst in (("description", "description"), ("developer", "developer"), ("publisher", "publisher"),
                                     ("genre", "genres"), ("releaseyear", "release")):
                    if ident.get(k_src):
                        info[k_dst] = ident[k_src]
                need_art = True
        if is_rom and need_art:
            system = PLATFORMS.get(extra.get("pid", ""), ("", "", [], ""))[3]
            if system:
                found = self.libretro_art(system, extra.get("rom_name", g["title"]), g["title"], titles)
                if found.get("match"):
                    extra["lr_match"] = found.pop("match")
                art.update({k: v for k, v in found.items() if k not in art})
        elif need_art and not appid and port:
            # PC ports / recomps of console games: use the original game's box art
            orig = extra.get("original") or {}
            # the identified original game only; otherwise the recomp's own names, never a bare one-word series name
            cands = [orig["title"]] if orig.get("title") else [t for t in titles if " " in norm(t)]
            systems = ([orig["system"]] if orig.get("system") else []) + [x for x in self.LR_SYSTEMS_FOR_PC_PORTS if x != orig.get("system")]
            found = {}
            for cand in cands:                       # most specific name first, searched on every console
                for system in systems:
                    found = self.libretro_art(system, "", cand)
                    if found:
                        break
                if found:
                    break
            if found:
                extra["lr_match"] = found.pop("match", None)
                art.update({k: v for k, v in found.items() if k not in art})
        if cfg.get("steamgriddb_key") and (need_art or not g.get("hero") or not g.get("logo")):
            for k, v in self.sgdb(cfg["steamgriddb_key"], g["title"]).items():
                if force or k not in art or not appid:
                    art[k] = v
        if (need_info and not info.get("description")) or (need_art and not art.get("cover")):
            otitle = (extra.get("original") or {}).get("title")
            w = self.wikipedia(([otitle] if otitle else []) + titles, g.get("platform") or "PC")
            if w.get("description") and not info.get("description"):
                info["description"] = w["description"]
            if w.get("cover") and not art.get("cover"):
                art["cover"] = w["cover"]

        wiki_tried = bool(need_info and not appid) or bool(need_art and not art.get("cover"))
        extra["art_source"] = ("steam:" + str(appid)) if appid else ("libretro" if extra.get("lr_match") else extra.get("art_source"))
        upd = {}
        for k in ("description", "developer", "publisher", "release", "genres", "steam_appid"):
            if info.get(k) and k not in locked and (force or not g.get(k)):
                upd[k] = info[k]
        if info.get("title") and info["title"] != orig_title:
            upd["title"] = info["title"]
        for kind in ("cover", "hero", "logo"):
            if kind in locked or (g.get(kind) and not force and (not str(g[kind]).startswith("http"))):
                continue
            src = art.get(kind) or g.get(kind)
            if kind == "cover" and art.get("cover", "").endswith("_2x.jpg"):
                p = self.fetch_image(art["cover"], g["id"], kind) or self.fetch_image(art["cover"].replace("_2x", ""), g["id"], kind)
            else:
                p = self.fetch_image(src, g["id"], kind) if src else None
            if kind == "cover" and not p and not wiki_tried:
                w = self.wikipedia(titles, g.get("platform") or "PC")
                wiki_tried = True
                if w.get("cover"):
                    p = self.fetch_image(w["cover"], g["id"], kind)
                    extra["art_source"] = "wikipedia"
            header_ok = g["source"] in ("steam", "heroic", "lutris") or bool(appid)
            if kind == "cover" and not p and extra.get("header") and header_ok:
                p = self.fetch_image(extra["header"], g["id"], "header")      # last resort: wide banner
            if kind == "hero" and not p and art.get("hero2"):
                p = self.fetch_image(art["hero2"], g["id"], "hero")
            if p:
                upd[kind] = p
        cur = self.db.get(g["id"])          # keep what other parts of Gameshelf saved while we were busy
        fresh = json.loads((cur or {}).get("extra") or "{}")
        for k in ("protondb", "hltb", "size", "news", "rating", "notes", "fixes", "perf", "proton", "proton_auto", "last_exit",
                  "nongame_checked", "auto_hidden", "features_manual", "kids_ok", "kids_hidden", "ps2_widescreen", "dup_ok",
                  "plan_hours", "share_hide",
                  "prefix", "args", "backup", "gh_repo", "gh_tag", "status"):
            if k in fresh:
                extra[k] = fresh[k]
        upd["extra"] = json.dumps(extra)
        upd["meta"] = "done" if (upd.get("cover") or g.get("cover")) else "notfound"
        self.db.update(g["id"], **upd)

    def run(self):
        while True:
            todo = self.db.all("meta='pending' ORDER BY installed DESC, last_played DESC LIMIT 1")
            if not todo:
                self.current = ""
                self.wake.wait(60)
                self.wake.clear()
                continue
            g = todo[0]
            self.current = g["title"]
            try:
                self.enrich(g, force=bool(json.loads(g.get("extra") or "{}").get("force_refresh")))
                if json.loads(self.db.get(g["id"]).get("extra") or "{}").pop("force_refresh", None):
                    ex = json.loads(self.db.get(g["id"])["extra"]); ex.pop("force_refresh", None)
                    self.db.update(g["id"], extra=json.dumps(ex))
            except Exception as e:  # noqa: BLE001
                log("metadata error for", g["title"], e)
                self.db.update(g["id"], meta="error")


# =========================================================================== #
# Proton: per-game fixes (umu GAMEID) and automatic version selection
# =========================================================================== #
def installed_protons() -> list[tuple[str, str]]:
    """[(display name, PROTONPATH value)] best-first. Names umu understands are downloaded on demand."""
    out = [("GE-Proton (latest)", "GE-Proton"), ("UMU-Proton (latest)", "UMU-Latest")]
    found = []
    for root in steam_roots():
        libs = [root / "steamapps"]
        lf = root / "steamapps/libraryfolders.vdf"
        if lf.exists():
            try:
                libs += [Path(v["path"]) / "steamapps" for v in parse_vdf_text(lf.read_text(errors="ignore"))
                         .get("libraryfolders", {}).values() if isinstance(v, dict) and v.get("path")]
            except OSError:
                pass
        for lib in libs:
            for d in (lib / "common").glob("Proton*"):
                if (d / "proton").exists():
                    found.append((d.name, str(d)))
        for d in (root / "compatibilitytools.d").glob("*"):
            if (d / "proton").exists():
                found.append((d.name, str(d)))
    for d in (HOME / ".local/share/umu/compatibilitytools").glob("*") if (HOME / ".local/share/umu/compatibilitytools").is_dir() else []:
        if (d / "proton").exists():
            found.append((d.name, str(d)))

    def rank(item):
        n = item[0].lower()
        if "experimental" in n:
            return (0, 0)
        if "hotfix" in n:
            return (3, 0)
        nums = [int(x) for x in re.findall(r"\d+", n)] or [0]
        return (1 if "ge" not in n else 2, -nums[0], -(nums[1] if len(nums) > 1 else 0))
    seen = set()
    for name, path in sorted(found, key=rank):
        if name not in seen:
            seen.add(name); out.append((name, path))
    return out


class UmuDB:
    """umu-database: maps games from GOG / Epic / Amazon / etc. to the GAMEID that umu's per-game fixes use."""
    URL = "https://raw.githubusercontent.com/Open-Wine-Components/umu-database/main/umu-database.csv"

    def __init__(self):
        self.rows: list[dict] = []
        self.loaded = 0.0

    def load(self):
        if self.rows and time.time() - self.loaded < 86400:
            return
        import csv
        import io
        cache = CACHE_DIR / "umu-database.csv"
        text = ""
        if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
            text = cache.read_text(errors="ignore")
        else:
            try:
                text = http_get(self.URL, timeout=20, raw=True).decode("utf-8", "ignore")
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(text)
            except Exception as e:  # noqa: BLE001
                log("umu-database download failed:", e)
                text = cache.read_text(errors="ignore") if cache.exists() else ""
        self.rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("UMU_ID")]
        self.loaded = time.time()

    def lookup(self, title: str, store: str = "", codename: str = "", exe: str = "") -> str | None:
        self.load()
        st = {"Epic": "egs", "GOG": "gog", "Amazon": "amazon"}.get(store, "")
        if codename and st:
            for r in self.rows:
                if r["STORE"].lower() == st and r["CODENAME"] == codename:
                    return r["UMU_ID"]
        exe_l = Path(exe).name.lower() if exe else ""
        best, score = None, 0.0
        for r in self.rows:
            if exe_l and exe_l in (r.get("EXE_STRINGS (Optional)") or "").lower():
                return r["UMU_ID"]
            sc = similar(title, r["TITLE"])
            if sc > score:
                best, score = r["UMU_ID"], sc
        return best if score >= 0.92 else None


UMUDB = UmuDB()


def umu_gameid(g: dict, exe: str = "") -> str:
    extra = json.loads(g.get("extra") or "{}")
    if extra.get("umu_id"):
        return extra["umu_id"]
    if g.get("steam_appid"):
        return f"umu-{g['steam_appid']}"   # umu applies Steam-keyed fixes from the Steam app id
    try:
        found = UMUDB.lookup(g["title"], g.get("store", ""), exe=exe)
    except Exception:  # noqa: BLE001
        found = None
    return found or "umu-default"


# =========================================================================== #
# Launching
# =========================================================================== #
class Launcher:
    FAIL_SECONDS = 25      # a Windows game that dies faster than this (with an error) "didn't start"
    GOOD_SECONDS = 90      # ...and one that runs this long "works" with that Proton

    def __init__(self, db: DB):
        self.db = db
        self.running: dict[str, subprocess.Popen] = {}
        self.events: list[dict] = []

    def note(self, msg: str):
        self.events.append({"t": time.time(), "msg": msg})
        self.events = self.events[-20:]
        log(msg)

    def pick_proton(self, g: dict, extra: dict, cfg: dict) -> tuple[str, str]:
        """(name, PROTONPATH) for this launch: your choice > what worked before > next one to try."""
        protons = installed_protons()
        if extra.get("proton"):
            val = extra["proton"]
            return next(((n, p) for n, p in protons if p == val or n == val), (val, val))
        auto = extra.get("proton_auto") or {}
        if auto.get("good"):
            hit = next(((n, p) for n, p in protons if p == auto["good"]), None)
            if hit:
                return hit
        default = cfg.get("proton") or "GE-Proton"
        order = sorted(protons, key=lambda x: x[1] != default)
        for n, p in order:
            if p not in auto.get("failed", []):
                return n, p
        return order[0]

    def build(self, g: dict, dry=False) -> tuple[list[str], dict, str | None]:
        cfg = load_config()
        L = json.loads(g.get("launch") or "{}")
        extra = json.loads(g.get("extra") or "{}")
        args = shlex.split(extra.get("args", "")) if extra.get("args") else []
        env = dict(os.environ)
        t = L.get("type")
        if t == "url":
            return ["xdg-open", L["url"]], env, None
        if t == "cmd":
            return list(L["cmd"]), env, None
        if t == "rom":
            tmpl = cfg["emulators"].get(L["platform"], "")
            if not tmpl:
                raise RuntimeError(f"No emulator set for {PLATFORMS[L['platform']][0]}. Add one in Settings → Emulators.")
            rom = L["file"]
            dirs = {str(Path(rom).parent)}
            if L.get("discs") and len(L["discs"]) > 1:
                # multi-disc game: an .m3u playlist lets the emulator swap discs
                m3u_dir = DATA_DIR / "m3u"
                m3u_dir.mkdir(parents=True, exist_ok=True)
                m3u = m3u_dir / (re.sub(r"[^A-Za-z0-9 ._-]+", "_", g["title"])[:80] + ".m3u")
                m3u.write_text("\n".join(L["discs"]) + "\n")
                rom = str(m3u)
                dirs |= {str(Path(d).parent) for d in L["discs"]} | {str(m3u_dir)}
            parts = []
            for tok in shlex.split(tmpl):
                tok = re.sub(r"\{core:([^}]+)\}", lambda m: retroarch_core(m.group(1)), tok)
                parts.append(tok.replace("{rom}", rom))
            if parts[:2] == ["flatpak", "run"]:
                # sandboxed emulators can't always see ~/Games: give this one access to the game's folder(s)
                for d in sorted(dirs):
                    parts.insert(2, f"--filesystem={d}")
            return parts + args, env, str(Path(L["file"]).parent)
        if t == "file":
            f = Path(L["file"])
            if not f.exists():
                raise RuntimeError(f"Can't find {f}")
            cwd = str(f.parent)
            kind = _kind(f) or ("exe" if f.suffix.lower() in (".exe", ".msi", ".bat") else None)
            if kind == "exe" or f.suffix.lower() in (".msi", ".bat"):
                umu = which_any("umu-run")
                env["WINEPREFIX"] = os.path.expanduser(extra.get("prefix") or cfg.get("wineprefix") or str(HOME / "Games/umu/umu-default"))
                Path(env["WINEPREFIX"]).mkdir(parents=True, exist_ok=True)
                apply_fixes(g, extra, env, f, dry)
                if umu:
                    env["GAMEID"] = umu_gameid(g, str(f))
                    pname, ppath = self.pick_proton(g, extra, cfg)
                    env["PROTONPATH"] = ppath
                    env["GAMESHELF_PROTON_NAME"] = pname
                    if env["GAMEID"] != "umu-default":
                        env.setdefault("STORE", {"Epic": "egs", "GOG": "gog", "Amazon": "amazon"}.get(g.get("store", ""), "none"))
                    return [umu, str(f)] + args, env, cwd
                if shutil.which("wine"):
                    return ["wine", str(f)] + args, env, cwd
                raise RuntimeError("Windows games need umu-run (Bazzite includes it) or wine.")
            if kind == "sh":
                return ["bash", str(f)] + args, env, cwd
            if not os.access(f, os.X_OK):
                os.chmod(f, f.stat().st_mode | 0o111)
            return [str(f)] + args, env, cwd
        if t == "command":
            return shlex.split(L["command"]) + args, env, L.get("cwd")
        raise RuntimeError("This game has no launch method - edit it to pick one.")

    def learn(self, g: dict, proton: str, pname: str, rc: int, secs: int):
        """Remember which Proton works for this game; move on to the next one if it crashed at startup."""
        extra = json.loads(g.get("extra") or "{}")
        auto = extra.setdefault("proton_auto", {"failed": []})
        auto.setdefault("failed", [])
        if secs >= self.GOOD_SECONDS:
            if auto.get("good") != proton:
                auto["good"] = proton
                self.note(f"{g['title']} works with {pname} — it'll use that from now on.")
        elif secs < self.FAIL_SECONDS and rc not in (0, None) and auto.get("good") != proton:
            if proton not in auto["failed"]:
                auto["failed"].append(proton)
            nxt = self.pick_proton(g, extra, load_config())[0]
            if len(auto["failed"]) >= len(installed_protons()):
                auto["failed"] = []
                self.note(f"{g['title']} didn't start with any Proton version. Check ✎ Edit → Launch.")
            else:
                self.note(f"{g['title']} closed right away on {pname}. Next launch will try {nxt}.")
        auto["last"] = pname
        extra["proton_auto"] = auto
        self.db.update(g["id"], extra=json.dumps(extra))

    def launch(self, gid: str) -> str:
        g = self.db.get(gid)
        if not g:
            raise RuntimeError("Game not found")
        if gid in self.running and self.running[gid].poll() is None:
            return "already running"
        cmd, env, cwd = self.build(g)
        L0 = json.loads(g.get("launch") or "{}")
        cfg = load_config()
        extra0 = json.loads(g.get("extra") or "{}")
        if L0.get("type") in ("file", "rom", "command"):
            perf = {**(cfg.get("perf_defaults") or {}), **(extra0.get("perf") or {})}
            cmd = apply_perf(cmd, env, perf)
        if cfg.get("backup_before_launch") and extra0.get("backup", True) and g["source"] != "rom" and ludusavi_cmd():
            try:
                save_backup(g)        # finish the backup before the game can touch its saves
            except Exception as e:  # noqa: BLE001
                log("backup skipped:", e)
        log("launch:", g["title"], "→", " ".join(shlex.quote(c) for c in cmd),
            f"[GAMEID={env.get('GAMEID')} PROTON={env.get('GAMESHELF_PROTON_NAME')}]" if "PROTONPATH" in env else "")
        (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
        logpath = DATA_DIR / "logs" / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[-80:] + ".log")
        logf = open(logpath, "w")
        logf.write(f"# {g['title']} - {time.strftime('%Y-%m-%d %H:%M:%S')}\n# {' '.join(shlex.quote(c) for c in cmd)}\n")
        for k in ("GAMEID", "PROTONPATH", "WINEPREFIX", "MANGOHUD", "DXVK_HDR", *{e for v in FIXES.values() for e in v[2]}):
            if k in env:
                logf.write(f"# {k}={env[k]}\n")
        logf.flush()
        shutil.copy2(logpath, DATA_DIR / "last-launch.log") if logpath.exists() else None
        p = subprocess.Popen(cmd, env=env, cwd=cwd, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        self.last_proc = p
        self.last_launch, self.last_launch_id = time.time(), gid
        start = int(time.time())
        if g.get("installed"):
            self.db.update(gid, last_played=start)
        L = json.loads(g.get("launch") or "{}")
        if L.get("type") in ("file", "rom", "command"):  # we own the process -> track playtime
            self.running[gid] = p

            proton = env.get("PROTONPATH")
            pname = env.get("GAMESHELF_PROTON_NAME")
            pinned = bool(json.loads(g.get("extra") or "{}").get("proton"))

            def wait():
                rc = p.wait()
                secs = int(time.time()) - start
                cur = self.db.get(gid)
                if cur:
                    ex = json.loads(cur.get("extra") or "{}")
                    ex["last_exit"] = {"code": rc, "seconds": secs, "time": int(time.time()), "log": str(logpath)}
                    self.db.update(gid, extra=json.dumps(ex))
                    cur = self.db.get(gid)
                if cur and secs >= 60:
                    self.db.update(gid, playtime=(cur.get("playtime") or 0) + secs // 60)
                if cur and proton and not pinned:
                    self.learn(cur, proton, pname, rc, secs)
                self.running.pop(gid, None)
            threading.Thread(target=wait, daemon=True).start()
        return "launched"


# =========================================================================== #
# Self-updater: checks GitHub for a newer version and installs it
# =========================================================================== #
def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


class Updater(threading.Thread):
    FILES = ("gameshelf.py", "ui.html", "phone.html", "gameshelf.svg", "install.sh", "README.md")

    def __init__(self, launcher: "Launcher"):
        super().__init__(daemon=True)
        self.launcher = launcher
        self.state = {"checked": 0, "latest": None, "error": None, "busy": False}
        self.wake = threading.Event()

    def latest(self, repo: str) -> tuple[str, str] | None:
        """(version, zip url) of the newest release or version tag."""
        api = f"https://api.github.com/repos/{repo}"
        hdr = {"Accept": "application/vnd.github+json"}
        rel = None
        try:
            rel = http_get(f"{api}/releases/latest", headers=hdr)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        tags = [t["name"] for t in http_get(f"{api}/tags?per_page=100", headers=hdr) if re.match(r"^v?\d+\.\d+", t["name"])]
        best = max(tags, key=vtuple) if tags else None
        if rel and (not best or vtuple(rel["tag_name"]) >= vtuple(best)):
            want = "gameshelf-steamdeck.zip" if edition() == "deck" else "gameshelf.zip"
            assets = rel.get("assets", [])
            asset = next((a["browser_download_url"] for a in assets if a["name"] == want), None) or \
                next((a["browser_download_url"] for a in assets if a["name"].endswith(".zip") and "steamdeck" not in a["name"]), None)
            return rel["tag_name"], asset or rel["zipball_url"]
        if not best:
            return None
        return best, f"https://codeload.github.com/{repo}/zip/refs/tags/{best}"

    def check(self, install=True) -> dict:
        cfg = load_config()
        repo = cfg.get("update_repo") or UPDATE_REPO
        self.state.update(busy=True, error=None)
        try:
            found = self.latest(repo)
            self.state["checked"] = int(time.time())
            if not found:
                self.state["latest"] = None
                return self.state
            tag, url = found
            self.state["latest"] = tag.lstrip("v")
            if vtuple(tag) > vtuple(VERSION) and install:
                self.install(tag, url)
        except Exception as e:  # noqa: BLE001
            self.state["error"] = str(e)
            log("update check failed:", e)
        finally:
            self.state["busy"] = False
        return self.state

    def install(self, tag: str, url: str):
        import tempfile
        import zipfile
        log(f"updating {VERSION} -> {tag}")
        data = http_get(url, timeout=120, raw=True)
        with tempfile.TemporaryDirectory(prefix="gameshelf-update-") as tmp:
            zpath = Path(tmp) / "update.zip"
            zpath.write_bytes(data)
            with zipfile.ZipFile(zpath) as z:
                for n in z.namelist():  # refuse anything that would escape the temp folder
                    if n.startswith("/") or ".." in Path(n).parts:
                        raise RuntimeError("unsafe file in update")
                z.extractall(Path(tmp) / "x")
            src = next((p.parent for p in (Path(tmp) / "x").rglob("gameshelf.py")), None)
            if not src or not (src / "ui.html").exists():
                raise RuntimeError("update is missing files")
            new_ver = re.search(r'^VERSION = "([^"]+)"', (src / "gameshelf.py").read_text(), re.M)
            if not new_ver or vtuple(new_ver.group(1)) <= vtuple(VERSION):
                raise RuntimeError("update isn't newer than this version")
            chk = subprocess.run([sys.executable, "-m", "py_compile", str(src / "gameshelf.py")], capture_output=True, text=True)
            if chk.returncode != 0:
                raise RuntimeError("update failed a safety check: " + chk.stderr[-300:])
            backup = HERE.parent / "app.previous"
            shutil.rmtree(backup, ignore_errors=True)
            shutil.copytree(HERE, backup, ignore=shutil.ignore_patterns("__pycache__"))
            for f in {*self.FILES, *(p.name for p in src.iterdir() if p.is_file() and p.suffix in (".py", ".html", ".svg", ".sh", ".md"))}:
                if (src / f).exists():
                    shutil.copy2(src / f, HERE / f)
            if (src / "deck").is_dir():
                shutil.copytree(src / "deck", HERE / "deck", dirs_exist_ok=True)
            icon = HOME / ".local/share/icons/hicolor/scalable/apps/gameshelf.svg"
            if (src / "gameshelf.svg").exists() and icon.parent.exists():
                shutil.copy2(src / "gameshelf.svg", icon)
        (DATA_DIR / "update.json").write_text(json.dumps({"from": VERSION, "to": new_ver.group(1), "time": int(time.time())}))
        log(f"updated to {new_ver.group(1)} - restarting")
        self.restart()

    def restart(self):
        # wait for games we're tracking playtime for to finish first
        while any(p.poll() is None for p in self.launcher.running.values()):
            time.sleep(30)
        time.sleep(1)
        os.execv(sys.executable, [sys.executable, str(HERE / "gameshelf.py"), "serve"])

    def run(self):
        time.sleep(20)
        while True:
            if load_config().get("auto_update", True) and os.access(HERE, os.W_OK):
                self.check()
            self.wake.wait(6 * 3600)
            self.wake.clear()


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


def shortcut_appid(exe: str, name: str) -> int:
    return (zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF) | 0x80000000


def steam_running() -> bool:
    for c in running_cmdlines():
        if re.search(r"(^|/)steam(\.sh)?( |$)|steamwebhelper|ubuntu12_32/steam", c):
            return True
    return False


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
    users = []
    for root in steam_roots():
        users += [d for d in (root / "userdata").glob("*") if d.name.isdigit() and d.name != "0" and (d / "config").is_dir()]
    if not users:
        raise RuntimeError("Couldn't find your Steam user folder. Open Steam once, then try again.")
    games = [g for g in db.all("installed=1 AND hidden=0") if g["source"] in srcs]
    seen_names: dict[str, int] = {}
    for g in games:
        n = seen_names.get(g["title"].lower(), 0)
        seen_names[g["title"].lower()] = n + 1
        if n:
            g["title"] = f"{g['title']} ({g.get('platform') or g.get('store')})" if n == 1 else f"{g['title']} ({n + 1})"
    exe = gameshelf_cmd()
    entries = []
    for g in games:
        name = g["title"]
        e = {"appid": 0, "AppName": name, "Exe": f'"{exe}"', "StartDir": f'"{HOME}"', "icon": "",
             "ShortcutPath": "", "LaunchOptions": f'launch "{g["id"]}"', "IsHidden": 0, "AllowDesktopConfig": 1,
             "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0,
             "LastPlayTime": 0, "FlatpakAppID": "", "tags": {"0": "Gameshelf", "1": g.get("platform") or "PC"}}
        uid = shortcut_appid(f'"{exe}"', name)
        e["appid"] = uid
        entries.append((e, g, uid))
    if sc.get("add_gameshelf", True):
        e = {"appid": 0, "AppName": "Gameshelf", "Exe": f'"{exe}"', "StartDir": f'"{HOME}"',
             "icon": str(HOME / ".local/share/icons/hicolor/scalable/apps/gameshelf.svg"), "ShortcutPath": "",
             "LaunchOptions": "open --couch --wait", "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0,
             "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0, "FlatpakAppID": "",
             "tags": {"0": "Gameshelf"}}
        uid = shortcut_appid(f'"{exe}"', "Gameshelf")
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
                existing = read_kv(f.read_bytes())[0].get("shortcuts", {})
            except Exception:  # noqa: BLE001
                existing = {}
            shutil.copy2(f, cfgdir / "shortcuts.vdf.gameshelf-backup")
        # keep everything that isn't ours
        keep = [v for v in existing.values() if isinstance(v, dict) and "Gameshelf" not in (v.get("tags") or {}).values()]
        allv = keep + [e for e, _, _ in entries]
        f.write_bytes(write_kv({"shortcuts": {str(i): v for i, v in enumerate(allv)}}))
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


# =========================================================================== #
# 2. Performance toggles (MangoHud, GameMode, gamescope / FSR, HDR, FPS cap)
# =========================================================================== #
def perf_tools() -> dict:
    return {"mangohud": bool(shutil.which("mangohud")), "gamemode": bool(shutil.which("gamemoderun")),
            "gamescope": bool(shutil.which("gamescope"))}


def apply_perf(cmd: list[str], env: dict, perf: dict) -> list[str]:
    tools = perf_tools()
    if perf.get("mangohud") and tools["mangohud"]:
        env["MANGOHUD"] = "1"
    nested = in_game_mode()                     # already inside gamescope (Steam Game Mode): don't nest another
    if perf.get("fps_cap") and tools["mangohud"] and (not perf.get("gamescope") or nested):
        env["MANGOHUD"] = "1"
        extra = "" if perf.get("mangohud") else ",no_display"     # cap the frame rate without showing the overlay
        env["MANGOHUD_CONFIG"] = (env.get("MANGOHUD_CONFIG", "") + f",fps_limit={int(perf['fps_cap'])}{extra}").strip(",")
    if perf.get("gamescope") and tools["gamescope"] and not nested:
        gs_cmd = ["gamescope", "-f"]
        if perf.get("width") and perf.get("height"):
            gs_cmd += ["-W", str(perf["width"]), "-H", str(perf["height"])]
        if perf.get("render_width") and perf.get("render_height"):
            gs_cmd += ["-w", str(perf["render_width"]), "-h", str(perf["render_height"])]
        if perf.get("fsr"):
            gs_cmd += ["-F", "fsr"]
        if perf.get("fps_cap"):
            gs_cmd += ["-r", str(int(perf["fps_cap"]))]
        if perf.get("hdr"):
            gs_cmd += ["--hdr-enabled"]
            env["DXVK_HDR"] = "1"
        if perf.get("mangohud") and tools["mangohud"]:
            gs_cmd += ["--mangoapp"]
            env.pop("MANGOHUD", None)
        cmd = gs_cmd + ["--"] + cmd
    elif perf.get("hdr"):
        env["DXVK_HDR"] = "1"
        env["PROTON_ENABLE_HDR"] = "1"
    if perf.get("gamemode") and tools["gamemode"]:
        cmd = ["gamemoderun"] + cmd
    return cmd


# =========================================================================== #
# 3. Recomp / GitHub-project updater
# =========================================================================== #
def guess_repo(folder_name: str) -> str | None:
    m = re.match(r"^gh-([A-Za-z0-9-]+?)-(.+)$", folder_name)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return None


def gh_api(path: str):
    return http_get(f"https://api.github.com/{path}", timeout=20, headers={"Accept": "application/vnd.github+json"})


def pick_asset(assets: list[dict], current_file: str) -> dict | None:
    def score(a):
        n = a["name"].lower()
        if re.search(r"(windows|win64|win32|\.exe$|macos|darwin|osx|\.dmg$|arm64|aarch64|\.sha256|\.sig$|source|\.flatpak$|\.deb$|\.rpm$|\.msi$|\.apk$)", n):
            return -1
        sc = 0
        if "linux" in n: sc += 5
        if "x86_64" in n or "amd64" in n or "x64" in n: sc += 3
        if n.endswith(".appimage"): sc += 12 if current_file.lower().endswith(".appimage") else 2
        if n.endswith((".tar.gz", ".tgz", ".tar.xz", ".zip")): sc += 3
        if "steamdeck" in n or "steam-deck" in n: sc += 1
        return sc
    ok = [a for a in assets if score(a) > 0]
    return max(ok, key=score) if ok else None


def check_project_update(g: dict) -> dict:
    extra = json.loads(g.get("extra") or "{}")
    repo = extra.get("gh_repo") or guess_repo(Path(g.get("path") or "").name)
    if not repo:
        return {"repo": None}
    try:
        rel = gh_api(f"repos/{repo}/releases/latest")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"repo": repo, "latest": None, "current": extra.get("gh_tag"), "update": False, "note": "no releases yet"}
        raise
    asset = pick_asset(rel.get("assets", []), json.loads(g.get("launch") or "{}").get("file", ""))
    cur = extra.get("gh_tag")
    return {"repo": repo, "latest": rel.get("tag_name"), "current": cur, "asset": asset and asset["name"],
            "asset_url": asset and asset["browser_download_url"], "notes": (rel.get("body") or "")[:1500],
            "update": bool(asset) and rel.get("tag_name") != cur}


def install_project_update(db: "DB", g: dict) -> str:
    import tarfile
    import tempfile
    import zipfile
    info = check_project_update(g)
    if not info.get("asset_url"):
        raise RuntimeError("No Linux download found in that project's latest release.")
    folder = Path(g["path"])
    backup = folder.parent / ".gameshelf-backups" / f"{folder.name}-{int(time.time())}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, backup, symlinks=True)
    data = http_get(info["asset_url"], timeout=600, raw=True)
    name = info["asset"].lower()
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / info["asset"]
        f.write_bytes(data)
        if name.endswith(".appimage"):
            cur = json.loads(g.get("launch") or "{}").get("file", "")
            dest = Path(cur) if cur.lower().endswith(".appimage") and Path(cur).parent == folder else folder / info["asset"]
            shutil.copy2(f, dest)
            os.chmod(dest, 0o755)
        else:
            out = Path(tmp) / "x"
            if name.endswith(".zip"):
                with zipfile.ZipFile(f) as z:
                    for n in z.namelist():
                        if n.startswith("/") or ".." in Path(n).parts:
                            raise RuntimeError("unsafe file in download")
                    z.extractall(out)
            else:
                with tarfile.open(f) as t:
                    for m in t.getmembers():
                        if m.name.startswith("/") or ".." in Path(m.name).parts or m.islnk():
                            raise RuntimeError("unsafe file in download")
                    t.extractall(out)
            kids = list(out.iterdir())
            src = kids[0] if len(kids) == 1 and kids[0].is_dir() else out
            shutil.copytree(src, folder, dirs_exist_ok=True, symlinks=True)
    extra = json.loads(g.get("extra") or "{}")
    extra["gh_tag"] = info["latest"]
    extra["gh_repo"] = info["repo"]
    extra["candidates"] = [c["path"] for c in find_launch_candidates(folder)[:12]]
    db.update(g["id"], extra=json.dumps(extra))
    return f"Updated to {info['latest']} (old version backed up in {backup.parent.name})"


# =========================================================================== #
# 4. Save backups (Ludusavi)
# =========================================================================== #
BACKUP_DIR = HOME / "Games" / "Save Backups"


def ludusavi_cmd() -> list[str] | None:
    if shutil.which("ludusavi"):
        return ["ludusavi"]
    if "com.github.mtkennerly.ludusavi" in flatpaks():
        return ["flatpak", "run", "com.github.mtkennerly.ludusavi"]
    return None


def save_backup(g: dict, restore=False) -> str:
    cmd = ludusavi_cmd()
    if not cmd:
        raise RuntimeError("Save backups need Ludusavi - install it from ⚙ Settings → Saves.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    extra = json.loads(g.get("extra") or "{}")
    name = extra.get("ludusavi_name") or g["title"]
    args = cmd + (["restore"] if restore else ["backup"]) + ["--force", "--path", str(BACKUP_DIR)]
    L = json.loads(g.get("launch") or "{}")
    if not restore and (L.get("file", "").lower().endswith(".exe")):
        args += ["--wine-prefix", os.path.expanduser(extra.get("prefix") or load_config().get("wineprefix"))]
    r = subprocess.run(args + [name], capture_output=True, text=True, timeout=90)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        if re.search(r"no info|unknown game|not found|no games", out, re.I):
            raise RuntimeError(f"Ludusavi doesn't know where '{name}' keeps its saves.")
        raise RuntimeError(out[-300:] or "Ludusavi failed")
    if not restore and (load_config().get("cloud") or {}).get("auto", True):
        cloud_upload(delay=90)
    return "Saves restored" if restore else "Saves backed up"


# =========================================================================== #
# 7. Live playtime for games launched outside Gameshelf (Steam, Heroic, Lutris, ...)
# =========================================================================== #
class PlaytimeWatcher(threading.Thread):
    TICK = 20

    def __init__(self, db: "DB", launcher: "Launcher"):
        super().__init__(daemon=True)
        self.db, self.launcher = db, launcher
        self.active: dict[str, float] = {}

    def markers(self, g: dict) -> list[str]:
        out = []
        if g["source"] == "steam" and g.get("steam_appid"):
            out.append(f"appid={g['steam_appid']} ")
        p = g.get("path")
        if p and len(p) > 12 and g["source"] != "steam":
            out.append(p.lower() if g["source"] in ("rom", "manual") and Path(p).suffix else p.lower().rstrip("/") + "/")
        if g["source"] == "steam" and p and len(p) > 12:
            out.append(p.lower() + "/")
        return out

    @staticmethod
    def shared_dirs(games: list[dict]) -> set[str]:
        """Folders that hold more than one game (or are library folders): seeing them running says nothing."""
        paths = sorted({(g.get("path") or "").lower().rstrip("/") for g in games if g.get("path")})
        out = {os.path.expanduser(f.get("path", "")).lower().rstrip("/") + "/" for f in load_config().get("folders", [])}
        out |= {str(HOME).lower() + "/", str(HOME).lower() + "/games/"}
        for i, p in enumerate(paths):
            if i + 1 < len(paths) and paths[i + 1].startswith(p + "/"):
                out.add(p + "/")
        return out

    def run(self):
        while True:
            time.sleep(self.TICK)
            try:
                procs = " \n ".join(c + " " for c in running_cmdlines())
                now = time.time()
                games = self.db.all("installed=1")
                shared = self.shared_dirs(games)
                for g in games:
                    if g["id"] in self.launcher.running:
                        continue
                    on = any(m in procs for m in self.markers(g) if m not in shared)
                    if on:
                        last = self.active.get(g["id"])
                        if last:
                            mins_add = (now - last) / 60
                            ex = json.loads(g.get("extra") or "{}")
                            ex["pt_frac"] = ex.get("pt_frac", 0) + mins_add
                            whole = int(ex["pt_frac"])
                            ex["pt_frac"] -= whole
                            self.db.update(g["id"], playtime=(g.get("playtime") or 0) + whole,
                                           last_played=int(now), extra=json.dumps(ex))
                        else:
                            self.db.update(g["id"], last_played=int(now))
                        self.active[g["id"]] = now
                    else:
                        self.active.pop(g["id"], None)
            except Exception as e:  # noqa: BLE001
                log("playtime watcher:", e)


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
                log("rom database download failed:", path, e)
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
    if pid in CART_DB and rom.suffix.lower() not in (".zip", ".7z"):
        crc = file_crc32(rom)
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
        exe = gameshelf_cmd()
        ids.add(str(shortcut_appid(f'"{exe}"', g["title"])))   # Game Mode shortcut made by Gameshelf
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
        global _FLATPAKS
        _FLATPAKS = None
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


# =========================================================================== #
# Web server
# =========================================================================== #
TOKEN = secrets.token_urlsafe(24)
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
               ".ico": "image/x-icon", ".svg": "image/svg+xml"}


def group_keys(g: dict) -> set[str]:
    ex = json.loads(g.get("extra") or "{}")
    keys = set()
    if g.get("steam_appid") and g["source"] in ("steam", "heroic", "lutris") or (g.get("steam_appid") and not is_port(g)):
        keys.add("steam:" + str(g["steam_appid"]))
    if ex.get("lr_match"):
        keys.add("t:" + norm(ex["lr_match"].split("|", 1)[1]))
    if (ex.get("original") or {}).get("title") and len(norm(ex["original"]["title"])) >= 6:
        keys.add("t:" + norm(ex["original"]["title"]))
    titles = [g["title"]] + (alt_titles(g) if g["source"] in ("folder", "manual") else [])
    for t in titles:
        n = norm(t)
        if len(n) >= 6:
            keys.add("t:" + n)
        m = re.match(r"^\s*([A-Za-z0-9]{2,5})\s+-\s+(.+)$", t)       # 'CTR - Crash Team Racing'
        if m and m.group(1).isupper() and len(norm(m.group(2))) >= 10:
            keys.add("t:" + norm(m.group(2)))
    return keys or {"id:" + g["id"]}


def group_key(g: dict) -> str:
    return sorted(group_keys(g))[0]


def version_rank(g: dict) -> tuple:
    """Which copy of a game gets the card: installed first, then recomp/port > PC store > emulated ROM."""
    pref = {"folder": 0, "manual": 1, "steam": 2, "heroic": 3, "lutris": 4, "rom": 5}.get(g["source"], 6)
    return (0 if g.get("installed") else 1, pref, -(g.get("last_played") or 0))


def grouped(games: list[dict]) -> dict[str, list[dict]]:
    """Union games that share any key (Steam id, box-art match, cleaned-up title)."""
    parent = list(range(len(games)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner: dict[str, int] = {}
    for i, g in enumerate(games):
        for k in group_keys(g):
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[dict]] = {}
    for i, g in enumerate(games):
        groups.setdefault(find(i), []).append(g)
    out = {}
    for lst in groups.values():
        lst.sort(key=version_rank)
        out["g:" + lst[0]["id"]] = lst
    return out


def version_label(g: dict) -> str:
    if g["source"] == "rom":
        return f"{g.get('platform')} (original, emulated)"
    if g["source"] == "folder":
        return f"{g.get('store')} (PC version)"
    return g.get("store") or g["source"]


def public(g: dict, full=False) -> dict:
    v = int(time.time()) // 3600
    out = {k: g.get(k) for k in ("id", "source", "store", "title", "platform", "installed", "favorite", "hidden",
                                 "playtime", "last_played", "added_at", "genres", "release", "meta", "status")}
    out["collections"] = json.loads(g.get("collections") or "[]")
    ym = re.search(r"(19[5-9]\d|20\d\d)", g.get("release") or "")
    out["year"] = int(ym.group(1)) if ym else None
    _ex = json.loads(g.get("extra") or "{}")
    out["discs"] = _ex.get("discs")
    out["serial"] = (_ex.get("rom_id") or {}).get("serial")
    out["original"] = _ex.get("original")
    out["project"] = (_ex.get("folder_id") or {}).get("project")
    out["protondb"] = (_ex.get("protondb") or {}).get("tier")
    out["size"] = (_ex.get("size") or {}).get("bytes")
    out["rating"] = _ex.get("rating") or 0
    out["notes"] = _ex.get("notes") or ""
    out["fixes"] = {k: v for k, v in (_ex.get("fixes") or {}).items() if v}
    nw = ((_ex.get("news") or {}).get("items") or [{}])[0]
    out["news_date"] = nw.get("date") or 0
    out["hltb_main"] = (_ex.get("hltb") or {}).get("main")
    out["features"] = game_features(_ex)
    out["features_manual"] = _ex.get("features_manual") or {}
    out["mature"] = is_mature(g, _ex)
    out["auto_hidden"] = bool(_ex.get("auto_hidden"))
    out["kids_ok"], out["kids_hidden"] = bool(_ex.get("kids_ok")), bool(_ex.get("kids_hidden"))
    out["ps2_widescreen"] = _ex.get("ps2_widescreen") or "default"
    out["share_hide"] = bool(_ex.get("share_hide"))
    out["protondb_tier"] = (_ex.get("protondb") or {}).get("tier")
    ex0 = json.loads(g.get("extra") or "{}")
    out["update_available"] = bool(ex0.get("gh_latest") and ex0.get("gh_latest") != ex0.get("gh_tag"))
    for kind in ("cover", "hero", "logo"):
        val = g.get(kind)
        out[kind] = (f"/img?id={urllib.parse.quote(g['id'])}&k={kind}&v={v}" if val and not str(val).startswith("http")
                     else val)
    if full:
        extra = json.loads(g.get("extra") or "{}")
        out.update({k: g.get(k) for k in ("description", "developer", "publisher", "path", "steam_appid", "locked")})
        out["launch"] = json.loads(g.get("launch") or "{}")
        out["candidates"] = extra.get("candidates", [])
        out["args"] = extra.get("args", "")
        out["prefix"] = extra.get("prefix", "")
        out["proton"] = extra.get("proton", "")
        out["proton_auto"] = extra.get("proton_auto") or {}
        out["perf"] = extra.get("perf") or {}
        out["backup"] = extra.get("backup", True)
        out["gh_repo"] = extra.get("gh_repo") or (guess_repo(Path(g.get("path") or "").name) if g["source"] == "folder" else None)
        out["gh_tag"] = extra.get("gh_tag")
        out["gh_latest"] = extra.get("gh_latest")
        out["ludusavi_name"] = extra.get("ludusavi_name", "")
        out["last_exit"] = extra.get("last_exit")
        out["header"] = extra.get("header")
    return out


def running_games(launcher: "Launcher") -> list[str]:
    ids = [gid for gid, p in launcher.running.items() if p.poll() is None]
    w = getattr(launcher, "watcher", None)
    if w:
        ids += [gid for gid, t in w.active.items() if time.time() - t < 60 and gid not in ids]
    if time.time() - getattr(launcher, "last_launch", 0) < 8:      # just launched: game window may not be up yet
        ids.append(getattr(launcher, "last_launch_id", ""))
    return list(dict.fromkeys(i for i in ids if i))


def make_handler(db: DB, lib: Library, meta: Metadata, launcher: Launcher, updater: "Updater", sizes: "Sizes | None" = None):
    sizes = sizes or Sizes(db)
    ui_path = HERE / "ui.html"

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_host(self):
            h = (self.headers.get("Host") or "").split(":")[0]
            return h in ("127.0.0.1", "localhost")

        def send(self, code, body, ctype="application/json", extra_headers=None):
            b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if not self._ok_host():
                return self.send(403, {"error": "forbidden"})
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path == "/":
                page = ui_path.read_text().replace("__TOKEN__", TOKEN).replace("__VERSION__", VERSION)
                return self.send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/api/ping":
                return self.send(200, {"ok": True, "app": APP})
            if u.path == "/shot":         # only serves files that are in that game's own screenshot list
                g = db.get(q.get("id", ""))
                shots = screenshots(g) if g else []
                try:
                    p = Path(shots[int(q.get("n", -1))])
                except (ValueError, IndexError):
                    return self.send(404, b"", "text/plain")
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "image/png"), {"Cache-Control": "max-age=3600"})
            if u.path == "/img":
                g = db.get(q.get("id", ""))
                p = Path(g.get(q.get("k", "cover")) or "") if g and q.get("k", "cover") in ("cover", "hero", "logo", "header") else None
                if not p or not p.is_file():
                    return self.send(404, b"", "text/plain")
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                                 {"Cache-Control": "max-age=86400"})
            # everything below needs the token (sent as header by the UI)
            if self.headers.get("X-Token") != TOKEN:
                return self.send(403, {"error": "bad token"})
            if u.path == "/api/games":
                allg = db.all()
                out = []
                for k, lst in grouped([g for g in allg if not g.get("hidden")]).items():
                    for i, g in enumerate(lst):
                        pg = public(g); pg["group"] = k; pg["primary"] = i == 0; pg["versions"] = len(lst)
                        out.append(pg)
                out += [{**public(g), "group": "hidden:" + g["id"], "primary": True, "versions": 1} for g in allg if g.get("hidden")]
                return self.send(200, overlay_profile(db, out))
            if u.path == "/api/game":
                g = db.get(q.get("id", ""))
                if not g:
                    return self.send(404, {"error": "not found"})
                pg = public(g, True)
                grp = next((lst for k, lst in grouped([x for x in db.all() if not x.get("hidden")]).items()
                            if any(x["id"] == g["id"] for x in lst)), [g])
                pg["versions"] = [{"id": x["id"], "label": version_label(x), "installed": x["installed"], "title": x["title"]}
                                  for x in grp]
                ov = overlay_profile(db, [pg])
                if not ov:
                    return self.send(404, {"error": "not found"})
                return self.send(200, ov[0])
            if u.path == "/api/debug":
                return self.send(200, {"text": debug_info(db, q.get("id"), launcher)})
            if u.path == "/api/screens":
                g = db.get(q.get("id", ""))
                return self.send(200, [f"/shot?id={urllib.parse.quote(g['id'])}&n={i}" for i, _ in enumerate(screenshots(g))] if g else [])
            if u.path == "/api/emulators/health":
                return self.send(200, emulator_health(db))
            if u.path == "/api/tools":
                return self.send(200, {**perf_tools(), "ludusavi": bool(ludusavi_cmd()), "steam_running": steam_running()})
            if u.path == "/api/status":
                pend = len(db.all("meta='pending'"))
                note = _jload(DATA_DIR / "update.json", None)
                return self.send(200, {**lib.status, "meta_pending": pend, "meta_current": meta.current, "version": VERSION,
                                       "update": {**updater.state, "just_updated": note}, "events": launcher.events[-5:],
                                       "running": [{"id": i, "title": (db.get(i) or {}).get("title", "")} for i in running_games(launcher)],
                                       "rev": db.c.total_changes})       # goes up whenever anything in the library changes
            if u.path == "/api/storage":
                return self.send(200, sizes.report())
            if u.path == "/api/deck":
                return self.send(200, deck_status())
            if u.path == "/api/plan":
                return self.send(200, plan_get(db))
            if u.path == "/api/health_check":
                return self.send(200, health_check(db))
            if u.path == "/api/duplicates":
                return self.send(200, find_duplicates(db))
            if u.path == "/api/emu_display":
                return self.send(200, emu_display_state())
            if u.path == "/api/profiles":
                return self.send(200, {"profiles": profiles(), "active": ACTIVE_PROFILE[0], "has_pin": bool(load_config().get("profile_pin"))})
            if u.path == "/api/cloud":
                return self.send(200, cloud_info())
            if u.path == "/api/phone":
                return self.send(200, phone_info())
            if u.path == "/api/recomps":
                return self.send(200, find_recomps(db))
            if u.path == "/api/stats":
                return self.send(200, play_stats(db))
            if u.path == "/api/wishlist":
                owned = {str(g.get("steam_appid")) for g in db.all() if g.get("steam_appid")}
                return self.send(200, [{**w, "owned": str(w.get("steam_appid")) in owned} for w in db.wish_all()])
            if u.path == "/api/protons":
                return self.send(200, [{"name": n, "value": p} for n, p in installed_protons()])
            if u.path == "/api/settings":
                cfg = load_config()
                return self.send(200, {**cfg, "platforms": {k: v[0] for k, v in PLATFORMS.items()},
                                       "detected": {"steam": [str(r) for r in steam_roots()],
                                                    "heroic": [str(r) for r, _ in heroic_roots()],
                                                    "lutris": [str(p) for p in (HOME / ".local/share/lutris/pga.db",
                                                               HOME / ".var/app/net.lutris.Lutris/data/lutris/pga.db") if p.exists()],
                                                    "umu": which_any("umu-run")}})
            self.send(404, {"error": "unknown"})

        def do_POST(self):
            if not self._ok_host() or self.headers.get("X-Token") != TOKEN:
                return self.send(403, {"error": "forbidden"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self.send(400, {"error": "bad json"})
            path = urllib.parse.urlparse(self.path).path
            try:
                return self.send(200, self.route(path, body))
            except Exception as e:  # noqa: BLE001
                return self.send(400, {"error": str(e)})

        def route(self, path, b):
            if path == "/api/launch":
                if active_profile().get("kids") and is_mature(db.get(b["id"]) or {"extra": "{}"}):
                    raise RuntimeError("That game isn't available in this profile")
                return {"result": launcher.launch(b["id"])}
            if path == "/api/rescan":
                threading.Thread(target=lambda: (lib.scan(), meta.wake.set()), daemon=True).start()
                return {"ok": True}
            if path == "/api/game/flag":
                if "favorite" in b and ACTIVE_PROFILE[0] != "main":
                    profile_write(db, b["id"], favorite=int(bool(b["favorite"])))
                    b = {k: v for k, v in b.items() if k != "favorite"}
                db.update(b["id"], **{k: int(bool(v)) for k, v in b.items() if k in ("favorite", "hidden")})
                if b.get("hidden") is not None and not b.get("hidden"):
                    set_extra(db, b["id"], auto_hidden=False)
                return {"ok": True}
            if path == "/api/game/update":
                g = db.get(b["id"])
                if not g:
                    raise RuntimeError("not found")
                locked = set(json.loads(g.get("locked") or "[]"))
                extra = json.loads(g.get("extra") or "{}")
                upd = {}
                for k in ("title", "description", "developer", "publisher", "release", "genres", "platform"):
                    if k in b and b[k] != g.get(k):
                        upd[k] = b[k]; locked.add(k)
                for kind in ("cover", "hero", "logo"):
                    if b.get(kind):
                        src = b[kind]
                        p = meta.fetch_image(src, g["id"] + "_user", kind) if src.startswith("http") else (
                            src if Path(os.path.expanduser(src)).exists() else None)
                        if not p:
                            raise RuntimeError(f"Couldn't load that {kind} image")
                        upd[kind] = os.path.expanduser(p); locked.add(kind)
                if b.get("launch_file"):
                    nf = os.path.expanduser(b["launch_file"])
                    curL = json.loads(g.get("launch") or "{}")
                    if curL.get("type") == "rom":      # keep emulated games in their emulator
                        upd["launch"] = json.dumps({"type": "rom", "platform": curL.get("platform"), "file": nf})
                        upd["path"] = nf
                    else:
                        upd["launch"] = json.dumps({"type": "file", "file": nf})
                    locked.add("launch")
                if "launch_command" in b and b["launch_command"]:
                    upd["launch"] = json.dumps({"type": "command", "command": b["launch_command"]}); locked.add("launch")
                for k in ("args", "prefix", "proton"):
                    if k in b:
                        extra[k] = b[k]
                if b.get("reset_proton"):
                    extra.pop("proton_auto", None)
                upd["extra"] = json.dumps(extra)
                upd["locked"] = json.dumps(sorted(locked))
                db.update(g["id"], **upd)
                return public(db.get(g["id"]), True)
            if path == "/api/game/refresh":
                g = db.get(b["id"])
                ex = json.loads(g.get("extra") or "{}"); ex["force_refresh"] = True
                locked = [x for x in json.loads(g.get("locked") or "[]") if x not in ("cover", "hero", "logo")] \
                    if b.get("reset_art") else json.loads(g.get("locked") or "[]")
                if b.get("steam_appid"):
                    db.update(g["id"], steam_appid=str(b["steam_appid"]))
                db.update(g["id"], meta="pending", extra=json.dumps(ex), locked=json.dumps(locked))
                meta.wake.set()
                return {"ok": True}
            if path == "/api/game/matches":
                items = meta.steam_search(b.get("query") or db.get(b["id"])["title"])[:12]
                return [{"appid": i["id"], "name": i["name"],
                         "cover": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{i['id']}/library_600x900.jpg",
                         "header": i.get("tiny_image")} for i in items]
            if path == "/api/game/add":
                title = (b.get("title") or "").strip()
                f = os.path.expanduser((b.get("file") or "").strip())
                cmd = (b.get("command") or "").strip()
                if not f and not cmd:
                    raise RuntimeError("Pick a game file or type a command")
                if f and not Path(f).exists():
                    raise RuntimeError("That file doesn't exist")
                title = title or (pretty_folder(Path(f).parent.name) if Path(f).stem.lower() in ("apprun", "start", "run", "play", "game")
                                  else clean_rom_title(Path(f).stem) if f else cmd.split()[0])
                key = secrets.token_hex(6)
                ext = Path(f).suffix.lower() if f else ""
                pid = next((p for p, d in PLATFORMS.items() if ext in d[2] and ext not in (".bin", ".iso")), None) \
                    or (b.get("platform") if b.get("platform") in PLATFORMS else None)
                if f and pid:
                    launch = {"type": "rom", "platform": pid, "file": f}
                    plat = PLATFORMS[pid][0]
                    extra = {"rom_name": Path(f).stem, "pid": pid}
                else:
                    launch = {"type": "file", "file": f} if f else {"type": "command", "command": cmd}
                    plat = "PC"; extra = {}
                g = G("manual", key, title, store="Added by you", platform=plat, launch=launch, path=f or None,
                      added_at=int(time.time()), extra=json.dumps(extra), locked=json.dumps(["title"] if b.get("title") else []))
                db.insert(g); meta.wake.set()
                return public(db.get(g["id"]), True)
            if path == "/api/game/delete":
                g = db.get(b["id"])
                if g and g["source"] == "manual":
                    db.delete(b["id"])
                elif g:
                    db.update(b["id"], hidden=1)
                return {"ok": True}
            if path == "/api/pick":
                return {"path": pick_path(b.get("kind", "file"), b.get("start", ""))}
            if path == "/api/settings":
                update_config(**{k: b[k] for k in ("sources", "folders", "emulators", "steamgriddb_key", "proton", "wineprefix",
                                                   "show_uninstalled", "auto_update", "perf_defaults", "backup_before_launch",
                                                   "steam_sync", "autostart", "drop", "auto_hide_nongames", "recap", "battery_saver") if k in b})
                if b.get("auto_hide_nongames"):
                    threading.Thread(target=hide_non_games, args=(db,), daemon=True).start()
                if "autostart" in b:
                    set_autostart(bool(b["autostart"]))
                if any(k in b for k in ("sources", "folders")):
                    threading.Thread(target=lambda: (lib.scan(), meta.wake.set()), daemon=True).start()
                if b.get("steamgriddb_key"):
                    meta.wake.set()
                return {"ok": True}
            if path == "/api/update/check":
                st = updater.check(install=False)
                if st.get("latest") and vtuple(st["latest"]) > vtuple(VERSION):
                    threading.Thread(target=updater.check, daemon=True).start()
                    return {**st, "installing": True}
                return st
            if path == "/api/update/auto":     # the window was opened: check if we haven't recently
                if load_config().get("auto_update", True) and time.time() - updater.state.get("checked", 0) > 1800 \
                        and not updater.state.get("busy") and os.access(HERE, os.W_OK):
                    threading.Thread(target=updater.check, daemon=True).start()
                return {"ok": True}
            if path == "/api/update/seen":
                (DATA_DIR / "update.json").unlink(missing_ok=True)
                return {"ok": True}
            if path == "/api/game/meta":     # status / collections / perf / backup flags
                if ACTIVE_PROFILE[0] != "main":
                    pw = {}
                    if "status" in b:
                        pw["status"] = b.pop("status") or ""
                    if "collections" in b:
                        pw["collections"] = json.dumps(sorted({c.strip() for c in b.pop("collections") if c.strip()}))
                    for k in ("rating", "notes"):
                        if k in b:
                            pw[k] = b.pop(k)
                    profile_write(db, b["id"], **pw)
                g = db.get(b["id"]); extra = json.loads(g.get("extra") or "{}"); upd = {}
                if "status" in b:
                    upd["status"] = b["status"] or ""
                if "collections" in b:
                    upd["collections"] = json.dumps(sorted({c.strip() for c in b["collections"] if c.strip()}))
                for k in ("perf", "backup", "ludusavi_name", "gh_repo", "rating", "notes", "fixes", "features_manual", "kids_ok", "kids_hidden", "plan_hours", "share_hide"):
                    if k in b:
                        extra[k] = b[k]
                upd["extra"] = json.dumps(extra)
                db.update(b["id"], **upd)
                return (overlay_profile(db, [public(db.get(b["id"]), True)]) or [{}])[0]
            if path == "/api/steam/sync":
                return sync_steam(db)
            if path == "/api/game/project":
                g = db.get(b["id"])
                if b.get("install"):
                    return {"message": install_project_update(db, g)}
                info = check_project_update(g)
                if info.get("latest"):
                    ex = json.loads(g.get("extra") or "{}"); ex["gh_latest"] = info["latest"]
                    if info.get("repo"):
                        ex["gh_repo"] = info["repo"]
                    db.update(g["id"], extra=json.dumps(ex))
                return info
            if path == "/api/game/backup":
                return {"message": save_backup(db.get(b["id"]), restore=bool(b.get("restore")))}
            if path == "/api/ludusavi/install":
                if not shutil.which("flatpak"):
                    raise RuntimeError("Flatpak isn't available on this system")
                subprocess.Popen(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", "com.github.mtkennerly.ludusavi"],
                                 stdout=open(DATA_DIR / "ludusavi-install.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
                global _FLATPAKS
                _FLATPAKS = None
                return {"ok": True}
            if path == "/api/backups/open":
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["xdg-open", str(BACKUP_DIR)])
                return {"ok": True}
            if path == "/api/emulators/fix":
                return {"message": fix_emulator(b.get("kind", ""), b.get("id", ""))}
            if path == "/api/deck/setup":
                return {"done": deck_setup(), **deck_status()}
            if path == "/api/deck/shortcut":
                if steam_running() and b.get("close_steam"):
                    subprocess.Popen(["steam", "-shutdown"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    for _ in range(60):
                        time.sleep(1)
                        if not steam_running():
                            break
                    r = add_gameshelf_to_steam()
                    subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return r
                return add_gameshelf_to_steam()
            if path == "/api/plan":
                plan_save([i for i in b.get("ids") or [] if db.get(i)])
                return plan_get(db)
            if path == "/api/plan/add":
                plan_save(plan_ids() + [b["id"]])
                return plan_get(db)
            if path == "/api/plan/remove":
                plan_save([i for i in plan_ids() if i != b["id"]])
                return plan_get(db)
            if path == "/api/share":
                return build_share_page(db, b)
            if path == "/api/open_path":
                pth = Path(os.path.expanduser(b.get("path") or ""))
                if pth.name != "My Gameshelf.html" and not str(pth).endswith(".html"):
                    raise RuntimeError("Can only open the shared page")
                subprocess.Popen(["xdg-open", str(pth.parent if b.get("folder") else pth)])
                return {"ok": True}
            if path == "/api/duplicates/act":
                return duplicate_action(db, b.get("ids") or [], b.get("action") or "")
            if path == "/api/emu_display":
                return set_emu_display(b["emu"], bool(b.get("widescreen")), int(b.get("scale") or 1))
            if path == "/api/game/ps2_widescreen":
                return {"mode": set_ps2_game_widescreen(db.get(b["id"]), b.get("mode") or "default")}
            if path == "/api/profiles":
                return save_profiles(b.get("profiles") or [], b.get("pin") or None)
            if path == "/api/profiles/switch":
                return switch_profile(b.get("id") or "main", b.get("pin"))
            if path == "/api/cloud/connect":
                return cloud_connect(b.get("provider") or "")
            if path == "/api/cloud/upload":
                return cloud_upload()
            if path == "/api/cloud/auto":
                update_config(cloud={**(load_config().get("cloud") or {}), "auto": bool(b.get("on"))})
                return cloud_info()
            if path == "/api/recap":
                return weekly_recap(db, force=True)
            if path == "/api/nongames/run":
                for g in db.all("hidden=0"):
                    set_extra(db, g["id"], nongame_checked=False)
                return {"hidden": hide_non_games(db)}
            if path == "/api/game/fixes":
                g = db.get(b["id"])
                if "fixes" in b:
                    set_extra(db, g["id"], fixes={k: bool(v) for k, v in b["fixes"].items() if k in FIXES})
                    g = db.get(b["id"])
                return fixes_state(g)
            if path == "/api/game/runtimes":
                return install_runtimes(db, launcher, b["id"], b.get("verbs") or [])
            if path == "/api/game/troubleshoot":
                return troubleshoot(db, db.get(b["id"]))
            if path == "/api/game/proton_next":
                g = db.get(b["id"]); ex = json.loads(g.get("extra") or "{}")
                auto = ex.setdefault("proton_auto", {"failed": []})
                cur = launcher.pick_proton(g, ex, load_config())
                auto.setdefault("failed", []).append(cur[1]); auto.pop("good", None)
                ex.pop("proton", None)
                set_extra(db, g["id"], proton_auto=auto, proton=None)
                return {"next": launcher.pick_proton(db.get(g["id"]), {**ex, "proton_auto": auto}, load_config())[0]}
            if path == "/api/game/news":
                g = db.get(b["id"])
                return game_news(db, g) if g else []
            if path == "/api/heroic/install":
                return heroic_install(lib, db.get(b["id"]))
            if path == "/api/recomps/install":
                return install_recomp(db, lib, launcher, b["repo"])
            if path == "/api/suggest":
                return suggest(db, float(b.get("hours") or 2))
            if path == "/api/leftovers":
                return find_leftovers(db)
            if path == "/api/leftovers/remove":
                return remove_leftovers(db, b.get("paths") or [])
            if path == "/api/phone/enable":
                p = phone_cfg(); p["enabled"] = bool(b.get("on")); update_config(phone=p)
                PHONE.start() if p["enabled"] else PHONE.stop()
                return phone_info()
            if path == "/api/phone/pair":
                if not PHONE.running():
                    raise RuntimeError("Turn on phone access first")
                PAIRING.update(code=f"{secrets.randbelow(10 ** 6):06d}", until=time.time() + 300, fails=[])
                return phone_info()
            if path == "/api/phone/remove":
                p = phone_cfg()
                p["devices"] = {k: v for k, v in p["devices"].items() if not k.startswith(b.get("id") or "-")}
                update_config(phone=p)
                return phone_info()
            if path == "/api/game/extras":
                g = db.get(b["id"])
                return game_extras(db, g) if g else {}
            if path == "/api/game/covers":
                return cover_choices(meta, db.get(b["id"]), (b.get("query") or "").strip())
            if path == "/api/storage/scan":
                threading.Thread(target=sizes.scan, kwargs={"force": True}, daemon=True).start()
                return {"ok": True}
            if path == "/api/open":
                g = db.get(b["id"])
                ps = game_paths(g) if g else []
                if not ps:
                    raise RuntimeError("That game's folder wasn't found")
                subprocess.Popen(["xdg-open", str(ps[0] if ps[0].is_dir() else ps[0].parent)])
                return {"ok": True}
            if path == "/api/wishlist/search":
                return cs_search(b.get("q") or "")
            if path == "/api/wishlist/add":
                db.wish_add(b)
                threading.Thread(target=wishlist_check, args=(db, False), daemon=True).start()
                return {"ok": True}
            if path == "/api/wishlist/remove":
                db.wish_del(int(b["id"]))
                return {"ok": True}
            if path == "/api/wishlist/target":
                t = b.get("target")
                db.wish_update(int(b["id"]), target=float(t) if t not in (None, "") else None, notified=None)
                return {"ok": True}
            if path == "/api/wishlist/refresh":
                return wishlist_check(db, alert=True)
            if path == "/api/wishlist/import":
                return import_steam_wishlist(db)
            if path == "/api/settings/detect":
                return {"folders": detect_folders(), "emulators": default_emulators()}
            raise RuntimeError("unknown action")
    return H



# =========================================================================== #
# 1.7: ProtonDB, HowLongToBeat, disk usage, play stats, wishlist + price alerts
# =========================================================================== #
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def http_post_json(url: str, data, headers=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                 headers={"User-Agent": UA, "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def set_extra(db: "DB", gid: str, **kv):
    """Change a few keys of a game's extra data without overwriting what other threads wrote meanwhile."""
    with db.lock:
        r = db.c.execute("SELECT extra FROM games WHERE id=?", (gid,)).fetchone()
        if not r:
            return
        ex = json.loads(r[0] or "{}")
        ex.update(kv)
        db.c.execute("UPDATE games SET extra=? WHERE id=?", (json.dumps(ex), gid))
        db.c.commit()


def notify(title: str, body: str, url: str | None = None):
    """Desktop notification (KDE/GNOME)."""
    try:
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", "Gameshelf", "-i", "applications-games", title, body],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("gdbus"):
            subprocess.Popen(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications", "--object-path",
                              "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.Notify",
                              "Gameshelf", "0", "applications-games", title, body, "[]", "{}", "8000"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        log("notification failed:", e)


# ---------- ProtonDB ----------
def protondb_eligible(g: dict) -> bool:
    return bool(g.get("steam_appid")) and (g.get("platform") or "PC") == "PC" and g.get("source") != "rom" and not is_port(g)


def protondb_tier(appid: str) -> dict:
    now = int(time.time())
    try:
        d = http_get(f"https://www.protondb.com/api/v1/reports/summaries/{urllib.parse.quote(str(appid))}.json", timeout=10)
        return {"tier": d.get("tier"), "trending": d.get("trendingTier"), "reports": d.get("total"), "t": now}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"tier": None, "t": now}
        raise


# ---------- HowLongToBeat ----------
class HLTB:
    BASE = "https://howlongtobeat.com"

    def __init__(self):
        self.auth, self.t, self.lock = None, 0.0, threading.Lock()

    def _hdr(self):
        return {"User-Agent": BROWSER_UA, "Origin": self.BASE, "Referer": self.BASE + "/", "Accept": "*/*"}

    def _init(self):
        for init, search in (("/api/search/site/init", "/api/search/site"), ("/api/search/init", "/api/search")):
            try:
                req = urllib.request.Request(f"{self.BASE}{init}?t={int(time.time() * 1000)}", headers=self._hdr())
                with urllib.request.urlopen(req, timeout=12) as r:
                    d = json.loads(r.read())
                if d.get("token"):
                    return {**d, "search": search}
            except Exception:  # noqa: BLE001
                continue
        return None

    def search(self, title: str, retry=True) -> list:
        with self.lock:
            if not self.auth or time.time() - self.t > 1200:
                self.auth, self.t = self._init(), time.time()
            a = self.auth
        if not a:
            raise RuntimeError("HowLongToBeat isn't answering")
        payload = {"searchType": "games", "searchTerms": title.split(), "searchPage": 1, "size": 20,
                   "searchOptions": {"games": {"userId": 0, "platform": "", "sortCategory": "popular", "rangeCategory": "main",
                                               "rangeTime": {"min": None, "max": None},
                                               "gameplay": {"perspective": "", "flow": "", "genre": "", "difficulty": ""},
                                               "rangeYear": {"min": "", "max": ""}, "modifier": ""},
                                     "users": {"sortCategory": "postcount"}, "lists": {"sortCategory": "follows"},
                                     "filter": "", "sort": 0, "randomizer": 0},
                   "useCache": True}
        hdr = {**self._hdr(), "x-auth-token": str(a["token"])}
        if a.get("hpKey"):
            payload[a["hpKey"]] = a.get("hpVal")
            hdr.update({"x-hp-key": str(a["hpKey"]), "x-hp-val": str(a.get("hpVal"))})
        try:
            return http_post_json(self.BASE + a["search"], payload, hdr, timeout=15).get("data") or []
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404) and retry:
                with self.lock:
                    self.auth = None
                return self.search(title, False)
            raise

    def lookup(self, titles: list[str]) -> dict:
        now = int(time.time())
        hours = lambda s: round((s or 0) / 3600, 1) or None   # noqa: E731
        for t in [x for x in titles if x][:3]:
            t = re.sub(r"\s*\((?:PC Port|USA|Europe|Japan|World)[^)]*\)", "", t)
            t = re.sub(r"[^\w\s'&:-]", " ", t).strip()
            res = self.search(t)
            if not res:
                continue
            best = max(res, key=lambda r: similar(r.get("game_name", ""), t))
            if similar(best.get("game_name", ""), t) >= 0.82:
                return {"id": best.get("game_id"), "name": best.get("game_name"), "main": hours(best.get("comp_main")),
                        "plus": hours(best.get("comp_plus")), "all": hours(best.get("comp_100")), "t": now}
        return {"id": None, "t": now}


HLTB_CLIENT = HLTB()


def game_extras(db: "DB", g: dict) -> dict:
    """ProtonDB rating + HowLongToBeat times, cached on the game (looked up when you open its page)."""
    ex = json.loads(g.get("extra") or "{}")
    now, upd = time.time(), {}
    if protondb_eligible(g):
        p = ex.get("protondb") or {}
        if not p or now - p.get("t", 0) > 7 * 86400:
            try:
                upd["protondb"] = protondb_tier(g["steam_appid"])
            except Exception as e:  # noqa: BLE001
                log("protondb failed:", g["title"], e)
    h = ex.get("hltb") or {}
    if not h or now - h.get("t", 0) > (30 if h.get("id") else 7) * 86400:
        orig = ex.get("original") or {}
        titles = ([orig.get("name") or orig.get("title")] if orig.get("title") else []) + alt_titles(g)[:2]
        try:
            upd["hltb"] = HLTB_CLIENT.lookup(titles)
        except Exception as e:  # noqa: BLE001
            log("howlongtobeat failed:", g["title"], e)
    if upd:
        set_extra(db, g["id"], **upd)
        ex.update(upd)
    return {"protondb": ex.get("protondb") if protondb_eligible(g) else None, "hltb": ex.get("hltb")}


# ---------- disk usage ----------
REAL_FS = {"btrfs", "ext4", "ext3", "ext2", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "exfat", "vfat", "zfs", "bcachefs", "jfs", "reiserfs"}


def real_mounts() -> list[str]:
    out = []
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] in REAL_FS:
                out.append(parts[1].replace("\\040", " "))
    except OSError:
        pass
    return sorted(set(out), key=len, reverse=True) or ["/"]


def mount_of(path: str, mounts: list[str]) -> str:
    rp = os.path.realpath(path)
    return next((m for m in mounts if rp == m or rp.startswith(m.rstrip("/") + "/")), "/")


def path_bytes(p: Path) -> int:
    try:
        if p.is_file():
            return p.stat().st_size
    except OSError:
        return 0
    total, stack = 0, [str(p)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def game_paths(g: dict) -> list[Path]:
    p = g.get("path")
    if not p:
        return []
    P = Path(os.path.expanduser(p))
    if P.is_dir():
        return [P]
    if not P.is_file():
        return []
    if P.suffix.lower() in (".cue", ".m3u", ".gdi"):      # disc images listed inside
        files = [P]
        try:
            for line in P.read_text(errors="ignore").splitlines():
                m = re.match(r'\s*FILE\s+"(.+?)"', line) if P.suffix.lower() == ".cue" else None
                name = m.group(1) if m else (line.strip() if P.suffix.lower() == ".m3u" and line.strip() and not line.startswith("#") else None)
                if P.suffix.lower() == ".gdi":
                    parts = line.split()
                    name = parts[4].strip('"') if len(parts) >= 5 else None
                if name and (P.parent / name).is_file():
                    f = P.parent / name
                    files.append(f)
                    if f.suffix.lower() == ".cue":
                        files += [x for x in game_paths({"path": str(f)})[1:]]
        except OSError:
            pass
        return files
    if g.get("source") == "manual" and P.suffix.lower() not in {e for d in PLATFORMS.values() for e in d[2]}:
        parent = P.parent
        roots = {os.path.realpath(os.path.expanduser(f.get("path", ""))) for f in load_config().get("folders", [])}
        if os.path.realpath(parent) not in roots | {str(HOME), "/", str(HOME / "Downloads"), str(HOME / "Desktop")}:
            return [parent]
    return [P]


class Sizes:
    def __init__(self, db: "DB"):
        self.db, self.busy, self.done_at = db, False, 0

    def scan(self, force=False):
        if self.busy:
            return
        self.busy = True
        try:
            seen: dict[str, int] = {}
            for g in self.db.all("installed=1"):
                ex = json.loads(g.get("extra") or "{}")
                s = ex.get("size") or {}
                if not force and s and time.time() - s.get("t", 0) < 86400:
                    continue
                total = 0
                for p in game_paths(g):
                    k = os.path.realpath(p)
                    if k not in seen:
                        seen[k] = path_bytes(p)
                    total += seen[k]
                set_extra(self.db, g["id"], size={"bytes": total, "t": int(time.time())})
        finally:
            self.busy, self.done_at = False, time.time()

    def report(self) -> dict:
        mounts = real_mounts()
        games, drives = [], {}
        for g in self.db.all("installed=1 AND hidden=0"):
            s = (json.loads(g.get("extra") or "{}").get("size") or {})
            if not s.get("bytes"):
                continue
            paths = game_paths(g)
            m = mount_of(str(paths[0]), mounts) if paths else "/"
            games.append({"id": g["id"], "title": g["title"], "store": g["store"], "platform": g["platform"], "bytes": s["bytes"],
                          "path": g.get("path"), "mount": m, "cover": public(g)["cover"], "last_played": g.get("last_played") or 0,
                          "playtime": g.get("playtime") or 0})
            drives.setdefault(m, 0)
            drives[m] += s["bytes"]
        out = []
        for m, used_by_games in drives.items():
            try:
                du = shutil.disk_usage(m)
                out.append({"mount": m, "total": du.total, "free": du.free, "used": du.used, "games": used_by_games,
                            "label": "Home drive" if os.path.realpath(str(HOME)).startswith(m.rstrip("/") + "/") or m == "/" else m})
            except OSError:
                pass
        pending = sum(1 for g in self.db.all("installed=1 AND hidden=0") if not json.loads(g.get("extra") or "{}").get("size"))
        return {"drives": sorted(out, key=lambda d: -d["games"]), "games": sorted(games, key=lambda x: -x["bytes"]),
                "busy": self.busy, "pending": pending}


# ---------- play stats ----------
def play_stats(db: "DB") -> dict:
    allg = [g for g in db.all() if not g.get("hidden")]
    played = [g for g in allg if (g.get("playtime") or 0) > 0]
    by = lambda k: sorted(((name, sum(g["playtime"] for g in played if (g.get(k) or "Other") == name))   # noqa: E731
                           for name in {(g.get(k) or "Other") for g in played}), key=lambda x: -x[1])
    with db.lock:
        rows = db.c.execute("SELECT day, game_id, minutes FROM play_log").fetchall()
    today = _date.today()
    monday = today - _td(days=today.weekday())
    weeks = []
    for i in range(11, -1, -1):
        start = monday - _td(weeks=i)
        end = start + _td(days=7)
        mins = sum(r[2] for r in rows if start.isoformat() <= r[0] < end.isoformat())
        weeks.append({"week": start.isoformat(), "minutes": mins})
    days = []
    for i in range(13, -1, -1):
        d = (today - _td(days=i)).isoformat()
        days.append({"day": d, "minutes": sum(r[2] for r in rows if r[0] == d)})
    names = {g["id"]: g for g in allg}
    recent: dict[str, int] = {}
    cut = (today - _td(days=30)).isoformat()
    for d, gid, m in rows:
        if d >= cut and gid in names:
            recent[gid] = recent.get(gid, 0) + m
    pick = lambda g: {"id": g["id"], "title": g["title"], "cover": public(g)["cover"], "platform": g["platform"],   # noqa: E731
                      "playtime": g.get("playtime") or 0, "last_played": g.get("last_played") or 0}
    statuses: dict[str, int] = {}
    for g in allg:
        if g.get("status"):
            statuses[g["status"]] = statuses.get(g["status"], 0) + 1
    return {"total_minutes": sum(g["playtime"] for g in played), "games_played": len(played),
            "games_owned": len({g["title"].lower() for g in allg}),
            "never_played": sum(1 for g in allg if g.get("installed") and not g.get("playtime") and not g.get("last_played")),
            "top": [pick(g) for g in sorted(played, key=lambda g: -g["playtime"])[:12]],
            "month": sorted(({**pick(names[k]), "minutes": v} for k, v in recent.items()), key=lambda x: -x["minutes"])[:8],
            "by_platform": by("platform")[:10], "by_store": by("store")[:10], "weeks": weeks, "days": days,
            "tracking_since": min((r[0] for r in rows), default=None), "statuses": statuses}


# ---------- wishlist + price alerts (prices from CheapShark: Steam, GOG, Epic, Humble, Fanatical, ...) ----------
CS_API = "https://www.cheapshark.com/api/1.0"


def cs_stores() -> dict:
    cache = CACHE_DIR / "cheapshark_stores.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
        return json.loads(cache.read_text())
    try:
        d = {s["storeID"]: s["storeName"] for s in http_get(f"{CS_API}/stores", timeout=15)}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(d))
        return d
    except Exception as e:  # noqa: BLE001
        log("cheapshark stores failed:", e)
        return json.loads(cache.read_text()) if cache.exists() else {}


def steam_capsule(appid) -> str | None:
    return f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg" if appid else None


def cs_search(q: str) -> list[dict]:
    res = http_get(f"{CS_API}/games?title={urllib.parse.quote(q)}&limit=20", timeout=15)
    return [{"cs_id": r.get("gameID"), "title": r.get("external"), "steam_appid": r.get("steamAppID"),
             "thumb": steam_capsule(r.get("steamAppID")) or r.get("thumb"), "cheapest": float(r.get("cheapest") or 0)}
            for r in res]


def steam_account_ids64() -> list[str]:
    out = []
    for root in steam_roots():
        for d in (root / "userdata").glob("*"):
            if d.name.isdigit() and d.name != "0":
                out.append(str(76561197960265728 + int(d.name)))
    return list(dict.fromkeys(out))


def wishlist_check(db: "DB", alert=True) -> dict:
    rows = [r for r in db.wish_all() if r.get("cs_id")]
    stores = cs_stores()
    checked = alerts = 0
    for i in range(0, len(rows), 25):
        chunk = rows[i:i + 25]
        try:
            d = http_get(f"{CS_API}/games?ids={','.join(str(r['cs_id']) for r in chunk)}", timeout=20)
        except Exception as e:  # noqa: BLE001
            log("price check failed:", e)
            continue
        for r in chunk:
            info = d.get(str(r["cs_id"])) if isinstance(d, dict) else None
            deals = (info or {}).get("deals") or []
            if not deals:
                continue
            best = min(deals, key=lambda x: float(x.get("price") or 1e9))
            price, retail = float(best["price"]), float(best.get("retailPrice") or best["price"])
            lowest = float(((info.get("cheapestPriceEver") or {}).get("price")) or price)
            upd = {"price": price, "retail": retail, "store": stores.get(str(best.get("storeID")), "a store"),
                   "deal": best.get("dealID"), "lowest": lowest, "checked": int(time.time())}
            target = r.get("target")
            hit = price <= target + 0.001 if target else price < retail - 0.01
            if hit:
                if r.get("notified") is None or price < float(r["notified"]) - 0.01:
                    if alert:
                        off = f" ({round(100 * (1 - price / retail))}% off)" if retail > price else ""
                        notify(f"{r['title']} is ${price:.2f}{off}",
                               f"At {upd['store']}." + (f" Your target was ${target:.2f}." if target else "")
                               + (" That's its lowest price ever!" if price <= lowest + 0.01 else ""))
                        alerts += 1
                    upd["notified"] = price
            else:
                upd["notified"] = None
            db.wish_update(r["id"], **upd)
            checked += 1
        time.sleep(1)
    return {"checked": checked, "alerts": alerts}


def import_steam_wishlist(db: "DB") -> dict:
    appids = []
    for sid in steam_account_ids64():
        try:
            d = http_get(f"https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid={sid}", timeout=15)
            appids += [str(i["appid"]) for i in (d.get("response") or {}).get("items", [])]
        except Exception as e:  # noqa: BLE001
            log("steam wishlist failed:", e)
    if not appids:
        raise RuntimeError("Your Steam wishlist came back empty. If it isn't, set Steam → your profile → Edit Profile → "
                           "Privacy Settings → Game details to Public, then try again.")
    have = {str(r.get("steam_appid")) for r in db.wish_all()} | {str(g.get("steam_appid")) for g in db.all() if g.get("steam_appid")}
    new = [a for a in dict.fromkeys(appids) if a not in have]
    fill_steam_store_cache(new)
    names = steam_store_cache()
    added = 0
    for a in new:
        hit = None
        try:
            res = http_get(f"{CS_API}/games?steamAppID={a}", timeout=15)
            hit = res[0] if res else None
        except Exception:  # noqa: BLE001
            pass
        title = (names.get(a) or {}).get("name") or (hit or {}).get("external") or f"Steam app {a}"
        db.wish_add({"title": title, "steam_appid": a, "cs_id": (hit or {}).get("gameID"), "thumb": steam_capsule(a)})
        added += 1
        time.sleep(0.4)
    wishlist_check(db, alert=False)
    return {"added": added, "skipped": len(appids) - added}


def cover_choices(meta: "Metadata", g: dict, query: str = "") -> list[dict]:
    """Box art options for the 'Change cover' picker, from every source we know."""
    if not g:
        return []
    ex = json.loads(g.get("extra") or "{}")
    orig = ex.get("original") or {}
    titles = [query] if query else list(dict.fromkeys(([orig["title"]] if orig.get("title") else []) + alt_titles(g)[:3]))
    out, seen = [], set()

    def add(url, source, label):
        if url and url not in seen:
            seen.add(url)
            out.append({"url": url, "source": source, "label": label})
    # console box art (libretro)
    systems = []
    if g["source"] == "rom" and ex.get("pid") in PLATFORMS:
        systems = [PLATFORMS[ex["pid"]][3]]
    elif orig.get("system"):
        systems = [orig["system"]]
    elif is_port(g) or query:
        systems = meta.LR_SYSTEMS_FOR_PC_PORTS[:7]
    for system in systems:
        scored = []
        for n in meta.libretro_names(system):
            nn = norm(clean_rom_title(n.replace(" _ ", " & ")))
            sc = max((difflib.SequenceMatcher(None, norm(clean_rom_title(t)), nn).ratio() for t in titles if t), default=0)
            if sc >= 0.72:
                scored.append((sc + (0.02 if "(USA" in n else 0), n))
        for sc, n in sorted(scored, reverse=True)[:6]:
            b = f"https://raw.githubusercontent.com/libretro-thumbnails/{meta.lr_repo(system)}/master/Named_Boxarts/"
            add(b + urllib.parse.quote(n) + ".png", system.split(" - ")[-1], clean_rom_title(n.replace(" _ ", " & ")))
    # Steam
    if g["source"] != "rom" or query:
        try:
            for it in meta.steam_search(titles[0])[:8]:
                add(f"https://cdn.cloudflare.steamstatic.com/steam/apps/{it['id']}/library_600x900.jpg", "Steam", it["name"])
        except Exception as e:  # noqa: BLE001
            log("cover picker steam:", e)
    # SteamGridDB (needs a key in settings)
    key = load_config().get("steamgriddb_key")
    if key:
        hdr = {"Authorization": f"Bearer {key}"}
        try:
            hits = http_get(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(titles[0])}", headers=hdr).get("data") or []
            for h in hits[:2]:
                for gr in (http_get(f"https://www.steamgriddb.com/api/v2/grids/game/{h['id']}?dimensions=600x900", headers=hdr).get("data") or [])[:8]:
                    add(gr.get("url"), "SteamGridDB", h.get("name", ""))
        except Exception as e:  # noqa: BLE001
            log("cover picker sgdb:", e)
    # Wikipedia
    try:
        w = meta.wikipedia(titles, g.get("platform") or "PC")
        add(w.get("cover"), "Wikipedia", titles[0])
    except Exception as e:  # noqa: BLE001
        log("cover picker wikipedia:", e)
    return out


# =========================================================================== #
# 1.8: game fixes, troubleshooting, recomp finder, Heroic installs, time picker,
#      Steam news, leftover cleanup, phone access
# =========================================================================== #
FIXES = {   # key: (label, help, environment)
    "dx8": ("DirectX 8 mode", "Ignore a DirectX 8 wrapper bundled with the game and use Proton's own (fixes 'DirectX error' / D3DX crashes in old games like BloodRayne).", {"PROTON_DXVK_D3D8": "1"}),
    "wined3d": ("OpenGL renderer (WineD3D)", "Draw with WineD3D instead of DXVK. Slower, but fixes some old games that crash or show a black screen.", {"PROTON_USE_WINED3D": "1"}),
    "nosync": ("Turn off esync/fsync", "Fixes some games that freeze or crash at startup.", {"PROTON_NO_ESYNC": "1", "PROTON_NO_FSYNC": "1", "PROTON_NO_NTSYNC": "1"}),
    "cpu4": ("Limit to 4 CPU cores", "Old games sometimes crash on CPUs with many cores.", {"WINE_CPU_TOPOLOGY": "4:0,1,2,3"}),
    "laa": ("More memory for 32-bit games", "Lets old 32-bit games use up to 4 GB (fixes out-of-memory crashes, common with mods).", {"PROTON_FORCE_LARGE_ADDRESS_AWARE": "1"}),
    "heap": ("Delay memory freeing", "Works around crashes in some older games that use memory after freeing it.", {"PROTON_HEAP_DELAY_FREE": "1"}),
}
RUNTIMES = {   # winetricks verb: what it is
    "d3dx9": "DirectX 9 extras (D3DX)", "d3dcompiler_47": "DirectX shader compiler", "vcrun2005": "Visual C++ 2005",
    "vcrun2008": "Visual C++ 2008", "vcrun2010": "Visual C++ 2010", "vcrun2013": "Visual C++ 2013",
    "vcrun2022": "Visual C++ 2015–2022", "xact": "XAudio / XACT (old game sound)", "physx": "NVIDIA PhysX",
    "dotnet48": ".NET Framework 4.8", "quartz": "DirectShow (old video playback)", "corefonts": "Microsoft fonts",
}
DLL_VERBS = [(r"d3dx9_\d+", "d3dx9"), (r"d3dcompiler_4[37]", "d3dcompiler_47"), (r"msvc[rp]80", "vcrun2005"),
             (r"msvc[rp]90", "vcrun2008"), (r"msvc[rp]100", "vcrun2010"), (r"msvc[rp]120", "vcrun2013"),
             (r"msvcp140|vcruntime140|concrt140|mfc140", "vcrun2022"), (r"xactengine|x3daudio|xaudio2_[0-7]", "xact"),
             (r"physxloader|physxcore|nxcooking|physx", "physx"), (r"mscoree", "dotnet48"), (r"quartz|qasf|amstream", "quartz")]
RUNTIME_JOBS: dict[str, dict] = {}


def game_exe(g: dict) -> Path | None:
    L = json.loads(g.get("launch") or "{}")
    f = L.get("file")
    return Path(f) if f and f.lower().endswith((".exe", ".bat", ".msi")) else None


def game_prefix(g: dict) -> str:
    ex = json.loads(g.get("extra") or "{}")
    return os.path.expanduser(ex.get("prefix") or load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))


def bundled_d3d8(exe: Path) -> str:
    """'on' = the game ships its own d3d8.dll and it's in use, 'off' = set aside, '' = none."""
    if (exe.parent / "d3d8.dll").exists():
        return "on"
    return "off" if any(exe.parent.glob("d3d8.dll.*")) else ""


def apply_fixes(g: dict, extra: dict, env: dict, exe: Path, dry=False):
    fixes = extra.get("fixes") or {}
    for k, on in fixes.items():
        if on and k in FIXES:
            env.update(FIXES[k][2])
    d, off = exe.parent / "d3d8.dll", exe.parent / "d3d8.dll.gameshelf-off"
    if dry:          # just showing the command (debug info): don't touch the game's files
        return
    try:
        if fixes.get("dx8") and d.exists():
            d.rename(off)
        elif not fixes.get("dx8") and off.exists() and not d.exists():
            off.rename(d)
    except OSError as e:
        log("dx8 fix:", e)


def install_runtimes(db: "DB", launcher: "Launcher", gid: str, verbs: list[str]):
    g = db.get(gid)
    verbs = [v for v in verbs if v in RUNTIMES]
    exe = game_exe(g) if g else None
    umu = which_any("umu-run")
    if not g or not verbs:
        raise RuntimeError("Nothing to install")
    if not exe or not umu:
        raise RuntimeError("This only works for Windows games Gameshelf starts itself (with umu-run).")
    ex = json.loads(g.get("extra") or "{}")
    prefix = game_prefix(g)
    env = dict(os.environ, WINEPREFIX=prefix, GAMEID=umu_gameid(g, str(exe)))
    env["PROTONPATH"] = launcher.pick_proton(g, ex, load_config())[1]
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    logp = DATA_DIR / "logs" / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[-70:] + "-winetricks.log")
    RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "running", "t": time.time()}

    def run():
        with open(logp, "w") as lf:
            rc = subprocess.call([umu, "winetricks", "-q", *verbs], env=env, stdout=lf, stderr=subprocess.STDOUT)
        names = ", ".join(RUNTIMES[v] for v in verbs)
        if rc == 0:
            cfg = load_config()
            pv = cfg.get("prefix_verbs") or {}
            pv[prefix] = sorted(set(pv.get(prefix, [])) | set(verbs))
            update_config(prefix_verbs=pv)
            RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "done", "t": time.time()}
            launcher.note(f"Installed {names} for {g['title']}. Try launching it again.")
        else:
            RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "failed", "t": time.time(), "log": str(logp)}
            launcher.note(f"Installing {names} for {g['title']} didn't finish (see its log).")
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


def fixes_state(g: dict) -> dict:
    ex = json.loads(g.get("extra") or "{}")
    exe = game_exe(g)
    prefix = game_prefix(g) if exe else None
    return {"supported": bool(exe), "fixes": ex.get("fixes") or {},
            "available": [{"key": k, "label": v[0], "help": v[1]} for k, v in FIXES.items()],
            "runtimes": [{"verb": k, "label": v} for k, v in RUNTIMES.items()],
            "installed": (load_config().get("prefix_verbs") or {}).get(prefix, []) if prefix else [],
            "bundled_d3d8": bundled_d3d8(exe) if exe else "", "job": RUNTIME_JOBS.get(g["id"]),
            "steam_hint": g["source"] == "steam"}


# ---------- troubleshooting ----------
def _tail(p: Path, n=200_000) -> str:
    try:
        with open(p, "rb") as f:
            f.seek(max(0, p.stat().st_size - n))
            return f.read().decode(errors="ignore")
    except OSError:
        return ""


def troubleshoot(db: "DB", g: dict) -> dict:
    ex = json.loads(g.get("extra") or "{}")
    last = ex.get("last_exit") or {}
    exe = game_exe(g)
    L = json.loads(g.get("launch") or "{}")
    own = L.get("type") in ("file", "rom", "command")
    texts, sources = [], []
    if last.get("log") and Path(last["log"]).exists():
        texts.append(_tail(Path(last["log"])))
        sources.append("Gameshelf's launch log")
    folder = exe.parent if exe else (Path(g["path"]) if g.get("path") and Path(g["path"]).is_dir() else None)
    since = (last.get("time") or 0) - (last.get("seconds") or 0) - 120 if last.get("time") else time.time() - 14 * 86400
    if folder:
        for p in sorted([*folder.glob("*.txt"), *folder.glob("*.log"), *folder.glob("*/*.log")])[:80]:
            try:
                if p.stat().st_size < 2_000_000 and re.search(r"error|crash|log", p.name, re.I) and p.stat().st_mtime >= since:
                    texts.append(_tail(p, 20_000))
                    sources.append(p.name)
            except OSError:
                pass
    blob = "\n".join(texts)
    findings = []

    def add(title, detail, fixes=None):
        findings.append({"title": title, "detail": detail, "fixes": fixes or []})
    d3d8 = bundled_d3d8(exe) if exe else ""
    if re.search(r"D3DXERR|88760B5\d|d3dx9_\d+\.dll", blob, re.I) or (d3d8 == "on" and re.search(r"DirectX error", blob)):
        fx = []
        if d3d8 == "on":
            fx.append({"label": "Turn on DirectX 8 mode", "action": {"type": "fix", "key": "dx8"}})
        fx.append({"label": "Install DirectX 9 extras (D3DX)", "action": {"type": "runtimes", "verbs": ["d3dx9"]}})
        add("A DirectX helper library failed", "The game (or the DirectX wrapper it ships with) needs Microsoft's D3DX library, and Proton's "
            "built-in replacement couldn't handle it." + (" This game ships its own d3d8.dll, so DirectX 8 mode is the quickest fix." if d3d8 == "on" else ""), fx)
    missing = set()
    for m in re.finditer(r"(?:import_dll|load_dll|Library|could not load|not found)[^\n]{0,80}?\b([\w-]+\.dll)\b", blob, re.I):
        dll = m.group(1).lower()
        for pat, verb in DLL_VERBS:
            if re.fullmatch(pat + r"\.dll", dll):
                missing.add(verb)
    missing -= {"d3dx9"} if any(f["title"].startswith("A DirectX helper") for f in findings) else set()
    if missing:
        add("Missing Windows components", "The log shows the game looking for files from: " + ", ".join(RUNTIMES[v] for v in sorted(missing)) + ".",
            [{"label": "Install " + ", ".join(RUNTIMES[v] for v in sorted(missing)), "action": {"type": "runtimes", "verbs": sorted(missing)}}])
    if re.search(r"vkCreateInstance|VK_ERROR_(?!OUT_OF_DATE)|No Vulkan|Failed to create Vulkan|vulkan.*(?:failed|not supported)", blob, re.I):
        add("Vulkan couldn't start", "Proton draws games with Vulkan, and that failed. Updating Bazzite usually fixes the driver; meanwhile the OpenGL renderer can get the game running.",
            [{"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}])
    if re.search(r"(?:e|f|nt)sync[^\n]{0,60}(?:fail|error|could not)", blob, re.I):
        add("A sync problem", "The log mentions esync/fsync errors.", [{"label": "Turn off esync/fsync", "action": {"type": "fix", "key": "nosync"}}])
    if re.search(r"out of memory|bad_alloc|virtual memory|Not enough memory", blob, re.I):
        add("Ran out of memory", "Old 32-bit games can only use 2 GB unless told otherwise.", [{"label": "Give it more memory", "action": {"type": "fix", "key": "laa"}}])
    if re.search(r"page fault on (?:read|write|execute) access|Unhandled exception|EXCEPTION_ACCESS_VIOLATION", blob) and not findings:
        add("The game crashed", "It hit a memory error. With old games this often comes from having lots of CPU cores, or from the renderer.",
            [{"label": "Limit to 4 CPU cores", "action": {"type": "fix", "key": "cpu4"}},
             {"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}])
    if re.search(r"DirectX error|Direct3D[^\n]{0,40}(?:fail|error)|D3DERR", blob) and not findings:
        add("A DirectX error", "The game reported a graphics error.", [{"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}]
            + ([{"label": "Turn on DirectX 8 mode", "action": {"type": "fix", "key": "dx8"}}] if d3d8 == "on" else []))
    if re.search(r"(?:Downloading|download)[^\n]*(?:failed|error)|urlopen error|Could not resolve host", blob, re.I):
        add("A download failed", "umu couldn't download Proton or its runtime. Check your internet connection and try again.")
    if g["source"] == "rom" and re.search(r"bios|firmware|keys", blob, re.I):
        add("The emulator needs BIOS or firmware files", "Open Settings → Emulators to see what's missing.", [{"label": "Check emulators", "action": {"type": "emulators"}}])
    if g["source"] == "rom" and re.search(r"No such file or directory|not installed|command not found|error: app/", blob, re.I):
        add("The emulator didn't start", "The emulator for this system may not be installed.", [{"label": "Check emulators", "action": {"type": "emulators"}}])
    fast_fail = last.get("code") not in (0, None) and (last.get("seconds") or 999) < 60
    if not findings and fast_fail and exe:
        add("Closed right away, no clear cause in the logs", "These usually help old Windows games, in this order.",
            [{"label": "Try the next Proton version", "action": {"type": "proton_next"}},
             {"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}},
             {"label": "Limit to 4 CPU cores", "action": {"type": "fix", "key": "cpu4"}}])
    for f in findings:     # hide fixes that are already on
        f["fixes"] = [x for x in f["fixes"] if not (x["action"].get("type") == "fix" and (ex.get("fixes") or {}).get(x["action"]["key"]))]
    excerpt = [ln for ln in blob.splitlines() if re.search(r"err:|error|fail|exception|fault|missing|not found", ln, re.I)
               and not re.search(r"unable to use parent for game drive|fixme:|ProtonFixes.*(?:WARN|INFO)", ln)][-25:]
    store_note = None if own else (f"{g['title']} is started by {g['store']}, so Gameshelf can't see its logs. In {g['store']}, these launch "
                                   "options often help old games: PROTON_USE_WINED3D=1 %command% (OpenGL renderer).")
    return {"findings": findings, "excerpt": "\n".join(excerpt), "sources": sources, "note": store_note,
            "last": last, "can_fix": bool(exe)}


# ---------- recomp finder ----------
RECOMP_CATALOG = [   # (GitHub repo, name, the games it plays, console id)
    ("Zelda64Recomp/Zelda64Recomp", "Zelda 64: Recompiled", ["The Legend of Zelda: Majora's Mask"], "n64"),
    ("HarbourMasters/2ship2harkinian", "2 Ship 2 Harkinian", ["The Legend of Zelda: Majora's Mask"], "n64"),
    ("HarbourMasters/Shipwright", "Ship of Harkinian", ["The Legend of Zelda: Ocarina of Time"], "n64"),
    ("HarbourMasters/Starship", "Starship", ["Star Fox 64"], "n64"),
    ("HarbourMasters/SpaghettiKart", "SpaghettiKart", ["Mario Kart 64"], "n64"),
    ("coop-deluxe/sm64coopdx", "sm64coopdx", ["Super Mario 64"], "n64"),
    ("fgsfdsfgs/perfect_dark", "Perfect Dark (PC port)", ["Perfect Dark"], "n64"),
    ("open-goal/launcher", "OpenGOAL", ["Jak and Daxter: The Precursor Legacy", "Jak II", "Jak 3"], "ps2"),
    ("hedge-dev/UnleashedRecomp", "Unleashed Recompiled", ["Sonic Unleashed"], "x360"),
]
RECOMP_JOBS: dict[str, dict] = {}


def recomp_base() -> Path:
    for f in load_config().get("folders", []):
        if f.get("type") == "games" and re.search(r"recomp|port", f.get("path", ""), re.I):
            return Path(os.path.expanduser(f["path"]))
    return HOME / "Games" / "Recomp Library"


def find_recomps(db: "DB") -> list[dict]:
    allg = db.all()
    roms = [g for g in allg if g["source"] == "rom"]
    have_repos = {str(json.loads(g.get("extra") or "{}").get("gh_repo") or guess_repo(Path(g.get("path") or "").name) or "").lower() for g in allg}
    have_names = " ".join(re.sub(r"[^a-z0-9]", "", Path(g.get("path") or "").name.lower()) for g in allg if g["source"] in ("folder", "manual"))
    cache = _jload(CACHE_DIR / "recomp_releases.json", {}) or {}
    out = []
    for repo, name, plays, pid in RECOMP_CATALOG:
        installed = repo.lower() in have_repos or re.sub(r"[^a-z0-9]", "", repo.split("/")[1].lower()) in have_names
        owned = []
        for g in roms:
            ex = json.loads(g.get("extra") or "{}")
            if ex.get("pid") != pid:
                continue
            if any(similar(clean_rom_title(g["title"]), p) >= 0.86 for p in plays):
                owned.append(g)
        if not owned:
            continue
        rel = cache.get(repo)
        if not rel or time.time() - rel.get("t", 0) > 86400:
            try:
                r = gh_api(f"repos/{repo}/releases/latest")
                a = pick_asset(r.get("assets", []), "")
                rel = {"t": int(time.time()), "tag": r.get("tag_name"), "asset": a and a["name"], "url": a and a["browser_download_url"],
                       "size": a and a.get("size")}
            except Exception as e:  # noqa: BLE001
                rel = {"t": int(time.time()) - 86400 + 3600, "error": str(e)}
            cache[repo] = rel
        out.append({"repo": repo, "name": name, "plays": plays[0], "platform": PLATFORMS[pid][0], "installed": installed,
                    "roms": [{"id": g["id"], "title": g["title"], "file": json.loads(g.get("launch") or "{}").get("file")} for g in owned[:3]],
                    "tag": rel.get("tag"), "asset": rel.get("asset"), "size": rel.get("size"),
                    "available": bool(rel.get("url")), "error": rel.get("error"), "job": RECOMP_JOBS.get(repo)})
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "recomp_releases.json").write_text(json.dumps(cache))
    return out


def extract_download(data: bytes, asset: str, folder: Path):
    import tarfile
    import tempfile
    import zipfile
    folder.mkdir(parents=True, exist_ok=True)
    name = asset.lower()
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / asset
        f.write_bytes(data)
        if name.endswith(".appimage"):
            shutil.copy2(f, folder / asset)
            os.chmod(folder / asset, 0o755)
            return
        out = Path(tmp) / "x"
        if name.endswith(".zip"):
            with zipfile.ZipFile(f) as z:
                for n in z.namelist():
                    if n.startswith("/") or ".." in Path(n).parts:
                        raise RuntimeError("unsafe file in download")
                z.extractall(out)
                for info in z.infolist():      # zip loses the 'executable' bit unless we put it back
                    mode = (info.external_attr >> 16) & 0o777
                    if mode & 0o111:
                        os.chmod(out / info.filename, mode)
        else:
            with tarfile.open(f) as t:
                for m in t.getmembers():
                    if m.name.startswith("/") or ".." in Path(m.name).parts or m.islnk():
                        raise RuntimeError("unsafe file in download")
                t.extractall(out)
        kids = list(out.iterdir())
        src = kids[0] if len(kids) == 1 and kids[0].is_dir() else out
        shutil.copytree(src, folder, dirs_exist_ok=True, symlinks=True)


def install_recomp(db: "DB", lib: "Library", launcher: "Launcher", repo: str):
    item = next((x for x in find_recomps(db) if x["repo"] == repo), None)
    if not item or not item["available"]:
        raise RuntimeError("No Linux download is available for that project right now.")
    rel = (_jload(CACHE_DIR / "recomp_releases.json", {}) or {}).get(repo) or {}
    owner, name = repo.split("/")
    folder = recomp_base() / f"gh-{owner}-{name}"
    RECOMP_JOBS[repo] = {"state": "downloading", "t": time.time()}

    def run():
        try:
            data = http_get(rel["url"], timeout=1800, raw=True)
            RECOMP_JOBS[repo] = {"state": "installing", "t": time.time()}
            extract_download(data, rel["asset"], folder)
            cfg = load_config()
            if not any(os.path.realpath(os.path.expanduser(f.get("path", ""))) == os.path.realpath(recomp_base()) for f in cfg.get("folders", [])):
                update_config(folders=cfg.get("folders", []) + [{"path": str(recomp_base()), "type": "games"}])
            lib.scan()
            for g in db.all("source='folder'"):
                if Path(g.get("path") or "") == folder:
                    set_extra(db, g["id"], gh_repo=repo, gh_tag=rel.get("tag"))
            RECOMP_JOBS[repo] = {"state": "done", "t": time.time()}
            rom = item["roms"][0]["file"] if item["roms"] else None
            launcher.note(f"Installed {item['name']}. The first time it starts it'll ask for your {item['plays']} ROM"
                          + (f": {rom}" if rom else "") + ".")
        except Exception as e:  # noqa: BLE001
            RECOMP_JOBS[repo] = {"state": "failed", "t": time.time(), "error": str(e)}
            launcher.note(f"Couldn't install {item['name']}: {e}")
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "folder": str(folder)}


# ---------- Heroic installs ----------
def heroic_install(lib: "Library", g: dict):
    if g["source"] != "heroic":
        raise RuntimeError("That isn't a Heroic game")
    runner, app = g["id"].split(":", 2)[1:]
    url = f"heroic://launch?appName={urllib.parse.quote(app)}&runner={runner}"
    roots = heroic_roots()
    fp = any(f for _, f in roots)
    cmd = ["flatpak", "run", "com.heroicgameslauncher.hgl", url] if fp else (["heroic", url] if shutil.which("heroic") else ["xdg-open", url])
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def watch():       # pick the game up as soon as Heroic finishes installing it
        for wait in (120, 180, 300, 300, 600, 600, 900):
            time.sleep(wait)
            lib.scan()
            cur = lib.db.get(g["id"])
            if cur and cur.get("installed"):
                return
    threading.Thread(target=watch, daemon=True).start()
    return {"ok": True}


# ---------- "I've got N hours" ----------
def suggest(db: "DB", hours: float) -> dict:
    mins = hours * 60
    pool = []
    for k, lst in grouped([g for g in db.all("installed=1") if not g.get("hidden")]).items():
        g = lst[0]
        if (g.get("status") or "") in ("beaten", "dropped"):
            continue
        h = json.loads(g.get("extra") or "{}").get("hltb") or {}
        pool.append((g, h))
    pick = lambda g, h, why: {**public(g), "why": why, "hltb_main": h.get("main")}   # noqa: E731
    finish, short, keep = [], [], []
    for g, h in pool:
        played = g.get("playtime") or 0
        main = (h.get("main") or 0) * 60
        if main and played > 30 and 0 < main - played <= mins:
            finish.append((main - played, pick(g, h, f"About {fmtm(main - played)} left of the main story")))
        elif main and not played and main <= mins * 1.25:
            short.append((main, pick(g, h, f"Main story is about {fmtm(main)}")))
        if g.get("status") == "playing" or (played and g.get("last_played") and time.time() - g["last_played"] < 30 * 86400):
            if not (main and played >= main):
                keep.append((-(g.get("last_played") or 0), pick(g, h, "You've been playing this" + (f" · {fmtm(max(0, main - played))} left" if main else ""))))
    srt = lambda x: [i for _, i in sorted(x, key=lambda y: y[0])][:6]   # noqa: E731
    known = sum(1 for _, h in pool if h.get("main"))
    return {"finish": srt(finish), "short": srt(short), "keep": srt(keep), "known": known, "total": len(pool)}


def fmtm(m: float) -> str:
    return f"{round(m)} min" if m < 60 else f"{m / 60:.1f}".rstrip("0").rstrip(".") + " hrs"


# ---------- Steam news ----------
def bbcode_text(s: str) -> str:
    s = re.sub(r"\[(?:img|previewyoutube|video)[^\]]*\].*?\[/(?:img|previewyoutube|video)\]", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"\[/?[a-z0-9*]+(?:=[^\]]*)?\]", " ", s, flags=re.I)
    s = re.sub(r"\{STEAM_CLAN_IMAGE\}\S*", " ", s)
    return re.sub(r"\s+", " ", strip_html(s)).strip()


def steam_news(appid: str) -> list[dict]:
    d = http_get(f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={urllib.parse.quote(str(appid))}"
                 f"&count=6&maxlength=600&feeds=steam_community_announcements&format=json", timeout=15)
    return [{"title": i.get("title"), "url": i.get("url"), "date": i.get("date"), "text": bbcode_text(i.get("contents"))[:400]}
            for i in (d.get("appnews") or {}).get("newsitems", [])]


def game_news(db: "DB", g: dict, max_age=6 * 3600) -> list[dict]:
    if not g.get("steam_appid"):
        return []
    n = json.loads(g.get("extra") or "{}").get("news") or {}
    if not n or time.time() - n.get("t", 0) > max_age:
        n = {"t": int(time.time()), "items": steam_news(g["steam_appid"])}
        set_extra(db, g["id"], news=n)
    return n["items"]


# ---------- leftovers ----------
def steam_libraries() -> list[Path]:
    libs = []
    for root in steam_roots():
        libs.append(root / "steamapps")
        lf = root / "steamapps/libraryfolders.vdf"
        try:
            for v in parse_vdf_text(lf.read_text(errors="ignore")).get("libraryfolders", {}).values():
                if isinstance(v, dict) and v.get("path"):
                    libs.append(Path(v["path"]) / "steamapps")
        except OSError:
            pass
    return list(dict.fromkeys(p for p in libs if p.is_dir()))


def find_leftovers(db: "DB") -> list[dict]:
    out = []
    libs = steam_libraries()
    installed = {a.stem.split("_", 1)[1] for lib in libs for a in lib.glob("appmanifest_*.acf")}
    names = steam_store_cache()
    if libs:
        for lib in libs:
            for kind, sub, warn in (("Proton prefix", "compatdata", True), ("Shader cache", "shadercache", False)):
                for d in (lib / sub).glob("*") if (lib / sub).is_dir() else []:
                    if not d.is_dir() or not d.name.isdigit() or d.name == "0" or int(d.name) >= 2 ** 31 or d.name in installed:
                        continue
                    title = (names.get(d.name) or {}).get("name") or f"Steam app {d.name}"
                    out.append({"kind": kind, "title": title, "path": str(d), "warn": warn, "store": "Steam"})
    used = {os.path.realpath(game_prefix(g)) for g in db.all() if game_exe(g)}
    used.add(os.path.realpath(os.path.expanduser(load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))))
    umu = HOME / "Games" / "umu"
    for d in umu.glob("*") if umu.is_dir() else []:
        if d.is_dir() and os.path.realpath(d) not in used and (d / "drive_c").exists():
            out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Gameshelf"})
    hp = HOME / "Games" / "Heroic" / "Prefixes" / "default"
    if hp.is_dir():
        inst = {norm(g["title"]) for g in db.all("source='heroic' AND installed=1")}
        for d in hp.glob("*"):
            if d.is_dir() and norm(d.name) not in inst and (d / "drive_c").exists():
                out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Heroic"})
    for x in out:
        x["bytes"] = path_bytes(Path(x["path"]))
    return sorted([x for x in out if x["bytes"] > 0], key=lambda x: -x["bytes"])


def remove_leftovers(db: "DB", paths: list[str]) -> dict:
    allowed = {x["path"]: x for x in find_leftovers(db)}
    freed, done, failed = 0, 0, []
    gio = shutil.which("gio")
    for p in paths:
        x = allowed.get(p)
        if not x:
            failed.append(p)
            continue
        try:
            if gio:      # recoverable from the Trash; if that fails, leave it alone rather than delete for good
                if subprocess.call([gio, "trash", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) != 0:
                    failed.append(p)
                    continue
            else:
                shutil.rmtree(p)
            freed += x["bytes"]
            done += 1
        except OSError:
            failed.append(p)
    return {"removed": done, "freed": freed, "failed": len(failed), "trash": bool(gio)}


# ---------- phone access ----------
PAIRING = {"code": None, "until": 0.0, "fails": []}


def lan_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def phone_cfg() -> dict:
    return {"enabled": False, "port": 8767, "devices": {}, **(load_config().get("phone") or {})}


def phone_info() -> dict:
    p = phone_cfg()
    return {"enabled": p["enabled"], "url": f"http://{lan_ip()}:{p['port']}", "running": PHONE.running(),
            "devices": [{"id": k[:12], "name": v.get("name"), "added": v.get("added"), "last": v.get("last")} for k, v in p["devices"].items()],
            "code": PAIRING["code"] if time.time() < PAIRING["until"] else None, "until": PAIRING["until"]}


def make_phone_handler(db: "DB", launcher: "Launcher"):
    page = HERE / "phone.html"

    class P(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", headers=None):
            b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def device(self):
            ck = dict(x.strip().split("=", 1) for x in (self.headers.get("Cookie") or "").split(";") if "=" in x)
            tok = ck.get("gsdev")
            if not tok:
                return None
            h = hashlib.sha256(tok.encode()).hexdigest()
            p = phone_cfg()
            dev = p["devices"].get(h)
            if dev and time.time() - (dev.get("last") or 0) > 3600:
                dev["last"] = int(time.time())
                update_config(phone={**p, "devices": {**p["devices"], h: dev}})
            return dev

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path in ("/", "/index.html"):
                if not page.exists():
                    return self.send(503, "<h2>Gameshelf is still setting up phone access. Refresh in a minute.</h2>", "text/html")
                return self.send(200, page.read_text().replace("__VERSION__", VERSION), "text/html; charset=utf-8",
                                 {"Cache-Control": "no-store"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            if u.path == "/p/games":
                out = []
                for k, lst in grouped([g for g in db.all() if not g.get("hidden")]).items():
                    g = lst[0]
                    pg = public(g)
                    out.append({k2: pg.get(k2) for k2 in ("id", "title", "cover", "store", "platform", "installed", "playtime",
                                                           "last_played", "favorite", "status")})
                return self.send(200, out)
            if u.path == "/p/status":
                return self.send(200, {"running": [{"id": i, "title": (db.get(i) or {}).get("title", "")} for i in running_games(launcher)],
                                       "version": VERSION})
            if u.path == "/p/wishlist":
                return self.send(200, db.wish_all())
            if u.path == "/img":
                g = db.get(q.get("id", ""))
                p = Path(g.get(q.get("k", "cover")) or "") if g and q.get("k", "cover") in ("cover", "hero", "logo") else None
                if not p or not p.is_file():
                    return self.send(404, b"", "text/plain")
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"), {"Cache-Control": "max-age=86400"})
            self.send(404, {"error": "unknown"})

        def do_POST(self):
            n = min(int(self.headers.get("Content-Length") or 0), 10_000)
            try:
                b = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                b = {}
            if self.headers.get("X-Gameshelf") != "1":       # stops other websites from posting here
                return self.send(403, {"error": "forbidden"})
            if self.path == "/p/pair":
                now = time.time()
                PAIRING["fails"] = [t for t in PAIRING["fails"] if now - t < 600]
                if len(PAIRING["fails"]) >= 5:
                    return self.send(429, {"error": "Too many tries. Wait 10 minutes."})
                if not PAIRING["code"] or now > PAIRING["until"] or not secrets.compare_digest(str(b.get("code", "")).strip(), PAIRING["code"]):
                    PAIRING["fails"].append(now)
                    return self.send(403, {"error": "That code isn't right, or it expired. Get a new one in Gameshelf → Settings → Phone."})
                tok = secrets.token_urlsafe(32)
                p = phone_cfg()
                p["devices"][hashlib.sha256(tok.encode()).hexdigest()] = {"name": str(b.get("name") or "Phone")[:40], "added": int(now), "last": int(now)}
                update_config(phone=p)
                PAIRING.update(code=None, until=0)
                launcher.note(f"Paired {str(b.get('name') or 'a phone')[:40]} with Gameshelf.")
                return self.send(200, {"ok": True}, headers={"Set-Cookie": f"gsdev={tok}; Max-Age=31536000; HttpOnly; SameSite=Strict; Path=/"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            try:
                if self.path == "/p/launch":
                    g = db.get(b.get("id", ""))
                    if not g or not g.get("installed"):
                        raise RuntimeError("That game isn't installed")
                    return self.send(200, {"result": launcher.launch(g["id"]), "title": g["title"]})
                if self.path == "/p/forget":
                    return self.send(200, {"ok": True}, headers={"Set-Cookie": "gsdev=; Max-Age=0; Path=/"})
            except Exception as e:  # noqa: BLE001
                return self.send(400, {"error": str(e)})
            self.send(404, {"error": "unknown"})
    return P


def ensure_app_files():
    """Updaters before 1.8 only copied a fixed list of files: fetch any page this version needs that didn't come along."""
    for name in ("phone.html",):
        if not (HERE / name).exists():
            try:
                data = http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/v{VERSION}/{name}", timeout=30, raw=True)
                if data.lstrip().startswith(b"<!DOCTYPE html>"):
                    (HERE / name).write_bytes(data)
                    log("fetched missing", name)
            except Exception as e:  # noqa: BLE001
                log(f"couldn't fetch {name}:", e)


class PhoneServer:
    def __init__(self):
        self.httpd, self.db, self.launcher = None, None, None

    def setup(self, db, launcher):
        self.db, self.launcher = db, launcher

    def running(self) -> bool:
        return self.httpd is not None

    def start(self):
        if self.httpd or not self.db:
            return
        p = phone_cfg()
        try:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", int(p["port"])), make_phone_handler(self.db, self.launcher))
        except OSError as e:
            log("phone access couldn't start:", e)
            self.httpd = None
            raise RuntimeError(f"Couldn't open port {p['port']}: {e}") from e
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        log("phone access on", phone_info()["url"])

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


PHONE = PhoneServer()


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
ACTIVE_PROFILE = ["main"]
PROFILE_FIELDS = ("favorite", "status", "rating", "notes", "collections", "playtime", "last_played")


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


# =========================================================================== #
# Steam Deck edition: Game Mode app, EmuDeck/SteamOS paths, battery saver
# =========================================================================== #
def edition() -> str:
    try:
        return (HERE / "EDITION").read_text().strip().lower() or "desktop"
    except OSError:
        return "desktop"


def on_deck_hardware() -> bool:
    try:
        vendor = Path("/sys/devices/virtual/dmi/id/board_vendor").read_text().strip().lower()
        product = Path("/sys/devices/virtual/dmi/id/product_name").read_text().strip().lower()
        return vendor == "valve" and product in ("jupiter", "galileo")
    except OSError:
        return False


def in_game_mode() -> bool:
    """Running inside Steam's Game Mode (gamescope session)."""
    e = os.environ
    return (e.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope" or e.get("XDG_SESSION_DESKTOP", "").lower() == "gamescope"
            or bool(e.get("SteamGamepadUI")) or (bool(e.get("GAMESCOPE_WAYLAND_DISPLAY")) and bool(e.get("SteamDeck"))))


def on_battery() -> bool:
    root = Path("/sys/class/power_supply")
    try:
        mains = [d for d in root.iterdir() if (d / "type").exists() and (d / "type").read_text().strip() == "Mains"]
        bats = [d for d in root.iterdir() if (d / "type").exists() and (d / "type").read_text().strip() == "Battery"]
        if not bats:
            return False
        if mains:
            return not any((d / "online").exists() and (d / "online").read_text().strip() == "1" for d in mains)
        return any((d / "status").exists() and (d / "status").read_text().strip() == "Discharging" for d in bats)
    except OSError:
        return False


def battery_saver_on() -> bool:
    v = load_config().get("battery_saver")
    return (edition() == "deck" or on_deck_hardware()) if v is None else bool(v)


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
    w = HOME / ".local/bin/gameshelf"
    exe, launch = (f'"{w}"', "open --couch --wait") if w.exists() else \
        (f'"{sys.executable}"', f'"{HERE / "gameshelf.py"}" open --couch --wait')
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
        keep = [v for v in existing.values() if isinstance(v, dict) and not (v.get("AppName") == "Gameshelf" and "gameshelf" in str(v.get("Exe", "")).lower())]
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


class Background(threading.Thread):
    """Slow, polite jobs: ProtonDB ratings for cards, disk sizes, wishlist price checks."""

    def __init__(self, db: "DB", sizes: Sizes, lib=None, launcher=None):
        super().__init__(daemon=True)
        self.db, self.sizes = db, sizes
        self.drop = DropFolder(db, lib, launcher) if lib and launcher else None
        now = time.time()
        self.next = {"protondb": now + 90, "wish": now + 150, "sizes": now + 240, "hltb": now + 400, "news": now + 600,
                     "nongames": now + 60, "drop": now + 20, "features": now + 700, "recap": now + 300}

    def run(self):
        while True:
            time.sleep(30)
            now = time.time()
            for job, every, fn in (("protondb", 6 * 3600, self.protondb), ("wish", 12 * 3600, lambda: wishlist_check(self.db)),
                                   ("sizes", 24 * 3600, self.sizes.scan), ("hltb", 6 * 3600, self.hltb),
                                   ("news", 12 * 3600, self.news), ("nongames", 1800, lambda: hide_non_games(self.db)),
                                   ("drop", 30, lambda: self.drop and self.drop.tick()), ("features", 3 * 3600, self.features),
                                   ("recap", 3600, lambda: weekly_recap(self.db))):
                if now >= self.next[job]:
                    if job in ("protondb", "wish", "sizes", "hltb", "news", "features") and battery_saver_on() and on_battery():
                        self.next[job] = now + 600          # unplugged: try again in 10 minutes
                        continue
                    self.next[job] = now + every
                    try:
                        fn()
                    except Exception as e:  # noqa: BLE001
                        log(f"background {job}:", e)

    def hltb(self):
        n = 0
        for g in self.db.all("installed=1 AND hidden=0"):
            ex = json.loads(g.get("extra") or "{}")
            if n >= 60 or ex.get("hltb"):
                continue
            try:
                game_extras(self.db, g)
            except Exception as e:  # noqa: BLE001
                log("hltb:", g["title"], e)
            n += 1
            time.sleep(4)

    def features(self):
        n = 0
        for g in self.db.all("hidden=0"):
            if n >= 120 or not g.get("steam_appid") or g["source"] == "rom":
                continue
            if json.loads(g.get("extra") or "{}").get("steamf"):
                continue
            try:
                d = http_get(f"https://store.steampowered.com/api/appdetails?appids={g['steam_appid']}&l=english", timeout=15)
                data = (d.get(str(g["steam_appid"])) or {}).get("data")
                set_extra(self.db, g["id"], steamf=steam_features(data) if data else {"features": [], "t": int(time.time())})
            except Exception as e:  # noqa: BLE001
                log("steam features:", g["title"], e)
            n += 1
            time.sleep(2)

    def news(self):
        recent = [g for g in self.db.all("hidden=0") if g.get("steam_appid") and g.get("source") == "steam"
                  and ((g.get("last_played") or 0) > time.time() - 60 * 86400 or g.get("favorite"))]
        for g in sorted(recent, key=lambda g: -(g.get("last_played") or 0))[:40]:
            try:
                game_news(self.db, g, max_age=11 * 3600)
            except Exception as e:  # noqa: BLE001
                log("news:", g["title"], e)
            time.sleep(1.5)

    def protondb(self):
        n = 0
        for g in self.db.all("hidden=0"):
            if n >= 150 or not protondb_eligible(g):
                continue
            p = json.loads(g.get("extra") or "{}").get("protondb") or {}
            if p and time.time() - p.get("t", 0) < 7 * 86400:
                continue
            try:
                set_extra(self.db, g["id"], protondb=protondb_tier(g["steam_appid"]))
            except Exception as e:  # noqa: BLE001
                log("protondb:", g["title"], e)
            n += 1
            time.sleep(1.5)

# =========================================================================== #
# Entry points
# =========================================================================== #
def serve():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = DB()
    lib = Library(db)
    meta = Metadata(db)
    launcher = Launcher(db)
    updater = Updater(launcher)
    sizes = Sizes(db)
    cfg = load_config()
    try:
        set_autostart(cfg.get("autostart", True))
    except OSError as e:
        log("autostart:", e)
    if cfg.get("meta_version") != VERSION:   # new version may find art the old one couldn't
        with db.lock:
            db.c.execute("UPDATE games SET meta='pending' WHERE meta IN ('notfound','error')")
            db.c.commit()
        if vtuple(cfg.get("meta_version") or "0") < (1, 9, 1):
            for g in db.all("source IN ('folder','manual')"):       # 1.9.1: name recomps again (1.8.1 let scans undo it)
                if is_port(g) and "title" not in json.loads(g.get("locked") or "[]"):
                    set_extra(db, g["id"], folder_id_done=False)
                    db.update(g["id"], meta="pending")
        if vtuple(cfg.get("meta_version") or "0") < (1, 8, 2):
            # 1.8.2: games whose 'folder' was a whole library folder (Lutris Jak II = PS2 Games) were credited
            # with other games' play time. Reset them to what their launcher says.
            try:
                shared = PlaytimeWatcher.shared_dirs(db.all("installed=1"))
                truth = {g["id"]: g for g in import_lutris(set())}
                for g in db.all("installed=1"):
                    if (g.get("path") or "").lower().rstrip("/") + "/" in shared and g["source"] == "lutris" and g["id"] in truth:
                        t = truth.get(g["id"], {})
                        with db.lock:
                            db.c.execute("UPDATE games SET playtime=?, last_played=?, path=COALESCE(?, path) WHERE id=?",
                                         (t.get("playtime", 0), t.get("last_played", 0), t.get("path"), g["id"]))
                            db.c.execute("DELETE FROM play_log WHERE game_id=?", (g["id"],))
                            db.c.commit()
                        log("reset play time for", g["title"], "to", t.get("playtime", 0), "min")
            except Exception as e:  # noqa: BLE001
                log("1.8.2 play time fix:", e)
        if vtuple(cfg.get("meta_version") or "0") < (1, 8, 1):
            for g in db.all("source IN ('folder','manual')"):       # 1.8.1: rename recomps the earlier check skipped
                if is_port(g) and "title" not in json.loads(g.get("locked") or "[]"):
                    set_extra(db, g["id"], folder_id_done=False)
                    db.update(g["id"], meta="pending")
        if vtuple(cfg.get("meta_version") or "0") < (1, 7, 0):
            for g in db.all("source IN ('folder','manual')"):       # 1.7.0 names recomps after the game they play
                if is_port(g) and "title" not in json.loads(g.get("locked") or "[]"):
                    set_extra(db, g["id"], folder_id_done=False)
                    db.update(g["id"], meta="pending")
        if vtuple(cfg.get("meta_version") or "0") < (1, 6, 0):
            for g in db.all("source IN ('folder','manual')"):       # 1.6.0 finds the game each recomp plays
                if not is_port(g):
                    continue
                locked = set(json.loads(g.get("locked") or "[]"))
                ex = json.loads(g.get("extra") or "{}")
                for k in ("folder_id_done", "lr_match", "lr_match_done", "original"):
                    ex.pop(k, None)
                ex["force_refresh"] = "cover" not in locked
                upd = {"extra": json.dumps(ex), "meta": "pending"}
                if "cover" not in locked and "/gameshelf/img/" in str(g.get("cover") or ""):
                    upd["cover"] = None
                db.update(g["id"], **upd)
        if vtuple(cfg.get("meta_version") or "0") < (1, 5, 2):
            for g in db.all("source IN ('folder','manual','rom')"):      # sequels were sometimes matched to the original
                locked = set(json.loads(g.get("locked") or "[]"))
                ex = json.loads(g.get("extra") or "{}")
                if not ex.get("lr_match") or "cover" in locked:
                    continue
                for k in ("lr_match", "lr_match_done"):
                    ex.pop(k, None)
                ex["force_refresh"] = True
                upd = {"extra": json.dumps(ex), "meta": "pending"}
                if "/gameshelf/img/" in str(g.get("cover") or ""):
                    upd["cover"] = None
                db.update(g["id"], **upd)
        if vtuple(cfg.get("meta_version") or "0") < (1, 5, 1):
            for g in db.all("source IN ('folder','manual')"):
                locked = set(json.loads(g.get("locked") or "[]"))
                ex = json.loads(g.get("extra") or "{}")
                if "cover" in locked:
                    continue
                stale_hdr = ex.pop("header", None)
                cov = str(g.get("cover") or "")
                upd = {"extra": json.dumps(ex)}
                if stale_hdr and cov.endswith(("_header.jpg", "_header.png")):
                    upd.update(cover=None, meta="pending")     # it was showing an old match's banner
                db.update(g["id"], **upd)
        if vtuple(cfg.get("meta_version") or "0") < (1, 5, 0):
            for g in db.all("source IN ('folder','manual')"):   # 1.5.0 reads games' own files to identify them
                locked = set(json.loads(g.get("locked") or "[]"))
                ex = json.loads(g.get("extra") or "{}")
                ex.pop("folder_id_done", None)
                ex["force_refresh"] = "cover" not in locked
                upd = {"meta": "pending", "extra": json.dumps(ex)}
                if "steam_appid" not in locked:
                    upd["steam_appid"] = None
                db.update(g["id"], **upd)
        if vtuple(cfg.get("meta_version") or "0") < (1, 4, 0):
            with db.lock:      # 1.4.0 can identify ROMs from their contents: look at every ROM once
                db.c.execute("UPDATE games SET meta='pending' WHERE source='rom'")
                db.c.commit()
        if vtuple(cfg.get("meta_version") or "0") < (1, 2, 2):
            # 1.2.2 fixes bad Steam / box-art matches: redo automatic matches (anything you set by hand is kept)
            for g in db.all("source IN ('folder','manual','rom')"):
                locked = set(json.loads(g.get("locked") or "[]"))
                ex = json.loads(g.get("extra") or "{}")
                for k in ("lr_match", "lr_match_done", "art_source"):
                    ex.pop(k, None)
                ex["force_refresh"] = "cover" not in locked
                upd = {"meta": "pending", "extra": json.dumps(ex)}
                if "steam_appid" not in locked and g["source"] != "steam":
                    upd["steam_appid"] = None
                for k in ("cover", "hero", "logo"):
                    if k not in locked and g.get(k) and "/gameshelf/img/" in str(g.get(k)):
                        upd[k] = None      # drop auto-downloaded art; it's fetched again with the new rules
                for k in ("description", "developer", "publisher", "release", "genres"):
                    if k not in locked:
                        upd[k] = None
                db.update(g["id"], **upd)
        update_config(meta_version=VERSION)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(db, lib, meta, launcher, updater, sizes))
    updater.start()
    Background(db, sizes, lib, launcher).start()
    threading.Thread(target=ensure_app_files, daemon=True).start()
    PHONE.setup(db, launcher)
    DB_REF[0] = db
    if (edition() == "deck" or on_deck_hardware()) and not cfg.get("deck_init"):
        try:
            log("Steam Deck setup:", deck_setup())
        except Exception as e:  # noqa: BLE001
            log("deck setup:", e)
    ACTIVE_PROFILE[0] = cfg.get("active_profile") or "main" if any(p["id"] == cfg.get("active_profile") for p in profiles()) else "main"
    if phone_cfg()["enabled"]:
        try:
            PHONE.start()
        except RuntimeError as e:
            log(e)
    launcher.watcher = PlaytimeWatcher(db, launcher)
    launcher.watcher.TICK = 8
    launcher.watcher.start()

    def project_checks():
        time.sleep(90)
        while True:
            for g in db.all("source='folder' AND installed=1"):
                ex = json.loads(g.get("extra") or "{}")
                if ex.get("gh_repo") or guess_repo(Path(g.get("path") or "").name):
                    try:
                        info = check_project_update(g)
                        if info.get("latest"):
                            ex = json.loads(db.get(g["id"]).get("extra") or "{}")
                            ex["gh_latest"] = info["latest"]; ex.setdefault("gh_repo", info["repo"])
                            db.update(g["id"], extra=json.dumps(ex))
                    except Exception as e:  # noqa: BLE001
                        log("project check", g["title"], e)
                    time.sleep(3)
            time.sleep(12 * 3600)
    threading.Thread(target=project_checks, daemon=True).start()

    def steam_owned_names():
        time.sleep(30)
        while True:
            try:
                if load_config()["sources"].get("steam", True) and fill_steam_store_cache(sorted(owned_steam_appids())):
                    lib.scan(); meta.wake.set()
            except Exception as e:  # noqa: BLE001
                log("steam owned games:", e)
            time.sleep(12 * 3600)
    threading.Thread(target=steam_owned_names, daemon=True).start()
    log(f"{APP} {VERSION} on http://127.0.0.1:{PORT}")
    threading.Thread(target=lambda: (lib.scan(), meta.start()), daemon=True).start()

    def periodic():
        n = 0
        while True:
            time.sleep(15 * 60)
            n += 1
            if n % 96 == 0:      # once a day: try again for games whose art/info couldn't be found
                with db.lock:
                    db.c.execute("UPDATE games SET meta='pending' WHERE meta IN ('notfound','error') AND installed=1")
                    db.c.commit()
            lib.scan(); meta.wake.set()
    threading.Thread(target=periodic, daemon=True).start()
    srv.serve_forever()


def server_up() -> bool:
    try:
        return bool(http_get(f"http://127.0.0.1:{PORT}/api/ping", timeout=1).get("ok"))
    except Exception:  # noqa: BLE001
        return False


def open_window(couch=False):
    couch = couch or in_game_mode()
    q = [x for x in (("couch=1" if couch else ""), ("deck=1" if edition() == "deck" or on_deck_hardware() else "")) if x]
    url = f"http://127.0.0.1:{PORT}/" + ("?" + "&".join(q) if q else "")
    prof = DATA_DIR / "browser-profile"
    size = "1280,800" if on_deck_hardware() else "1440,900"
    flags = [f"--app={url}", "--class=Gameshelf", "--name=Gameshelf", f"--window-size={size}"] + (["--start-fullscreen"] if couch else [])
    for exe in ("chromium-browser", "chromium", "google-chrome-stable", "google-chrome", "brave-browser", "microsoft-edge"):
        if shutil.which(exe):
            return subprocess.Popen([exe, *flags, f"--user-data-dir={prof}"], start_new_session=True,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fp = flatpaks()
    for app in ("org.chromium.Chromium", "com.google.Chrome", "io.github.ungoogled_software.ungoogled_chromium",
                "com.brave.Browser", "com.microsoft.Edge"):
        if app in fp:     # own profile inside the app's sandbox, so it doesn't hand off to an open browser window
            fprof = HOME / ".var/app" / app / "data/gameshelf-profile"
            return subprocess.Popen(["flatpak", "run", app, *flags, f"--user-data-dir={fprof}"], start_new_session=True,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return subprocess.Popen(["xdg-open", url], start_new_session=True)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "open"
    if cmd == "serve":
        return serve()
    if cmd == "scan":
        lib = Library(DB()); lib.scan()
        print(json.dumps(lib.status, indent=2))
        return 0
    if cmd == "launch" and len(argv) > 1:
        # used by Steam shortcuts: start the game and stay alive until it exits (so Steam/Game Mode tracks it)
        db = DB(); L = Launcher(db)
        try:
            L.launch(argv[1])
        except Exception as e:  # noqa: BLE001
            print(e); subprocess.run(["notify-send", APP, str(e)]) if shutil.which("notify-send") else None
            return 1
        p = getattr(L, "last_proc", None)
        if p:
            p.wait()
            if argv[1] in L.running or True:
                time.sleep(2)   # let playtime / Proton bookkeeping finish
        return 0
    if cmd == "background":       # started at login: run the service, no window
        if server_up():
            return 0
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"],
                         stdout=open(LOG_FILE, "a"), stderr=subprocess.STDOUT, start_new_session=True)
        return 0
    if cmd == "sync-steam":
        print(json.dumps(sync_steam(DB()), indent=2))
        return 0
    if cmd in ("open", "--open"):
        couch = "--couch" in argv
        if not server_up():
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"],
                             stdout=open(LOG_FILE, "a"), stderr=subprocess.STDOUT, start_new_session=True)
            for _ in range(50):
                time.sleep(0.1)
                if server_up():
                    break
        p = open_window(couch)
        if "--wait" in argv and p:      # Steam/Game Mode keeps showing Gameshelf while this runs
            p.wait()
        return 0
    if cmd == "deck-setup":
        print(json.dumps(deck_setup(), indent=2))
        try:
            print(json.dumps(add_gameshelf_to_steam(), indent=2))
        except RuntimeError as e:
            print("steam-running" if str(e) == "steam-running" else e)
            return 2 if str(e) == "steam-running" else 1
        return 0
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    print(f"unknown command {cmd!r}\n{__doc__}")
    return 1


if __name__ == "__main__":
    sys.exit(main() or 0)
