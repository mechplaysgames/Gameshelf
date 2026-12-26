"""Gameshelf: uninstalling a game from its page. ROMs and games in your own folders go to the Trash; a store's games are
uninstalled by that store's app, which Gameshelf opens."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import gs_archive
from gs_cleanup import (_trash, game_paths, path_bytes)
from gs_saveplaces import SAVE_FILES
from gs_sources import heroic_roots
from gs_util import (HOME, load_config, log, PLATFORMS, report, update_config)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_sources import Library

HERE_TOO = ("rom", "folder")
STORES = {"steam": "Steam", "heroic": "Heroic", "lutris": "Lutris", "itch": "the itch app", "bottles": "Bottles"}


def _roots() -> list[dict]:
    return [f for f in load_config().get("folders") or [] if f.get("path")]


def _real(p) -> str:
    return os.path.realpath(os.path.expanduser(str(p)))


def _inside(p: str, d: str) -> bool:
    return p == d or p.startswith(d.rstrip("/") + "/")


def _launch(g: dict) -> dict:
    try:
        return json.loads(g.get("launch") or "{}")
    except ValueError:
        return {}


def _belongs(p: Path, sheet: str) -> bool:
    """Is a file that a .cue or .m3u lists in its own folder, or in a ROM folder? Anything else isn't thrown away with it."""
    at = os.path.normpath(p)
    homes = [os.path.dirname(os.path.expanduser(sheet)), *(os.path.expanduser(r["path"]) for r in _roots() if r.get("type") == "roms")]
    return any(_inside(at, os.path.normpath(d)) for d in homes)


GAME_FILES = {e for p in PLATFORMS.values() for e in p[2]} - {".md"} | {*gs_archive.ARCHIVES, ".exe", ".appimage"}     # (.md: readmes)


def _files(g: dict) -> list[Path]:
    """Every file of a ROM (all discs, all tracks), or the game's folder."""
    out: list[Path] = []
    for f in [g.get("path"), *(_launch(g).get("discs") or [])]:
        for p in game_paths({"path": f, "source": g["source"]}) if f else []:
            if p not in out and (p == Path(os.path.expanduser(f)) or _belongs(p, f)):
                out.append(p)
    return out


def _own_folder(g: dict, files: list[Path], others: list[dict]) -> Path | None:
    """The sub-folder of the ROM folder that holds only this game (a disc game with its tracks and notes), if it has one."""
    for r in _roots():
        root = Path(os.path.expanduser(r["path"]))
        try:
            top = root / files[0].relative_to(root).parts[0]
        except (ValueError, IndexError):
            continue
        if top == files[0] or not top.is_dir() or not all(top in f.parents for f in files):
            return None
        if any(_inside(str(o.get("path") or ""), str(top)) for o in others):
            return None
        if not top.is_symlink() and any(f.suffix.lower() in SAVE_FILES for f in top.rglob("*")):
            return None                      # saves next to the game stay
        if any(f.suffix.lower() in GAME_FILES and f not in files for f in top.rglob("*")):
            return None                      # something that looks like another game, even if it's not in the library
        return top
    return None


def _problem(p: Path, g: dict, others: list[dict]) -> str | None:
    """Why this must not be thrown away."""
    if p.is_symlink():
        return None                            # only the shortcut goes
    real = _real(p)
    if any(_inside(str(x), real) for x in (_real(HOME), _real(HOME / "Games"))):
        return "That's a whole folder of yours, not one game."
    for r in _roots():
        if _inside(_real(r["path"]), real) and not (r.get("type") == "game" and _real(r["path"]) == real):
            return "That folder is one of your game folders, so other games could be in it."
    if p.is_dir() and any(_inside(_real(o["path"]), real) for o in others if o.get("path")):
        return "Another game in your library is in the same folder."
    return None


def plan(db: "DB", g: dict) -> dict:
    """What uninstalling this game would do, for the question that's asked first."""
    src = g["source"]
    if src in STORES:
        return {"how": "store", "store": STORES[src]}
    if src not in HERE_TOO:
        return {"how": "no", "why": "Gameshelf can't uninstall this one. Use the app it was installed with." if src == "wine"
                else "You added this game yourself. Remove it from Gameshelf instead; its files stay where they are."}
    files = _files(g)
    if not files:
        return {"how": "no", "why": "Its files aren't there right now. If they're on another drive, plug it in first."}
    same = {_real(f) for f in files}
    others = [o for o in db.all("installed=1") if o["id"] != g["id"] and o.get("path") and _real(o["path"]) not in same]
    if src == "rom":
        own = _own_folder(g, files, others)
        files = [own] if own else files
    for p in files:
        why = _problem(p, g, others)
        if why:
            return {"how": "no", "why": why}
    links = [str(p) for p in files if p.is_symlink()]
    return {"how": "trash", "paths": [str(p) for p in files], "bytes": sum(0 if p.is_symlink() else path_bytes(p) for p in files),
            "shortcuts": [{"path": x, "to": os.path.realpath(x)} for x in links], "trash": bool(shutil.which("gio")),
            "folder_game": src == "folder"}


def _delete(p: Path) -> bool:
    try:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()
        return True
    except OSError as e:
        log("uninstall: couldn't delete", str(p), repr(e))
        return False


def _back_up_saves(g: dict, db: "DB"):
    try:
        if g["source"] == "rom":
            import gs_vault  # noqa: PLC0415
            gs_vault.backup(g, "manual")
        else:
            from gs_saves import ludusavi_cmd, save_backup  # noqa: PLC0415
            if ludusavi_cmd():
                save_backup(g, db=db)
    except Exception as e:  # noqa: BLE001 - no saves, or a game Ludusavi doesn't know
        log("uninstall: saves of", g["title"], "not backed up:", e)


def uninstall(db: "DB", lib: "Library", g: dict, paths: list[str] | None = None, permanent: bool = False) -> dict:
    """`paths`: what you were asked about; if that's not what would go now, nothing does."""
    pl = plan(db, g)
    if pl["how"] == "no":
        raise RuntimeError(pl["why"])
    if pl["how"] == "store":
        _open_store(g)
        _watch(db, lib, g["id"])
        return {"message": f"{pl['store']} is asking you to confirm" if g["source"] == "steam" else
                f"Opening {pl['store']}: uninstall {g['title']} there, and Gameshelf notices by itself", "store": True}
    if paths is not None and sorted(paths) != sorted(pl["paths"]):
        raise RuntimeError("Its files changed in the meantime, so nothing was removed. Try again.")
    if not pl["trash"] and not permanent:
        return {"no_trash": True}
    _back_up_saves(g, db)
    left = []
    for p in map(Path, pl["paths"]):
        if not (_delete(p) if permanent else _trash(p)):
            left.append(p)
    if len(left) == len(pl["paths"]):
        if permanent:
            raise RuntimeError("Gameshelf isn't allowed to delete those files")
        return {"no_trash": True}                   # that drive has no Trash: ask before deleting for good
    log(f"uninstalled {g['title']}:", ", ".join(pl["paths"]), "(deleted)" if permanent else "(Trash)")
    if g["source"] == "rom":
        L = _launch(g)
        for f in [L.get("file"), *(L.get("discs") or [])]:         # its unpacked copy, unless saves ended up in it
            if f and gs_archive.is_archive(f) and any(c["from"] == f for c in gs_archive.copies()):
                shutil.rmtree(gs_archive.folder_for(f), ignore_errors=True)
    cfg = load_config()
    gone = [f for f in cfg.get("folders") or [] if f.get("type") == "game" and os.path.expanduser(f.get("path") or "") in pl["paths"]]
    if gone:
        update_config(folders=[f for f in cfg["folders"] if f not in gone])
    for o in db.all("installed=1"):                 # this game (and anything else that started from the same files)
        if o["id"] == g["id"] or (o.get("path") and o["source"] in (*HERE_TOO, "manual") and any(_inside(o["path"], p) for p in pl["paths"])):
            if db.has_user_data(o) or o["source"] == "manual":
                db.update(o["id"], installed=0)
            else:
                db.delete(o["id"])
    return {"message": f"{g['title']} was " + ("deleted" if permanent else "moved to the Trash")
            + (f". {len(left)} file{'s' if len(left) > 1 else ''} couldn't be removed: {left[0]}" if left else ""),
            "freed": pl["bytes"], "kept": bool(db.get(g["id"]))}


# =========================================================================== #
# Store games: open the store's own app
# =========================================================================== #
def _store_cmd(g: dict) -> list[str]:
    src, key = g["source"], g["id"].split(":", 1)[1]
    has = shutil.which
    if src == "steam":
        return ["xdg-open", f"steam://uninstall/{key}"]
    if src == "heroic":
        flat = any(f for _, f in heroic_roots())
        return ["flatpak", "run", "com.heroicgameslauncher.hgl"] if flat or not has("heroic") else ["heroic"]
    if src == "lutris":
        return ["flatpak", "run", "net.lutris.Lutris"] if key.startswith("fp:") or not has("lutris") else ["lutris"]
    if src == "itch":
        return ["xdg-open", "itch://library"]
    return ["bottles"] if has("bottles") else ["flatpak", "run", "com.usebottles.bottles"]


def _open_store(g: dict):
    try:
        subprocess.Popen(_store_cmd(g), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        raise RuntimeError(f"Couldn't open {STORES[g['source']]}: {e.strerror or e}") from e


def _watch(db: "DB", lib: "Library", gid: str, waits=(15, 15, 30, 60, 120, 240)):
    """Rescan now and then until the store has uninstalled it."""
    def run():
        for w in waits:
            time.sleep(w)
            try:
                lib.scan()
            except Exception as e:  # noqa: BLE001
                report("uninstall: rescan failed:", e)
            g = db.get(gid)
            if not g or not g.get("installed"):
                return
    threading.Thread(target=run, daemon=True).start()
