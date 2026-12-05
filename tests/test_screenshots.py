"""Screenshots: Steam's (incl. Game Mode shortcuts), emulators', and anything taken while you were playing."""
import os
import time
import unittest

import _env
from gs_db import DB
from gs_system import all_screenshots, steam_shot_ids


class Screenshots(unittest.TestCase):
    def setUp(self):
        self.db = DB(_env.HOME / f"shots-{self._testMethodName}.db")
        for g in ({"id": "steam:504230", "source": "steam", "title": "Celeste", "steam_appid": "504230"},
                  {"id": "folder:/g/Hollow Knight", "source": "folder", "title": "Hollow Knight"},
                  {"id": "rom:ps2:/r/Jak.iso", "source": "rom", "title": "Jak and Daxter", "extra": '{"rom_name": "Jak and Daxter - The Precursor Legacy (USA)"}'}):
            self.db.insert({"store": "", "platform": "PC", "installed": 1, "launch": "{}", "extra": "{}", **g})

    def test_finds_each_kind(self):
        remote = _env.HOME / ".local/share/Steam/userdata/123/760/remote"
        _env.write(remote / "504230/screenshots/20261205_1.jpg", b"\xff\xd8")
        hk_long = [i for i in steam_shot_ids(self.db.get("folder:/g/Hollow Knight")) if len(i) > 12][0]
        _env.write(remote / hk_long / "screenshots/20261205_2.jpg", b"\xff\xd8")       # Game Mode shortcut (64-bit id)
        _env.write(_env.HOME / ".config/PCSX2/snaps/Jak and Daxter - The Precursor Legacy (USA)_001.png", b"\x89PNG")
        now = int(time.time())
        self.db.update("folder:/g/Hollow Knight", playtime=20, last_played=now)            # played the last 20 minutes
        during = _env.write(_env.HOME / "Pictures/Screenshots/Screenshot_20261205_1.png", b"\x89PNG")
        os.utime(during, (now - 600, now - 600))
        before = _env.write(_env.HOME / "Pictures/Screenshots/Screenshot_20261204_1.png", b"\x89PNG")
        os.utime(before, (now - 86400, now - 86400))                                       # not while playing
        shots = all_screenshots(self.db, fresh=True)
        self.assertEqual(len(shots["steam:504230"]), 1)
        self.assertIn(str(during), shots["folder:/g/Hollow Knight"])
        self.assertNotIn(str(before), sum(shots.values(), []))
        self.assertEqual(len([p for p in shots["folder:/g/Hollow Knight"] if "760" in p]), 1)
        self.assertEqual(len(shots["rom:ps2:/r/Jak.iso"]), 1)


if __name__ == "__main__":
    unittest.main()
