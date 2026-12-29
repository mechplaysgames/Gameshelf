"""Clicks through the real pages in a real browser (headless Chromium, through Playwright).

Needs: pip install playwright && playwright install chromium. Without them these tests are skipped, except where
GAMESHELF_BROWSER=1 is set (GitHub sets it before every release): then a missing browser is a failure.
A failing check leaves a picture of the page in browser-failures/.
"""
import hashlib
import json
import os
import re
import struct
import tempfile
import threading
import time
import unittest
import zlib
from datetime import date, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import _env
import gs_displays
import gs_server
import gs_sharing
import gs_util
from gs_db import DB, set_extra
from gs_launch import Launcher, Updater
from gs_metadata import Metadata
from gs_sources import G, Library

MUST = _env.REAL_ENV.get("GAMESHELF_BROWSER") == "1"
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

TITLES = ["Jak and Daxter: The Precursor Legacy", "Jak II", "Jak 3", "Sly Cooper (PC Port)", "Sly 2 - Band of Thieves",
          "TimeSplitters 2 (PC Port)", "TimeSplitters - Future Perfect", "Ratchet & Clank (PC Port)", "Ratchet & Clank - Going Commando",
          "Van Helsing", "The Bouncer", "The Mark of Kri", "Spyro the Dragon", "Spyro Reignited Trilogy"]

# a pretend controller: the test sets window.__b[button] to press it
PAD = """window.__b=[];const P={id:'Test pad (Vendor: 045e Product: 028e)',index:0,mapping:'standard',connected:true,timestamp:1,axes:[0,0,0,0],
get buttons(){return Array.from({length:17},(_,i)=>({pressed:!!window.__b[i],value:+!!window.__b[i]}))}};
navigator.getGamepads=()=>[P];document.hasFocus=()=>true;"""


def png(path: Path, rgb, w=60, h=90) -> Path:
    raw = (b"\0" + bytes(rgb) * w) * h
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))   # noqa: E731
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def serve(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, f"http://127.0.0.1:{s.server_address[1]}"


class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not sync_playwright:
            if MUST:
                raise RuntimeError("Playwright isn't installed")
            raise unittest.SkipTest("Playwright isn't installed")
        with mock.patch.dict(os.environ, _env.REAL_ENV, clear=True):          # your real home folder, where the browser is
            cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:  # noqa: BLE001 - its browser isn't downloaded
            if MUST:
                raise
            raise unittest.SkipTest("no browser for Playwright: " + str(e)[:120]) from e
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="gameshelf-browser-"))
        old = gs_util.CONFIG_FILE.read_text() if gs_util.CONFIG_FILE.exists() else None
        gs_util.CONFIG_FILE.unlink(missing_ok=True)
        self.addCleanup(lambda: gs_util.CONFIG_FILE.write_text(old) if old else gs_util.CONFIG_FILE.unlink(missing_ok=True))
        offline = mock.patch.dict(os.environ, {"https_proxy": "http://127.0.0.1:9"})     # no real websites from here
        offline.start()
        self.addCleanup(offline.stop)
        self.now = int(time.time())
        gs_server.GAMES_CACHE.clear()          # by library version, and every test has a library of its own
        self.db = DB(self.dir / "library.db")
        self.launcher = Launcher(self.db)
        for i in range(60):
            g = G("manual", str(i), TITLES[i] if i < len(TITLES) else f"Sample Game {i}", store="Recomp Library" if i % 2 else "Emulated",
                  platform="PC" if i % 2 else "PlayStation 2", launch={"type": "command", "command": "true"}, path=f"/g/x{i}", added_at=i)
            g["installed"] = 1
            self.db.insert(g)
            self.db.update(g["id"], count_play=False, cover=str(png(self.dir / f"{i}.png", (i * 47 % 200 + 30, i * 83 % 200 + 20, i * 29 % 200 + 30))),
                           meta="ok", playtime=i * 7, last_played=1766000000 + i)
        gs_util.update_config(welcomed=True)
        up = Updater(self.launcher)
        up.check = lambda *a, **k: up.state
        srv, self.url = serve(gs_server.make_handler(self.db, Library(self.db), Metadata(self.db), self.launcher, up))
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        self.errors, self.asked = [], []
        self.cx = self.browser.new_context(viewport={"width": 1500, "height": 900}, accept_downloads=True)
        self.addCleanup(self.cx.close)
        self.pg = self.page(self.cx)

    def page(self, cx):
        pg = cx.new_page()
        pg.set_default_timeout(15000)
        pg.on("pageerror", lambda e: self.errors.append(str(e)[:300]))
        pg.on("dialog", lambda d: (self.asked.append(d.message), d.accept()))
        return pg

    def tearDown(self):
        failed = getattr(self._outcome, "result", None)
        bad = failed and any(t is self or getattr(t, "test_case", None) is self for t, _ in [*failed.failures, *failed.errors])
        if bad or self.errors:
            out = _env.REPO / "browser-failures"
            out.mkdir(exist_ok=True)
            for i, p in enumerate(self.cx.pages):
                p.screenshot(path=str(out / f"{self._testMethodName}-{i}.png"))
        self.assertEqual(self.errors, [], "errors on the page")

    # ---- helpers
    def until(self, what, why=""):
        """Wait until what() is true: pages answer in their own time, and GitHub's machines are slow."""
        end = time.time() + 10
        while True:
            v = what()
            if v:
                return v
            if time.time() > end:
                try:
                    self.pg.screenshot(path=str(self.dir / "fail.png"))
                    out = _env.REPO / "browser-failures"
                    out.mkdir(exist_ok=True)
                    (out / f"{self._testMethodName}.png").write_bytes((self.dir / "fail.png").read_bytes())
                finally:
                    self.fail(f"didn't happen: {why}")
            self.pg.wait_for_timeout(50)

    def js(self, code, pg=None):
        return (pg or self.pg).evaluate(code)

    def open(self, view="all"):
        self.pg.goto(self.url)
        self.pg.wait_for_function("window.S === undefined ? typeof S !== 'undefined' && S.games && S.version : true")
        if view:
            self.js(f"setView({{kind:{json.dumps(view)}}})")
            self.pg.wait_for_selector("#grid .card")

    def game(self, i):
        self.js(f"void openGame('manual:{i}')")
        self.until(lambda: self.js(f"S.cur && S.cur.id === 'manual:{i}' && $('#detail').classList.contains('show')"), "the game's page opens")

    def settings(self):
        self.js("void openSettings()")
        self.pg.wait_for_selector("#setsaved", state="attached")
        self.until(lambda: self.js("!!S._setWas"), "settings are ready")

    def cfg(self):
        return gs_util.load_config()

    def extra(self, i):
        return json.loads(self.db.get(f"manual:{i}")["extra"] or "{}")

    def seed(self):
        for i, t in enumerate(TITLES):
            self.db.update(f"manual:{i}", count_play=False, title=t, release=str(1998 + i), status=["", "playing", "backlog", "beaten"][i % 4],
                           last_played=self.now - 3600 - i * 90000 if i % 3 else 0, playtime=i * 50 if i % 3 else 0,
                           genres="Platformer" if i < 9 else "Action")
        set_extra(self.db, "manual:1", record={"on": True, "series": "Jak II", "profile": ""}, recordings=[{"file": "/v/a.mkv", "time": self.now, "minutes": 3}],
                  launches=[{"start": self.now, "code": 0, "seconds": 600}], last_exit={"code": 0, "seconds": 600, "time": self.now})

    # ---- the main page
    def test_a_pc_games_page_tells_the_truth_about_its_saves(self):
        said = {"last": 0, "known": False, "empty": False}
        old = [{"id": "backup-1", "time": self.now - 60, "game": ""}, {"id": "backup-1", "time": self.now - 90000, "game": "Old <b>'Name'"}]
        with mock.patch.object(gs_server, "ludusavi_cmd", return_value=["ludusavi"]), mock.patch.object(gs_server, "save_status", side_effect=lambda *a: dict(said)), \
                mock.patch.object(gs_server, "list_backups", return_value=old), mock.patch.object(gs_server, "save_backup", return_value="Saves backed up"), \
                mock.patch.object(gs_server, "restore_backup_from", return_value="Saves put back") as put_back:
            self.open()
            self.game(1)
            self.pg.click('.gtabs [data-t="saves"]')
            line = lambda: self.pg.text_content("#pcstat")   # noqa: E731
            self.until(lambda: line() == "Not backed up: Ludusavi doesn't know this game", "it says there are no backups")
            said.update(last=self.now, known=True)
            self.js("void backup(false)")
            self.until(lambda: line().startswith("Last backup: "), "a backup shows right away")
            self.js("void pcSaves()")
            self.pg.wait_for_selector("#pcsaves button")
            self.assertIn("backed up as “Old <b>'Name'”", self.pg.text_content("#pcsaves"))
            self.pg.locator("#pcsaves button").nth(1).click()
            self.until(lambda: put_back.called, "the one you picked is put back")
            self.assertEqual(put_back.call_args.args[1:3], ("backup-1", "Old <b>'Name'"))

    def test_welcome_then_home(self):
        self.seed()
        gs_util.CONFIG_FILE.unlink(missing_ok=True)
        gs_util.update_config(library_created=self.now)
        self.open(None)
        self.pg.wait_for_selector("#welc")
        self.pg.click("#sheet footer .primary")
        self.until(lambda: self.cfg().get("welcomed"), "the welcome is remembered")
        self.pg.reload()
        self.pg.wait_for_selector(".homehero")
        self.assertEqual(self.pg.locator("#modal.show").count(), 0)
        self.pg.locator('.strip[data-k="new"] .card').first.focus()
        self.pg.keyboard.press("ArrowRight")
        self.assertEqual(self.js("[...document.activeElement.parentNode.children].indexOf(document.activeElement)"), 1)

    def test_scroll_menu_and_undo(self):
        self.seed()
        self.open()
        self.js("$('#main').scrollTop=700; setView({kind:'fav'})")
        self.js("setView({kind:'all'})")
        self.until(lambda: self.js("$('#main').scrollTop") == 700, "the scroll position is remembered")
        self.js("$('#main').scrollTop=0")
        c = self.pg.locator("#grid .card").first
        gid = c.get_attribute("data-id")
        was = self.db.get(gid)["status"]
        c.click(button="right")
        self.pg.click('.ctx [data-s="dropped"]')
        self.until(lambda: self.db.get(gid)["status"] == "dropped", "status from the right-click menu")
        self.pg.click("#toast button")
        self.until(lambda: self.db.get(gid)["status"] == was, "undo")
        c = self.pg.locator("#grid .card").nth(3)
        gid = c.get_attribute("data-id")
        c.focus()
        self.pg.keyboard.press("ContextMenu")
        self.pg.wait_for_selector(".ctx")
        self.pg.keyboard.press("Escape")
        self.until(lambda: self.js("document.activeElement.dataset.id") == gid, "focus goes back to the card")
        c.click(button="right")
        self.pg.click('.ctx [data-k="hide"]')
        self.until(lambda: self.db.get(gid)["hidden"] == 1, "hidden")
        self.until(lambda: self.js("!!S._undo"), "the page can undo it")      # not just any Undo button: the last one may still be fading out
        self.js("document.activeElement.blur()")
        self.pg.keyboard.press("Control+z")
        self.until(lambda: self.db.get(gid)["hidden"] == 0, "Ctrl+Z brings it back")

    def test_hide_beaten_on_one_shelf(self):
        for i in range(6):
            self.db.update(f"manual:{i}", count_play=False, status="beaten" if i < 2 else "", collections=json.dumps(["Optimized"] if i < 4 else ["Other"]), genres="Action")
        self.db.update("manual:4", count_play=False, status="beaten")
        self.open()
        go = lambda kind, val: self.js(f"setView({json.dumps({'kind': kind, 'val': val, 'label': val})})")   # noqa: E731
        cards = lambda: self.pg.locator("#grid .card").count()   # noqa: E731
        side = lambda name: self.pg.locator("#side .nav", has_text=name).first.locator("small").text_content()   # noqa: E731
        go("coll", "Optimized")
        self.until(lambda: cards() == 4, "every game on the shelf")
        self.pg.click("#beatenbtn")
        self.until(lambda: cards() == 2, "the beaten ones are hidden")
        self.assertEqual((self.pg.text_content("#beatenbtn"), side("Optimized"), side("Other")), ("✔ Show beaten (2)", "2", "2"))
        self.until(lambda: self.cfg()["ui"]["beaten"] == {"coll:Optimized": True}, "saved")
        go("coll", "Other")
        self.until(lambda: cards() == 2, "another shelf still shows its beaten game")
        self.assertEqual(self.pg.text_content("#beatenbtn"), "✔ Hide beaten")
        self.pg.reload()
        self.until(lambda: self.js("!!(S.games && S.settings)"), "loaded again")
        go("coll", "Optimized")
        self.until(lambda: cards() == 2, "remembered")
        self.pg.click("#beatenbtn")
        self.until(lambda: cards() == 4, "and back")
        self.js("toggleBeaten(true)")                            # the switch in the sidebar: everywhere, also on shelves it used to skip
        self.until(lambda: cards() == 2, "hidden everywhere")
        self.until(lambda: self.cfg()["ui"]["beaten"] == {} and self.cfg()["hide_beaten"] is True, "choices per shelf are cleared")
        go("genre", "Action")
        self.until(lambda: self.js("visible().every((g) => g.status !== 'beaten')"), "genres too")
        go("status", "beaten")
        self.until(lambda: cards() == 3, "the Beaten shelf keeps them")
        self.assertFalse(self.pg.is_visible("#beatenbtn"))

    def test_select_several(self):
        self.open()
        self.pg.click("#selbtn")
        c = self.pg.locator("#grid .card")
        c.nth(1).click()
        c.nth(5).click(modifiers=["Shift"])
        self.pg.select_option("#bulk select", "beaten")
        self.until(lambda: sum(g["status"] == "beaten" for g in self.db.all()) == 5, "status on five games")
        self.pg.fill("#bulk input", "My Set")
        self.pg.keyboard.press("Enter")
        self.until(lambda: sum("My Set" in (g["collections"] or "") for g in self.db.all()) == 5, "collection on five games")
        self.pg.click("#bulk .primary")
        self.until(lambda: self.pg.locator("body.selecting").count() == 0, "done selecting")

    def test_list_groups_and_smart_collections(self):
        self.seed()
        self.open()
        self.pg.click("#layoutbtn")
        times = "[...document.querySelectorAll('.lcard')].map(x=>S.games.find(g=>g.id===x.dataset.id).playtime)"
        self.pg.click('.lhead button:has-text("Played")')
        self.until(lambda: (a := self.js(times)) and a == sorted(a, reverse=True), "sorted by play time")
        self.pg.click('.lhead button:has-text("Played")')
        self.until(lambda: (a := self.js(times)) == sorted(a), "and the other way round")
        self.pg.locator(".lcard").nth(2).focus()
        self.pg.keyboard.press("ArrowDown")
        self.assertEqual(self.js("document.activeElement.dataset.i"), "3")
        self.pg.select_option("#group", "series")
        self.until(lambda: any("Jak" in x for x in self.js("[...document.querySelectorAll('.gsep')].map(x=>x.innerText)")), "grouped by series")
        self.pg.click("#layoutbtn")
        self.pg.select_option("#group", "")
        self.pg.fill("#q", "backlog platformer")
        self.until(lambda: 0 < self.pg.locator("#grid .card").count() < 10, "searched")
        n = self.pg.locator("#grid .card").count()
        self.pg.click("#smartctl button")
        self.pg.wait_for_selector("dialog.ask")
        self.pg.keyboard.press("Enter")
        self.until(lambda: [x["q"] for x in self.cfg().get("smart") or []] == ["backlog platformer"], "saved")
        self.db.update("manual:0", status="backlog")
        self.until(lambda: self.pg.locator("#grid .card").count() == n + 1, "stays up to date")
        self.pg.click('#smartctl button:has-text("Remove")')
        self.until(lambda: not self.cfg().get("smart"), "removed")
        self.pg.click("#toast button")
        self.until(lambda: len(self.cfg().get("smart") or []) == 1, "undo")

    def test_command_bar_and_shortcuts(self):
        self.seed()
        self.open()
        self.pg.keyboard.press("Control+k")
        self.pg.keyboard.type("van")
        self.pg.keyboard.press("Control+Enter")
        self.until(lambda: self.js("S.cur && S.cur.title") == "Van Helsing", "opens the game's page")
        self.js("closeDetail()")
        self.pg.keyboard.press("Control+k")
        self.pg.keyboard.type("reduce mo")
        self.pg.keyboard.press("Enter")
        self.pg.wait_for_selector(".tab.on:has-text('Look')")
        self.pg.click('.theme[data-t="ocean"]')
        self.until(lambda: (self.cfg().get("ui") or {}).get("theme") == "ocean", "theme saved")
        self.pg.click("#sheet footer .primary")
        self.pg.keyboard.press("Control+k")
        self.pg.keyboard.type("disc ch")
        self.pg.keyboard.press("Enter")
        self.until(lambda: "Disc check" in self.pg.inner_text("#vtitle"), "opens a page")
        self.js("document.activeElement.blur()")
        self.pg.keyboard.press("?")
        self.pg.wait_for_selector(".keys")

    def test_every_page_opens(self):
        self.seed()
        self.open()
        for v in ("home", "stats", "year", "storage", "recomps", "dups", "plan", "discs", "wishlist", "health"):
            with self.subTest(page=v):
                self.js(f"setView({{kind:'page',val:{json.dumps(v)},label:'x'}})")
                self.until(lambda: self.js("!!$('#grid .page') && !/^\\s*Loading/.test($('#grid').innerText)"), v)
                self.assertNotRegex(self.pg.inner_text("#grid"), r"is not (defined|a function)|Cannot read")
                self.assertNotIn("undefined", self.pg.inner_text("#grid"))

    def test_small_windows(self):
        self.open()
        for w in (800, 520):
            self.pg.set_viewport_size({"width": w, "height": 900})
            self.until(lambda: self.js("document.querySelector('.top [title=Settings]').getBoundingClientRect().right <= innerWidth"), f"settings fits at {w}")
        self.pg.click("#menubtn")
        self.pg.wait_for_selector("#side.open")
        self.pg.click('#side .nav:has-text("Favorites")')
        self.until(lambda: self.pg.locator("#side.open").count() == 0, "the drawer closes")

    # ---- a game's page
    def test_game_page_tabs_edit_and_notes(self):
        self.seed()
        self.open()
        self.game(1)
        for t in ("settings", "saves", "history"):
            self.pg.click(f'.gtabs [data-t="{t}"]')
            self.assertTrue(self.js("document.querySelectorAll('.gpanel.show h5').length"), t)
        self.pg.click('.gtabs [data-t="saves"]')
        self.pg.uncheck("#rec_on")
        self.until(lambda: not self.extra(1).get("record", {}).get("on"), "recording off")
        self.assertEqual(self.js("S.gtab"), "saves")
        self.pg.click('.actions button:has-text("Edit")')
        self.pg.fill("#e_title", "Changed")
        self.pg.keyboard.press("Escape")
        self.until(lambda: self.asked, "asks before losing what you typed")
        self.game(7)
        self.pg.fill("#notes", "a")
        self.until(lambda: self.extra(7).get("notes") == "a", "notes save themselves")
        self.pg.fill("#notes", "b")
        self.game(8)
        self.until(lambda: self.extra(7).get("notes") == "b", "...also when you go to another game")
        self.assertFalse(self.extra(8).get("notes"))
        self.pg.fill("#notes", "reload")
        self.pg.reload()
        self.until(lambda: self.extra(8).get("notes") == "reload", "...and when the page reloads")

    def test_correct_play_time(self):
        day = (date.today() - timedelta(days=3)).isoformat()
        self.db.c.execute("INSERT INTO play_log VALUES(?, 'manual:20', 1330)", (day,))
        self.db.c.execute("INSERT INTO play_log VALUES(?, 'manual:21', 45)", (day,))
        self.db.c.execute("UPDATE games SET playtime=1500 WHERE id='manual:20'")
        self.db.c.commit()
        mins = lambda: dict((g, m) for d, g, m in self.db.play_rows() if d == day)     # noqa: E731
        self.open()
        self.js("setView({kind:'page',val:'stats',label:'Play stats'})")
        self.pg.locator(".bcol.pick").nth(10).click()                       # three days ago in the 14-day chart
        self.pg.wait_for_selector(".ptrow .hm")
        row = self.pg.locator("#sheet .hm[data-i='0'] input")
        row.nth(0).fill("2")
        row.nth(1).fill("10")
        self.pg.click("#sheet footer .primary")
        self.until(lambda: mins() == {"manual:20": 130, "manual:21": 45}, "the day is corrected")
        self.assertEqual(self.db.get("manual:20")["playtime"], 300)
        self.until(lambda: "2.9 hrs" in (self.pg.locator(".bcol.pick").nth(10).get_attribute("title") or ""), "the chart follows")
        self.pg.click("#toast button")
        self.until(lambda: mins()["manual:20"] == 1330 and self.db.get("manual:20")["playtime"] == 1500, "undo")
        self.game(20)
        self.pg.click('[title="Correct play time"]')
        self.pg.locator("#sheet .hm[data-i='0'] input").nth(0).fill("0")
        total = "[...document.querySelectorAll('#pt_total input')].map(x=>+x.value)"
        self.assertEqual(self.js(total), [3, 0])                              # the total moves along: 25:00 less 22:00
        self.pg.locator("#pt_total input").nth(0).fill("5")
        self.pg.keyboard.press("Escape")
        self.until(lambda: self.asked, "asks before throwing it away")
        self.assertEqual(self.db.get("manual:20")["playtime"], 1500)

    def test_undo_button_and_focus(self):
        self.open()
        self.js("toast('Hidden',0,()=>{window.undone=1});toast('Launching…')")
        self.pg.click("#toast button")                                         # another message doesn't take it away
        self.until(lambda: self.js("window.undone") == 1, "undo")
        self.pg.click(".top [title=Settings]")
        self.pg.wait_for_selector("#setfind")
        for _ in range(40):
            self.pg.keyboard.press("Tab")
            self.assertTrue(self.js("document.activeElement===document.body||!!document.activeElement.closest('#modal')"))
        self.pg.keyboard.press("Escape")
        self.until(lambda: self.js("document.activeElement.title") == "Settings", "focus goes back")
        self.assertFalse(self.js("$('.app').inert"))

    # ---- settings
    def test_settings_save_themselves(self):
        self.open()
        self.settings()
        self.pg.fill("#setfind", "fps")
        self.pg.click("#setres button")
        self.until(lambda: self.js("document.activeElement.id") == "pd_fps", "jumps to the setting")
        self.pg.keyboard.type("141")
        self.pg.keyboard.press("Escape")
        self.until(lambda: (self.cfg().get("perf_defaults") or {}).get("fps_cap") == 141, "typed, then Esc")
        self.settings()
        self.pg.click('.tab:has-text("Updates")')
        self.pg.check("#s_test")
        self.until(lambda: self.cfg().get("test_updates") is True, "test versions on")

    def test_display_profiles(self):
        screens = [{"key": k, "name": k, "connector": c, "hz": hz, "width": 3840, "height": 2160} for k, c, hz in (("M32U", "DP-1", 144), ("LG TV", "HDMI-A-1", 120))]
        (self.dir / "sunshine.conf").write_text("")
        with mock.patch.object(gs_displays, "screens", lambda: screens), mock.patch.object(gs_displays, "SUNSHINE_CONF", (self.dir / "sunshine.conf",)):
            self.open()
            self.settings()
            self.pg.click('.tab:has-text("Displays")')
            self.pg.locator('[data-disp="M32U"] [data-f="fps_cap"]').fill("141")
            self.pg.locator('[data-disp="stream"] [data-f="hdr"]').select_option("off")
            self.until(lambda: set(self.cfg().get("displays") or {}) == {"M32U", "stream"}, "both saved")
            self.pg.keyboard.press("Escape")
            self.assertEqual(len(self.cfg()["displays"]), 2)

    def test_year_picture_and_rom_patch(self):
        for i in range(90):
            self.db.c.execute("INSERT INTO play_log VALUES(?,?,?)", ((date.today() - timedelta(days=i)).isoformat(), f"manual:{20 + i % 5}", 30 + i))
        self.db.c.commit()
        rom = self.dir / "roms/Game (Japan).gba"
        rom.parent.mkdir()
        rom.write_bytes(bytes(2000))
        g = G("rom", str(rom), "Game", store="Emulated", platform="Game Boy Advance", launch={"type": "rom", "platform": "gba", "file": str(rom)}, path=str(rom), added_at=9)
        g["installed"] = 1
        self.db.insert(g)
        self.db.update(g["id"], meta="ok")
        self.open()
        self.js("setView({kind:'page',val:'year',label:'Year'})")
        with self.pg.expect_download() as dl:
            self.pg.click('button:has-text("Save picture")')
        self.assertGreater(Path(dl.value.path()).stat().st_size, 20000)
        self.js(f"void openGame({json.dumps(g['id'])})")
        self.pg.click('.gtabs [data-t="settings"]')
        ips = self.dir / "English.ips"
        ips.write_bytes(b"PATCH\0\0\5\0\3abcEOF")
        with self.pg.expect_file_chooser() as fc:
            self.pg.click("#patchsec button")
        fc.value.set_files(str(ips))
        self.until(lambda: len(list(rom.parent.iterdir())) == 2, "a patched copy next to the game")
        self.assertEqual(rom.read_bytes(), bytes(2000))                        # the original stays as it was

    # ---- the other pages
    def test_couch_mode_with_a_controller(self):
        self.seed()
        self.db.update("manual:9", last_played=self.now)
        c = self.pg = self.page(self.cx)
        c.set_viewport_size({"width": 1920, "height": 1080})
        c.add_init_script(PAD)

        def press(i, ms=80):
            # down for ms and at least three frames, up for at least three: a busy machine draws slowly and would miss a quick tap
            c.evaluate("""async ([i, ms]) => { const frames = async (n) => { while (n--) await new Promise(requestAnimationFrame); };
                __b[i] = 1; await Promise.all([frames(3), new Promise((r) => setTimeout(r, ms))]);
                __b[i] = 0; await Promise.all([frames(3), new Promise((r) => setTimeout(r, 180))]); }""", [i, ms])
        c.goto(self.url + "/couch")
        c.wait_for_function("typeof S !== 'undefined' && typeof foc !== 'undefined' && S.view && document.querySelector('.card')")
        c.wait_for_timeout(600)
        press(5)                                   # RB: the library
        self.until(lambda: self.js("S.view") == "library", "library")
        self.js("setFocus($$('#scroll .grid .card')[2], true)")
        gid = self.js("foc.dataset.id")
        fav = self.db.get(gid)["favorite"]
        press(0, 700)                              # hold A: the game's menu
        c.wait_for_selector("#sheet.show")
        press(13)
        self.until(lambda: (self.js("foc.dataset.menu") or "").startswith("q-fav"), "down moves in the menu")
        press(0)
        self.until(lambda: self.db.get(gid)["favorite"] != fav, "favorite from the menu")
        self.until(lambda: self.js("foc && foc.dataset.id") == gid, "focus stays on the game")
        press(0, 100)
        self.until(lambda: self.js("S.view") == "game", "a short press opens it")
        press(1)
        self.until(lambda: self.js("S.view") == "library", "back")
        c.goto(self.url + "/overlay")
        c.wait_for_timeout(500)

    def couch(self, w, h, text="auto"):
        c = self.pg = self.page(self.cx)
        c.set_viewport_size({"width": w, "height": h})
        c.add_init_script(PAD + f"localStorage.setItem('couch_text', '{text}');")
        c.goto(self.url + "/couch")
        c.wait_for_function("typeof S !== 'undefined' && typeof foc !== 'undefined' && S.view && document.querySelector('.card')")
        return c

    def couch_games(self):
        self.seed()
        art = str(png(self.dir / "tall.png", (90, 60, 160), 600, 900))
        for i in range(60):
            self.db.update(f"manual:{i}", cover=art, description="A long story about a strange world. " * 20, favorite=int(i in (3, 5, 9)))

    def test_couch_play_button_is_always_on_screen(self):
        self.couch_games()
        for w, h, text in ((1280, 800, "auto"), (1280, 800, "xl"), (1920, 1080, "xl")):
            with self.subTest(size=(w, h, text)):
                c = self.couch(w, h, text)
                self.js("void openGame('manual:3')")
                c.wait_for_selector(".gp .side img")
                self.until(lambda: self.js("$('.gp .side img').complete && foc.dataset.act === 'play'"), "the page is ready")
                top, bottom, end = self.js("[foc.getBoundingClientRect().top, foc.getBoundingClientRect().bottom, $('#main').getBoundingClientRect().bottom]")
                self.assertGreater(top, 0)
                self.assertLessEqual(bottom, end)
                self.assertGreaterEqual(self.js("$('.gp .kicker').getBoundingClientRect().top - $('#main').getBoundingClientRect().top"), 0)

    def test_couch_browsing_keeps_your_place_and_says_which_game(self):
        self.couch_games()
        c = self.couch(1920, 1080)
        here = "foc.dataset.id + ' ' + foc.closest('.row').dataset.row"
        self.js("""void setFocus($$('.row').find((r) => r.dataset.row === 'Favorites').querySelectorAll('.card')[1], true)""")
        was, title = self.js(here), self.js("byId(foc.dataset.id).title")
        self.assertEqual(self.js("$('#info h1').textContent"), title)
        c.keyboard.press("Enter")
        self.until(lambda: self.js("S.view === 'game' && !!$('.gp')"), "its page")
        self.assertIsNone(self.js("document.body.dataset.info || null"))
        c.keyboard.press("Escape")
        self.until(lambda: self.js("S.view") == "home", "back home")
        self.assertEqual(self.js(here), was)                      # the row you came from, not the first one with this game
        c.keyboard.press("ContextMenu")
        c.wait_for_selector("#sheet.show")
        c.keyboard.press("Escape")
        self.assertEqual(self.js(here), was)                      # closing a menu too
        self.js("S.q = 'a'; setTab('search'); setFocus($$('.results .card').at(-1), true)")
        c.wait_for_timeout(500)
        self.assertLessEqual(self.js("foc.getBoundingClientRect().bottom"), self.js("$('#main').getBoundingClientRect().bottom"))
        self.assertGreater(self.js("(([a, b]) => b.getBoundingClientRect().left - a.getBoundingClientRect().right)($$('.results .card'))"), 5)
        self.js("setFocus($$('.results .card').filter((e) => e.offsetLeft === $('.results .card').offsetLeft).at(-1), true)")
        c.wait_for_timeout(400)
        c.keyboard.press("ArrowLeft")
        self.assertTrue(self.js("foc.classList.contains('key')"))      # and back to the keyboard

    def test_couch_text_size_launch_screen_and_dimming(self):
        self.couch_games()
        c = self.couch(1920, 1080)
        size = lambda: self.js("parseFloat(getComputedStyle($('#hints')).fontSize)")     # noqa: E731
        self.assertGreaterEqual(size(), 20)                       # bigger on a TV by itself
        self.js("powerMenu(); void menuAction('text', $('[data-menu=text]')); closeSheet()")
        self.assertLess(size(), 18)
        self.assertEqual(self.js("localStorage.getItem('couch_text')"), "normal")
        c.route("**/api/launch", lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "No such file"}'))
        self.js("void play('manual:3')")
        self.until(lambda: self.js("$('#toast').textContent") == "No such file", "it says why")
        self.assertFalse(self.js("launchOn()"))
        self.assertFalse(self.js("padBlocked"))
        c.unroute("**/api/launch")
        c.route("**/api/launch", lambda r: r.fulfill(content_type="application/json", body='{"result": "started"}'))
        self.js("void play('manual:3')")
        self.assertTrue(self.js("launchOn()"))
        self.assertEqual(self.js("""(() => { const out = [];
            S.running = [{ id: 'manual:3', waiting_for: 'GE-Proton11-5-x86_64' }]; checkLaunch(); out.push(launchOn(), $('#launch p').textContent.includes('GE-Proton11-5.'));
            S.running = [{ id: 'manual:3' }]; checkLaunch(); out.push(launchOn());
            S.running = []; checkLaunch(); out.push(launchOn()); return out; })()"""), [True, True, True, False])
        self.js("padBlocked = false; idleAt = Date.now() - 61000")
        self.until(lambda: self.js("document.body.classList.contains('dim')"), "it dims after a minute")
        c.keyboard.press("ArrowDown")
        self.assertFalse(self.js("document.body.classList.contains('dim')"))

    def test_phone_page(self):
        gs_util.update_config(phone={"devices": {hashlib.sha256(b"tok").hexdigest(): {"name": "p", "added": 0, "last": self.now}}})
        stopped = []

        class Running:
            def poll(self):
                return None
        self.launcher.stop = lambda i: (stopped.append(i), self.launcher.running.pop(i, None)) and "stopped"
        srv, url = serve(gs_sharing.make_phone_handler(self.db, self.launcher))
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        cx = self.browser.new_context(viewport={"width": 390, "height": 800}, has_touch=True)
        self.addCleanup(cx.close)
        cx.add_cookies([{"name": "gsdev", "value": "tok", "url": url}])
        f = self.pg = self.page(cx)
        f.goto(url)
        f.wait_for_function("typeof openGame === 'function' && document.querySelectorAll('img').length > 5")
        f.evaluate("openGame('manual:20')")
        f.click('.st button:has-text("Playing")')
        self.until(lambda: self.db.get("manual:20")["status"] == "playing", "status from the phone")
        f.fill("#notes", "Chapter 3")
        self.until(lambda: self.extra(20).get("notes") == "Chapter 3", "notes from the phone")
        self.launcher.running["manual:20"] = Running()
        f.evaluate("document.activeElement.blur(); poll()")
        f.click(".sheet .danger")
        f.wait_for_timeout(150)
        self.assertEqual(stopped, [])                                          # asks first
        f.click(".sheet .danger")
        self.until(lambda: stopped == ["manual:20"], "quit from the phone")

    def test_uninstall_a_rom_from_its_page(self):
        import gs_uninstall
        roms = self.dir / "ps1"
        f = _env.write(roms / "Crash.chd", b"x" * 2048)
        gs_util.update_config(folders=[{"type": "roms", "platform": "ps1", "path": str(roms)}])
        g = G("rom", f"ps1:{f}", "Crash", store="Emulated", platform="PlayStation", path=str(f),
              launch={"type": "rom", "platform": "ps1", "file": str(f)}, extra=json.dumps({"pid": "ps1"}))
        self.db.insert(g)
        self.db.update(g["id"], favorite=1)
        self.open()
        with mock.patch.object(gs_uninstall, "_trash", return_value=False):       # a drive without a Trash asks once more
            self.js(f"void openGame({json.dumps(g['id'])})")
            self.pg.wait_for_selector("#morebtn")
            self.pg.click("#morebtn")
            self.pg.click("text=Uninstall…")
            self.until(lambda: not f.exists(), "the file is gone")
        self.assertIn(str(f), self.asked[0])
        self.assertIn("can't be undone", self.asked[-1])
        self.until(lambda: self.js(f"!S.games.find((g) => g.id === {json.dumps(g['id'])})?.installed"), "the list knows")
        self.js(f"void openGame({json.dumps(g['id'])})")
        self.pg.wait_for_selector("text=Not on this PC")

    def test_remove_a_game_and_keep_its_stats(self):
        self.seed()
        self.open()
        stats = lambda: self.js("api('/api/stats')")             # noqa: E731
        was = stats()
        gid = lambda i: f"manual:{i}"                            # noqa: E731
        shown = lambda i: self.js(f"[...document.querySelectorAll('#grid .card')].some((c) => c.dataset.id === '{gid(i)}')")     # noqa: E731
        self.game(7)                                             # beaten, played
        self.pg.click("#morebtn")
        self.pg.click("text=Remove, keep stats")
        self.until(lambda: not self.js("$('#detail').classList.contains('show')") and not shown(7), "it's out of the library")
        self.assertEqual(self.asked, [])                         # nothing to confirm: there's Undo
        now = stats()
        self.assertEqual((now["total_minutes"], now["statuses"]["beaten"]), (was["total_minutes"], was["statuses"]["beaten"]))
        self.pg.click("#toast button")
        self.until(lambda: shown(7), "undo")
        # from the right-click menu, then the Removed list
        self.pg.click(f'#grid .card[data-id="{gid(7)}"]', button="right")
        self.pg.click(".ctx >> text=Remove, keep stats")
        self.until(lambda: not shown(7), "removed again")
        self.js("setView({kind:'removed',label:'Removed'})")
        self.until(lambda: shown(7), "it's in the Removed list")
        self.assertEqual(self.pg.locator("#grid .card").count(), 1)
        # (a card that isn't drawn yet has no inner text: ui.css skips drawing cards until they're on screen)
        self.assertRegex(self.pg.text_content("#grid .card .cfoot"), r"^\d.* played")
        self.game(7)
        self.pg.wait_for_selector("text=stats kept")
        self.pg.click("#morebtn")
        self.pg.click("text=Put back in library")
        self.until(lambda: not self.db.get(gid(7))["hidden"], "put back")
        self.until(lambda: self.pg.locator("text=stats kept").count() == 0, "the page knows")
        # several at once, then one erased for good
        self.js("setView({kind:'all'})")
        self.pg.click("#selbtn")
        for i in (7, 10):
            self.pg.click(f'#grid .card[data-id="{gid(i)}"]')
        self.pg.click("#bulk >> text=Remove, keep stats")
        self.until(lambda: not shown(7) and not shown(10), "both are gone")
        self.pg.click("#bulk .primary")
        self.game(10)
        self.pg.click("#morebtn")
        self.pg.click("text=Erase its stats too")
        self.until(lambda: self.db.get(gid(10)) is None, "erased")
        self.assertIn("can't be undone", self.asked[-1])

    def test_get_backups_from_the_cloud(self):
        job, got = {"state": "idle"}, []
        info = lambda: {"connected": True, "provider": "drive", "auto": True, "last": None, "pending": not got, "job": job}   # noqa: E731
        with mock.patch.object(gs_server, "cloud_info", info), mock.patch.object(gs_server, "cloud_download", lambda db: got.append(1) or {"ok": True}):
            self.open()
            self.settings()
            self.pg.click("#sheet .tab:text-is('Saves')")
            self.pg.wait_for_selector("text=save backups in this cloud already")
            self.assertTrue(self.js("[...document.querySelectorAll('button')].find((b) => b.textContent === 'Upload now').disabled"))
            self.js("[...document.querySelectorAll('button')].find((b) => b.textContent.includes('Get my backups')).click()")
            self.until(lambda: got, "the download starts")
            self.until(lambda: "Get backups from the cloud" in self.js("document.body.textContent"), "the choice is gone")

    def test_nothing_is_nameless(self):
        """Buttons with only an icon have a name for screen readers, and everything clickable can be reached with Tab."""
        self.seed()
        self.open()
        nameless = "[...document.querySelectorAll('button')].filter(e=>!/[a-z]/i.test(e.innerText||'')&&!e.getAttribute('aria-label')&&!e.title).map(e=>e.outerHTML.slice(0,120))"
        self.assertEqual(self.js(nameless), [])
        self.game(1)
        self.assertEqual(self.js(nameless), [])
        self.assertTrue(re.search(r"\d", self.js("getComputedStyle(document.documentElement).getPropertyValue('--accent')") or ""))


if __name__ == "__main__":
    unittest.main()
