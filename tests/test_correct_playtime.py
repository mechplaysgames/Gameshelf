"""Correcting play time by hand: one day, a total, per profile, surviving rescans, and undo."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import _env  # noqa: F401
import gs_playtime
from gs_db import DB, set_extra
from gs_playtime import correct_playtime, play_stats, playtime_of, year_review
from gs_sources import G, Library
from gs_util import ACTIVE_PROFILE

DAY = date(2026, 12, 18).isoformat()


class CorrectPlaytime(unittest.TestCase):
    def setUp(self):
        self.db = DB(Path(tempfile.mkdtemp()) / "l.db")
        for i, t in (("a", "Blitz"), ("b", "Def Jam")):
            self.db.insert(G("manual", i, t, launch={"type": "command", "command": "true"}, path=f"/g/{i}", added_at=1))
            self.db.c.execute("UPDATE games SET installed=1, playtime=1000 WHERE id=?", (f"manual:{i}",))
            self.db.c.execute("INSERT INTO play_log VALUES(?,?,?)", (DAY, f"manual:{i}", 600))
        self.db.c.commit()

    def tearDown(self):
        ACTIVE_PROFILE[0] = "main"

    def total(self, g):
        return self.db.get(g)["playtime"]

    def test_a_day_and_the_totals(self):
        self.assertEqual([(g["id"], g["minutes"], g["total"]) for g in playtime_of(self.db, day=DAY)["games"]],
                         [("manual:a", 600, 1000), ("manual:b", 600, 1000)])
        was = correct_playtime(self.db, [{"id": "manual:a", "day": DAY, "minutes": 60}, {"id": "manual:b", "day": DAY, "minutes": 0}],
                               {"manual:a": 460, "manual:b": 400})
        self.assertEqual((self.total("manual:a"), self.total("manual:b")), (460, 400))
        self.assertEqual(playtime_of(self.db, "manual:b")["days"], [])
        self.assertEqual(self.db.play_rows(), [(DAY, "manual:a", 60)])           # nothing was added to today
        self.assertEqual(play_stats(self.db)["total_minutes"], 860)
        self.assertEqual(year_review(self.db, 2026)["minutes"], 60)
        correct_playtime(self.db, was["days"], was["totals"])
        self.assertEqual((self.total("manual:a"), self.total("manual:b")), (1000, 1000))
        self.assertEqual(sorted(self.db.play_rows()), [(DAY, "manual:a", 600), (DAY, "manual:b", 600)])
        self.assertEqual(json.loads(self.db.get("manual:a")["extra"])["pt_offset"], 0)

    def test_only_your_own_profiles_time(self):
        self.db.c.execute("INSERT INTO profile_data(profile, game_id, playtime) VALUES('kid', 'manual:a', 300)")
        self.db.c.execute("INSERT INTO play_log_profile VALUES('kid', ?, 'manual:a', 200)", (DAY,))
        self.assertEqual(playtime_of(self.db, "manual:a")["total"], 700)
        correct_playtime(self.db, [{"id": "manual:a", "day": DAY, "minutes": 10}], {"manual:a": 100})
        self.assertEqual(self.total("manual:a"), 400)                              # 100 yours + 300 theirs
        self.assertEqual(self.db.play_rows("kid"), [(DAY, "manual:a", 200)])
        self.assertIn((DAY, "manual:a", 10), self.db.play_rows("main"))
        ACTIVE_PROFILE[0] = "kid"
        with mock.patch.object(gs_playtime, "active_profile", return_value={"id": "kid", "name": "K"}):
            was = correct_playtime(self.db, [{"id": "manual:a", "day": DAY, "minutes": 50}], {"manual:a": 60})
        self.assertEqual(was, {"days": [{"id": "manual:a", "day": DAY, "minutes": 200}], "totals": {"manual:a": 300}})
        self.assertEqual(self.total("manual:a"), 160)
        self.assertIn((DAY, "manual:a", 10), self.db.play_rows("main"))
        with mock.patch.object(gs_playtime, "active_profile", return_value={"id": "kid", "kids": True}), self.assertRaises(RuntimeError):
            correct_playtime(self.db, [], {"manual:a": 0})

    def test_nonsense_changes_nothing(self):
        for days, totals in (([{"id": "manual:a", "day": DAY, "minutes": 1500}], {}), ([{"id": "manual:a", "day": DAY, "minutes": -1}], {}),
                             ([{"id": "nope", "day": DAY, "minutes": 1}], {"manual:a": 1}), ([], {"manual:a": -5}),
                             ([{"id": "manual:a", "day": (date.today() + timedelta(days=400)).isoformat(), "minutes": 1}], {})):
            with self.assertRaises(RuntimeError):
                correct_playtime(self.db, days, totals)
        self.assertEqual((self.total("manual:a"), len(self.db.play_rows())), (1000, 2))

    def test_the_longest_session_follows_a_corrected_day(self):
        from datetime import datetime
        s = int(datetime(2026, 12, 18, 12).timestamp())
        self.db.c.execute("INSERT INTO sessions VALUES('manual:a', ?, ?)", (s, s + 590 * 60))
        self.assertEqual(year_review(self.db, 2026)["longest"]["minutes"], 590)
        correct_playtime(self.db, [{"id": "manual:a", "day": DAY, "minutes": 60}], {})
        self.assertIsNone(year_review(self.db, 2026)["longest"])


class Rescan(unittest.TestCase):
    """Steam keeps reporting its own total; a rescan must not bring back what you took off."""
    def scan(self, minutes):
        g = G("steam", "1", "Celeste", launch={"type": "steam", "appid": "1"}, path="/s/Celeste", steam_appid="1", playtime=minutes)
        g["installed"] = 1
        with mock.patch("gs_sources.load_config", return_value={**self.cfg, "sources": {"steam": True}}), \
                mock.patch("gs_sources.import_steam", return_value=[g]):
            Library(self.db).scan()
        return self.db.get("steam:1")["playtime"]

    def test_a_corrected_steam_total_stays(self):
        from gs_util import load_config
        self.cfg = load_config()
        self.db = DB(Path(tempfile.mkdtemp()) / "l.db")
        self.assertEqual(self.scan(1000), 1000)
        correct_playtime(self.db, [], {"steam:1": 400})
        self.assertEqual(self.scan(1000), 400)
        self.assertEqual(self.scan(1030), 430)                  # half an hour more on Steam: half an hour more here
        correct_playtime(self.db, [], {"steam:1": 500})
        self.assertEqual((self.scan(1030), self.scan(1040)), (500, 510))


class CarriedOver(unittest.TestCase):
    def test_carried_over_play_time_isnt_todays(self):
        """A renamed game file or a restored backup used to add the game's whole play time to today."""
        db = DB(Path(tempfile.mkdtemp()) / "l.db")
        db.insert(G("manual", "a", "Blitz", launch={"type": "command", "command": "true"}, path="/g/a", added_at=1))
        db.update("manual:a", count_play=False, playtime=600)
        self.assertEqual((db.get("manual:a")["playtime"], db.play_rows()), (600, []))
        db.update("manual:a", playtime=610)
        self.assertEqual(db.play_rows(), [(date.today().isoformat(), "manual:a", 10)])

    def test_backup_keeps_a_correction(self):
        from gs_backup import _apply_game, _personal
        db = DB(Path(tempfile.mkdtemp()) / "l.db")
        for i in "ab":
            db.insert(G("manual", i, "Blitz " + i, launch={"type": "command", "command": "true"}, path="/g/" + i, added_at=1))
            db.update(f"manual:{i}", count_play=False, playtime=1000)
        correct_playtime(db, [], {"manual:a": 300})
        _apply_game(db, "manual:b", _personal(db.get("manual:a")), None)          # onto a PC where Steam says 1000
        self.assertEqual((db.get("manual:b")["playtime"], db.play_rows()), (300, []))
        set_extra(db, "manual:b", notes="x")
        _apply_game(db, "manual:a", {"playtime": 1000}, None)                      # an older backup from before the correction
        self.assertEqual(db.get("manual:a")["playtime"], 300)


if __name__ == "__main__":
    unittest.main()
