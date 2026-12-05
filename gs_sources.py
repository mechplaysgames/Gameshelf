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
            self.merge(found)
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
