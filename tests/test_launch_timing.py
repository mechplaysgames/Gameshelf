"""Launch timing: one log line per launch saying how long Gameshelf took from Play to starting the game."""
import json
import time
import unittest

import _env
from gs_db import DB
from gs_launch import Launcher


class Timing(unittest.TestCase):
    def test_each_launch_logs_how_long_it_took(self):
        db = DB(_env.HOME / "timing.db")
        db.insert({"id": "folder:/games/Quick", "source": "folder", "store": "", "title": "Quick Game", "platform": "pc",
                   "installed": 1, "extra": "{}", "launch": json.dumps({"type": "command", "command": "true"})})
        from unittest import mock
        import gs_launch
        lines = []
        with mock.patch.object(gs_launch, "log", side_effect=lambda *a: lines.append(" ".join(map(str, a)))):
            Launcher(db).launch("folder:/games/Quick")
            time.sleep(0.3)
        line = next((x for x in lines if "launch timing: Quick Game" in x), "")
        self.assertRegex(line, r"launch timing: Quick Game - \d+ ms from Play to starting the game")


class VaultQuickCheck(unittest.TestCase):
    def test_an_unchanged_backup_reads_no_save_files(self):
        from unittest import mock
        import gs_vault as V
        from test_vault import CFG, Base
        b = Base()
        b.setUp()
        V.backup(b.spyro, cfg=CFG)
        with mock.patch.object(V, "_hash", side_effect=AssertionError("read the files")):
            r = V.backup(b.spyro, cfg=CFG)
        self.assertEqual(r["why"], "unchanged since the last backup")


if __name__ == "__main__":
    unittest.main()
