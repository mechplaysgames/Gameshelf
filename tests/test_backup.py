"""Backup & restore: everything you've set, onto this PC or another one (where game files live elsewhere)."""
import json
import os
import time
import unittest
import zipfile
import io

import _env
from gs_backup import BACKUP_DIR, PENDING, apply_pending, auto_backup, make_backup, restore_backup
from gs_db import DB, set_extra
from gs_util import ART_DIR, load_config, update_config


def game(gid, title, source="folder", **kw):
    g = {"id": gid, "source": source, "store": "", "title": title, "platform": "PC", "installed": 1, "launch": "{}",
         "extra": "{}", "locked": "[]"}
    g.update(kw)
    return g


class BackupRestore(unittest.TestCase):
    def setUp(self):
        PENDING.unlink(missing_ok=True)
        self.a = DB(_env.HOME / f"bk-a-{self._testMethodName}.db")     # this PC
        self.b = DB(_env.HOME / f"bk-b-{self._testMethodName}.db")     # the Steam Deck: other paths
        pic = _env.write(_env.HOME / "Pictures/my-hk.png", b"\x89PNG my own cover")
        self.a.insert(game("folder:/home/me/Games/Hollow Knight", "Hollow Knight", favorite=1, playtime=600, last_played=1700000000,
                           status="playing", cover=str(pic), locked=json.dumps(["cover", "title"])))
        set_extra(self.a, "folder:/home/me/Games/Hollow Knight", rating=5, notes="get the dash first", perf={"fps": 60})
        self.a.insert(game("steam:504230", "Celeste", source="steam", steam_appid="504230", hidden=1))
        self.a.insert(game("rom:ps2:/home/me/PS2/Jak.iso", "Jak and Daxter", source="rom", platform="PlayStation 2", playtime=90))
        self.a.insert(game("folder:/home/me/Games/Nothing Set", "Nothing Set"))
        with self.a.lock:
            self.a.c.execute("INSERT INTO play_log VALUES('2026-12-01','folder:/home/me/Games/Hollow Knight',45)")
            self.a.c.commit()
        self.a.wish_add({"title": "Hades II", "steam_appid": "1145350", "target": 20})
        self.b.insert(game("folder:/run/media/deck/sd/Hollow Knight", "Hollow Knight", playtime=700))
        self.b.insert(game("steam:504230", "Celeste", source="steam", steam_appid="504230"))

    def test_round_trip_to_another_machine(self):
        update_config(folders=[{"path": "/deck/games", "type": "game"}])
        data = make_backup(self.a)
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        self.assertIn("backup.json", names)
        self.assertTrue(any(n.startswith("art/") for n in names))          # the cover you picked comes along
        bj = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("backup.json"))
        self.assertNotIn("Nothing Set", [g["title"] for g in bj["games"]])  # nothing to keep for it
        self.assertNotIn("folders", bj["settings"])                       # this machine's folders stay here

        r = restore_backup(self.b, data)
        self.assertEqual((r["games"], r["waiting"], r["wishlist"]), (2, 1, 1))
        hk = self.b.get("folder:/run/media/deck/sd/Hollow Knight")
        ex = json.loads(hk["extra"])
        self.assertEqual((hk["favorite"], hk["status"], ex["rating"], ex["notes"]), (1, "playing", 5, "get the dash first"))
        self.assertEqual(hk["playtime"], 700)                              # play time is never lowered
        self.assertTrue(hk["cover"].startswith(str(ART_DIR)))
        self.assertEqual(open(hk["cover"], "rb").read(), b"\x89PNG my own cover")
        self.assertIn("cover", json.loads(hk["locked"]))
        self.assertEqual(self.b.get("steam:504230")["hidden"], 1)
        log = self.b.c.execute("SELECT minutes FROM play_log WHERE game_id='folder:/run/media/deck/sd/Hollow Knight'").fetchone()
        self.assertEqual(log[0], 45)
        self.assertEqual(load_config()["folders"], [{"path": "/deck/games", "type": "game"}])

    def test_games_installed_later_are_restored_then(self):
        restore_backup(self.b, make_backup(self.a))
        self.assertEqual(apply_pending(self.b), 0)                         # Jak isn't on the Deck yet
        self.b.insert(game("rom:ps2:/run/media/deck/sd/roms/ps2/Jak.iso", "Jak and Daxter", source="rom", platform="PlayStation 2"))
        self.assertEqual(apply_pending(self.b), 1)
        self.assertEqual(self.b.get("rom:ps2:/run/media/deck/sd/roms/ps2/Jak.iso")["playtime"], 90)
        self.assertFalse(PENDING.exists())

    def test_restoring_twice_changes_nothing_more(self):
        data = make_backup(self.a)
        restore_backup(self.b, data)
        first = self.b.get("folder:/run/media/deck/sd/Hollow Knight")
        r = restore_backup(self.b, data)
        self.assertEqual(r["wishlist"], 0)
        again = self.b.get("folder:/run/media/deck/sd/Hollow Knight")
        self.assertEqual({k: again[k] for k in ("favorite", "playtime", "status", "locked")},
                         {k: first[k] for k in ("favorite", "playtime", "status", "locked")})

    def test_not_a_backup(self):
        for bad in (b"hello", self._zip({"other.txt": "x"}), self._zip({"backup.json": json.dumps({"format": 99})})):
            with self.assertRaises(ValueError):
                restore_backup(self.b, bad)

    def _zip(self, files):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        return buf.getvalue()

    def test_weekly_backup_keeps_the_last_four(self):
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        for f in BACKUP_DIR.glob("*"):
            f.unlink()
        for i in range(5):
            f = BACKUP_DIR / f"gameshelf-2026-0{i + 1}-01.gsbackup"
            f.write_bytes(b"x")
            os.utime(f, (time.time() - 30 * 86400, time.time() - 30 * 86400))
        self.assertIsNotNone(auto_backup(self.a))
        self.assertEqual(len(list(BACKUP_DIR.glob("*.gsbackup"))), 4)
        self.assertIsNone(auto_backup(self.a))                             # not again this week


if __name__ == "__main__":
    unittest.main()
