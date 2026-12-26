"""A damaged library file: Gameshelf still starts, with everything it can get back, and keeps the damaged file."""
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import _env
import gs_app
import gs_backup
import gs_recover as R
from gs_db import DB, set_extra
from gs_util import HOME, load_config, update_config


def game(gid, title, **kw):
    return {"id": gid, "source": "folder", "store": "", "title": title, "platform": "PC", "installed": 1, "launch": "{}",
            "extra": "{}", "locked": "[]", **kw}


def ruin(path: Path):
    """The whole file is garbage."""
    path.write_bytes(b"\0" * 100 + b"garbage" * 5000)


class Recover(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="gs-recover-", dir=HOME))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "library.db"
        for p in (mock.patch.object(gs_backup, "BACKUP_DIR", self.dir / "backups"), mock.patch.object(R, "BACKUP_DIR", self.dir / "backups"),
                  mock.patch.object(gs_backup, "PENDING", self.dir / "pending.json")):
            p.start()
            self.addCleanup(p.stop)
        self.db = DB(self.path)
        for i in range(200):                        # enough for the file to have many pages
            self.db.insert(game(f"g{i}", f"Game {i}", description="x" * 500))
        self.db.update("g1", favorite=1, playtime=600, count_play=False)
        set_extra(self.db, "g1", rating=5, ludusavi_name="Game One")

    def close(self):
        self.db.c.close()

    def open(self, in_use=False):
        db, msg = R.open_library(lambda: in_use, self.path)
        self.addCleanup(db.c.close)
        return db, msg

    def kept(self):
        return [p for p in self.dir.iterdir() if ".damaged-" in p.name and not p.name.endswith(R.SIDE_FILES)]

    def test_a_healthy_library_is_left_alone(self):
        self.close()
        before = self.path.read_bytes()
        db, msg = self.open()
        self.assertIsNone(msg)
        self.assertEqual(len(db.all()), 200)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.kept(), [])

    def test_the_weekly_backup_comes_back_when_the_games_are_found_again(self):
        gs_backup.auto_backup(self.db)
        update_config(ui_test="now")
        self.addCleanup(update_config, ui_test=None)
        self.close()
        ruin(self.path)
        damaged = self.path.read_bytes()
        db, msg = self.open()
        self.assertIn(time.strftime("%Y-%m-%d"), msg)
        self.assertEqual(self.kept()[0].read_bytes(), damaged)
        self.assertEqual(load_config()["ui_test"], "now")           # settings are another file, and newer
        db.insert(game("g1", "Game 1"))                          # the scan finds it
        self.assertEqual(gs_backup.apply_pending(db), 1)
        g = db.get("g1")
        self.assertEqual((g["favorite"], g["playtime"]), (1, 600))
        ex = json.loads(g["extra"])
        self.assertEqual((ex["rating"], ex["ludusavi_name"]), (5, "Game One"))
        self.assertIsNone(self.open()[1])                        # and next time all is well

    def test_a_damaged_backup_is_skipped(self):
        gs_backup.auto_backup(self.db)
        good, = (self.dir / "backups").iterdir()
        good.rename(good.with_name("gameshelf-2026-01-01.gsbackup"))
        (self.dir / "backups/gameshelf-2026-01-08.gsbackup").write_bytes(b"cut short")
        self.close()
        ruin(self.path)
        self.assertIn("weekly backup", self.open()[1])
        self.assertTrue((self.dir / "pending.json").exists())

    def test_without_a_backup_it_starts_again(self):
        self.close()
        for data in (b"garbage" * 1000, b""):
            self.path.write_bytes(data)
            db, msg = self.open()
            self.assertIn("no backup", msg)
            self.assertEqual(db.all(), [])

    def test_a_library_that_can_still_be_read_is_repaired_with_nothing_lost(self):
        gs_backup.auto_backup(self.db)
        self.db.update("g1", playtime=999, count_play=False)          # newer than the backup
        self.db.c.execute("INSERT INTO sessions VALUES('g1', 1, 2)")
        self.db.c.commit()
        page = self.db.c.execute("SELECT rootpage FROM sqlite_master WHERE name='sessions_game'").fetchone()[0]
        size = self.db.c.execute("PRAGMA page_size").fetchone()[0]
        self.close()
        with open(self.path, "r+b") as f:                # only an index
            f.seek((page - 1) * size)
            f.write(b"\xff" * size)
        db, msg = self.open()
        self.assertIn("repaired", msg)
        self.assertEqual((len(db.all()), db.get("g1")["playtime"]), (200, 999))
        self.assertEqual(db.c.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)
        self.assertIsNone(R.check(self.path))

    def test_a_damaged_page_of_games_means_the_backup(self):
        gs_backup.auto_backup(self.db)
        size = self.db.c.execute("PRAGMA page_size").fetchone()[0]
        self.close()
        with open(self.path, "r+b") as f:
            f.seek(self.path.stat().st_size - 3 * size)
            f.write(b"\xff" * size * 2)
        self.assertIn("weekly backup", self.open()[1])

    def test_it_isnt_swapped_while_another_gameshelf_uses_it(self):
        self.close()
        ruin(self.path)
        with self.assertRaises(sqlite3.DatabaseError) as e:
            self.open(in_use=True)
        self.assertTrue(R.damage(e.exception))
        self.assertEqual(self.kept(), [])

    def test_a_recovery_that_fails_leaves_everything_in_place(self):
        self.close()
        ruin(self.path)
        damaged = self.path.read_bytes()
        with mock.patch.object(R, "_copy_all", side_effect=OSError("No space left on device")), self.assertRaises(OSError):
            self.open()
        self.assertEqual(self.path.read_bytes(), damaged)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["library.db"])

    def test_it_isnt_taken_for_a_bad_update(self):
        with mock.patch("gs_launch.roll_back") as back:
            self.assertFalse(gs_app.rollback_after_crash(sqlite3.DatabaseError("file is not a database")))
        back.assert_not_called()
        self.assertFalse(R.damage(sqlite3.OperationalError("database is locked")))

    def test_what_only_another_profile_set_comes_back_too(self):
        self.db.c.execute("INSERT INTO profile_data(profile, game_id, favorite) VALUES('kid', 'g7', 1)")
        self.db.c.commit()
        gs_backup.auto_backup(self.db)
        self.close()
        ruin(self.path)
        db, _ = self.open()
        db.insert(game("g7", "Game 7"))
        gs_backup.apply_pending(db)
        self.assertEqual([tuple(r) for r in db.c.execute("SELECT profile, game_id, favorite FROM profile_data")], [("kid", "g7", 1)])

    def test_a_played_windows_game_without_its_own_prefix_goes_on_in_the_shared_one(self):
        import gs_tuning
        shared = self.dir / "shared"
        shared.mkdir()
        exe = json.dumps({"type": "umu", "file": "/x/g.exe"})
        self.db.insert(game("w1", "Played", launch=exe, playtime=50))
        gs_backup.auto_backup(self.db)
        self.close()
        ruin(self.path)
        db, _ = self.open()
        db.insert(game("w1", "Played", launch=exe))
        db.insert(game("w2", "Never played", launch=exe))
        with mock.patch.object(gs_tuning, "shared_prefix", return_value=str(shared)):
            gs_backup.apply_pending(db)
            self.assertEqual(gs_tuning.game_prefix(db.get("w1")), str(shared))
            self.assertNotEqual(gs_tuning.game_prefix(db.get("w2")), str(shared))


class WholeApp(unittest.TestCase):
    def test_gameshelf_starts_with_a_damaged_library(self):
        home = _env.build_home(Path(tempfile.mkdtemp(prefix="gameshelf-test-recover-")))
        self.addCleanup(shutil.rmtree, home, True)
        env = _env.env_for(home)
        data = home / ".local/share/gameshelf"
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from gs_db import DB; from gs_sources import Library; import gs_backup\n"
                "db = DB(); Library(db).scan(); g = next(x for x in db.all() if x['title'].startswith('Hollow'))\n"
                "db.update(g['id'], favorite=1, playtime=77, count_play=False); gs_backup.auto_backup(db)")
        subprocess.run([sys.executable, "-c", code, str(_env.REPO)], env=env, check=True, capture_output=True, timeout=60)
        for end in R.SIDE_FILES:
            (data / f"library.db{end}").unlink(missing_ok=True)
        ruin(data / "library.db")
        with open(home / "log", "w") as out:
            p = subprocess.Popen([sys.executable, str(_env.REPO / "gameshelf.py"), "serve"], env=env, stdout=out, stderr=out,
                                 start_new_session=True)
        try:
            hk = {}
            for _ in range(120):
                time.sleep(0.25)
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{env['GAMESHELF_PORT']}/", timeout=5) as r:
                        token = r.read().decode().split('TOKEN = "')[1].split('"')[0]
                    req = urllib.request.Request(f"http://127.0.0.1:{env['GAMESHELF_PORT']}/api/games", headers={"X-Token": token})
                    with urllib.request.urlopen(req, timeout=5) as r:
                        d = json.loads(r.read())
                    hk = next((g for g in (d["games"] if isinstance(d, dict) else d) if g["title"].startswith("Hollow")), {})
                except (OSError, IndexError):
                    continue
                if hk.get("favorite"):
                    break
            self.assertEqual((hk.get("favorite"), hk.get("playtime")), (1, 77), (home / "log").read_text()[-2000:])
        finally:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(20)


if __name__ == "__main__":
    unittest.main()
