"""Play time over sleep, edits made while a game runs, phone access in a kids profile, recomp updates and backups."""
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import _env  # noqa: F401
from page_calls import source
import gs_installs
import gs_playtime
import gs_profiles
import gs_sharing
import gs_util
from gs_cleanup import find_leftovers
from gs_db import DB, set_extra
from gs_sources import G


class Stop(BaseException):
    pass


class FakeLauncher:
    def __init__(self):
        self.running, self.launched = {}, []

    def launch(self, gid):
        self.launched.append(gid)
        return "launched"


def make_db(folder):
    db = DB(Path(folder) / "t.db")
    g = G("steam", "111", "Some Game", store="Steam", platform="PC", launch={"type": "steam"},
          path="/games/steamapps/common/Some Game", added_at=1)
    g.update(steam_appid="111", installed=1)
    db.insert(g)
    return db, g["id"]


class Watcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db, self.gid = make_db(self.tmp.name)
        self.w = gs_playtime.PlaytimeWatcher(self.db, FakeLauncher())

    def ticks(self, steps):
        """Run the watcher with a fake clock; each step is (wall seconds, awake seconds)."""
        wall, mono, todo = [time.time()], [1000.0], list(steps)

        def sleep(_):
            if not todo:
                raise Stop
            a, b = todo.pop(0)
            wall[0] += a
            mono[0] += b
        clock = mock.Mock(sleep=sleep, time=lambda: wall[0], monotonic=lambda: mono[0])
        with mock.patch.object(gs_playtime, "time", clock), \
                mock.patch.object(gs_playtime, "running_cmdlines", lambda: ["reaper steamlaunch appid=111 -- game"]):
            try:
                self.w.run()
            except Stop:
                pass

    def test_sleep_is_not_play_time(self):
        self.ticks([(20, 20), (60, 60), (8 * 3600, 5), (60, 60)])
        self.assertEqual(self.db.get(self.gid)["playtime"], 2)

    def test_a_note_saved_during_a_tick_is_kept(self):
        real = self.w.markers

        def markers(g):
            set_extra(self.db, self.gid, notes="my note")
            return real(g)
        self.w.markers = markers
        self.ticks([(20, 20), (90, 90)])
        ex = json.loads(self.db.get(self.gid)["extra"])
        self.assertEqual(ex["notes"], "my note")
        self.assertAlmostEqual(ex["pt_frac"], 0.5, places=3)
        self.assertEqual(self.db.get(self.gid)["playtime"], 1)


class WhileYouPlay(unittest.TestCase):
    def test_saved_before_the_game_closes(self):
        import gs_launch
        with tempfile.TemporaryDirectory() as d:
            db = DB(Path(d) / "t.db")
            g = G("manual", "1", "Long Game", store="", platform="PC", launch={"type": "command", "command": "sleep 30"}, added_at=1)
            g["installed"] = 1
            db.insert(g)
            L = gs_launch.Launcher(db)
            L.SAVE_EVERY = 0.1
            clock = [0.0]
            real = time.monotonic
            with mock.patch.object(gs_launch.time, "monotonic", lambda: real() + clock[0]):
                L.launch(g["id"])
                time.sleep(0.3)
                self.assertEqual(db.get(g["id"])["playtime"], 0)
                clock[0] = 150
                end = time.time() + 5
                while db.get(g["id"])["playtime"] < 2 and time.time() < end:
                    time.sleep(0.05)
                self.assertEqual(db.get(g["id"])["playtime"], 2)       # still running, already saved
                clock[0] = 200
                L.stop(g["id"], grace=2)
                end = time.time() + 5
                while g["id"] in L.running and time.time() < end:
                    time.sleep(0.05)
            self.assertEqual(db.get(g["id"])["playtime"], 3)           # and nothing counted twice
            self.assertEqual(sum(r[2] for r in db.play_rows("main")), 3)


class StatsPerProfile(unittest.TestCase):
    def tearDown(self):
        gs_util.ACTIVE_PROFILE[0] = "main"

    def test_each_profile_sees_its_own(self):
        with tempfile.TemporaryDirectory() as d:
            db, gid = make_db(d)
            db.update(gid, playtime=100)
            gs_util.ACTIVE_PROFILE[0] = "kid"
            db.update(gid, playtime=130)
            s = gs_playtime.play_stats(db)
            self.assertEqual((s["total_minutes"], s["weeks"][-1]["minutes"]), (30, 30))
            self.assertIn("30 min", gs_playtime.weekly_recap(db, force=True)["lines"][0])
            gs_util.ACTIVE_PROFILE[0] = "main"
            s = gs_playtime.play_stats(db)
            self.assertEqual((s["total_minutes"], s["weeks"][-1]["minutes"]), (100, 100))


class Phone(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db, self.gid = make_db(self.tmp.name)
        self.launcher = FakeLauncher()
        cfg = {"devices": {hashlib.sha256(b"tok").hexdigest(): {"name": "p", "added": 0, "last": int(time.time())}}}
        self.old = gs_util.load_config()
        gs_util.update_config(phone=cfg, profiles=[{"id": "main", "name": "Me"}, {"id": "kid", "name": "Kid", "kids": True}],
                              profile_pin=hashlib.sha256(b"1234").hexdigest())
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), gs_sharing.make_phone_handler(self.db, self.launcher))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        gs_util.ACTIVE_PROFILE[0] = "main"
        gs_util.update_config(profiles=[], profile_pin=None, phone={})
        self.srv.shutdown()
        self.srv.server_close()

    def ask(self, path, body=None, raw=False):
        r = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{path}", headers={"Cookie": "gsdev=tok", "X-Gameshelf": "1"},
                                   data=json.dumps(body).encode() if body else None)
        data = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r).read()
        return data if raw else json.loads(data)

    def test_kids_profile_hides_and_blocks_games(self):
        set_extra(self.db, self.gid, kids_hidden=True)
        self.assertEqual(len(self.ask("/p/games")), 1)
        gs_util.ACTIVE_PROFILE[0] = "kid"
        self.assertEqual(self.ask("/p/games"), [])
        with self.assertRaises(urllib.error.HTTPError):
            self.ask("/p/launch", {"id": self.gid})
        self.assertEqual(self.launcher.launched, [])
        with self.assertRaises(RuntimeError):         # a kid can't edit the profiles to get out either
            gs_profiles.save_profiles([{"id": "main", "name": "Me"}], None)

    def test_changes_from_the_phone(self):
        self.assertEqual(self.ask("/p/set", {"id": self.gid, "status": "beaten", "favorite": 1, "notes": "from my phone"}), {"ok": True})
        g = self.ask("/p/game?id=" + urllib.request.quote(self.gid))
        self.assertEqual((g["status"], g["favorite"], g["notes"]), ("beaten", 1, "from my phone"))
        self.ask("/p/set", {"id": self.gid, "status": "nonsense"})
        self.assertEqual(self.db.get(self.gid)["status"], "beaten")
        gs_util.ACTIVE_PROFILE[0] = "kid"                       # another profile: its own status, not yours
        self.ask("/p/set", {"id": self.gid, "status": "playing"})
        self.assertEqual(self.ask("/p/game?id=" + urllib.request.quote(self.gid))["status"], "playing")
        self.assertEqual(self.db.get(self.gid)["status"], "beaten")
        set_extra(self.db, self.gid, kids_hidden=True)
        for path in ("/p/set", "/p/quit"):
            with self.assertRaises(urllib.error.HTTPError):
                self.ask(path, {"id": self.gid, "status": "dropped"})

    def test_quit_from_the_phone(self):
        self.launcher.stop = lambda gid: self.launcher.launched.append("stop " + gid) or "stopped"
        self.assertEqual(self.ask("/p/quit", {"id": self.gid})["result"], "stopped")
        self.assertEqual(self.launcher.launched, ["stop " + self.gid])

    def test_small_covers(self):
        cover = Path(self.tmp.name) / "c.png"
        cover.write_bytes(b"full size cover")
        self.db.update(self.gid, cover=str(cover))
        t = gs_sharing.gs_thumbs.path_for(cover, 240)
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_bytes(b"small")
        q = "/img?id=" + urllib.request.quote(self.gid) + "&k=cover"
        self.assertEqual(self.ask(q + "&w=240", raw=True), b"small")
        self.assertEqual(self.ask(q, raw=True), b"full size cover")


class Year(unittest.TestCase):
    def test_review(self):
        with tempfile.TemporaryDirectory() as d:
            db, gid = make_db(d)
            for day, m in (("2025-12-31", 999), ("2026-03-01", 60), ("2026-03-02", 200), ("2026-03-03", 30), ("2026-07-01", 10)):
                db.c.execute("INSERT INTO play_log VALUES(?,?,?)", (day, gid, m))
            t = int(time.mktime((2026, 3, 2, 12, 0, 0, 0, 0, -1)))
            db.c.execute("INSERT INTO sessions VALUES(?,?,?)", (gid, t, t + 30 * 3600))       # the PC slept: can't be right
            db.c.execute("INSERT INTO sessions VALUES(?,?,?)", (gid, t, t + 3 * 3600))
            y = gs_playtime.year_review(db)
            self.assertEqual((y["year"], y["years"], y["minutes"], y["games"], y["days"], y["streak"]), (2026, [2026, 2025], 300, 1, 4, 3))
            self.assertEqual((y["busiest"], y["longest"]["minutes"], y["months"][2]), ({"day": "2026-03-02", "minutes": 200}, 180, 290))
            self.assertEqual(gs_playtime.year_review(db, 2025)["minutes"], 999)


class PcSaves(unittest.TestCase):
    G = {"id": "x", "title": "Celeste", "extra": '{"ludusavi_name": "Celeste"}', "launch": "{}"}

    def run_with(self, fn, backup_ok=True):
        import gs_saves
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            out = json.dumps({"games": {"Celeste": {"backups": [
                {"name": "backup-1", "when": "2026-12-01T10:00:00.123Z", "locked": False}, {"name": "backup-2", "when": "2026-12-02T10:00:00Z", "locked": False}]}}})
            return mock.Mock(returncode=0 if backup_ok or "backup" not in cmd else 1, stdout=out if "backups" in cmd else "", stderr="")
        with mock.patch.object(gs_saves, "ludusavi_cmd", lambda: ["ludusavi"]), mock.patch.object(gs_saves.subprocess, "run", run), \
                mock.patch.object(gs_saves, "cloud_upload", lambda **k: None):
            return fn(gs_saves), calls

    def test_listed_newest_first(self):
        got, _ = self.run_with(lambda s: s.list_backups(self.G))
        self.assertEqual([b["id"] for b in got], ["backup-2", "backup-1"])
        self.assertEqual(got[1]["time"], 1796119200)

    def test_the_current_saves_are_backed_up_before_one_is_put_back(self):
        _, calls = self.run_with(lambda s: s.restore_backup_from(self.G, "backup-1"))
        self.assertEqual([c[1] for c in calls], ["backups", "backup", "restore"])
        self.assertIn("backup-1", calls[2])
        self.assertEqual(calls[1][calls[1].index("--full-limit") + 1], "4")

    def test_nothing_is_restored_if_that_fails(self):
        def go(s):
            with self.assertRaisesRegex(RuntimeError, "nothing was changed"):
                s.restore_backup_from(self.G, "backup-1")
        _, calls = self.run_with(go, backup_ok=False)
        self.assertEqual([c[1] for c in calls if c[1] != "find"], ["backups", "backup"])      # (find: does it still know the game?)


class RecompUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db, _ = make_db(self.tmp.name)
        self.folder = Path(self.tmp.name) / "recomps" / "port"
        _env.write(self.folder / "game", b"old", 0o755)
        g = G("folder", str(self.folder), "Port", store="", platform="PC", launch={"type": "file", "file": str(self.folder / "game")},
              path=str(self.folder), added_at=1)
        g["installed"] = 1
        self.db.insert(g)
        self.g = self.db.get(g["id"])

    def update(self, get=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n in ("game", "tools/helper"):
                i = zipfile.ZipInfo(n)
                i.create_system, i.external_attr = 3, 0o755 << 16
                z.writestr(i, b"\x7fELF")
            z.writestr("readme.txt", "hi")
        info = {"asset_url": "u", "asset": "port-linux.zip", "latest": "v2", "repo": "o/r"}
        with mock.patch.object(gs_installs, "check_project_update", lambda g: info), \
                mock.patch.object(gs_installs, "http_get", get or (lambda *a, **k: buf.getvalue())):
            return gs_installs.install_project_update(self.db, self.g)

    def test_programs_stay_runnable_and_edits_are_kept(self):
        set_extra(self.db, self.g["id"], notes="written while it downloads")
        self.update()
        self.assertTrue(os.access(self.folder / "tools/helper", os.X_OK))
        ex = json.loads(self.db.get(self.g["id"])["extra"])
        self.assertEqual((ex["gh_tag"], ex["notes"]), ("v2", "written while it downloads"))
        old = list((self.folder.parent / gs_installs.BACKUPS).iterdir())
        self.assertEqual((old[0] / "game").read_bytes(), b"old")

    def test_failed_download_changes_nothing(self):
        def get(*a, **k):
            raise OSError("offline")
        with self.assertRaises(OSError):
            self.update(get)
        self.assertFalse((self.folder.parent / gs_installs.BACKUPS).exists())

    def test_cleanup_lists_all_but_the_newest_backup(self):
        b = self.folder.parent / gs_installs.BACKUPS
        for t in (1700000000, 1700000100, 1700000200):
            _env.write(b / f"port-{t}" / "game", b"x" * 10)
        _env.write(b / "other-1700000000" / "game", b"x")
        _env.write(b / "my own folder" / "file", b"x")
        found = [Path(x["path"]).name for x in find_leftovers(self.db) if x["kind"] == "Old version backup"]
        self.assertEqual(sorted(found), ["port-1700000000", "port-1700000100"])


class Pages(unittest.TestCase):
    def test_no_browser_prompts(self):
        """Electron has no prompt(): it would do nothing in Gameshelf's own window."""
        for f in ("ui.html", "couch.html", "overlay.html"):
            self.assertIsNone(re.search(r"(?<![\w.$])prompt\(", source(str(_env.REPO / f))), f)


if __name__ == "__main__":
    unittest.main()
