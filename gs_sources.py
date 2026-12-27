"""Gameshelf: Importers (Steam, Heroic, Lutris, your folders, ROMs) and library sync."""

from __future__ import annotations

import html as htmlmod
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (
    BIOS_RE,
    camel_split,
    clean_rom_title,
    EXE_SKIP,
    HOME,
    load_config,
    log,
    norm,
    parse_vdf_text,
    PLATFORMS,
    pretty_folder,
    report,
    similar,
    update_config,
)
from gs_steam import (
    fill_steam_store_cache,
    owned_steam_appids,
    steam_art,
    steam_playtimes,
    steam_roots,
    steam_schema_name,
    steam_store_cache,
    sync_steam,
)

import gs_archive
from gs_db import removed_info, set_extra, set_removed

if TYPE_CHECKING:
    from gs_db import DB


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
        owned = owned_steam_appids() - seen
        unknown = [a for a in owned if a not in store]
        if len(unknown) > 20:      # the info file is new or was deleted: look the games up now, not just at start-up
            fill_steam_store_cache(unknown)
            store = steam_store_cache()
        for appid in sorted(owned):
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

        nile = [x for x in (_jload(root / "nile_config/nile/installed.json", []) or []) if isinstance(x, dict)]
        gog = [x for x in (_jload(root / "gog_store/installed.json", {}) or {}).get("installed", []) if isinstance(x, dict)]
        places = {x.get("appName"): x.get("install_path") for x in gog} | {x.get("id"): x.get("path") for x in nile}
        for f in (HOME / ".config/legendary/installed.json", root / "legendaryConfig/legendary/installed.json"):
            places |= {k: v.get("install_path") for k, v in (_jload(f, {}) or {}).items() if isinstance(v, dict)}
        installed = {
            "legendary": set((_jload(root / "legendaryConfig/legendary/installed.json", {}) or {}).keys())
            | set((_jload(HOME / ".config/legendary/installed.json", {}) or {}).keys()),
            "gog": {x.get("appName") for x in gog},
            "nile": {x.get("id") for x in nile},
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
                               platform="PC", path=(it.get("install") or {}).get("install_path") or (places.get(app) if is_inst else None)))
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


def rom_files(root: Path, max_depth: int = 3):
    """Every file up to max_depth folders down, following folder shortcuts (a game folder that's a symlink to
    another drive) but never visiting the same real folder twice."""
    seen = set()
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            real = os.path.realpath(d)
            if real in seen:
                continue
            seen.add(real)
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            p = Path(e.path)
            try:
                if e.is_dir():          # follows symlinks
                    if depth + 1 < max_depth and not e.name.startswith("."):
                        stack.append((p, depth + 1))
                else:
                    yield p
            except OSError:
                continue


def ps3_folders(root: Path, max_depth: int = 3) -> list[Path]:
    """PS3 games kept as folders: a disc copy (PS3_GAME/USRDIR/EBOOT.BIN) or an installed game (USRDIR/EBOOT.BIN)."""
    out, seen, stack = [], set(), [(root, 0)]
    while stack:
        d, depth = stack.pop()
        real = os.path.realpath(d)
        if real in seen:
            continue
        seen.add(real)
        if depth and ((d / "PS3_GAME/USRDIR/EBOOT.BIN").is_file() or ((d / "USRDIR/EBOOT.BIN").is_file() and (d / "PARAM.SFO").is_file())):
            out.append(d)
            continue
        if depth < max_depth:
            try:
                stack += [(Path(e.path), depth + 1) for e in os.scandir(d) if not e.name.startswith(".") and e.is_dir()]
            except OSError:
                pass
    return sorted(out)


def ps3_folder_game(d: Path, root: Path, pname: str) -> dict:
    from gs_emu import ps3_info  # noqa: PLC0415 (it builds on other files)
    try:
        info = ps3_info(d)
    except Exception as e:  # noqa: BLE001 - a damaged PARAM.SFO: the folder's name will do
        log("PS3 folder:", d.name, repr(e))
        info = {}
    title = clean_rom_title(re.sub(r"[\[(]?\b[A-Z]{4}-?\d{5}\b[\])]?", " ", re.sub(r"\.ps3(dir)?$", "", d.name, flags=re.I)).strip(" -_"))
    if len(norm(title)) < 2:                 # the folder is only named after its disc ID (BLUS30443)
        title = " ".join(re.sub(r"[\u2122\u00ae\u00a9]", "", info.get("title") or "").split()) or d.name
    extra = {"rom_name": title, "pid": "ps3", "discs": None}
    if info.get("serial"):
        extra["disc"] = {"serial": info["serial"], "ver": info.get("ver")}
    return G("rom", f"ps3:{d}", title, store="Emulated", platform=pname,
             launch={"type": "rom", "platform": "ps3", "file": str(d)}, path=str(d), extra=json.dumps(extra))


def cue_tracks(cue: Path) -> list[Path]:
    try:
        return [cue.parent / m for m in re.findall(r'^\s*FILE\s+"([^"]+)"', cue.read_text(errors="replace"), re.I | re.M)]
    except OSError:
        return []


# what follows a game's title in the name of its update, DLC, patched copy, bonus disc... and of nothing else
SAME_GAME = re.compile(r"(?:upd|updates?|dlcs?|patch|patched|hotfix|fixed|undub|undubbed|uncensored|demo|beta|proto|prototype|trial version|"
                       r"add ?ons?|expansions?|season pass|bonus (?:dis[ck]|dvd|cd|content)|v[01]|v\d+ \d+|v\d{3,}|ver(?:sion)? ?\d+|rev(?:ision)?(?: ?\d+| [a-z])|"
                       r"(?:\w+ )?(?:translation|translated)|(?:english|eng|fan) patch(?:ed)?)\b")
# "Okami USA" next to "Okami": the same game when nothing but these words is added
REGIONS = re.compile(r"(?:(?:usa|uk|europe|eur|japan|jpn|pal|ntsc|english|japanese|german|french|spanish|italian)(?: |$))+")


def _title_words(t: str) -> str:
    """A title for comparing files in one folder. norm() isn't used: it calls "Tomb Raider" and "Tomb Raider Anniversary" one title."""
    t = re.sub(r"[^\w]+|_", " ", t.lower().replace("'", "").replace("’", "").replace("&", " and "))
    return " ".join(re.sub(r"\b(the|a|an)\b", " ", t).split())


def split_games(files: list[Path], pid: str) -> list[list[Path]]:
    """The games in one sub-folder of a ROM folder: usually one (its discs, regions, updates and DLC), but a folder like
    "RPG" or "USA" holds several. A longer title is another game ("Golden Sun", "Golden Sun - The Lost Age") unless what
    it adds says it isn't ("Zelda", "Zelda DLC")."""
    if len(files) < 2 or any(f.suffix.lower() in (".pkg", ".cia") for f in files):     # packages: a game with its updates
        return [files]
    groups: dict = {}
    if pid in ("switch", "switch2"):          # updates and DLC share the game's title ID, apart from its last digits
        for f in files:
            m = re.search(r"\[([0-9a-f]{16})\]", f.stem, re.I)
            if not m:
                return [files]
            groups.setdefault(int(m.group(1), 16) >> 13, []).append(f)
        return list(groups.values())
    named = []
    for f in files:
        n = _title_words(re.sub(r"\b(?:dis[ck]|cd)[\s_]*(?:\d+|one|two|three|four|[a-d]\b).*", "", clean_rom_title(re.sub(
            r"[(\[]\s*(?:dis[ck]|cd)\b[^)\]]*[)\]]", "", f.stem)), flags=re.I))
        if not n:                              # "Disc 1.cue": only the folder says which game it is
            return [files]
        named.append((n, f))
    for n, f in sorted(named, key=lambda x: len(x[0])):
        same = next((k for k in groups if n == k or n.startswith(k + " ")
                     and (SAME_GAME.match(n[len(k) + 1:]) or REGIONS.fullmatch(n[len(k) + 1:]))), n)
        groups.setdefault(same, []).append(f)
    return list(groups.values())


def import_roms(folder_cfgs) -> list[dict]:
    games = []
    listings = gs_archive.Listings()
    for fc in folder_cfgs:
        if fc.get("type") != "roms":
            continue
        root = Path(os.path.expanduser(fc["path"]))
        pid = fc.get("platform")
        if not root.is_dir() or pid not in PLATFORMS:
            continue
        pname, _, exts, _ = PLATFORMS[pid]
        groups: dict[str, list[Path]] = {}
        ps3 = ps3_folders(root) if pid == "ps3" else []
        for d in ps3:
            games.append(ps3_folder_game(d, root, pname))
        disc_re = re.compile(r"\s*[\(\[]\s*(?:dis[ck]|cd)\s*\d+(?:\s*of\s*\d+)?\s*[\)\]]", re.I)
        for p in rom_files(root):
            rel = p.relative_to(root)
            if len(rel.parts) > 3 or any(part.startswith(".") for part in rel.parts) or not p.is_file():
                continue
            if BIOS_RE.match(p.name) or any(d in p.parents for d in ps3):     # (packages inside a PS3 game's folder)
                continue
            if p.suffix.lower() not in exts and not (gs_archive.is_archive(p) and gs_archive.is_game(p, pid, listings)):
                continue
            key = rel.parts[0] if len(rel.parts) > 1 else disc_re.sub("", p.stem) + "\0disc"  # 'Game (Disc 1).cue' + 'Game (Disc 2).cue' -> one game
            groups.setdefault(key, []).append(p)
        # tracks a .cue plays ("Game (Track 2).bin") belong to that disc: they're not games of their own
        tracks = {t for fs in groups.values() for f in fs if f.suffix.lower() == ".cue" for t in cue_tracks(f)}
        for key, files in sorted(groups.items()):
            files = [f for f in files if f not in tracks]
            cues = {f.with_suffix("").name.lower() for f in files if f.suffix.lower() in (".cue", ".m3u", ".gdi")}
            files = [f for f in files if not (f.suffix.lower() == ".bin" and (cues or len(files) > 1) and pid != "genesis")]     # (there a .bin is a game)
            if not files:
                continue
            rank = {e: i for i, e in enumerate(exts)}
            by_rank = lambda f: (rank.get(f.suffix.lower(), 99), -f.stat().st_size)  # noqa: E731

            def pick(files):
                """(the discs of a multi-disc game, the file that starts it)"""
                # one preferred file per disc (e.g. the .cue rather than its .bin)
                per_disc: dict[int, Path] = {}
                for f in sorted(files, key=by_rank):
                    m = re.search(r"(?:dis[ck]|cd)\s*(\d+)", f.stem, re.I)
                    per_disc.setdefault(int(m.group(1)) if m else 0, f)
                discs = [per_disc[k] for k in sorted(per_disc)] if len(per_disc) > 1 and 0 not in per_disc else []
                return discs, discs[0] if discs else min(files, key=by_rank)
            in_folder = not key.endswith("\0disc")
            key = key.replace("\0disc", "")
            parts = split_games(files, pid) if in_folder else [files]
            first = pick(files)[1]
            for part in parts:
                discs, best = pick(part)
                # a folder that used to be one entry: the game it started keeps that entry (play time, favorite, art...)
                ident = first if first in part else best
                if discs:
                    name_src = disc_re.sub("", best.stem)
                elif best.parent == root or len(part) == 1 or len(parts) > 1:
                    name_src = best.stem
                else:
                    name_src = Path(key).name
                if re.search(r"\[[0-9a-f]{16}\]", name_src, re.I):  # switch-style "[titleid][v123]"
                    name_src = re.sub(r"\[[^\]]*\]", "", name_src)
                launch = {"type": "rom", "platform": pid, "file": str(best)}
                if discs:
                    launch["discs"] = [str(d) for d in discs]
                games.append(G("rom", f"{pid}:{ident}", clean_rom_title(name_src), store="Emulated", platform=pname,
                               launch=launch, path=str(best),
                               extra=json.dumps({"rom_name": disc_re.sub("", best.stem) if discs else best.stem, "pid": pid,
                                                 "discs": len(discs) or None})))
                games[-1]["_files"] = [f"rom:{pid}:{f}" for f in part]        # (for merge: an entry stays with its files)
    listings.save()
    return games


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", htmlmod.unescape(s)).strip()


# =========================================================================== #
# Library sync
# =========================================================================== #
SHRINK_GRACE = 30 * 60      # a folder that suddenly lost most of its games is left alone this long


def folder_roots(folder_cfgs) -> list[Path]:
    """Your game and ROM folders, longest first (so a folder inside another one wins)."""
    roots = {Path(os.path.expanduser(fc["path"])) for fc in folder_cfgs or [] if fc.get("path")}
    return sorted(roots, key=lambda p: len(str(p)), reverse=True)


def root_of(path: str | Path, roots: list[Path]) -> Path | None:
    p = str(path)
    for r in roots:
        if p == str(r) or p.startswith(str(r).rstrip("/") + "/"):
            return r
    return None


def folder_state(db: "DB", folder_cfgs) -> list[dict]:
    """Each of your game folders: is it there right now, and how many installed games are listed from it."""
    roots, count = folder_roots(folder_cfgs), {}
    for g in db.all("installed=1 AND source IN ('rom', 'folder')"):
        r = root_of(g.get("path") or "", roots)
        plat = json.loads(g.get("launch") or "{}").get("platform") if g["source"] == "rom" else None
        count[str(r), plat] = count.get((str(r), plat), 0) + 1
    there: dict[str, bool] = {}
    # (a network drive that's gone can keep a check waiting for minutes: the page doesn't wait along)
    checks = [threading.Thread(target=lambda r=r: there.update({str(r): r.is_dir()}), daemon=True) for r in roots]
    for t in checks:
        t.start()
    end = time.monotonic() + 2
    for t in checks:
        t.join(max(0, end - time.monotonic()))
    out = []
    for f in folder_cfgs or []:
        p = Path(os.path.expanduser(f.get("path") or ""))
        plat = f.get("platform") if f.get("type") == "roms" else None
        out.append({**f, "found": there.get(str(p), False), "games": count.get((str(p), plat), 0)})
    return out


def offline(path: str | Path, roots: list[Path]) -> bool:
    """A game's file can't be checked right now (as opposed to being deleted): its library folder isn't there,
    or it's a shortcut (symlink) to a drive that isn't mounted yet, e.g. right after login."""
    p = Path(path)
    root = root_of(p, roots)
    if root is not None and not root.is_dir():
        return True
    # walk up from the file to its library folder: a dangling shortcut anywhere on the way means "drive missing"
    q = p
    while True:
        if q.is_symlink() and not q.exists():
            return True
        if root is None or q == root or q.parent == q:
            return False
        q = q.parent


def wait_for_drives(db: DB, folder_cfgs, timeout: float = 120, step: float = 5) -> bool:
    """Right after login a second drive can take a while to mount. Wait (a little) until the folders your games
    were last seen in are there again, so the first scan doesn't find them missing. True if they all are."""
    roots = folder_roots(folder_cfgs)
    samples: dict[str, list[str]] = {}
    for g in db.all("source IN ('rom', 'folder') AND installed=1"):
        r = root_of(g.get("path") or "", roots)
        if r is not None and len(samples.setdefault(str(r), [])) < 5:
            samples[str(r)].append(g["path"])
    end = time.time() + timeout
    while True:
        waiting = [r for r, paths in samples.items() if not Path(r).is_dir() or all(offline(p, roots) for p in paths)]
        if not waiting:
            return True
        if time.time() >= end:
            log(f"scan: still waiting for {', '.join(waiting)} after {int(timeout)}s - scanning anyway")
            return False
        time.sleep(step)


class Library:
    def __init__(self, db: DB):
        self.db = db
        self.scan_lock = threading.Lock()
        self.status = {"scanning": False, "last_scan": 0, "counts": {}, "errors": []}
        self.shrunk_since: dict[str, float] = {}
        self.again = False

    def scan(self):
        if not self.scan_lock.acquire(blocking=False):
            self.again = True            # something changed while a scan is running: that scan looks once more
            return
        self.again = False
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
                    report(f"scan {name} failed:", e)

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
            import gs_stores  # noqa: PLC0415 (it builds on this file)
            if src.get("itch", True):
                run("itch", gs_stores.import_itch)
            if src.get("bottles", True):
                run("bottles", gs_stores.import_bottles)
            if src.get("wine", True):
                run("wine", gs_stores.import_wine_stores)
            self.merge(found, cfg.get("folders"))
            if not cfg.get("library_created"):
                update_config(library_created=int(time.time()) + 600)
            if (cfg.get("steam_sync") or {}).get("enabled"):
                try:
                    sync_steam(self.db, auto=True)
                except Exception as e:  # noqa: BLE001
                    report("steam sync skipped:", e)
            self.status.update(scanning=False, last_scan=int(time.time()), errors=errors,
                               counts={k: len(v) for k, v in found.items()})
            log("scan done:", self.status["counts"])
        finally:
            self.status["scanning"] = False
            self.scan_lock.release()
        if self.again:
            self.scan()

    def _shrunk_folders(self, source: str, existing: dict, games: list[dict], roots: list[Path], now: int) -> set[str]:
        """Folders where this scan suddenly found far fewer games than before (a drive still mounting, a network
        share that dropped): their missing games are left alone for a while instead of being removed."""
        if source not in ("rom", "folder"):
            return set()
        before: dict[str, int] = {}
        after: dict[str, int] = {}
        for g in existing.values():
            r = root_of(g.get("path") or "", roots)
            if r is not None and g.get("installed"):
                before[str(r)] = before.get(str(r), 0) + 1
        for g in games:
            r = root_of(g.get("path") or "", roots)
            if r is not None:
                after[str(r)] = after.get(str(r), 0) + 1
        held = set()
        for r, n in before.items():
            key = f"{source}:{r}"
            if n >= 5 and after.get(r, 0) < n / 2:
                since = self.shrunk_since.setdefault(key, now)
                if now - since < SHRINK_GRACE:
                    held.add(r)
                    log(f"scan: {r} has {after.get(r, 0)} of its {n} games right now - leaving the rest alone for now")
            else:
                self.shrunk_since.pop(key, None)
        return held

    def merge(self, found: dict[str, list[dict]], folder_cfgs=None):
        now = int(time.time())
        roots = folder_roots(load_config().get("folders") if folder_cfgs is None else folder_cfgs)
        for source, games in found.items():
            existing = {g["id"]: g for g in self.db.all("source=?", (source,))}
            seen = set()
            ids = {g["id"] for g in games}
            part_of = {}
            for g in games:
                mine = g.pop("_files", None) or []
                if g["id"] not in existing:         # it had an entry through another of its files: keep that one (play time, art...)
                    g["id"] = next((i for i in mine if i in existing and i not in ids and i not in seen), g["id"])
                part_of.update(dict.fromkeys(mine, g["id"]))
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
                pt = g.get("playtime") or 0
                if pt and _oex.get("pt_offset"):         # you corrected this game's total: the store's number moves with it
                    pt = max(0, pt + _oex["pt_offset"])
                if pt > (old.get("playtime") or 0):
                    upd["playtime"] = pt
                if g.get("last_played", 0) > (old.get("last_played") or 0):
                    upd["last_played"] = g["last_played"]
                if "extra" in g:
                    ex = json.loads(old.get("extra") or "{}")
                    before = dict(ex)
                    new_ex = json.loads(g["extra"])
                    if (_oex.get("rom_id") or {}).get("name"):
                        new_ex.pop("rom_name", None)
                    ex.update(new_ex)
                    upd["extra"] = json.dumps(ex)
                    if ex == before:
                        del upd["extra"]
                was = removed_info(old, _oex)
                back = was and not was.get("installed") and not old.get("installed") and upd.get("installed")
                with self.db.lock:
                    if back:                   # it was gone when you removed it, and now you've installed it again
                        set_removed(self.db, g["id"], False)
                    if "extra" in upd:         # onto what's there now: a game may have ended, or you saved a note, since the scan read it
                        del upd["extra"]
                        set_extra(self.db, g["id"], **new_ex)
                    if "playtime" in upd and upd["playtime"] <= ((self.db.get(g["id"]) or {}).get("playtime") or 0):
                        del upd["playtime"]
                    self.db.update(g["id"], **upd)
            gone = [gid for gid in existing if gid not in seen]
            if not games and len(existing) > 3:
                log(f"scan: {source} returned nothing (was {len(existing)}) - keeping the library as it was")
                continue
            held = self._shrunk_folders(source, existing, games, roots, now)
            def ident(x):
                xe = json.loads(x.get("extra") or "{}")
                return (xe.get("pid") or source, norm(clean_rom_title(x["title"])))
            fresh = {ident(g): g["id"] for g in games}       # what this scan found
            for gid in gone:
                old = existing[gid]
                has_user_data = self.db.has_user_data(old)
                op = Path(old.get("path") or "")
                if source in ("rom", "folder") and old.get("path"):
                    root = root_of(op, roots)
                    if offline(op, roots) or (root is not None and str(root) in held):
                        continue      # its drive isn't there (yet): leave the game exactly as it is
                    # gone for good: the library folder is there but the file isn't (even if its own folder was renamed)
                    really_gone = not op.exists() and (op.parent.is_dir() if root is None else root.is_dir())
                    # or the file is still there but the game is now found through another one (a .bin next to
                    # its .cue, say): the old entry is the same game
                    if not really_gone and op.exists() and source == "rom" and (part_of.get(gid) or fresh.get(ident(old))) not in (None, gid):
                        really_gone = True
                else:
                    really_gone = False
                if really_gone:
                    succ = part_of.get(gid) or fresh.get(ident(old))      # (now one of another entry's files, or the same title)
                    succ = succ if succ != gid and self.db.get(succ or "") else None
                    was = removed_info(old)
                    if was and succ in existing and part_of.get(gid) != succ:
                        succ = None      # another copy you had all along: the removed one keeps its own play time
                    if succ:      # the file was renamed or moved: carry play time, favorite, status etc. over
                        new = self.db.get(succ)
                        upd = {k: old[k] for k in ("favorite", "status", "collections", "last_played", "hidden")
                               if old.get(k) not in (None, "", 0, "[]") and new.get(k) in (None, "", 0, "[]")}
                        if was and not was.get("installed"):
                            upd.pop("hidden", None)          # you removed it after deleting it, and here it is again
                        both = succ in existing and part_of.get(gid) == succ       # two entries you could see until now, one game from here on
                        if both:
                            upd.pop("hidden", None)          # hiding one of them didn't hide the other
                        mine = [k for k in json.loads(old.get("locked") or "[]") if k in ("title", "cover", "hero", "logo", "description",
                                                                                          "developer", "publisher", "release", "genres")]
                        if mine and new.get("locked") in (None, "", "[]"):       # covers and details you set yourself
                            upd.update({k: old.get(k) for k in mine}, locked=json.dumps(mine))
                        if (old.get("playtime") or 0) > (new.get("playtime") or 0):
                            upd["playtime"] = old["playtime"]
                        if both and old.get("playtime"):
                            upd["playtime"] = (new.get("playtime") or 0) + old["playtime"]
                        oex, nex = json.loads(old.get("extra") or "{}"), json.loads(new.get("extra") or "{}")
                        for k in ("rating", "notes", "fixes", "perf", "features_manual", "kids_ok", "kids_hidden", "args", "prefix",
                                  "proton", "plan_hours", "ps2_widescreen", "dup_ok", "share_hide", "link_group", "version_split", "record", "recordings", "controller_mode", "pt_offset"):
                            if oex.get(k) and not nex.get(k):
                                nex[k] = oex[k]
                        if was and upd.get("hidden"):
                            nex["removed"] = was
                        if both and oex.get("notes") and oex["notes"] not in nex["notes"]:
                            nex["notes"] += "\n\n" + oex["notes"]
                        upd["extra"] = json.dumps(nex)
                        with self.db.lock:
                            self.db.c.execute("UPDATE play_log SET game_id=? WHERE game_id=? AND NOT EXISTS "
                                              "(SELECT 1 FROM play_log p2 WHERE p2.game_id=? AND p2.day=play_log.day)", (succ, gid, succ))
                            self.db.c.execute("UPDATE OR IGNORE play_log_profile SET game_id=? WHERE game_id=?", (succ, gid))
                            if both:
                                for o in self.db.c.execute("SELECT * FROM profile_data WHERE game_id=?", (gid,)).fetchall():
                                    self.db.c.execute(
                                        "UPDATE profile_data SET playtime=playtime+?, last_played=max(COALESCE(last_played, 0), ?), "
                                        "favorite=max(COALESCE(favorite, 0), ?), status=CASE WHEN COALESCE(status, '')='' THEN ? ELSE status END, "
                                        "rating=CASE WHEN COALESCE(rating, 0)=0 THEN ? ELSE rating END, "
                                        "notes=trim(COALESCE(notes, '')||char(10)||?, char(10)) WHERE game_id=? AND profile=?",
                                        (o["playtime"] or 0, o["last_played"] or 0, o["favorite"] or 0, o["status"] or "", o["rating"] or 0,
                                         o["notes"] or "", succ, o["profile"]))
                            self.db.c.execute("UPDATE OR IGNORE profile_data SET game_id=? WHERE game_id=?", (succ, gid))
                            if both:
                                self.db.c.execute("DELETE FROM profile_data WHERE game_id=?", (gid,))
                            self.db.c.commit()
                        self.db.update(succ, count_play=False, **upd)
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
