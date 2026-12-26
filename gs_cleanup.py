"""Gameshelf: Library housekeeping: duplicates, non-games, drop-in folder, leftovers, storage, health check."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (clean_rom_title, HOME, load_config, log, norm, notify, PLATFORMS, report, which_any)
from gs_db import (set_extra)
from gs_identify import (iso_read_file)
from gs_sources import (heroic_roots, import_heroic)
from gs_steam import (steam_libraries, steam_store_cache)
from gs_tuning import (game_exe, game_prefix)
from gs_emulators import (emulator_health)
from gs_view import (public)
from gs_playtime import (PlaytimeWatcher)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher
    from gs_sources import Library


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
    tags = {hashlib.sha1(g["id"].encode()).hexdigest()[:6] for g in db.all()}      # (also one from before a game was renamed)
    for d in umu.glob("*") if umu.is_dir() else []:
        if d.is_dir() and os.path.realpath(d) not in used and d.name[-6:] not in tags and (d / "drive_c").exists():
            out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Gameshelf"})
    hp = HOME / "Games" / "Heroic" / "Prefixes" / "default"
    keep = heroic_prefixes(db) if hp.is_dir() else None
    for d in hp.glob("*") if keep else []:
        here = os.path.realpath(d)
        if d.is_dir() and (d / "drive_c").exists() and d.name.lower() not in ("default", "shared", "pfx") \
                and not any(p == here or p.startswith(here + "/") for p in {*keep["paths"], *used}) \
                and d.name.casefold() not in keep["names"] and norm(d.name) not in keep["norms"]:
            out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Heroic"})
    out += old_ge_protons(db)
    from gs_installs import old_backups  # noqa: PLC0415
    out += old_backups(db)
    out += old_unpacked(db)
    for x in out:
        x["bytes"] = path_bytes(Path(x["path"]))
    return sorted([x for x in out if x["bytes"] > 0], key=lambda x: -x["bytes"])


HEROIC_DROPS = re.compile(r"""[:|/*?<>\\&{}%$@`!\u2122+'"\u00ae]""")      # what Heroic leaves out of a title when it names a prefix folder


def heroic_prefixes(db: "DB") -> dict | None:
    """The Wine prefixes installed Heroic games use: {"paths": from Heroic's settings, "names" / "norms": folder names made
    from titles}. None when Heroic's files can't be read or don't say it for every game: then nothing can be called left over."""
    paths, names, installed, lists = set(), set(), set(), []

    def read(f: Path, kind):
        if f.name in ("installed.json", "library.json"):
            lists.append(f)
        d = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(d, kind):
            raise ValueError(f"{f} isn't what was expected")
        return d

    def place(p: str) -> str:
        return os.path.realpath(os.path.expanduser(p))
    roots = [r for r, _ in heroic_roots()]
    try:
        for f in (HOME / ".config/legendary/installed.json", HOME / ".var/app/com.heroicgameslauncher.hgl/config/legendary/installed.json", *(r / "legendaryConfig/legendary/installed.json" for r in roots)):
            if f.exists():
                installed |= {k for k, v in read(f, dict).items() if not v.get("is_dlc")}
        for r in roots:
            for f in r.glob("*_store/installed.json"):                       # GOG (and others laid out the same way)
                installed |= {x.get("appName") for x in read(f, dict).get("installed") or [] if not x.get("is_dlc")}
            if (r / "nile_config/nile/installed.json").exists():
                installed |= {x.get("id") for x in read(r / "nile_config/nile/installed.json", list)}
            if (r / "sideload_apps/library.json").exists():
                installed |= {x.get("app_name") for x in read(r / "sideload_apps/library.json", dict).get("games") or []}
        titles: dict[str, set] = {}
        for g in [*import_heroic(), *db.all("source='heroic' AND installed=1")]:      # (Heroic's own title, and yours)
            if g.get("installed"):
                titles.setdefault(g["id"].split(":", 2)[2], set()).add(g["title"])
        installed = {str(a) for a in installed if a and "redist" not in str(a).lower()} | set(titles)
        sure = set()                       # games whose prefix is known
        for r in roots:
            if (r / "config.json").exists():
                p = (read(r / "config.json", dict).get("defaultSettings") or {}).get("winePrefix")
                paths |= {place(p)} if p else set()
            for app in installed:
                f = r / "GamesConfig" / f"{app}.json"
                p = (read(f, dict).get(app) or {}).get("winePrefix") if f.exists() else None
                if p:
                    paths.add(place(p))
                    sure.add(app)
    except (OSError, ValueError, AttributeError, TypeError, IndexError) as e:
        log("leftovers: couldn't read Heroic's settings, so its prefixes aren't listed:", repr(e))
        return None
    if not roots or not lists or any(a not in sure and a not in titles for a in installed):
        return None
    every = {t for ts in titles.values() for t in ts}
    names = {n.casefold() for t in every for n in (HEROIC_DROPS.sub("", t), HEROIC_DROPS.sub("", t).strip())}
    return {"paths": paths, "names": names, "norms": {norm(x) for t in every for x in (t, HEROIC_DROPS.sub("", t))}}


def old_unpacked(db: "DB", days: int = 30) -> list[dict]:
    """Unpacked copies of zipped games you haven't played for a while (or whose archive is gone)."""
    import gs_archive  # noqa: PLC0415
    recent = set()
    for g in db.all("source IN ('rom', 'manual')"):
        if (g.get("last_played") or 0) > time.time() - days * 86400:
            L = json.loads(g.get("launch") or "{}")
            recent |= {L.get("file"), *(L.get("discs") or [])}
    return [{"kind": "Unpacked copy of a zipped game", "title": c["title"], "path": c["path"], "warn": False, "store": "made again when you play it"}
            for c in gs_archive.copies() if c["from"] not in recent]


GE_NAME = re.compile(r"^GE-Proton(\d+)-(\d+)(?:-[A-Za-z0-9_]+)?$")
GE_MENTION = re.compile(r"GE-Proton\d+-\d+(?:-(?:x86_64|aarch64))?")
KEEP_NEWEST = 2


def ge_in_use(db: "DB") -> set[str]:
    """GE-Proton versions something still uses: a game's or Gameshelf's chosen Proton, or a game's setting in
    Steam (config.vdf), Heroic or Lutris."""
    used = set()
    texts = [json.dumps(load_config().get("proton") or "")]
    texts += [g.get("extra") or "" for g in db.all()]
    places = [HOME / ".local/share/Steam/config/config.vdf",
              *(HOME / ".var/app/com.heroicgameslauncher.hgl/config/heroic/GamesConfig").glob("*.json"),
              *(HOME / ".config/heroic/GamesConfig").glob("*.json"),
              *(HOME / ".local/share/lutris/games").glob("*.yml"), *(HOME / ".config/lutris/games").glob("*.yml")]
    for f in places:
        try:
            texts.append(f.read_text(errors="replace"))
        except OSError:
            pass
    for t in texts:
        used |= set(GE_MENTION.findall(t))
    return used


def old_ge_protons(db: "DB", compat: Path | None = None) -> list[dict]:
    """GE-Proton versions in Steam's compatibility tools folder that nothing uses any more (each ~1-1.5 GB).
    The newest two are always kept (umu uses the newest for "GE-Proton (latest)")."""
    compat = compat or HOME / ".local/share/Steam/compatibilitytools.d"
    found = []
    for d in compat.glob("GE-Proton*") if compat.is_dir() else []:
        m = GE_NAME.match(d.name)
        if m and d.is_dir() and (d / "proton").exists():
            found.append(((int(m.group(1)), int(m.group(2))), d))
    keep = set(sorted({v for v, _ in found}, reverse=True)[:KEEP_NEWEST])                 # the newest two versions
    keep |= {(int(m.group(1)), int(m.group(2))) for u in ge_in_use(db) if (m := GE_NAME.match(u))}   # anything in use
    out = []
    for v, d in sorted(found, key=lambda x: x[0], reverse=True):
        if v in keep:
            continue
        out.append({"kind": "Old GE-Proton", "title": d.name, "path": str(d), "warn": False, "store": "Proton"})
    return out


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


# =========================================================================== #
# Duplicates, things that aren't games, drop-in folder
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


def _duplicate_files(g: dict) -> list[Path]:
    """What goes to the Trash with a duplicate. For a game you added yourself that's its folder, but an AppImage is a
    game by itself, and a folder right in your home folder (~/Applications) or a whole drive is never one game's."""
    own = Path(os.path.expanduser(g.get("path") or ""))
    if g["source"] != "manual" or own.is_dir():
        return game_paths(g)
    if own.suffix.lower() == ".appimage":
        return [own] if own.is_file() else []
    return [own if p == own.parent and (os.path.realpath(p.parent) == os.path.realpath(HOME) or os.path.ismount(p)) else p
            for p in game_paths(g)]


def not_just_this_game(p: Path, g: dict, others: list[dict]) -> bool:
    from gs_uninstall import _problem  # noqa: PLC0415 (it builds on this file)
    return bool(_problem(p, g, others))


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
            paths = _duplicate_files(g)
            others = [o for o in db.all("installed=1") if o["id"] != gid]
            if not paths or any(str(p).lower().rstrip("/") + "/" in shared or not_just_this_game(p, g, others) for p in paths):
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


ADDON_RE = re.compile(r"(?i)\b(?:expansion(?: pass| pack)?|dlc|season pass|soundtrack|ost|part (?:one|two|three|four|[1-4])|"
                      r"(?:weapons?|skins?|costume|character|bonus|content|map|cosmetic|starter|upgrade|expansion) pack|"
                      r"upgrade|add-?on|deluxe upgrade|digital deluxe content)\b")


def is_addon(title: str, base_titles: set[str]) -> bool:
    """'DOOM Eternal: The Ancient Gods - Part One' when you own 'DOOM Eternal': an add-on Steam lists as its own app.
    Needs both: it starts with another game's name, and the rest says it's an add-on (so sequels like
    'Half-Life 2: Episode One' stay)."""
    t = title.strip()
    for base in base_titles:
        if len(base) >= 3 and t != base and t.lower().startswith(base.lower()):
            rest = t[len(base):]
            if re.match(r"^\s*(?::|-|–|—)\s*", rest) and ADDON_RE.search(rest):
                return True
    return False


def is_non_game(g: dict, base_titles: set[str] | None = None) -> bool:
    if NON_GAME_RE.search(g["title"].strip()):
        return True
    if base_titles and g["source"] == "steam" and is_addon(g["title"], base_titles):
        return True
    if g["source"] == "steam" and g.get("steam_appid"):
        t = (steam_store_cache().get(str(g["steam_appid"])) or {}).get("type")
        return t in (3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15)     # not games, demos (1), mods (2) or betas (13)
    return False


NONGAME_RULES = 2      # bump when the rules change, so every game is checked again (2: Steam add-ons)


def hide_non_games(db: "DB") -> int:
    if load_config().get("auto_hide_nongames") is False:
        return 0
    n = 0
    allg = db.all()
    bases = {g["title"].strip() for g in allg if g["source"] == "steam"}
    for g in allg:
        if g.get("hidden"):
            continue
        try:
            ex = json.loads(g.get("extra") or "{}")
        except ValueError:
            ex = {}
        if int(ex.get("nongame_checked") or 0) >= NONGAME_RULES or ex.get("auto_hidden") is False:
            continue     # already checked, or you un-hid it yourself (your choice wins)
        hide = is_non_game(g, bases)
        set_extra(db, g["id"], nongame_checked=NONGAME_RULES, **({"auto_hidden": True} if hide else {}))
        if hide:
            db.update(g["id"], hidden=1)
            n += 1
    if n:
        log(f"hid {n} launchers, tools and add-ons that aren't games")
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


def cue_tracks(cue: Path) -> list[Path]:
    """The .bin files a .cue lists (only ones that sit next to it)."""
    names = re.findall(r'FILE\s+"([^"]+)"', cue.read_text(errors="ignore"), re.I)
    return [cue.parent / n for n in dict.fromkeys(names) if n == Path(n).name and n != cue.name]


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
        here = sorted(root.iterdir())
        tracks = {t for c in here if c.suffix.lower() == ".cue" and c.is_file() for t in cue_tracks(c)}
        for p in here:
            if p.name.startswith(".") or not p.is_file() or p in tracks:      # (a track moves together with its .cue)
                continue
            if p.suffix.lower() == ".cue" and any(t.is_file() and time.time() - t.stat().st_mtime < 15 for t in cue_tracks(p)):
                continue                       # its tracks are still being copied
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
                report("drop folder:", p.name, e)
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
                    src = Path(os.path.commonpath([f.parent for f in main]))     # every disc, also when each has its own folder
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
            tracks = cue_tracks(p)
            if not all(t.is_file() for t in tracks):
                raise RuntimeError("its .bin files aren't next to it")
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
            level = "info" if e.get("info_only") else ("warn" if all("BIOS" in p or "ignore" in p for p in e["problems"]) else "error")
            first = e["problems"][0]
            issues.append({"kind": "emulator", "level": level,
                           "title": f"{e['name']}: " + (first if e.get("info_only") else first.split(". ")[0]),
                           "detail": " · ".join(e["problems"][1:]),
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
