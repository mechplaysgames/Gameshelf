"""Gameshelf: Background jobs, upgrades between versions and the command line."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from gs_achievements import (refresh_achievements)
from gs_backup import (apply_pending, auto_backup)
from gs_util import (
    ACTIVE_PROFILE,
    APP,
    battery_saver_on,
    bug,
    DATA_DIR,
    edition,
    flatpaks,
    HERE,
    HOME,
    http_get,
    in_game_mode,
    load_config,
    log,
    LOG_FILE,
    notify,
    on_battery,
    on_deck_hardware,
    PORT,
    report,
    update_config,
    VERSION,
)
from gs_db import (DB, set_extra)
from gs_recover import (damage, open_library)
from gs_steam import (fill_steam_store_cache, owned_steam_appids, sync_steam)
from gs_sources import (Library, wait_for_drives)
from gs_watch import FolderWatcher
import gs_obs
from gs_obs import Recorder
from gs_pad import PadArrival, PadWatcher
from gs_view import running_games as _running_games, seen_games, starting_game
from gs_online import (DB_REF, game_extras, game_news, protondb_eligible, protondb_tier, steam_features)
from gs_metadata import (heal_missing_art, Metadata)
from gs_migrate import migrate
from gs_launch import (Launcher, Updater)
from gs_installs import (check_project_update, guess_repo)
from gs_system import (set_autostart)
from gs_wishlist import (wishlist_check)
from gs_profiles import (profiles)
from gs_playtime import (PlaytimeWatcher, weekly_recap)
from gs_cleanup import (DropFolder, hide_non_games, Sizes)
from gs_sharing import (ensure_app_files, PHONE, phone_cfg)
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
  gameshelf highlight  mark this moment in the OBS recording that's running (for a keyboard shortcut)
"""

SELFTEST_PAGES = ("/", "/couch", "/overlay", "/api/status", "/api/games", "/api/tools")


def selftest() -> int:
    """The updater runs this on a new version before switching to it, against a copy of your library and settings:
    the web server starts (no background jobs) and the main pages load. 0 = it works."""
    import urllib.request
    import gs_server  # noqa: PLC0415
    if os.environ.get("GAMESHELF_SELFTEST") != "1":
        print("selftest is run by the updater on a copy of your library")
        return 2
    db = DB()
    cfg = load_config()
    if cfg.get("meta_version") != VERSION:
        migrate(db, cfg.get("meta_version"), VERSION)        # the library upgrade this version would do
    launcher = Launcher(db)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db, Library(db), Metadata(db), launcher, Updater(launcher), Sizes(db)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    bad = []
    for page in SELFTEST_PAGES:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}{page}", headers={"X-Token": gs_server.TOKEN})
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
                if page.startswith("/api/"):
                    json.loads(body)
                elif b"<html" not in body[:2000].lower():
                    bad.append(f"{page}: not a page")
                for part in re.findall(rb'(?:src|href)="/([\w.-]+\.(?:js|css))', body) if page == "/" else []:     # its code and look
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/{part.decode()}", timeout=60) as r2:
                        if len(r2.read()) < 200:
                            bad.append(f"{part.decode()}: empty")
        except Exception as e:  # noqa: BLE001
            bad.append(f"{page}: {e}")
    srv.shutdown()
    bad += [f"{n}: missing" for n in gs_server.UI_PARTS if not (HERE / n).is_file()]
    if bad:
        print("; ".join(bad), file=sys.stderr)
        return 1
    print("ok")
    return 0


UPDATE_GRACE = 30 * 60      # a version that crashes within half an hour of being installed is put back


def rollback_after_crash(e: BaseException) -> bool:
    """Gameshelf failed to start right after an update: put the previous version back. True if it did."""
    import errno
    from gs_launch import PREVIOUS, previous_version, roll_back  # noqa: PLC0415
    if isinstance(e, OSError) and e.errno == errno.EADDRINUSE:
        return False                  # another Gameshelf is already running - not this version's fault
    if damage(e):
        return False                  # the library file is damaged: every version has that problem
    try:
        note = json.loads((DATA_DIR / "update.json").read_text())
    except (OSError, ValueError):
        return False
    if note.get("to") != VERSION or note.get("ok") or time.time() - float(note.get("time") or 0) > UPDATE_GRACE:
        return False
    if not previous_version(PREVIOUS):
        return False
    try:
        roll_back(f"{VERSION} didn't start: {e!r}")
    except Exception as e2:  # noqa: BLE001
        report("couldn't go back to the previous version:", e2)
        return False
    return True


def mark_update_ok(wait: float = 60):
    """This version has been running fine for a minute: an update to it is no longer put back automatically."""
    time.sleep(wait)
    f = DATA_DIR / "update.json"
    try:
        note = json.loads(f.read_text())
    except (OSError, ValueError):
        return
    if note.get("to") == VERSION and not note.get("ok"):
        note["ok"] = True
        f.write_text(json.dumps(note))


class Background(threading.Thread):
    """Slow, polite jobs: ProtonDB ratings for cards, disk sizes, wishlist price checks."""

    def __init__(self, db: "DB", sizes: Sizes, lib=None, launcher=None):
        super().__init__(daemon=True)
        self.db, self.sizes = db, sizes
        self.drop = DropFolder(db, lib, launcher) if lib and launcher else None
        now = time.time()
        self.next = {"protondb": now + 90, "wish": now + 150, "sizes": now + 240, "hltb": now + 400, "news": now + 600,
                     "nongames": now + 60, "drop": now + 20, "features": now + 700, "recap": now + 300,
                     "art": now + 45, "backup": now + 900, "restore": now + 120, "ach": now + 90}

    def heal_art(self):
        heal_missing_art(self.db)       # the art fetcher checks for work every minute

    def run(self):
        while True:
            time.sleep(30)
            now = time.time()
            for job, every, fn in (("protondb", 6 * 3600, self.protondb), ("wish", 12 * 3600, lambda: wishlist_check(self.db)),
                                   ("sizes", 24 * 3600, self.sizes.scan), ("hltb", 6 * 3600, self.hltb),
                                   ("news", 12 * 3600, self.news), ("nongames", 1800, lambda: hide_non_games(self.db)),
                                   ("drop", 30, lambda: self.drop and self.drop.tick()), ("features", 3 * 3600, self.features),
                                   ("recap", 3600, lambda: weekly_recap(self.db)),
                                   ("art", 1800, self.heal_art),
                                   ("backup", 6 * 3600, lambda: auto_backup(self.db)),
                                   ("restore", 900, lambda: apply_pending(self.db)),
                                   ("ach", 1800, lambda: refresh_achievements(self.db))):
                if now >= self.next[job]:
                    if job in ("protondb", "wish", "sizes", "hltb", "news", "features") and battery_saver_on() and on_battery():
                        self.next[job] = now + 600          # unplugged: try again in 10 minutes
                        continue
                    self.next[job] = now + every
                    try:
                        fn()
                    except Exception as e:  # noqa: BLE001
                        report(f"background {job}:", e)

    def hltb(self):
        n = 0
        for g in self.db.all("installed=1 AND hidden=0"):
            ex = json.loads(g.get("extra") or "{}")
            if n >= 60 or ex.get("hltb"):
                continue
            try:
                game_extras(self.db, g)
            except Exception as e:  # noqa: BLE001
                report("hltb:", g["title"], e)
            n += 1
            time.sleep(4)

    def features(self):
        n = 0
        for g in self.db.all("hidden=0"):
            if n >= 120 or not g.get("steam_appid") or g["source"] == "rom":
                continue
            if (json.loads(g.get("extra") or "{}").get("steamf") or {}).get("v", 1) >= 2:
                continue                  # (v2 adds partial controller support)
            try:
                d = http_get(f"https://store.steampowered.com/api/appdetails?appids={g['steam_appid']}&l=english", timeout=15)
                data = (d.get(str(g["steam_appid"])) or {}).get("data")
                set_extra(self.db, g["id"], steamf=steam_features(data) if data else {"features": [], "t": int(time.time())})
            except Exception as e:  # noqa: BLE001
                report("steam features:", g["title"], e)
            n += 1
            time.sleep(2)
        # controller support for games Steam's store doesn't cover: PCGamingWiki
        from gs_controllers import pcgw_controller  # noqa: PLC0415
        n = 0
        for g in self.db.all("hidden=0 AND installed=1"):
            if n >= 60 or g["source"] == "rom" or g.get("steam_appid"):
                continue
            ex = json.loads(g.get("extra") or "{}")
            if time.time() - (ex.get("pcgw_ctl") or {}).get("t", 0) < 60 * 86400:
                continue
            try:
                set_extra(self.db, g["id"], pcgw_ctl=pcgw_controller(g["title"]))
            except Exception as e:  # noqa: BLE001
                report("controller support:", g["title"], e)
                set_extra(self.db, g["id"], pcgw_ctl={"support": "unknown", "t": int(time.time())})
            n += 1
            time.sleep(2)

    def news(self):
        recent = [g for g in self.db.all("hidden=0") if g.get("steam_appid") and g.get("source") == "steam"
                  and ((g.get("last_played") or 0) > time.time() - 60 * 86400 or g.get("favorite"))]
        for g in sorted(recent, key=lambda g: -(g.get("last_played") or 0))[:40]:
            try:
                game_news(self.db, g, max_age=11 * 3600)
            except Exception as e:  # noqa: BLE001
                report("news:", g["title"], e)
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
                report("protondb:", g["title"], e)
            n += 1
            time.sleep(1.5)

# =========================================================================== #
# Entry points
# =========================================================================== #
def serve():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # a background job that crashes should say why in the log, with the full traceback
    threading.excepthook = lambda a: None if a.exc_type is SystemExit else \
        bug(f"background job {a.thread.name if a.thread else ''}", a.exc_value)
    for retired in ("gs_tools.py", "gs_insights.py", "gs_features.py", "gs_extras.py"):   # merged into others in 1.12.1
        try:
            (HERE / retired).unlink(missing_ok=True)
        except OSError:
            pass
    db, recovered = open_library(server_up)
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
    if cfg.get("meta_version") != VERSION:
        migrate(db, cfg.get("meta_version"), VERSION)
        update_config(meta_version=VERSION)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(db, lib, meta, launcher, updater, sizes))
    threading.Thread(target=mark_update_ok, daemon=True, name="update-ok").start()
    threading.Timer(3.0, lambda: prepare_window() and log("app window ready in the tray")).start()
    updater.start()
    Background(db, sizes, lib, launcher).start()
    threading.Thread(target=ensure_app_files, daemon=True).start()
    PHONE.setup(db, launcher)
    DB_REF[0] = db
    if (edition() == "deck" or on_deck_hardware()) and not cfg.get("deck_init"):
        try:
            log("Steam Deck setup:", deck_setup())
        except Exception as e:  # noqa: BLE001
            report("deck setup:", e)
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
                            set_extra(db, g["id"], gh_latest=info["latest"], gh_repo=ex.get("gh_repo") or info["repo"])
                    except Exception as e:  # noqa: BLE001
                        report("project check", g["title"], e)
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
                report("steam owned games:", e)
            time.sleep(12 * 3600)
    threading.Thread(target=steam_owned_names, daemon=True).start()
    log(f"{APP} {VERSION} on http://127.0.0.1:{PORT}")
    # the first scan waits (up to 2 minutes) for drives that mount a little after login
    def first_scan():
        wait_for_drives(db, load_config().get("folders"))
        lib.scan()
        if recovered:
            apply_pending(db)         # what the backup knows about the games that were just found
            launcher.note(recovered)
            notify("Gameshelf recovered your library", recovered)
        meta.start()
        def ge_proton():               # each new GE-Proton, before a game has to wait ~2 minutes to download it
            import gs_ge  # noqa: PLC0415
            while True:
                gs_ge.prefetch()
                time.sleep(6 * 3600)
        threading.Thread(target=ge_proton, daemon=True, name="ge-proton").start()
        try:                          # small copies of every cover, so the library and couch mode scroll lightly
            import gs_thumbs  # noqa: PLC0415
            gs_thumbs.tidy()
            games = sorted(db.all("cover IS NOT NULL AND cover != ''"), key=lambda g: (not g.get("installed"), g["title"]))
            gs_thumbs.maker().warm([g["cover"] for g in games], 360)
        except Exception as e:  # noqa: BLE001
            report("making small cover copies:", e)
        if not load_config().get("disc_ids_checked"):       # 1.24: once, now that every drive is there
            try:
                from gs_migrate import drop_misread_disc_ids  # noqa: PLC0415
                _n, complete = drop_misread_disc_ids(db)
                if complete:                  # a drive that isn't there yet: look again next start
                    update_config(disc_ids_checked=True)
            except Exception as e:  # noqa: BLE001
                report("checking learned disc IDs:", e)
    threading.Thread(target=first_scan, daemon=True).start()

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

    def rescan_now():
        # a game was added to (or removed from) one of your folders: scan as soon as any running scan is done
        for _ in range(120):
            if not lib.status.get("scanning"):
                break
            time.sleep(1)
        log("folder watcher: something changed in your game folders - rescanning")
        lib.scan(); meta.wake.set()
    if load_config().get("watch_folders", True):
        FolderWatcher(rescan_now).start()
    try:
        from gs_tuning import keep_existing_games_in_shared_prefix  # noqa: PLC0415
        kept = keep_existing_games_in_shared_prefix(db)
        if kept:
            log(f"per-game Wine prefixes: {kept} Windows games you've already played keep the shared one")
    except Exception as e:  # noqa: BLE001
        log("per-game prefixes:", repr(e))
    # OBS recording for games you switched it on for
    Recorder(db, lambda: seen_games(launcher), launcher.note, starting=lambda: starting_game(launcher)).start()
    ocfg = load_config()
    arrival = None
    if not in_game_mode():           # Game Mode is already a couch view
        def couch_ok() -> bool:      # switched on (checked each time, so the setting works right away), nothing being played
            return load_config().get("couch_on_controller", True) and not _running_games(launcher)
        arrival = PadArrival(lambda: open_window(couch=True), should_open=couch_ok).start()
    overlay_on = ocfg.get("overlay", True)
    if overlay_on or arrival:
        # reads the controllers: hold Select + Start in a game for the overlay (resume / quit / back to Gameshelf), and
        # the first press after 5 quiet minutes opens couch mode (receivers keep a controller "connected" while it's off)
        PadWatcher(open_overlay if overlay_on else (lambda: None),
                   should_listen=lambda: overlay_on and bool(_running_games(launcher)),
                   combo=ocfg.get("overlay_combo", "select+start"), hold=float(ocfg.get("overlay_hold", 1.0)),
                   on_wake=arrival.wake if arrival else None).start()
    if ocfg.get("highlight_combo", "select+rb"):
        def mark():                  # marks the moment in the recording; nothing pops up, or it would be in the video
            gs_obs.CURRENT.highlight()
        PadWatcher(mark, should_listen=lambda: bool(gs_obs.CURRENT and gs_obs.CURRENT.status.get("recording")),
                   combo=ocfg.get("highlight_combo", "select+rb"), hold=0.3).start()
    from gs_discord import Presence  # noqa: PLC0415
    Presence(db, lambda: _running_games(launcher)).start()
    srv.serve_forever()


def server_up() -> bool:
    try:
        return bool(http_get(f"http://127.0.0.1:{PORT}/api/ping", timeout=1).get("ok"))
    except Exception:  # noqa: BLE001
        return False


FIREFOX_PREFS = """// Gameshelf's own Firefox profile: shows Gameshelf as an app window (no tabs or address bar)
user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);
user_pref("browser.tabs.inTitlebar", 0);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("startup.homepage_welcome_url", "");
user_pref("startup.homepage_welcome_url.additional", "");
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);
user_pref("browser.startup.firstrunSkipsHomepage", true);
user_pref("trailhead.firstrun.didSeeAboutWelcome", true);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("browser.tabs.warnOnClose", false);
user_pref("browser.warnOnQuit", false);
user_pref("browser.link.open_newwindow.override.external", 1);
user_pref("browser.translations.automaticallyPopup", false);
user_pref("extensions.pocket.enabled", false);
"""
FIREFOX_CSS = """/* Gameshelf app window: hide everything but the page */
#TabsToolbar, #nav-bar, #PersonalToolbar, #titlebar, #sidebar-box, #sidebar-header, .browserSidebarContainer > .sidebar-splitter,
#tabbrowser-tabs, #toolbar-menubar, #sidebar-main { visibility: collapse !important; }
"""


def firefox_profile(d: Path) -> Path:
    """A separate Firefox profile set up as an app window, so Gameshelf never opens in (or as a tab of) your own browser."""
    (d / "chrome").mkdir(parents=True, exist_ok=True)
    for f, text in ((d / "user.js", FIREFOX_PREFS), (d / "chrome/userChrome.css", FIREFOX_CSS)):
        if not f.exists() or f.read_text() != text:
            f.write_text(text)
    return d


def window_command(url: str, couch: bool = False) -> list[str]:
    """How to show Gameshelf as its own window: a Chromium-family browser in app mode if there is one,
    otherwise Firefox with Gameshelf's own app-style profile, otherwise (last resort) your default browser."""
    size = "1280,800" if on_deck_hardware() else "1440,900"
    flags = [f"--app={url}", "--class=Gameshelf", "--name=Gameshelf", f"--window-size={size}"] + (["--start-fullscreen"] if couch else [])
    for exe in ("chromium-browser", "chromium", "google-chrome-stable", "google-chrome", "brave-browser", "brave", "microsoft-edge",
                "vivaldi-stable", "vivaldi"):
        if shutil.which(exe):
            return [exe, *flags, f"--user-data-dir={DATA_DIR / 'browser-profile'}"]
    fp = flatpaks()
    for app in ("org.chromium.Chromium", "com.google.Chrome", "io.github.ungoogled_software.ungoogled_chromium",
                "com.brave.Browser", "com.microsoft.Edge", "com.vivaldi.Vivaldi"):
        if app in fp:     # own profile inside the app's sandbox, so it doesn't hand off to an open browser window
            return ["flatpak", "run", app, *flags, f"--user-data-dir={HOME / '.var/app' / app / 'data/gameshelf-profile'}"]
    # no --new-window: if Gameshelf's Firefox window is already open, the page loads there instead of a second window
    ff = ["--name", "Gameshelf", "--class", "Gameshelf"] + (["--kiosk"] if couch else [])
    for app in ("org.mozilla.firefox", "io.gitlab.librewolf-community", "net.waterfox.waterfox"):
        if app in fp:     # the profile lives in the app's own folder, which its sandbox can always reach
            prof = firefox_profile(HOME / ".var/app" / app / "data/gameshelf-profile")
            return ["flatpak", "run", app, "--profile", str(prof), *ff, url]
    for exe in ("firefox", "librewolf", "waterfox"):
        if shutil.which(exe):
            return [exe, "--profile", str(firefox_profile(DATA_DIR / "firefox-profile")), *ff, url]
    return ["xdg-open", url]


DESKTOP_APP = DATA_DIR / "desktop/Gameshelf.AppImage"


def desktop_app_command(url: str, couch: bool = False) -> list[str] | None:
    """Gameshelf's own app window (downloaded by the updater), unless it's switched off or it failed to start before."""
    cfg = load_config()
    if cfg.get("desktop_app") is False or not DESKTOP_APP.exists() or not os.access(DESKTOP_APP, os.X_OK):
        return None
    if (DATA_DIR / "desktop/failed").exists():
        return None
    return [str(DESKTOP_APP), f"--url={url}"] + (["--couch"] if couch else [])


def prepare_window():
    """At start-up: open Gameshelf's app window hidden in the tray, so opening Gameshelf or couch mode later just shows
    it (no waiting for it to start). Only with a version of the window that understands --hidden."""
    if in_game_mode() or load_config().get("window_ready", True) is False:
        return False
    try:
        caps = json.loads((DATA_DIR / "desktop/caps.json").read_text())
    except (OSError, ValueError):
        return False
    app = desktop_app_command(f"http://127.0.0.1:{PORT}/")
    if not app or not caps.get("hidden"):
        return False
    subprocess.Popen(app + ["--hidden"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def open_overlay():
    """Show the in-game overlay on top of the game (needs Gameshelf's app window)."""
    app = desktop_app_command(f"http://127.0.0.1:{PORT}/")
    if app and PORT == 8766:
        app = app[:1]           # no address: given one, the window leaves couch mode for the library (8766 is its default)
    if not app:
        log("overlay: Gameshelf's app window isn't installed, so the overlay can't open")
        return False
    subprocess.Popen(app + ["--overlay"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def open_window(couch=False):
    couch = couch or in_game_mode()
    q = [x for x in (("couch=1" if couch else ""), ("deck=1" if edition() == "deck" or on_deck_hardware() else "")) if x]
    url = f"http://127.0.0.1:{PORT}/" + ("?" + "&".join(q) if q else "")
    app = desktop_app_command(f"http://127.0.0.1:{PORT}/couch" if couch else url, couch)
    if app:
        p = subprocess.Popen(app, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            rc = p.wait(timeout=4)          # still running after 4 s: the window is up
        except subprocess.TimeoutExpired:
            return p
        if rc == 0:                         # it handed over to the window that was already open
            return p
        err = (p.stderr.read() or b"").decode(errors="replace")[-400:] if p.stderr else ""
        log(f"Gameshelf's app window didn't start (exit {rc}): {err.strip()} - using the browser window instead")
        (DATA_DIR / "desktop/failed").write_text(err)
    cmd = window_command(url, couch)
    if cmd[0] == "xdg-open":
        log("no Chromium-family browser or Firefox found - opening Gameshelf in the default browser")
    return subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else "open"
    if cmd == "serve":
        try:
            return serve()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:
            if rollback_after_crash(e):        # a fresh update that won't start: run the previous version instead
                log("starting the previous version")
                os.execv(sys.executable, [sys.executable, str(HERE / "gameshelf.py"), "serve"])
            raise
    if cmd == "selftest":
        return selftest()
    if cmd == "scan":
        lib = Library(open_library(server_up)[0]); lib.scan(); apply_pending(lib.db)
        print(json.dumps(lib.status, indent=2))
        return 0
    if cmd == "launch" and len(argv) > 1:
        # used by Steam shortcuts: start the game and stay alive until it exits (so Steam/Game Mode tracks it)
        db, recovered = open_library(server_up); L = Launcher(db)
        if recovered:                 # its games are found again first
            Library(db).scan(); apply_pending(db)
            notify("Gameshelf recovered your library", recovered)
        try:
            L.launch(argv[1])
        except Exception as e:  # noqa: BLE001
            print(e); subprocess.run(["notify-send", APP, str(e)]) if shutil.which("notify-send") else None
            return 1
        p = getattr(L, "last_proc", None)
        if p:
            p.wait()
            if getattr(L, "waiter", None):
                L.waiter.join(120)      # let play time, saves and Proton bookkeeping finish
        return 0
    if cmd == "background":       # started at login: run the service, no window
        if server_up():
            return 0
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([sys.executable, str(HERE / "gameshelf.py"), "serve"],
                         stdout=open(LOG_FILE, "a"), stderr=subprocess.STDOUT, start_new_session=True)
        return 0
    if cmd == "highlight":           # for a keyboard shortcut: marks this moment in the recording that's running
        try:
            base = f"http://127.0.0.1:{PORT}"
            tok = re.search(r'const TOKEN = "([^"]+)"', http_get(base + "/overlay", timeout=5, raw=True).decode())
            req = urllib.request.Request(base + "/api/highlight", data=b"{}", headers={"X-Token": tok.group(1) if tok else ""})
            with urllib.request.urlopen(req, timeout=8) as r:
                print(json.loads(r.read()).get("message"))
            return 0
        except urllib.error.HTTPError as e:
            print(json.loads(e.read() or b"{}").get("error", e))
        except (OSError, ValueError) as e:
            print("Gameshelf isn't running:", e)
        return 1
    if cmd == "sync-steam":
        print(json.dumps(sync_steam(open_library(server_up)[0]), indent=2))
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
