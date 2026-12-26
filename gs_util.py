"""Gameshelf: Paths, config, small helpers, platform list and Steam Deck detection."""

from __future__ import annotations

import difflib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path



VERSION = re.search(r'^VERSION = "([^"]+)"', (Path(__file__).resolve().parent / "gameshelf.py").read_text(), re.M).group(1)
UPDATE_REPO = "mechplaysgames/Gameshelf"
APP = "Gameshelf"
HOME = Path.home()
HERE = Path(__file__).resolve().parent
CONF_DIR = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "gameshelf"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local/share")) / "gameshelf"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "gameshelf"   # only things that can be downloaded again
ART_DIR = DATA_DIR / "img"     # covers etc.: kept with your library (cleanup tools empty ~/.cache)
CONFIG_FILE = CONF_DIR / "config.json"
CONFIG_COPY = CONF_DIR / "config.json.last-good"
DB_FILE = DATA_DIR / "library.db"
LOG_FILE = DATA_DIR / "gameshelf.log"
PORT = int(os.environ.get("GAMESHELF_PORT", "8766"))
UA = f"Gameshelf/{VERSION} (personal game library; +https://github.com)"


def log(*a):
    msg = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(x) for x in a)
    print(msg, flush=True)


_WARNED: dict[str, float] = {}


def warn(key: str, *msg, every: int = 3600):
    """Log a problem that's expected now and then (offline, a site down, a bad API key) - at most once per
    `every` seconds for the same kind of problem, so the log shows it without filling up."""
    now = time.time()
    if now - _WARNED.get(key, 0) >= every:
        _WARNED[key] = now
        log("warning:", *msg)


def bug(where: str, e: BaseException):
    """Log an unexpected error with its full traceback (these are bugs worth reporting)."""
    import traceback  # noqa: PLC0415
    log(f"unexpected error in {where}: {type(e).__name__}: {e}\n" + "".join(traceback.format_exception(type(e), e, e.__traceback__)).rstrip())


# errors that are just a message for you (e.g. "Close Steam first"), as opposed to bugs
USER_ERRORS = (RuntimeError, ValueError, FileNotFoundError, PermissionError, TimeoutError, ConnectionError)


def report(*a):
    """Log a caught error: a one-liner for everyday problems (offline, file missing, a message for you),
    the full traceback for anything unexpected (a bug). Call as report("what failed:", details..., e)."""
    *parts, e = a
    if isinstance(e, (OSError, *USER_ERRORS, subprocess.SubprocessError)):
        log(*parts, e)
    else:
        bug(" ".join(str(p) for p in parts).rstrip(": "), e)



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


def names_file(path: str, cmdlines: str) -> bool:
    """Is this very file in these command lines? Not "game-server" or "game2" for "game"."""
    return path in cmdlines and bool(re.search(re.escape(path) + r"(?![\w.-])", cmdlines))


def clean_rom_title(stem: str) -> str:
    """'Legend of Zelda, The - Breath of the Wild (World) (En,Ja) (Rev 3)' -> 'The Legend of Zelda - Breath of the Wild'"""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", stem).strip()
    t = re.sub(r"\.(xiso|dec)$", "", t, flags=re.I)
    t = re.sub(r"\s*\+\s*(update|dlc|patch|v\d)\b.*$", "", t, flags=re.I)   # 'Game + Update 3.2.0 + DLC' -> 'Game'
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



# ---------- GitHub (60 requests an hour without an account, shared by everything on this PC) ----------
_GH = {"lock": threading.Lock(), "cache": None, "until": 0.0}
GH_CACHE = DATA_DIR / "github_cache.json"


def _gh_cache() -> dict:
    if _GH["cache"] is None:
        try:
            _GH["cache"] = json.loads(GH_CACHE.read_text())
        except (OSError, ValueError):
            _GH["cache"] = {}
    return _GH["cache"]


def github(path: str, timeout: int = 20):
    """GitHub's API, politely: answers are remembered and re-asked with "changed since?" (those don't count
    against the hourly limit), and once the limit is used up nothing is asked again until it resets."""
    url = path if path.startswith("http") else f"https://api.github.com/{path.lstrip('/')}"
    with _GH["lock"]:
        cached = _gh_cache().get(url)
    if time.time() < _GH["until"]:
        if cached:
            return cached["body"]
        raise RuntimeError("GitHub's hourly limit is used up - trying again at " + time.strftime("%H:%M", time.localtime(_GH["until"])))
    hdr = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    tok = load_config().get("github_token")
    if tok:
        hdr["Authorization"] = f"Bearer {tok}"
    if cached and cached.get("etag"):
        hdr["If-None-Match"] = cached["etag"]
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
            body = json.loads(r.read())
            etag = r.headers.get("ETag")
    except urllib.error.HTTPError as e:
        if e.code == 304 and cached:
            return cached["body"]
        if e.code in (403, 429) and (e.headers.get("X-RateLimit-Remaining") == "0" or e.headers.get("Retry-After")
                                     or "rate limit" in str(e.reason).lower()):
            reset = e.headers.get("X-RateLimit-Reset")
            wait_until = float(reset) if reset and reset.isdigit() else time.time() + int(e.headers.get("Retry-After") or 900)
            _GH["until"] = max(_GH["until"], min(wait_until, time.time() + 3600) + 5)
            warn("github-limit", "GitHub's hourly limit is used up; Gameshelf waits until",
                 time.strftime("%H:%M", time.localtime(_GH["until"])), "before asking again")
            if cached:
                return cached["body"]
            raise RuntimeError("GitHub's hourly limit is used up - trying again at "
                               + time.strftime("%H:%M", time.localtime(_GH["until"]))) from None
        raise
    if etag:
        with _GH["lock"]:
            c = _gh_cache()
            c[url] = {"etag": etag, "body": body, "t": int(time.time())}
            if len(c) > 400:     # keep the newest
                for k in sorted(c, key=lambda k: c[k].get("t", 0))[:len(c) - 400]:
                    del c[k]
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                tmp = GH_CACHE.with_suffix(".tmp")
                tmp.write_text(json.dumps(c))
                tmp.replace(GH_CACHE)
            except OSError:
                pass
    return body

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
            except Exception as e:  # noqa: BLE001
                warn("flatpak-list", "couldn't list flatpak apps:", repr(e))
    return _FLATPAKS


# =========================================================================== #
# Platforms & emulators
# =========================================================================== #
PLATFORMS = {
    # id: (display name, folder-name regex, extensions in priority order, libretro thumbnail system)
    "ps1": ("PlayStation", r"\b(ps1|psx|playstation( ?1)?)\b(?! ?[2-9])", [".m3u", ".chd", ".cue", ".pbp", ".iso", ".bin"], "Sony - PlayStation"),
    "ps2": ("PlayStation 2", r"\b(ps2|playstation ?2)\b", [".chd", ".iso", ".cso", ".gz", ".cue", ".bin"], "Sony - PlayStation 2"),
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
BIOS_RE = re.compile(r"^(scph\d+|.*bios(?![a-z]).*|dc_boot|dc_flash|syscard\d|gba_bios)\.", re.I)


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
    from gs_sources import find_launch_candidates  # noqa: PLC0415 (avoid import cycle)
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


def write_atomic(path: Path, data: str | bytes, mode: int | None = None):
    """Write a whole file or nothing: a crash, a full drive or a power cut halfway leaves the old one as it was."""
    path = Path(os.path.realpath(path))
    if mode is None:
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            mode = 0o644
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data.encode() if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_config(path: Path) -> dict | None:
    """The settings in this file; None if it's damaged."""
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, FileNotFoundError):
        return None
    return cfg if isinstance(cfg, dict) else None


def _rescue_config() -> dict:
    """config.json is damaged: keep it for a look, and go on with the copy from the last time it was saved."""
    aside = CONFIG_FILE.with_name(f"config.json.damaged-{time.strftime('%Y-%m-%d_%H%M%S')}")
    os.replace(CONFIG_FILE, aside)
    cfg = _read_config(CONFIG_COPY)
    log(f"config.json was damaged (kept as {aside.name}) -", "using the last good copy" if cfg else "starting fresh")
    if cfg:
        save_config(cfg)
    return cfg or {}


def load_config() -> dict:
    with CONFIG_LOCK:
        return _load_config()


def _load_config() -> dict:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_FILE.exists():
        cfg = _read_config(CONFIG_FILE)
        if cfg is None:
            cfg = _rescue_config()
    changed = False
    defaults = {"sources": {"steam": True, "heroic": True, "lutris": True, "itch": True, "bottles": True, "wine": True, "folders": True},
                "folders": None, "emulators": None, "steamgriddb_key": "",
                "proton": "GE-Proton", "wineprefix": str(HOME / "Games/umu/umu-default"),
                "show_uninstalled": False, "hide_beaten": False, "auto_update": True, "test_updates": False, "update_repo": UPDATE_REPO,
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
    text = json.dumps(cfg, indent=2)
    with CONFIG_LOCK:
        for f in (CONFIG_FILE, CONFIG_COPY):       # (only you can read them: your SteamGridDB and other keys are in there)
            write_atomic(f, text, 0o600)


ACTIVE_PROFILE = ["main"]
PROFILE_FIELDS = ("favorite", "status", "rating", "notes", "collections", "playtime", "last_played")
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


def reset_flatpaks():
    """Forget the cached flatpak list (after installing one)."""
    global _FLATPAKS
    _FLATPAKS = None


# ---- Your own folders -------------------------------------------------------- #
EXE_SKIP = re.compile(r"(unins|uninstall|^crash$|crash[\W_]*(?:rep|rpt|handl|pad|dump|send|upload|catch|monitor|serv|client|log|info|diag|msg|sight)|setup|redist|vcredist|dxweb|dxsetup|oalinst|dotnet|ndp\d|"
                      r"ubisoftconnect|easyanticheat|eac_|updater|bssndrpt|capabilit|install|(?<![a-z])clean(?:up|er)?(?![a-z])|rebuild|"
                      r"(?<![a-z])test_|config|settings|dxwebsetup|physx|ue4prereq|prereq|helper|(?<!ob)server|benchmark|"
                      r"apprun-hooks|\.so\b)", re.I)


# =========================================================================== #
# Web requests and desktop notifications
# =========================================================================== #
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def http_post_json(url: str, data, headers=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                 headers={"User-Agent": UA, "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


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
