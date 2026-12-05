"""The library database: the change counter open windows watch to know when to redraw."""
import unittest

import _env
from gs_db import DB, set_extra


class ChangeCounter(unittest.TestCase):
    def setUp(self):
        self.db = DB(_env.HOME / f"db-{self._testMethodName}.db")
        self.db.insert({"id": "g1", "source": "folder", "store": "", "title": "Game", "platform": "pc", "installed": 1,
                        "launch": "{}", "extra": "{}"})

    def test_background_info_doesnt_make_windows_redraw(self):
        before = self.db.rev()
        set_extra(self.db, "g1", steamf={"features": ["local_coop"]})
        set_extra(self.db, "g1", hltb={"main": 10}, news=[])
        self.assertEqual(self.db.rev(), before)

    def test_changes_you_can_see_do(self):
        before = self.db.rev()
        self.db.update("g1", favorite=1)
        self.assertGreater(self.db.rev(), before)
        before = self.db.rev()
        set_extra(self.db, "g1", steamf={}, plan_hours=5)     # mixed with something visible
        self.assertGreater(self.db.rev(), before)

    def test_saved_info_is_still_saved(self):
        set_extra(self.db, "g1", steamf={"features": ["online_coop"]})
        self.assertIn("online_coop", self.db.get("g1")["extra"])


if __name__ == "__main__":
    unittest.main()
