"""Profiles: the PIN around a kids profile, and what each person sees."""
import tempfile
import unittest
from pathlib import Path

import _env  # noqa: F401
import gs_profiles as P
from gs_db import DB
from gs_util import ACTIVE_PROFILE, load_config, update_config

MAIN, KID, SAM = {"id": "main", "name": "Me"}, {"id": "kid", "name": "Kid", "kids": True}, {"id": "sam", "name": "Sam"}


class Profiles(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self.reset)
        self.reset()

    def reset(self):
        ACTIVE_PROFILE[0] = "main"
        update_config(profiles=[], profile_pin=None, active_profile="main")

    def test_a_kids_profile_needs_a_pin(self):
        self.assertRaisesRegex(RuntimeError, "Set a PIN", P.save_profiles, [MAIN, KID], None)
        self.assertRaisesRegex(RuntimeError, "4 to 8 digits", P.save_profiles, [MAIN, KID], "12")
        self.assertTrue(P.save_profiles([MAIN, KID], "1234")["has_pin"])
        self.assertNotIn("1234", str(load_config()["profile_pin"]))

    def test_leaving_a_kids_profile_takes_the_pin(self):
        P.save_profiles([MAIN, KID], "1234")
        P.switch_profile("kid")
        for wrong in (None, "", "4321"):
            self.assertRaisesRegex(RuntimeError, "PIN", P.switch_profile, "main", wrong)
        self.assertEqual(P.active_profile()["id"], "kid")
        P.switch_profile("main", "1234")
        self.assertEqual(P.active_profile()["id"], "main")

    def test_removing_the_active_profile_goes_back_to_yours(self):
        P.save_profiles([MAIN, SAM], None)
        P.switch_profile("sam")
        self.assertEqual(P.save_profiles([MAIN], None)["active"], "main")

    def test_each_profile_has_its_own_favorites_and_play_time(self):
        P.save_profiles([MAIN, SAM, KID], "1234")
        db = DB(Path(tempfile.mkdtemp()) / "library.db")
        items = [{"id": "a", "favorite": 1, "playtime": 50, "group": "g", "group_playtime": 60},
                 {"id": "b", "favorite": 0, "playtime": 10, "mature": 1, "group": "g", "group_playtime": 60}]
        self.assertEqual(P.overlay_profile(db, items), items)             # your own profile: as stored
        P.switch_profile("sam")
        P.profile_write(db, "a", playtime=5, title="not a profile field")
        P.profile_write(db, "b", playtime=7, favorite=1)
        a, b = P.overlay_profile(db, items)
        self.assertEqual((a["favorite"], a["playtime"], a["total_playtime"], a["group_playtime"]), (0, 5, 50, 12))
        self.assertEqual(b["favorite"], 1)
        P.switch_profile("kid")
        self.assertEqual([i["id"] for i in P.overlay_profile(db, items)], ["a"])      # mature games are hidden


if __name__ == "__main__":
    unittest.main()
