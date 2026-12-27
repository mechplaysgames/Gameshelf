"""Gameshelf: The local web server (UI + JSON API)."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING

from gs_achievements import (game_achievements, ra_test, refresh_achievements)
from gs_backup import (make_backup, restore_backup)
from gs_metadata import (heal_missing_art)
from gs_util import (
    ACTIVE_PROFILE,
    APP,
    ART_DIR,
    bug,
    clean_rom_title,
    DATA_DIR,
    default_emulators,
    detect_folders,
    HERE,
    HOME,
    load_config,
    log,
    PLATFORMS,
    pretty_folder,
    reset_flatpaks,
    update_config,
    USER_ERRORS,
    VERSION,
    warn,
    which_any,
)
from gs_db import (can_erase, erase_game, merge_extra, removed_info, set_extra, set_removed)
from gs_steam import (steam_roots, steam_running, sync_steam)
from gs_sources import (_jload, G, folder_state, heroic_roots)
from gs_online import (cover_choices, game_extras, game_news, is_mature)
from gs_tuning import (FIXES, fixes_state, install_runtimes, installed_protons, perf_tools, troubleshoot)
from gs_emulators import (
    add_bios_file,
    emu_display_state,
    emulator_health,
    fix_emulator,
    set_emu_display,
    set_ps2_game_widescreen,
    setup_all_emulators,
)
from gs_saves import (BACKUP_DIR, cloud_after_backup, cloud_connect, cloud_download, cloud_info, cloud_start_uploading, cloud_upload, list_backups, ludusavi_cmd, restore_backup_from, save_backup, save_status)
from gs_launch import (previous_version, vtuple)
from gs_emu import (game_settings, save_game_settings)
import gs_discs
import gs_live
import gs_obs
import gs_thumbs
import gs_uninstall
import gs_vault
from gs_obs import (obs_state, safe_name)
from gs_installs import (check_project_update, find_recomps, heroic_install, install_project_update, install_recomp)
from gs_system import (all_screenshots, debug_info, pick_path, screenshots, set_autostart)
from gs_view import (grouped, IMAGE_TYPES, public, running_games, version_label)
from gs_wishlist import (cs_search, import_steam_wishlist, wishlist_check)
from gs_profiles import (active_profile, overlay_profile, profile_write, profiles, save_profiles, switch_profile)
from gs_playtime import (correct_playtime, playtime_of, plan_get, plan_ids, plan_save, play_stats, suggest, weekly_recap, year_review)
from gs_cleanup import (
    duplicate_action,
    find_duplicates,
    find_leftovers,
    game_paths,
    health_check,
    hide_non_games,
    remove_leftovers,
    Sizes,
)
from gs_stores import (detected as stores_detected)
from gs_sharing import (build_share_page, PAIRING, PHONE, phone_cfg, phone_info)
from gs_deck import (add_gameshelf_to_steam, deck_setup, deck_status)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher
    from gs_launch import Updater
    from gs_metadata import Metadata
    from gs_sources import Library


# =========================================================================== #
# Web server
# =========================================================================== #

def shot_key(p) -> str:
    return hashlib.sha1(str(p).encode()).hexdigest()[:16]


def shot_info(g: dict, p) -> dict:
    p = Path(p)
    try:
        t = int(p.stat().st_mtime)
    except OSError:
        t = 0
    return {"url": f"/shot?id={urllib.parse.quote(g['id'])}&f={shot_key(p)}", "f": shot_key(p), "t": t, "name": p.name}

GAMES_CACHE: dict = {}     # the last /api/games answer, by library version
VERSION_GROUPS: dict = {}       # rev of the library -> {game id: the versions it's grouped with}


def version_group(db, g) -> list:
    """The versions this game is grouped with (itself first if alone). Worked out for the whole library once per change,
    not on every game page."""
    rev = db.rev()
    if VERSION_GROUPS.get("rev") != rev:
        by = {}
        for lst in grouped([x for x in db.all() if not x.get("hidden")]).values():
            for x in lst:
                by[x["id"]] = lst
        VERSION_GROUPS.clear()
        VERSION_GROUPS.update(rev=rev, by=by)
    lst = VERSION_GROUPS["by"].get(g["id"])
    if not lst:
        return [g]
    return [g if x["id"] == g["id"] else (db.get(x["id"]) or x) for x in lst]   # each as it is now (play time...)


TOKEN = secrets.token_urlsafe(24)
UI_PARTS = ("ui.css", "ui-core.js", "ui-library.js", "ui-game.js", "ui-dialogs.js", "ui-settings.js", "ui-pages.js", "ui-tools.js", "ui-app.js")
MISSING_PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Gameshelf</title>
<body style="background:#0a0c10;color:#e9ecf3;font:17px/1.6 system-ui;max-width:560px;margin:12vh auto;padding:0 24px"><h1>Almost there</h1>
<p>Gameshelf updated from a very old version and a few files didn't come along. Your library and settings are safe.</p>
<p><a style="color:#ff7a45" href="https://github.com/mechplaysgames/Gameshelf/releases/latest">Download Gameshelf again</a> and run its install.sh once.</p></body></html>"""
THEMES = ("midnight", "oled", "contrast", "ocean", "forest", "violet")


def themed(page: str) -> str:
    """The page with your theme and size on it from the start (no flash of the default look)."""
    ui = load_config().get("ui") or {}
    theme = ui.get("theme") if ui.get("theme") in THEMES else THEMES[0]
    size = ui.get("size") if ui.get("size") in (100, 125, 150, 175, 200) else 0
    motion = "less" if ui.get("motion") == "less" else "system"
    return page.replace('<html lang="en">', f'<html lang="en" data-theme="{theme}" data-size="{size}" data-motion="{motion}">', 1)


def make_handler(db: DB, lib: Library, meta: Metadata, launcher: Launcher, updater: "Updater", sizes: "Sizes | None" = None):
    def waiting_for(gid: str) -> str | None:
        """A game Gameshelf started that's still waiting for umu to download Proton (first launch after a release)."""
        p = launcher.running.get(gid)
        lp = (getattr(launcher, "logpaths", None) or {}).get(gid)
        if not p or p.poll() is not None or not lp or time.time() - (getattr(launcher, "started", {}) or {}).get(gid, 0) > 1800:
            return None
        import gs_ge  # noqa: PLC0415
        return gs_ge.waiting_for_proton(lp)

    def shot_file(g: dict, f: str):
        """A screenshot of this game by its key (only files in the game's own screenshot list)."""
        return next((Path(p) for p in screenshots(db, g) if shot_key(p) == f), None)

    sizes = sizes or Sizes(db)
    discs = gs_discs.Checker(db)
    ui_path = HERE / "ui.html"

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _ok_host(self):
            h = (self.headers.get("Host") or "").split(":")[0]
            return h in ("127.0.0.1", "localhost")

        def send(self, code, body, ctype="application/json", extra_headers=None):
            b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            extra_headers = dict(extra_headers or {})
            if (len(b) > 1024 and ctype.startswith(("application/json", "text/")) and "Content-Encoding" not in extra_headers
                    and "gzip" in (self.headers.get("Accept-Encoding") or "")):
                b = gzip.compress(b, compresslevel=5)     # the game list: ~1.2 MB -> ~150 KB (phones, the Deck)
                extra_headers["Content-Encoding"] = "gzip"
                extra_headers["Vary"] = "Accept-Encoding"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("X-Frame-Options", "SAMEORIGIN")       # no website can show Gameshelf inside its own page
            for k, v in extra_headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            try:
                return self._get()
            except (BrokenPipeError, ConnectionResetError):
                pass     # the window closed mid-request
            except Exception as e:  # noqa: BLE001
                try:
                    return self.fail(self.path.split("?")[0], e)
                except OSError:
                    pass

        def _get(self):
            if not self._ok_host():
                return self.send(403, {"error": "forbidden"})
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path == "/":
                gone = [n for n in UI_PARTS if not (HERE / n).is_file()]
                if gone:             # an updater from long ago (1.10 or older) that doesn't know these files
                    log("the main page's files are missing:", ", ".join(gone))
                    return self.send(200, MISSING_PAGE, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                page = themed(ui_path.read_text()).replace("__TOKEN__", TOKEN).replace("__VERSION__", VERSION)
                return self.send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/couch":        # couch mode: the living-room view
                page = themed((HERE / "couch.html").read_text()).replace("__TOKEN__", TOKEN)
                return self.send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/overlay":      # the in-game overlay (opened by the controller combo)
                page = themed((HERE / "overlay.html").read_text()).replace("__TOKEN__", TOKEN)
                return self.send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path[1:] in UI_PARTS:    # the main page's look and code
                kind = "text/css" if u.path.endswith(".css") else "text/javascript"
                return self.send(200, (HERE / u.path[1:]).read_text(), f"{kind}; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/padmap.js":    # turns controllers the browser doesn't recognise into the standard layout
                return self.send(200, (HERE / "padmap.js").read_text(), "text/javascript; charset=utf-8", {"Cache-Control": "no-store"})
            if u.path == "/api/controllers/layouts":     # raw button order of each controller (nothing private)
                from gs_controllers import layouts  # noqa: PLC0415
                return self.send(200, layouts())
            if u.path == "/api/ping":
                return self.send(200, {"ok": True, "app": APP})
            if u.path == "/shot":         # only serves files that are in that game's own screenshot list
                g = db.get(q.get("id", ""))
                p = shot_file(g, q.get("f", "")) if g else None
                if not p or not p.is_file():
                    return self.send(404, b"", "text/plain")
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "image/png"), {"Cache-Control": "max-age=86400"})
            if u.path == "/img":
                g = db.get(q.get("id", ""))
                p = Path(g.get(q.get("k", "cover")) or "") if g and q.get("k", "cover") in ("cover", "hero", "logo", "header") else None
                if not p or not p.is_file():
                    if g and str(p or "").startswith("/") and heal_missing_art(db, [g["id"]]):
                        meta.wake.set()      # the file is gone: fetch it again
                    return self.send(404, b"", "text/plain")
                w = gs_thumbs.size_for(q.get("w")) if q.get("k", "cover") == "cover" else None
                if w:                    # a card asks for a small copy: send it if it's made, otherwise make it
                    t, exact = gs_thumbs.best(p, w)
                    if not exact:
                        gs_thumbs.maker().want(p, w)
                    if t:              # (a bigger copy for now: asked again next time, when the right size is there)
                        return self.send(200, t.read_bytes(), "image/jpeg",
                                         {"Cache-Control": "max-age=86400" if exact else "no-cache"})
                    return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                                     {"Cache-Control": "no-cache"})    # ask again next time: the small copy will be there
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                                 {"Cache-Control": "max-age=86400"})
            # everything below needs the token (sent as header by the UI)
            if self.headers.get("X-Token") != TOKEN:
                return self.send(403, {"error": "bad token"})
            if u.path == "/api/games":
                # the list only changes when the library does: build it once per change (and re-check every few minutes)
                key = (db.rev(), ACTIVE_PROFILE[0], int(time.time() // 300))
                tag = '"' + hashlib.sha1(repr(key).encode()).hexdigest()[:16] + '"'
                hdrs = {"ETag": tag, "Cache-Control": "no-cache"}
                if self.headers.get("If-None-Match") == tag:
                    self.send_response(304)
                    for k, v in hdrs.items():
                        self.send_header(k, v)
                    self.end_headers()
                    return None
                if GAMES_CACHE.get("key") == key:
                    return self.send(200, GAMES_CACHE["body"], extra_headers=hdrs)
                allg = db.all()
                out = []
                for k, lst in grouped([g for g in allg if not g.get("hidden")]).items():
                    total = sum(x.get("playtime") or 0 for x in lst)
                    for i, g in enumerate(lst):
                        pg = public(g); pg["group"] = k; pg["primary"] = i == 0; pg["versions"] = len(lst)
                        if len(lst) > 1:
                            pg["group_playtime"] = total       # play time of all versions together
                        out.append(pg)
                out += [{**public(g), "group": "hidden:" + g["id"], "primary": True, "versions": 1} for g in allg if g.get("hidden")]
                body = json.dumps(overlay_profile(db, out)).encode()
                GAMES_CACHE.update(key=key, body=body)
                return self.send(200, body, extra_headers=hdrs)
            if u.path == "/api/thumbs/todo":      # this PC has no picture tool: covers the app window should shrink
                w = gs_thumbs.size_for(q.get("w")) or 360
                if gs_thumbs.tool():
                    return self.send(200, {"todo": []})
                todo = []
                for g in db.all("installed=1") + db.all("installed=0"):
                    c = g.get("cover")
                    if c and Path(c).is_file() and not gs_thumbs.existing(Path(c), w):
                        todo.append({"id": g["id"], "w": w})
                        if len(todo) >= 40:
                            break
                return self.send(200, {"todo": todo})
            if u.path == "/api/controllers":
                from gs_controllers import MODES, controllers  # noqa: PLC0415
                return self.send(200, {"controllers": controllers(), "modes": MODES})
            if u.path == "/api/obs":
                return self.send(200, obs_state())
            if u.path == "/api/game/emu":
                g = db.get(q.get("id", ""))
                if not g:
                    return self.send(404, {"error": "not found"})
                return self.send(200, game_settings(g, db))
            if u.path == "/api/game":
                g = db.get(q.get("id", ""))
                if not g:
                    return self.send(404, {"error": "not found"})
                pg = public(g, True)
                grp = version_group(db, g)
                pg["versions"] = [{"id": x["id"], "label": version_label(x), "installed": x["installed"], "title": x["title"],
                                   "playtime": x.get("playtime") or 0,
                                   "linked": bool(json.loads(x.get("extra") or "{}").get("link_group"))}
                                  for x in grp]
                if len(grp) > 1:
                    pg["group_playtime"] = sum(x.get("playtime") or 0 for x in grp)
                gex = json.loads(g.get("extra") or "{}")
                pg["record"] = gex.get("record") or {}
                from gs_tuning import game_exe, game_prefix  # noqa: PLC0415
                if game_exe(g):
                    pg["wine_prefix"] = {"path": game_prefix(g), "shared": bool(gex.get("prefix_shared")) and not gex.get("prefix"),
                                         "custom": bool(gex.get("prefix"))}
                pg["launches"] = gex.get("launches") or []
                pg["disc_check"] = gex.get("disc_check")
                pg["recordings"] = [r for r in (gex.get("recordings") or [])[-10:]][::-1]
                ov = overlay_profile(db, [pg])
                if not ov:
                    return self.send(404, {"error": "not found"})
                return self.send(200, ov[0])
            if u.path == "/api/backup":
                name = time.strftime("gameshelf-%Y-%m-%d.gsbackup")
                return self.send(200, make_backup(db), "application/zip",
                                 {"Content-Disposition": f'attachment; filename="{name}"'})
            if u.path == "/api/debug":
                return self.send(200, {"text": debug_info(db, q.get("id"), launcher)})
            if u.path == "/api/game/log":      # the log of one of a game's last launches
                g = db.get(q.get("id", ""))
                from gs_launch import history_log  # noqa: PLC0415
                text = history_log(g["id"], q["t"]) if g and (q.get("t") or "").isdigit() else None
                return self.send(200, {"text": text}) if text is not None else self.send(404, {"error": "That log isn't kept any more"})
            if u.path == "/api/displays":
                import gs_displays  # noqa: PLC0415
                return self.send(200, gs_displays.report())
            if u.path == "/api/year":
                return self.send(200, year_review(db, int(q["y"]) if (q.get("y") or "").isdigit() else None))
            if u.path == "/api/game/backups":      # a PC game's save backups (Ludusavi)
                g = db.get(q.get("id", ""))
                return self.send(200, list_backups(g, db) if g else [])
            if u.path == "/api/game/saves":        # ...and what its page says about them
                g = db.get(q.get("id", ""))
                return self.send(200, save_status(g, db) if g else {})
            if u.path == "/api/discs":
                return self.send(200, discs.report())
            if u.path == "/api/screens":
                g = db.get(q.get("id", ""))
                return self.send(200, [shot_info(g, p) for p in screenshots(db, g)] if g else [])
            if u.path == "/api/screens_all":
                games = {g["id"]: g for g in db.all("hidden=0")}
                rows = [{"id": gid, "title": games[gid]["title"], "shots": [shot_info(games[gid], p) for p in ps]}
                        for gid, ps in all_screenshots(db, fresh=q.get("fresh") == "1").items() if gid in games]
                rows.sort(key=lambda r: -max(s["t"] for s in r["shots"]))
                return self.send(200, rows)
            if u.path == "/api/game/vault":     # PS1/PS2/PS3 save backups for the game page
                g = db.get(q.get("id", ""))
                if g:
                    gs_vault.adopt(db, only=g)        # backups of it that came from another PC through the cloud
                return self.send(200, gs_vault.info(g) if g else {"platform": None, "snapshots": []})
            if u.path == "/api/achievements":
                g = db.get(q.get("id", ""))
                return self.send(200, (game_achievements(g) or {}) if g else {})
            if u.path == "/api/emulators/health":
                return self.send(200, emulator_health(db))
            if u.path == "/api/tools":
                return self.send(200, {**perf_tools(), "ludusavi": bool(ludusavi_cmd()), "steam_running": steam_running()})
            if u.path == "/api/status":
                pend = len(db.all("meta='pending'"))
                note = _jload(DATA_DIR / "update.json", None)
                return self.send(200, {**lib.status, "meta_pending": pend, "meta_current": meta.current, "version": VERSION,
                                       "update": {**updater.state, "just_updated": note, "previous": previous_version(),
                                                  "skip_version": load_config().get("skip_version")}, "events": launcher.events[-5:],
                                       "running": [{"id": i, "title": (db.get(i) or {}).get("title", ""),
                                                    "can_quit": (i in launcher.running and launcher.running[i].poll() is None)
                                                    or i in (getattr(getattr(launcher, "watcher", None), "active", None) or {}),
                                                    "since": (getattr(launcher, "started", {}) or {}).get(i),
                                                    "waiting_for": waiting_for(i)}
                                                   for i in running_games(launcher)],
                                       "recording": dict(gs_obs.CURRENT.status) if gs_obs.CURRENT else {},
                                       "rev": db.rev()})       # goes up whenever anything in the library changes
            if u.path == "/api/storage":
                return self.send(200, sizes.report())
            if u.path == "/api/live":        # what the in-game overlay can change right now
                return self.send(200, gs_live.state(launcher, q.get("id", "")))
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
            if u.path == "/api/playtime":      # one game's days, or one day's games, to correct by hand
                try:
                    return self.send(200, playtime_of(db, q.get("id"), q.get("day")))
                except (RuntimeError, ValueError):
                    return self.send(404, {"error": "Nothing to correct there"})
            if u.path == "/api/wishlist":
                owned = {str(g.get("steam_appid")) for g in db.all() if g.get("steam_appid")}
                return self.send(200, [{**w, "owned": str(w.get("steam_appid")) in owned} for w in db.wish_all()])
            if u.path == "/api/protons":
                return self.send(200, [{"name": n, "value": p} for n, p in installed_protons()])
            if u.path == "/api/folders":      # Settings: is each game folder there, and how many games came from it
                return self.send(200, {"scanning": bool(lib.status.get("scanning")), "folders": folder_state(db, load_config().get("folders"))})
            if u.path == "/api/settings":
                cfg = load_config()
                return self.send(200, {**cfg, "platforms": {k: v[0] for k, v in PLATFORMS.items()},
                                       "detected": {"steam": [str(r) for r in steam_roots()],
                                                    "heroic": [str(r) for r, _ in heroic_roots()],
                                                    "lutris": [str(p) for p in (HOME / ".local/share/lutris/pga.db",
                                                               HOME / ".var/app/net.lutris.Lutris/data/lutris/pga.db") if p.exists()],
                                                    "umu": which_any("umu-run"), **stores_detected()}})
            self.send(404, {"error": "unknown"})

        def do_POST(self):
            if not self._ok_host() or self.headers.get("X-Token") != TOKEN:
                return self.send(403, {"error": "forbidden"})
            n = int(self.headers.get("Content-Length") or 0)
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/restore":           # a backup file: raw bytes
                if n > 500_000_000:
                    return self.send(400, {"error": "That file is too big to be a Gameshelf backup"})
                try:
                    return self.send(200, restore_backup(db, self.rfile.read(n)))
                except Exception as e:  # noqa: BLE001
                    return self.fail(path, e)
            if path == "/api/game/patch":        # a ROM patch: raw bytes, the game and the patch's name in headers
                try:
                    if n > 1_000_000_000:
                        raise RuntimeError("That file is too big to be a patch")
                    import gs_patch  # noqa: PLC0415
                    g = db.get(urllib.parse.unquote(self.headers.get("X-Game") or ""))
                    L = json.loads((g or {}).get("launch") or "{}")
                    if L.get("type") != "rom":
                        raise RuntimeError("Only emulated games can be patched")
                    if len(L.get("discs") or []) > 1:
                        raise RuntimeError("This game has several discs. Patch each disc image with a separate patcher for now.")
                    out = gs_patch.patch_rom(L["file"], urllib.parse.unquote(self.headers.get("X-Filename") or "patch"), self.rfile.read(n))
                    threading.Thread(target=lambda: (lib.scan(), meta.wake.set()), daemon=True).start()
                    return self.send(200, {"file": out.name})
                except Exception as e:  # noqa: BLE001
                    return self.fail(path, e)
            if path == "/api/bios/add":          # a dropped file: raw bytes, name in a header
                if n > 600_000_000:
                    return self.send(400, {"error": "That file is too big for a BIOS or firmware file"})
                try:
                    return self.send(200, add_bios_file(urllib.parse.unquote(self.headers.get("X-Filename") or ""), self.rfile.read(n)))
                except Exception as e:  # noqa: BLE001
                    return self.fail(path, e)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self.send(400, {"error": "bad json"})
            path = urllib.parse.urlparse(self.path).path
            try:
                return self.send(200, self.route(path, body))
            except Exception as e:  # noqa: BLE001
                return self.fail(path, e)

        def fail(self, path, e):
            if isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError):
                warn("offline", f"{path}: couldn't reach the internet ({e.reason})")
                return self.send(503, {"error": "Couldn't reach the internet - are you online?"})
            if isinstance(e, USER_ERRORS):
                return self.send(400, {"error": str(e)})
            bug(f"{self.command} {path}", e)
            return self.send(500, {"error": f"Something went wrong ({type(e).__name__}). Details are in the Gameshelf log - "
                                            "Settings → Updates → Copy debug info includes it."})

        def route(self, path, b):
            if path == "/api/launch":
                if active_profile().get("kids") and is_mature(db.get(b["id"]) or {"extra": "{}"}):
                    raise RuntimeError("That game isn't available in this profile")
                return {"result": launcher.launch(b["id"])}
            if path == "/api/power":         # couch mode's power menu
                act = b.get("action")
                cmd = {"sleep": ["systemctl", "suspend"], "restart": ["systemctl", "reboot"],
                       "shutdown": ["systemctl", "poweroff"]}.get(act)
                if not cmd:
                    raise RuntimeError("Unknown power action")
                if running_games(launcher):      # also ones started from Steam, Heroic or Lutris
                    raise RuntimeError("Quit the game first")
                subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {"ok": True}
            if path == "/api/art/retry":     # look again for covers that weren't found (couch mode asks once a day)
                n = 0
                week = int(time.time()) - 7 * 86400
                for g in db.all("installed=1 AND hidden=0 AND meta IN ('notfound','error')"):
                    ex = json.loads(g.get("extra") or "{}")
                    if (ex.get("art_retry") or 0) > week:
                        continue
                    ex["art_retry"] = int(time.time())
                    db.update(g["id"], meta="pending", extra=json.dumps(ex))
                    n += 1
                if n:
                    meta.wake.set()
                return {"retrying": n}
            if path == "/api/game/own_prefix":
                g = db.get(b.get("id", ""))
                if not g:
                    raise RuntimeError("Game not found")
                if g["id"] in launcher.running and launcher.running[g["id"]].poll() is None:
                    raise RuntimeError("Close the game first")
                from gs_tuning import move_to_own_prefix  # noqa: PLC0415
                return {"ok": True, "path": move_to_own_prefix(db, g)}
            if path == "/api/game/record":
                g = db.get(b.get("id", ""))
                if not g:
                    raise RuntimeError("Game not found")
                ex = json.loads(g.get("extra") or "{}")
                ex["record"] = {"on": bool(b.get("on")), "profile": str(b.get("profile") or ""),
                                "series": safe_name(b["series"]) if (b.get("series") or "").strip() else ""}
                db.update(g["id"], extra=json.dumps(ex))
                return {"ok": True, "record": ex["record"]}
            if path == "/api/game/emu":
                g = db.get(b.get("id", ""))
                if not g:
                    raise RuntimeError("Game not found")
                if g["id"] in launcher.running and launcher.running[g["id"]].poll() is None:
                    raise RuntimeError("Close the game first: the emulator saves its own settings when it exits and would undo these")
                return save_game_settings(g, b.get("changes") or {}, b.get("patches") or {}, db)
            if path == "/api/live":
                return gs_live.change(launcher, b.get("id", ""), b)
            if path == "/api/game/stop":
                return {"result": launcher.stop(b["id"])}
            if path == "/api/rescan":
                threading.Thread(target=lambda: (lib.scan(), meta.wake.set()), daemon=True).start()
                return {"ok": True}
            if path == "/api/game/flag":
                if "favorite" in b and ACTIVE_PROFILE[0] != "main":
                    profile_write(db, b["id"], favorite=int(bool(b["favorite"])))
                    b = {k: v for k, v in b.items() if k != "favorite"}
                db.update(b["id"], **{k: int(bool(v)) for k, v in b.items() if k in ("favorite", "hidden")})
                if b.get("hidden") is not None:       # hidden or shown by you: either way it's back among your games
                    set_removed(db, b["id"], False, hidden=bool(b["hidden"]))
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
                if "launch_command" in b:
                    curL = json.loads(g.get("launch") or "{}")
                    cmd_txt = (b["launch_command"] or "").strip()
                    if cmd_txt:
                        if curL.get("type") != "command":
                            extra["launch_before_command"] = curL      # so clearing the command can undo it
                        upd["launch"] = json.dumps({"type": "command", "command": cmd_txt}); locked.add("launch")
                    elif curL.get("type") == "command":
                        prev = extra.pop("launch_before_command", None)
                        if "launch" not in upd:
                            if not prev and extra.get("candidates"):
                                prev = {"type": "file", "file": extra["candidates"][0]}
                            if not prev:
                                raise RuntimeError("Pick the game's file under Launch so Gameshelf knows what to start")
                            upd["launch"] = json.dumps(prev)
                for k in ("args", "prefix", "proton"):
                    if k in b:
                        extra[k] = b[k]
                if "controller_mode" in b:
                    from gs_controllers import MODES  # noqa: PLC0415
                    if b["controller_mode"] not in MODES:
                        raise RuntimeError("Unknown controller mode")
                    extra["controller_mode"] = b["controller_mode"]
                if "controller_support" in b:     # you know better: full / none / "" (as detected)
                    fm = extra.get("features_manual") or {}
                    if b["controller_support"] in ("full", "none"):
                        fm["controller"] = b["controller_support"] == "full"
                    else:
                        fm.pop("controller", None)
                    extra["features_manual"] = fm
                if b.get("reset_proton"):
                    extra.pop("proton_auto", None)
                upd["locked"] = json.dumps(sorted(locked))
                with db.lock:             # (fetching a picture takes a while: keep what was saved meanwhile)
                    merge_extra(db, g["id"], json.loads(g.get("extra") or "{}"), extra)
                    db.update(g["id"], **upd)
                return public(db.get(g["id"]), True)
            if path == "/api/games/bulk":     # one change to several games at once
                n = 0
                for gid in dict.fromkeys(b.get("ids") or []):
                    g = db.get(gid)
                    if not g:
                        continue
                    if "status" in b:
                        self.route("/api/game/meta", {"id": gid, "status": b["status"]})
                    if b.get("collection"):
                        now = (overlay_profile(db, [public(g)]) or [{}])[0].get("collections") or []
                        self.route("/api/game/meta", {"id": gid, "collections": [*now, str(b["collection"])]})
                    if "favorite" in b or "hidden" in b:
                        self.route("/api/game/flag", {"id": gid, **{k: b[k] for k in ("favorite", "hidden") if k in b}})
                    if "removed" in b:                # out of the library with its stats kept, or back in it
                        set_removed(db, gid, bool(b["removed"]))
                    if b.get("refresh"):
                        self.route("/api/game/refresh", {"id": gid})
                    n += 1
                return {"changed": n}
            if path == "/api/games/restore":  # undo: put these back as they were
                n = 0
                for x in (b.get("items") or [])[:20000]:
                    if not isinstance(x, dict) or not db.get(x.get("id") or ""):
                        continue
                    self.route("/api/game/meta", {"id": x["id"], "status": str(x.get("status") or ""),
                                                  "collections": [str(c) for c in x.get("collections") or []]})
                    if x.get("removed"):
                        self.route("/api/game/flag", {"id": x["id"], "favorite": x.get("favorite")})
                        set_removed(db, x["id"], True)
                    else:
                        self.route("/api/game/flag", {"id": x["id"], "favorite": x.get("favorite"), "hidden": x.get("hidden")})
                    n += 1
                return {"changed": n}
            if path == "/api/discs/check":
                ids = [g["id"] for g in discs.games()] if b.get("all") else [i for i in b.get("ids") or [] if db.get(i)]
                discs.add(ids)
                return {"ok": True, "games": len(ids)}
            if path == "/api/discs/stop":
                discs.stop()
                return {"ok": True}
            if path == "/api/highlight":
                if not gs_obs.CURRENT:
                    raise RuntimeError("Gameshelf isn't recording a game right now")
                r = gs_obs.CURRENT.highlight()
                return {**r, "message": f"Highlight {r['count']} at {gs_obs.stamp(r['at'])}"}
            if path == "/api/game/link":
                # you say these are versions of the same game: link them (and whatever each is already linked to)
                a, b2 = db.get(b["id"]), db.get(b["other"])
                if not a or not b2 or a["id"] == b2["id"]:
                    raise RuntimeError("Pick another game to link")
                exa, exb = (json.loads(x.get("extra") or "{}") for x in (a, b2))
                token = exa.get("link_group") or exb.get("link_group") or secrets.token_hex(6)
                for x, ex in ((a, exa), (b2, exb)):
                    old = ex.get("link_group")
                    if old and old != token:     # merging two linked groups: move the other group's members too
                        for y in db.all():
                            ey = json.loads(y.get("extra") or "{}")
                            if ey.get("link_group") == old:
                                set_extra(db, y["id"], link_group=token)
                    set_extra(db, x["id"], link_group=token, version_split=None)
                return public(db.get(a["id"]), True)
            if path == "/api/game/unlink":
                # "not the same game": take this one out of its versions group for good
                g = db.get(b["id"])
                if not g:
                    raise RuntimeError("not found")
                set_extra(db, g["id"], link_group=None, version_split=True)
                return {"ok": True}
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
                if active_profile().get("kids"):
                    raise RuntimeError("Leave the kids profile first")
                if g and not can_erase(g):
                    raise RuntimeError("Remove the game from your library first" if not removed_info(g) else
                                       "This game is still on this PC or in your store account, so a rescan would add it again")
                if g:
                    erase_game(db, g["id"])
                return {"ok": True}
            if path == "/api/game/uninstall":
                g = db.get(b.get("id", ""))
                if not g:
                    raise RuntimeError("Game not found")
                if active_profile().get("kids"):
                    raise RuntimeError("Leave the kids profile first")
                if b.get("ask"):
                    return gs_uninstall.plan(db, g)
                if g["id"] in running_games(launcher):
                    raise RuntimeError("Close the game first")
                return gs_uninstall.uninstall(db, lib, g, b.get("paths"), bool(b.get("permanent")))
            if path == "/api/pick":
                return {"path": pick_path(b.get("kind", "file"), b.get("start", ""))}
            if path == "/api/playtime":
                return {"was": correct_playtime(db, b.get("days") or [], b.get("totals") or {})}
            if path == "/api/settings":
                if isinstance(b.get("ui"), dict):         # one choice at a time: keep the others
                    b["ui"] = {**(load_config().get("ui") or {}), **b["ui"]}
                old_sgdb = load_config().get("steamgriddb_key") or ""
                update_config(**{k: b[k] for k in ("sources", "folders", "emulators", "steamgriddb_key", "proton", "wineprefix",
                                                   "show_uninstalled", "hide_beaten", "auto_update", "perf_defaults", "backup_before_launch",
                                                   "steam_sync", "autostart", "drop", "auto_hide_nongames", "recap", "battery_saver",
                                                   "couch_on_controller", "window_ready", "discord", "ui", "smart", "welcomed", "displays", "test_updates") if k in b})
                if "test_updates" in b:
                    updater.state["checked"] = 0       # look again the next time the window opens
                if b.get("auto_hide_nongames"):
                    threading.Thread(target=hide_non_games, args=(db,), daemon=True).start()
                if "autostart" in b:
                    set_autostart(bool(b["autostart"]))
                if any(k in b for k in ("sources", "folders")):
                    threading.Thread(target=lambda: (lib.scan(), meta.wake.set()), daemon=True).start()
                if b.get("steamgriddb_key"):
                    meta.wake.set()
                    if b["steamgriddb_key"] != old_sgdb:      # a new key: better art for the games you already have
                        threading.Thread(target=meta.sgdb_upgrade, args=(b["steamgriddb_key"],), daemon=True).start()
                return {"ok": True}
            if path == "/api/update/check":
                st = updater.check(install=False)
                if st.get("latest") and vtuple(st["latest"]) > vtuple(VERSION):
                    # you asked: install it even if it's a version that was rolled back before
                    threading.Thread(target=lambda: updater.check(force=True), daemon=True).start()
                    return {**st, "installing": True}
                return st
            if path == "/api/update/rollback":     # go back to the version before the last update
                import gs_launch  # noqa: PLC0415
                if running_games(launcher):
                    raise RuntimeError("Close the game that's running first")
                prev = gs_launch.roll_back("you asked to go back")
                threading.Thread(target=lambda: (time.sleep(1.5), updater.restart()), daemon=True).start()
                return {"ok": True, "version": prev}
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
                    set_extra(db, g["id"], gh_latest=info["latest"], **({"gh_repo": info["repo"]} if info.get("repo") else {}))
                return info
            if path == "/api/proton/prefetch":   # get the newest GE-Proton now (normally done in the background)
                import gs_ge  # noqa: PLC0415
                if b.get("wait"):
                    return {"result": gs_ge.prefetch(), **gs_ge.STATE}
                gs_ge.prefetch_in_background()
                return {"result": "started", **gs_ge.STATE}
            if path == "/api/thumb":           # a small cover copy made by the app window (no picture tool here)
                g = db.get(b.get("id", ""))
                w = gs_thumbs.size_for(b.get("w"))
                c = Path(g.get("cover") or "") if g else None
                if not (c and c.is_file() and w):
                    raise RuntimeError("Unknown cover")
                gs_thumbs.save_from_window(c, w, base64.b64decode(b.get("data") or ""))
                return {"ok": True}
            if path == "/api/couch/diag":      # what couch mode's window gets from controllers, for the log
                log("couch:", json.dumps(b, separators=(",", ":"))[:900])
                return {"ok": True}
            if path == "/api/game/vault":
                g = db.get(b.get("id", ""))
                if not g:
                    raise RuntimeError("Game not found")
                act = b.get("action")
                if act == "backup":
                    r = gs_vault.backup(g, "manual")
                    if r.get("made"):
                        cloud_after_backup()
                    return {"message": "Saves backed up" if r.get("made") else
                            ("Already backed up - nothing changed since the last backup" if r.get("why", "").startswith("unchanged")
                             else f"Nothing to back up ({r.get('why')})"), **gs_vault.info(g)}
                if act in ("plan", "restore"):
                    pl = gs_vault.plan(g, str(b.get("snap", "")), bool(b.get("everything")))
                    if act == "plan":
                        return {k: [gs_vault.describe(x) for x in pl[k]] for k in ("put_back", "remove", "shared")}
                    if running_games(launcher):
                        raise RuntimeError("Close the game that's running first - saves can't be put back while a game is open")
                    r = gs_vault.restore(g, str(b.get("snap", "")), bool(b.get("everything")))
                    n = len(r["restored"]) + len(r["removed"])
                    return {"message": f"Saves put back ({n} item{'s' if n != 1 else ''}). Your saves from just before are kept as a backup too."
                            + (" " + r["hint"] if r.get("hint") else ""), **gs_vault.info(g)}
                raise RuntimeError("Unknown save vault action")
            if path == "/api/game/backup":
                if b.get("backup"):
                    if running_games(launcher):
                        raise RuntimeError("Close the game that's running first")
                    return {"message": restore_backup_from(db.get(b["id"]), str(b["backup"]), b.get("game") or None, db)}
                return {"message": save_backup(db.get(b["id"]), restore=bool(b.get("restore")), db=db, again=True)}
            if path == "/api/ludusavi/install":
                if not shutil.which("flatpak"):
                    raise RuntimeError("Flatpak isn't available on this system")
                subprocess.Popen(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", "com.github.mtkennerly.ludusavi"],
                                 stdout=open(DATA_DIR / "ludusavi-install.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
                reset_flatpaks()

                return {"ok": True}
            if path == "/api/backups/open":
                BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["xdg-open", str(BACKUP_DIR)])
                return {"ok": True}
            if path == "/api/emulators/fix":
                return {"message": fix_emulator(b.get("kind", ""), b.get("id", ""))}
            if path == "/api/screens/background":      # use a screenshot as the game page's background
                g = db.get(b["id"])
                p = shot_file(g, b.get("f", "")) if g else None
                if not p:
                    raise ValueError("Screenshot not found")
                ART_DIR.mkdir(parents=True, exist_ok=True)
                dest = ART_DIR / f"shot_{hashlib.sha1(str(p).encode()).hexdigest()[:12]}{p.suffix.lower()}"
                shutil.copy2(p, dest)
                locked = set(json.loads(g.get("locked") or "[]") or []) | {"hero"}
                db.update(g["id"], hero=str(dest), locked=json.dumps(sorted(locked)))
                return {"ok": True}
            if path == "/api/screens/folder":
                g = db.get(b["id"])
                p = shot_file(g, b.get("f", "")) if g else None
                if not p:
                    raise ValueError("Screenshot not found")
                subprocess.Popen(["xdg-open", str(p.parent)], start_new_session=True)
                return {"ok": True}
            if path == "/api/achievements/refresh":
                return {"changed": refresh_achievements(db)}
            if path == "/api/ra/connect":
                update_config(ra_user=(b.get("user") or "").strip(), ra_key=(b.get("key") or "").strip())
                if not b.get("user"):
                    return {"message": "RetroAchievements disconnected"}
                msg = ra_test()
                threading.Thread(target=lambda: refresh_achievements(db), daemon=True).start()
                return {"message": msg}
            if path == "/api/emulators/setup_all":
                return {"message": setup_all_emulators(db)}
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
                return cloud_start_uploading() if b.get("start") else cloud_upload()
            if path == "/api/cloud/download":
                if running_games(launcher):
                    raise RuntimeError("Close the game that's running first")
                return cloud_download(db)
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
