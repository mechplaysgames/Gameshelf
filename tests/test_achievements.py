"""Achievements: Steam's (from Steam's own files on this PC) and RetroAchievements'."""
import json
import time
import unittest
from unittest import mock

import _env
import gs_achievements as A
from gs_db import DB
from gs_steam import write_kv
from gs_view import public

STATS = _env.HOME / ".local/share/Steam/appcache/stats"


def make_steam_stats(appid, unlocked_bits, times=None, user="123"):
    bits = {str(i): {"name": f"ACH_{i}", "display": {"name": {"english": f"Achievement {i}", "token": "x"},
                                                        "desc": {"english": f"Do thing {i}"}, "hidden": 1 if i == 3 else 0,
                                                        "icon": f"icon{i}.jpg", "icon_gray": f"gray{i}.jpg"}} for i in range(4)}
    schema = {appid: {"gamename": "Test Game", "stats": {"1": {"type": "ACHIEVEMENTS", "bits": bits}, "2": {"type": "INT", "name": "kills"}}}}
    data = sum(1 << b for b in unlocked_bits)
    st = {"data": data}
    if times:
        st["AchievementTimes"] = {str(k): v for k, v in times.items()}
    STATS.mkdir(parents=True, exist_ok=True)
    (STATS / f"UserGameStatsSchema_{appid}.bin").write_bytes(write_kv(schema))
    (STATS / f"UserGameStats_{user}_{appid}.bin").write_bytes(write_kv({"cache": {"crc": 1, "1": st}}))


class SteamAchievements(unittest.TestCase):
    def test_reads_progress_names_and_times(self):
        make_steam_stats("504230", [0, 2], {0: 1700000000, 2: 1700001000})
        a = A.steam_achievements("504230")
        self.assertEqual((a["got"], a["total"], a["last"]), (2, 4, 1700001000))
        first = a["list"][0]
        self.assertEqual((first["name"], first["desc"], first["unlocked"], first["time"]), ("Achievement 0", "Do thing 0", True, 1700000000))
        self.assertTrue(first["icon"].endswith("/504230/icon0.jpg"))
        self.assertTrue(a["list"][1]["icon"].endswith("/gray1.jpg"))         # locked: grey icon
        self.assertTrue(a["list"][3]["hidden"])

    def test_no_achievements(self):
        self.assertIsNone(A.steam_achievements("999999"))

    def test_library_progress_and_shelves(self):
        make_steam_stats("504230", [0, 1, 2, 3])
        db = DB(_env.HOME / "ach-lib.db")
        db.insert({"id": "steam:504230", "source": "steam", "store": "Steam", "title": "Celeste", "platform": "PC",
                   "installed": 1, "launch": "{}", "extra": "{}", "steam_appid": "504230"})
        self.assertGreaterEqual(A.refresh_achievements(db), 1)
        p = public(db.get("steam:504230"))
        self.assertEqual((p["ach_got"], p["ach_total"]), (4, 4))
        self.assertEqual(A.refresh_achievements(db), 0)                     # nothing new: nothing rewritten


class RetroAchievements(unittest.TestCase):
    def setUp(self):
        from gs_util import update_config
        update_config(ra_user="dylan", ra_key="k3y")

    def tearDown(self):
        from gs_util import update_config
        update_config(ra_user="", ra_key="")

    def test_matches_your_rom_by_console_and_name(self):
        rom = {"id": "rom:ps2:/x/Jak.iso", "source": "rom", "title": "Jak and Daxter - The Precursor Legacy",
               "extra": json.dumps({"pid": "ps2"})}
        progress = [{"GameID": 1, "Title": "Jak and Daxter: The Precursor Legacy", "ConsoleName": "PlayStation 2", "NumAwarded": 5, "MaxPossible": 40},
                    {"GameID": 2, "Title": "Jak and Daxter: The Precursor Legacy", "ConsoleName": "PlayStation", "NumAwarded": 1, "MaxPossible": 10}]
        self.assertEqual(A.ra_match(rom, progress)["GameID"], 1)
        self.assertIsNone(A.ra_match({**rom, "title": "Sly Cooper"}, progress))

    def test_game_page_list(self):
        resp = {"Achievements": {"10": {"Title": "First Steps", "Description": "Start", "Points": 5, "BadgeName": "111",
                                        "DateEarned": "2026-11-30 20:15:00"},
                                 "11": {"Title": "Big One", "Description": "Finish", "Points": 25, "BadgeName": "112"}}}
        with mock.patch("gs_achievements.http_get", return_value=resp) as hg:
            a = A.ra_game(55)
        self.assertIn("u=dylan", hg.call_args.args[0])
        self.assertEqual((a["got"], a["total"]), (1, 2))
        self.assertTrue(a["list"][0]["icon"].endswith("/Badge/111.png"))
        self.assertTrue(a["list"][1]["icon"].endswith("/Badge/112_lock.png"))
        self.assertGreater(a["list"][0]["time"], 0)

    def test_needs_your_key(self):
        from gs_util import update_config
        update_config(ra_user="", ra_key="")
        with self.assertRaises(RuntimeError):
            A.ra_get("API_GetUserProfile.php")


class Sessions(unittest.TestCase):
    def test_playing_records_when(self):
        db = DB(_env.HOME / "sessions.db")
        db.insert({"id": "g", "source": "folder", "store": "", "title": "G", "platform": "PC", "installed": 1, "launch": "{}"})
        now = int(time.time())
        db.update("g", playtime=30, last_played=now)          # a 30-minute session just ended
        db.update("g", last_played=now + 60)                  # still playing a minute later
        rows = db.c.execute("SELECT start, end FROM sessions WHERE game_id='g'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][0], rows[0][1]), (now - 30 * 60, now + 60))
        db.update("g", last_played=now + 4 * 3600)            # hours later: a new session
        self.assertEqual(db.c.execute("SELECT count(*) FROM sessions").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
