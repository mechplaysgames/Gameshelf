"""The app as a whole: start the real server on a fake home and use the API like the UI does."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import _env
from page_calls import source


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = _env.build_home(Path(tempfile.mkdtemp(prefix="gameshelf-test-server-")))
        # pretend this is an old install so every upgrade step runs
        _env.write(cls.home / ".config/gameshelf/config.json", json.dumps({"meta_version": "1.0.0"}))
        cls.env = _env.env_for(cls.home)
        cls.base = f"http://127.0.0.1:{cls.env['GAMESHELF_PORT']}"
        cls.logfile = cls.home / "server.log"
        cls.proc = subprocess.Popen([sys.executable, str(_env.REPO / "gameshelf.py"), "serve"], env=cls.env,
                                    stdout=open(cls.logfile, "w"), stderr=subprocess.STDOUT, text=True)
        page = None
        for _ in range(100):
            time.sleep(0.2)
            try:
                page = urllib.request.urlopen(cls.base + "/", timeout=2).read().decode()
                break
            except OSError:
                if cls.proc.poll() is not None:
                    break
        if page is None:
            cls.proc.kill()
            raise RuntimeError("server didn't start:\n" + cls.logfile.read_text())
        cls.page = page
        cls.token = re.search(r'TOKEN\s*=\s*"([^"]+)"', page).group(1)
        for _ in range(100):     # wait for the first scan
            if cls.get("/api/status").get("last_scan"):
                break
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)
        shutil.rmtree(cls.home, ignore_errors=True)

    @classmethod
    def get(cls, path, token=True, body=None):
        req = urllib.request.Request(cls.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Token": cls.token if token else "nope", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def test_ui_page_has_version_and_token(self):
        self.assertNotIn("__TOKEN__", self.page)
        self.assertNotIn("__VERSION__", self.page)

    def test_api_needs_the_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/games", token=False)
        self.assertEqual(e.exception.code, 403)

    def test_library(self):
        r = self.get("/api/games")
        games = r["games"] if isinstance(r, dict) else r
        titles = {g["title"] for g in games}
        self.assertIn("Celeste", titles)
        self.assertIn("Hollow Knight", titles)
        self.assertNotIn("Steamworks Common Redistributables", titles)

    def test_upgrades_ran(self):
        from gs_util import VERSION
        cfg = json.loads((self.home / ".config/gameshelf/config.json").read_text())
        self.assertEqual(cfg.get("meta_version"), VERSION)

    def test_every_screen_loads(self):
        games = self.get("/api/games")
        gid = (games["games"] if isinstance(games, dict) else games)[0]["id"]
        for path in ["/api/status", "/api/settings", "/api/stats", "/api/storage", "/api/wishlist", "/api/duplicates",
                     "/api/protons", "/api/tools", "/api/profiles", "/api/plan", "/api/health_check", "/api/deck",
                     "/api/emulators/health", "/api/emu_display", "/api/discs", "/api/cloud", "/api/phone", "/api/screens",
                     "/api/recomps", "/api/game?id=" + urllib.request.quote(gid)]:
            with self.subTest(path=path):
                self.assertIsInstance(self.get(path), (dict, list))

    def test_saving_settings_round_trips(self):
        s = self.get("/api/settings")
        self.get("/api/settings", body={**s, "battery_saver": False})
        self.assertIs(self.get("/api/settings").get("battery_saver"), False)

    def test_hide_beaten_setting_is_saved(self):
        self.assertIs(self.get("/api/settings").get("hide_beaten"), False)   # off until you turn it on
        self.get("/api/settings", body={"hide_beaten": True})
        self.assertIs(self.get("/api/settings").get("hide_beaten"), True)
        self.get("/api/settings", body={"hide_beaten": False})
        code = source(str(_env.REPO / "ui.html"))
        self.assertIn('class="chip beat"', code)                            # the ✔ on beaten games' covers
        self.assertIn("Hide beaten games", code)

    def test_search_and_planner(self):
        self.assertIsInstance(self.get("/api/suggest", body={"hours": 2}), (dict, list))
        self.assertIsInstance(self.get("/api/recap", body={}), (dict, list))

    def test_a_message_for_you_is_shown_as_is(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/launch", body={"id": "no-such-game"})
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(json.loads(e.exception.read())["error"], "Game not found")

    def test_a_bug_is_logged_with_details(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/game/flag", body={})          # missing "id": a bug in the caller
        self.assertEqual(e.exception.code, 500)
        self.assertIn("Something went wrong", json.loads(e.exception.read())["error"])
        time.sleep(0.3)
        log = self.logfile.read_text()
        self.assertIn("unexpected error in POST /api/game/flag", log)
        self.assertIn("Traceback", log)

    def test_no_unexpected_errors_during_normal_use(self):
        self.test_every_screen_loads()
        time.sleep(0.3)
        log = self.logfile.read_text().split("unexpected error in POST /api/game/flag")[0]
        self.assertNotIn("unexpected error", log)
        self.assertNotIn("Traceback", log)

    def test_missing_cover_file_is_fetched_again(self):
        import sqlite3
        db = sqlite3.connect(self.home / ".local/share/gameshelf/library.db")
        gid = db.execute("SELECT id FROM games WHERE title='Hollow Knight'").fetchone()[0]
        db.execute("UPDATE games SET cover=?, meta='done' WHERE id=?", (str(self.home / ".cache/gameshelf/img/gone.jpg"), gid))
        db.commit()
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.base + "/img?k=cover&id=" + urllib.request.quote(gid))
        self.assertEqual(e.exception.code, 404)
        meta, cover = db.execute("SELECT meta, cover FROM games WHERE id=?", (gid,)).fetchone()
        self.assertIsNone(cover)
        self.assertIn(meta, ("pending", "done", "notfound"))   # queued (or already retried: offline here)
        db.close()

    def test_covers_come_as_small_copies_once_made(self):
        import base64
        import sqlite3
        from test_thumbs import png
        cover = _env.write(self.home / ".cache/gameshelf/img/hk-cover.png", png(600, 900))
        db = sqlite3.connect(self.home / ".local/share/gameshelf/library.db")
        gid = db.execute("SELECT id FROM games WHERE title='Hollow Knight'").fetchone()[0]
        db.execute("UPDATE games SET cover=?, meta='done' WHERE id=?", (str(cover), gid))
        db.commit()
        db.close()
        url = self.base + "/img?k=cover&w=300&id=" + urllib.request.quote(gid)
        r = urllib.request.urlopen(url)
        body = r.read()
        if body[:3] != b"\xff\xd8\xff":          # not made yet: the full cover, asked for again next time
            self.assertEqual(body, cover.read_bytes())
            self.assertEqual(r.headers["Cache-Control"], "no-cache")
            # the app window makes it when there's no picture tool (or a tool here makes it in the background)
            jpg = b"\xff\xd8\xff" + b"small" * 100
            self.get("/api/thumb", body={"id": gid, "w": 300, "data": base64.b64encode(jpg).decode()})
            for _ in range(20):
                r = urllib.request.urlopen(url)
                body = r.read()
                if body[:3] == b"\xff\xd8\xff":
                    break
                time.sleep(0.1)
        self.assertEqual(body[:3], b"\xff\xd8\xff")
        self.assertEqual(r.headers["Content-Type"], "image/jpeg")
        self.assertEqual(r.headers["Cache-Control"], "max-age=86400")
        full = urllib.request.urlopen(self.base + "/img?k=cover&id=" + urllib.request.quote(gid)).read()
        self.assertEqual(full, cover.read_bytes())               # without w: the full-size cover, as before
        self.assertIsInstance(self.get("/api/thumbs/todo?w=360")["todo"], list)

    def test_dropping_a_file_that_isnt_a_bios(self):
        req = urllib.request.Request(self.base + "/api/bios/add", data=b"just a picture",
                                     headers={"X-Token": self.token, "X-Filename": "holiday.jpg"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 400)
        self.assertIn("doesn't look like a BIOS", json.loads(e.exception.read())["error"])

    def test_dropping_a_ps1_bios(self):
        req = urllib.request.Request(self.base + "/api/bios/add", data=b"\0" * 524288,
                                     headers={"X-Token": self.token, "X-Filename": "scph5501.bin"})
        r = json.loads(urllib.request.urlopen(req, timeout=10).read())
        self.assertEqual(r["kind"], "ps1")

    def test_game_list_is_compressed_and_not_resent_when_unchanged(self):
        import gzip
        req = urllib.request.Request(self.base + "/api/games", headers={"X-Token": self.token, "Accept-Encoding": "gzip"})
        r = urllib.request.urlopen(req, timeout=10)
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        games = json.loads(gzip.decompress(r.read()))
        tag = r.headers.get("ETag")
        self.assertTrue(tag and games)
        same = urllib.request.Request(self.base + "/api/games", headers={"X-Token": self.token, "If-None-Match": tag})
        with self.assertRaises(urllib.error.HTTPError) as e:            # urllib reports 304 as an error
            urllib.request.urlopen(same, timeout=10)
        self.assertEqual(e.exception.code, 304)
        gid = (games["games"] if isinstance(games, dict) else games)[0]["id"]
        self.get("/api/game/flag", body={"id": gid, "favorite": True})
        r2 = urllib.request.urlopen(same, timeout=10)                   # changed: the new list comes back
        self.assertNotEqual(r2.headers.get("ETag"), tag)

    def test_backup_download_and_restore(self):
        r = urllib.request.urlopen(urllib.request.Request(self.base + "/api/backup", headers={"X-Token": self.token}), timeout=20)
        self.assertIn("attachment", r.headers.get("Content-Disposition"))
        data = r.read()
        self.assertEqual(data[:2], b"PK")
        res = json.loads(urllib.request.urlopen(urllib.request.Request(
            self.base + "/api/restore", data=data, headers={"X-Token": self.token}), timeout=20).read())
        self.assertIn("games", res)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(self.base + "/api/restore", data=b"nope",
                                                          headers={"X-Token": self.token}), timeout=10)
        self.assertEqual(e.exception.code, 400)

    def test_achievements_and_screenshot_routes(self):
        games = self.get("/api/games")
        gid = (games["games"] if isinstance(games, dict) else games)[0]["id"]
        self.assertIsInstance(self.get("/api/achievements?id=" + urllib.request.quote(gid)), dict)
        self.assertIsInstance(self.get("/api/screens?id=" + urllib.request.quote(gid)), list)
        self.assertIsInstance(self.get("/api/screens_all"), list)
        with self.assertRaises(urllib.error.HTTPError) as e:     # only files in that game's own list are served
            urllib.request.urlopen(self.base + "/shot?id=" + urllib.request.quote(gid) + "&f=deadbeef", timeout=10)
        self.assertEqual(e.exception.code, 404)

    def test_being_offline_isnt_a_bug(self):
        games = self.get("/api/games")
        g = next((x for x in (games["games"] if isinstance(games, dict) else games) if x.get("source") == "steam"), None)
        if not g:
            self.skipTest("no Steam game in the test library")
        try:
            self.get("/api/game/news", body={"id": g["id"]})          # the test machine has no internet
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 503)
            self.assertIn("internet", json.loads(e.read())["error"])
        time.sleep(0.2)
        self.assertNotIn("unexpected error in POST /api/game/news", self.logfile.read_text())

    def test_custom_command_can_be_cleared(self):
        r = self.get("/api/games")
        games = r["games"] if isinstance(r, dict) else r
        from urllib.parse import quote
        detail = (self.get("/api/game?id=" + quote(x["id"])) for x in games)
        g = next((d for d in detail if (d.get("launch") or {}).get("type") == "file"), None)
        if not g:
            self.skipTest("no game launched from a file in the test library")
        before = g["launch"]
        out = self.get("/api/game/update", body={"id": g["id"], "launch_command": "gamescope -- %command%"})
        self.assertEqual(out["launch"]["type"], "command")
        out = self.get("/api/game/update", body={"id": g["id"], "launch_command": ""})
        self.assertEqual(out["launch"], before)

    def test_recording_switch(self):
        self.assertIn("profiles", self.get("/api/obs"))
        gid = self.get("/api/games")[0]["id"] if isinstance(self.get("/api/games"), list) else self.get("/api/games")["games"][0]["id"]
        r = self.get("/api/game/record", body={"id": gid, "on": True, "profile": "No Commentary", "series": "My: Series"})
        self.assertEqual(r["record"], {"on": True, "profile": "No Commentary", "series": "My Series"})
        self.assertTrue(self.get("/api/game?id=" + urllib.parse.quote(gid))["record"]["on"])

    def test_couch_page_power_and_art_retry(self):
        page = urllib.request.urlopen(self.base + "/couch").read().decode()
        self.assertIn("Continue playing", page)
        self.assertNotIn("__TOKEN__", page)
        with self.assertRaises(urllib.error.HTTPError):
            self.get("/api/power", body={"action": "format-the-disk"})
        self.assertIn("retrying", self.get("/api/art/retry", body={}))
        g = self.get("/api/games")
        g = g if isinstance(g, list) else g["games"]
        self.assertIn("parts", g[0])

    def test_changing_several_games(self):
        ids = [g["id"] for g in self.get("/api/games")][:2]
        self.assertEqual(self.get("/api/games/bulk", body={"ids": [*ids, "nope"], "status": "backlog", "collection": "Bulk", "favorite": 1})["changed"], 2)
        now = {g["id"]: g for g in self.get("/api/games")}
        for i in ids:
            self.assertEqual((now[i]["status"], now[i]["collections"], bool(now[i]["favorite"])), ("backlog", ["Bulk"], True))
        self.get("/api/games/bulk", body={"ids": ids, "status": "", "favorite": 0})
        self.assertFalse(any(g["status"] for g in self.get("/api/games") if g["id"] in ids))

    def test_undo_puts_games_back(self):
        g = self.get("/api/games")[0]
        self.get("/api/games/bulk", body={"ids": [g["id"]], "status": "beaten", "collection": "Oops", "favorite": 1, "hidden": 1})
        was = {"id": g["id"], "status": g["status"], "collections": g["collections"], "favorite": g["favorite"], "hidden": g["hidden"]}
        self.assertEqual(self.get("/api/games/restore", body={"items": [was, {"id": "nope"}]})["changed"], 1)
        now = next(x for x in self.get("/api/games") if x["id"] == g["id"])
        self.assertEqual({k: now[k] for k in was}, was)

    def test_removing_games_and_undoing_it(self):
        g = self.get("/api/games")[0]
        find = lambda: next(x for x in self.get("/api/games") if x["id"] == g["id"])     # noqa: E731
        self.get("/api/games/bulk", body={"ids": [g["id"]], "removed": 1})
        self.assertTrue(find()["removed"] and find()["hidden"])
        with self.assertRaises(urllib.error.HTTPError):            # it's still on this PC
            self.get("/api/game/delete", body={"id": g["id"]})
        self.get("/api/games/restore", body={"items": [{"id": g["id"], "status": "", "collections": [], "favorite": 0, "hidden": 0, "removed": 0}]})
        self.assertFalse(find()["removed"] or find()["hidden"])
        self.get("/api/games/restore", body={"items": [{"id": g["id"], "status": "", "collections": [], "favorite": 0, "hidden": 1, "removed": 1}]})
        self.assertTrue(find()["removed"])
        self.get("/api/game/flag", body={"id": g["id"], "hidden": 0})
        self.assertFalse(find()["removed"] or find()["hidden"])

    def test_look_choices_and_smart_collections_are_kept(self):
        self.get("/api/settings", body={"ui": {"theme": "forest"}})
        self.get("/api/settings", body={"ui": {"motion": "less"}, "smart": [{"id": "s1", "name": "Short", "q": "short"}]})
        s = self.get("/api/settings")
        self.assertEqual((s["ui"]["theme"], s["ui"]["motion"], s["smart"][0]["q"]), ("forest", "less", "short"))
        self.assertIn('data-motion="less"', urllib.request.urlopen(self.base + "/couch").read().decode()[:300])

    def test_theme_is_on_the_page_from_the_start(self):
        self.get("/api/settings", body={"ui": {"theme": "oled", "size": 125}})
        for path in ("/", "/couch"):
            self.assertIn('data-theme="oled" data-size="125"', urllib.request.urlopen(self.base + path).read().decode()[:300])
        self.get("/api/settings", body={"ui": {"theme": '"><script>', "size": 9}})
        self.assertIn('data-theme="midnight" data-size="0"', urllib.request.urlopen(self.base + "/").read().decode()[:300])

    def test_highlight_without_a_recording(self):
        with self.assertRaises(urllib.error.HTTPError):
            self.get("/api/highlight", body={})

    def test_overlay_page(self):
        req = urllib.request.Request(self.base + "/overlay")
        page = urllib.request.urlopen(req).read().decode()
        self.assertIn("Gameshelf Overlay", page)
        self.assertNotIn("__TOKEN__", page)
        st = self.get("/api/status")
        self.assertIn("recording", st)

    def test_force_quit(self):
        self.assertEqual(self.get("/api/game/stop", body={"id": "folder:/nowhere"})["result"], "not running")
        self.assertIn("forceQuit", self.page)
        for r in self.get("/api/status")["running"]:
            self.assertIn("can_quit", r)

    def test_what_a_pc_games_page_says_about_its_saves(self):
        exe = _env.write(self.home / "Games/Saver/Saver.exe")
        g = self.get("/api/game/add", body={"file": str(exe), "title": "Saver"})
        self.assertEqual(self.get("/api/game/saves?id=" + urllib.parse.quote(g["id"])), {"last": 0, "known": None, "empty": False})      # (no Ludusavi here)
        self.assertEqual(self.get("/api/game/saves?id=nope"), {})

    def test_save_vault_for_an_emulator_game(self):
        iso = _env.write(self.home / "Emulation/roms/ps2/Jak and Daxter - The Precursor Legacy (USA).iso")
        jak = self.get("/api/game/add", body={"file": str(iso), "platform": "ps2", "title": "Jak and Daxter"})
        self.assertEqual(jak["save_vault"], "ps2")
        r = self.get("/api/game/vault", body={"id": jak["id"], "action": "backup"})
        self.assertIn("no emulator is set up for PS2", r["message"])
        old = self.get("/api/settings").get("emulators") or {}
        self.get("/api/settings", body={"emulators": {**old, "ps2": f"{self.home}/Applications/pcsx2-Qt.AppImage {{rom}}"}})
        conf = self.home / ".config/PCSX2"                   # the PCSX2 AppImage's settings
        _env.write(conf / "inis/PCSX2.ini", "[MemoryCards]\nSlot1_Enable = true\nSlot1_Filename = Folder.ps2\n")
        _env.write(conf / "memcards/Folder.ps2/BASCUS-97124JAK/data", b"jak-v1")
        info = self.get("/api/game/vault?id=" + urllib.parse.quote(jak["id"]))
        self.assertEqual((info["platform"], info["snapshots"]), ("ps2", []))
        r = self.get("/api/game/vault", body={"id": jak["id"], "action": "backup"})
        self.assertEqual(r["message"], "Saves backed up")
        snap = r["snapshots"][0]["id"]
        _env.write(conf / "memcards/Folder.ps2/BASCUS-97124JAK/data", b"jak-broken")
        # the disc ID isn't known (an empty test image), so nothing is this game's yet: it takes "everything"
        self.assertEqual(self.get("/api/game/vault", body={"id": jak["id"], "action": "plan", "snap": snap})["put_back"], [])
        pl = self.get("/api/game/vault", body={"id": jak["id"], "action": "plan", "snap": snap, "everything": True})
        self.assertEqual(pl["put_back"], ["Folder.ps2 › BASCUS-97124JAK"])
        r = self.get("/api/game/vault", body={"id": jak["id"], "action": "restore", "snap": snap, "everything": True})
        self.assertIn("Saves put back", r["message"])
        self.assertEqual((conf / "memcards/Folder.ps2/BASCUS-97124JAK/data").read_bytes(), b"jak-v1")
        self.assertEqual(len(r["snapshots"]), 2)             # + the saves from just before, to undo it
        self.get("/api/settings", body={"emulators": old})   # leave the shared test server as it was

    def test_going_back_needs_an_older_version(self):
        st = self.get("/api/status")["update"]
        self.assertIn("previous", st)
        self.assertIsNone(st["previous"])
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/update/rollback", body={})
        self.assertIn("no earlier version", json.loads(e.exception.read())["error"])

    def test_couch_on_controller_setting_saves(self):
        self.get("/api/settings", body={"couch_on_controller": False})
        self.assertIs(self.get("/api/settings")["couch_on_controller"], False)
        self.get("/api/settings", body={"couch_on_controller": True})

    def test_couch_mode_reports_what_it_gets_from_controllers(self):
        r = self.get("/api/couch/diag", body={"kind": "opened", "focus": True, "pads": [{"id": "8BitDo", "seen": 0}]})
        self.assertEqual(r, {"ok": True})
        time.sleep(0.2)
        self.assertIn('couch: {"kind":"opened"', self.logfile.read_text())
        page = urllib.request.urlopen(self.base + "/couch").read().decode()
        self.assertIn("requestAnimationFrame(padLoop);        // first", page)

    def test_the_main_pages_parts_load(self):
        parts = re.findall(r'(?:src|href)="/([\w-]+\.(?:js|css))[^"]*"', self.page)
        self.assertEqual(set(parts), {"padmap.js", "ui.css", *(p.name for p in _env.REPO.glob("ui-*.js"))})
        for f in parts:
            with urllib.request.urlopen(f"{self.base}/{f}") as r:
                self.assertEqual(r.read().decode(), (_env.REPO / f).read_text(), f)
                self.assertIn("css" if f.endswith("css") else "javascript", r.headers["Content-Type"])
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base + "/gs_server.py")          # only the page's own files are handed out

    def test_play_time_can_be_corrected_and_undone(self):
        gid = next(g["id"] for g in self.get("/api/games") if g["title"] == "Celeste")
        q = "/api/playtime?id=" + urllib.parse.quote(gid)
        self.assertEqual(self.get(q)["total"], 0)
        day = time.strftime("%Y-%m-%d")
        was = self.get("/api/playtime", body={"days": [{"id": gid, "day": day, "minutes": 90}], "totals": {gid: 90}})["was"]
        self.assertEqual((self.get(q)["total"], self.get(q)["days"]), (90, [{"day": day, "minutes": 90}]))
        self.assertEqual([g["minutes"] for g in self.get("/api/playtime?day=" + day)["games"]], [90])
        self.get("/api/playtime", body=was)
        self.assertEqual((self.get(q)["total"], self.get(q)["days"]), (0, []))
        for bad in ("?day=nonsense", "?id=nope", ""):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.get("/api/playtime" + bad)
            self.assertEqual(e.exception.code, 404)

    def test_controller_layouts_and_padmap_for_every_page(self):
        js = urllib.request.urlopen(self.base + "/padmap.js").read().decode()
        self.assertIn("window.GSPad", js)
        self.assertIsInstance(json.loads(urllib.request.urlopen(self.base + "/api/controllers/layouts").read()), dict)
        for page in ("/", "/couch", "/overlay"):
            self.assertIn('<script src="/padmap.js"></script>', urllib.request.urlopen(self.base + page).read().decode(), page)

    def test_linking_and_splitting_versions(self):
        from urllib.parse import quote
        r = self.get("/api/games")
        games = {g["title"]: g for g in (r["games"] if isinstance(r, dict) else r)}
        a, b = games["Celeste"], games["Hollow Knight"]          # two different games
        self.assertNotEqual(a["group"], b["group"])
        self.get("/api/game/link", body={"id": a["id"], "other": b["id"]})
        r = self.get("/api/games")
        games = {g["title"]: g for g in (r["games"] if isinstance(r, dict) else r)}
        self.assertEqual(games["Celeste"]["group"], games["Hollow Knight"]["group"])
        self.assertIn("group_playtime", games["Celeste"])
        detail = self.get("/api/game?id=" + quote(a["id"]))
        self.assertEqual({v["id"] for v in detail["versions"]}, {a["id"], b["id"]})
        self.get("/api/game/unlink", body={"id": b["id"]})
        r = self.get("/api/games")
        games = {g["title"]: g for g in (r["games"] if isinstance(r, dict) else r)}
        self.assertNotEqual(games["Celeste"]["group"], games["Hollow Knight"]["group"])


if __name__ == "__main__":
    unittest.main()
