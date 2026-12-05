"""Gameshelf: Background jobs and the command-line entry points."""

from __future__ import annotations

from http.server import ThreadingHTTPServer
from pathlib import Path
import json
import shutil
import subprocess
import sys
import threading
import time

from gs_util import (
    ACTIVE_PROFILE,
    APP,
    battery_saver_on,
    DATA_DIR,
    edition,
    flatpaks,
    HERE,
    HOME,
    http_get,
    in_game_mode,
    is_port,
    load_config,
    log,
    LOG_FILE,
    on_battery,
    on_deck_hardware,
    PORT,
    update_config,
    VERSION,
)
from gs_db import (DB)
from gs_sources import (fill_steam_store_cache, import_lutris, Library, owned_steam_appids)
from gs_metadata import (Metadata)
from gs_launch import (Launcher, Updater, vtuple)
from gs_tools import (check_project_update, guess_repo, PlaytimeWatcher, sync_steam)
from gs_system import (set_autostart)
from gs_insights import (game_extras, protondb_eligible, protondb_tier, set_extra, Sizes, wishlist_check)
from gs_features import (ensure_app_files, game_news, PHONE, phone_cfg)
from gs_extras import (DB_REF, DropFolder, hide_non_games, profiles, steam_features, weekly_recap)
from gs_deck import (add_gameshelf_to_steam, deck_setup)
from gs_server import (make_handler)


USAGE = """\
Gameshelf - one library for every game on your PC.

Finds games automatically from Steam, Heroic (Epic / GOG / Amazon), Lutris, your own game
folders (Windows .exe games, native Linux games, AppImages, recomps) and ROM folders, then
fills in covers, artwork and info. Click Play and it launches the right way for each one.

  gameshelf            open the library window (starts the background service if needed)
  gameshelf serve      run the background service in the foreground (for debugging)
  gameshelf scan       rescan all sources once and exit
"""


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
        subprocess.Popen([sys.executable, str(HERE / "gameshelf.py"), "serve"],
                         stdout=open(LOG_FILE, "a"), stderr=subprocess.STDOUT, start_new_session=True)
        return 0
    if cmd == "sync-steam":
        print(json.dumps(sync_steam(DB()), indent=2))
        return 0
    if cmd in ("open", "--open"):
        couch = "--couch" in argv
        if not server_up():
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([sys.executable, str(HERE / "gameshelf.py"), "serve"],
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
        print(USAGE)
        return 0
    print(f"unknown command {cmd!r}\n{USAGE}")
    return 1
