"""Gameshelf: More stores: itch.io, Bottles, and EA, Ubisoft and Battle.net games installed inside a Wine prefix."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from gs_util import (HOME, load_config, log, pretty_folder)
from gs_steam import (steam_roots)
from gs_sources import (find_launch_candidates, G)


# ---- itch.io --------------------------------------------------------------- #
def itch_dbs() -> list[Path]:
    return [p for p in (HOME / ".config/itch/db/butler.db", HOME / ".var/app/io.itch.itch/config/itch/db/butler.db") if p.exists()]


def _when(v) -> int:
    """An itch time ('2026-01-31T10:00:00Z', with or without fractions) as seconds."""
    m = re.match(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)", str(v or ""))
    if not m or m.group(1) < "1980":
        return 0
    return int(datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}+00:00").timestamp())


def import_itch() -> list[dict]:
    """Games installed with the itch app, from its own library file. They start directly, without the app."""
    games, seen = [], set()
    for p in itch_dbs():
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
        try:
            c.row_factory = sqlite3.Row
            caves = [dict(r) for r in c.execute("SELECT * FROM caves")]
            info = {r["id"]: dict(r) for r in c.execute("SELECT * FROM games")}
            places = {r["id"]: dict(r) for r in c.execute("SELECT * FROM install_locations")}
        finally:
            c.close()
        for cave in caves:
            g = info.get(cave.get("game_id")) or {}
            if not g.get("title") or (g.get("classification") or "game") != "game" or cave["id"] in seen:
                continue
            base = (places.get(cave.get("install_location_id")) or {}).get("path")
            folder = cave.get("custom_install_folder") or (os.path.join(base, cave.get("install_folder_name") or "") if base else "")
            if not folder or not Path(folder).is_dir():
                continue
            cands = find_launch_candidates(Path(folder))
            if not cands:              # browser games and downloads that aren't programs
                continue
            seen.add(cave["id"])
            games.append(G("itch", cave["id"], g["title"], store="itch.io", launch={"type": "file", "file": cands[0]["path"]}, path=folder,
                           cover=g.get("still_cover_url") or g.get("cover_url") or None, description=g.get("short_text") or None,
                           playtime=int(cave.get("seconds_run") or 0) // 60, last_played=_when(cave.get("last_touched_at")),
                           extra=json.dumps({"candidates": [x["path"] for x in cands[:12]]})))
    return games


# ---- Bottles --------------------------------------------------------------- #
def bottles_roots() -> list[tuple[Path, bool]]:
    """(folder holding the bottles, is it the Flatpak)."""
    out = []
    for data, fp in ((HOME / ".var/app/com.usebottles.bottles/data/bottles", True), (HOME / ".local/share/bottles", False)):
        if (data / "bottles").is_dir():
            out.append((data / "bottles", fp))
        try:                      # you can keep bottles somewhere else (Bottles → Preferences)
            m = re.search(r"^custom_bottles_path:\s*['\"]?(.+?)['\"]?\s*$", (data / "data.yml").read_text(errors="replace"), re.M)
            if m and Path(m.group(1)).is_dir():
                out.append((Path(m.group(1)), fp))
        except OSError:
            pass
    return out


def _yml_value(v: str):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except ValueError:
            return v[1:-1]
    return {"true": True, "false": False, "null": None, "~": None, "": None}.get(v.lower(), v)


def bottle_config(text: str) -> tuple[str, list[dict]]:
    """(name, programs you added) from a bottle.yml: just enough YAML for the way Bottles writes it."""
    name = ""
    progs: list[dict] = []
    inside, entry, field, last = False, None, None, None
    raw: dict[str, str] = {}

    def done():
        if raw:
            progs.append({k: _yml_value(v) for k, v in raw.items()})
            raw.clear()
    for ln in text.splitlines():
        if not ln.strip():
            continue
        ind = len(ln) - len(ln.lstrip(" "))
        if ind == 0:
            done()
            k, _, v = ln.partition(":")
            inside, entry, field = k == "External_Programs", None, None
            if k == "Name":
                name = str(_yml_value(v) or "")
            continue
        if not inside:
            continue
        if entry is None:
            entry = ind
        if ind <= entry:
            done()
            field = None
            continue
        if field is None:
            field = ind
        if ind == field:
            last, _, v = ln.strip().partition(":")
            raw[last] = v.strip()
        elif last:                 # a long value carried on to the next line
            raw[last] += " " + ln.strip()
    done()
    return name, progs


def bottles_cmd(flatpak: bool, *args: str) -> list[str]:
    return (["flatpak", "run", "--command=bottles-cli", "com.usebottles.bottles"] if flatpak else ["bottles-cli"]) + ["run", *args]


def unix_path(prefix: Path, p: str) -> str:
    """C:\\Games\\x.exe inside a prefix as a normal path."""
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p or "")
    if not m:
        return p or ""
    rest = m.group(2).replace("\\", "/")
    return "/" + rest if m.group(1).lower() == "z" else str(prefix / f"drive_{m.group(1).lower()}" / rest)


def bottles() -> list[dict]:
    out = []
    for root, fp in bottles_roots():
        for f in sorted(root.glob("*/bottle.yml")):
            try:
                name, progs = bottle_config(f.read_text(errors="replace"))
            except OSError:
                continue
            out.append({"name": name or f.parent.name, "path": f.parent, "flatpak": fp, "programs": progs})
    return out


def import_bottles() -> list[dict]:
    games, seen = [], set()
    for b in bottles():
        for p in b["programs"]:
            exe = unix_path(b["path"], str(p.get("path") or ""))
            title = str(p.get("name") or "")
            if p.get("removed") or not title or not exe or exe in seen or not Path(exe).is_file():
                continue
            seen.add(exe)
            if re.fullmatch(r"[A-Za-z0-9_.-]+", title) and title.lower() == Path(exe).stem.lower() and Path(exe).parent.name.lower() not in (
                    "bin", "binaries", "x64", "win64", "win32", "game"):
                title = pretty_folder(Path(exe).parent.name)       # 'game_x64' in the folder 'Some Game'
            games.append(G("bottles", exe, title, store="Bottles", path=exe,
                           launch={"type": "cmd", "cmd": bottles_cmd(b["flatpak"], "-b", b["name"], "-p", str(p["name"]))}))
    return games


# ---- EA, Ubisoft and Battle.net inside a Wine prefix ------------------------ #
def wine_prefixes() -> list[tuple[Path, dict | None]]:
    """(prefix, the bottle it belongs to or None): Gameshelf's own, Heroic's, Steam's and Bottles'."""
    cands: list[tuple[Path, dict | None]] = [(b["path"], b) for b in bottles()]
    cands.append((Path(os.path.expanduser(load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))), None))
    for d in (HOME / "Games/umu", HOME / "Games/Heroic/Prefixes/default", HOME / "Games/Heroic/Prefixes"):
        if d.is_dir():
            cands += [(x, None) for x in sorted(d.iterdir()) if x.is_dir()]
    for r in steam_roots():
        cands += [(x, None) for x in sorted((r / "steamapps/compatdata").glob("*/pfx"))]
    out, seen = [], set()
    for p, b in cands:
        p = p if (p / "drive_c").is_dir() else p / "pfx"
        real = os.path.realpath(p)
        if (p / "drive_c").is_dir() and real not in seen:
            seen.add(real)
            out.append((p, b))
    return out


def _ea_title(d: Path) -> str | None:
    try:
        t = (d / "__Installer/installerdata.xml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r'<gameTitle[^>]*locale="en_US"[^>]*>([^<]+)<', t) or re.search(r"<gameTitle[^>]*>([^<]+)<", t)
    return re.sub(r"[™®©]", "", m.group(1).replace("&amp;", "&")).strip() if m else None


def store_folders(prefix: Path) -> list[tuple[str, Path, str]]:
    """(store, game folder, title) for each game its launcher installed in this prefix."""
    out = []
    for pf in ("Program Files", "Program Files (x86)"):
        base = prefix / "drive_c" / pf
        for sub in ("EA Games", "Origin Games"):
            for d in sorted((base / sub).glob("*")) if (base / sub).is_dir() else []:
                if d.is_dir():
                    out.append(("EA", d, _ea_title(d) or pretty_folder(d.name)))
        ubi = base / "Ubisoft/Ubisoft Game Launcher/games"
        for d in sorted(ubi.glob("*")) if ubi.is_dir() else []:
            if d.is_dir():
                out.append(("Ubisoft", d, pretty_folder(d.name)))
        for d in sorted(base.glob("*")) if base.is_dir() else []:
            if d.is_dir() and d.name.lower() not in ("battle.net", "blizzard app") and (d / ".build.info").exists():
                out.append(("Battle.net", d, pretty_folder(d.name)))
    return out


def import_wine_stores() -> list[dict]:
    games = []
    for prefix, bottle in wine_prefixes():
        try:
            found = store_folders(prefix)
        except OSError as e:
            log("couldn't look for games in", str(prefix), repr(e))
            continue
        for store, d, title in found:
            cands = [c for c in find_launch_candidates(d) if c["kind"] == "exe" and "/__Installer/" not in c["path"]]
            if not cands:
                continue
            exe = cands[0]["path"]
            launch = ({"type": "cmd", "cmd": bottles_cmd(bottle["flatpak"], "-b", bottle["name"], "-e", exe)} if bottle
                      else {"type": "file", "file": exe})      # the game starts its store's app by itself, in the same prefix
            extra = {"candidates": [c["path"] for c in cands[:12]]}
            if not bottle:
                extra["found_prefix"] = str(prefix)
            games.append(G("wine", str(d), title, store=store, path=str(d), launch=launch, extra=json.dumps(extra)))
    return games


def detected() -> dict:
    return {"itch": [str(p) for p in itch_dbs()], "bottles": [str(p) for p, _ in bottles_roots()],
            "wine": sorted({s for p, _ in wine_prefixes() for s, _d, _t in store_folders(p)}),
            "bottles_cli": bool(shutil.which("bottles-cli"))}
