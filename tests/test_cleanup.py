"""Leftover cleanup: only ever removes what it showed you, and only leftovers."""
import shutil
import unittest
from unittest import mock

import _env
from gs_cleanup import find_leftovers, remove_leftovers
from gs_db import DB

STEAMAPPS = _env.HOME / ".local/share/Steam/steamapps"


class Leftovers(unittest.TestCase):
    def setUp(self):
        self.db = DB(_env.HOME / f"cleanup-{self._testMethodName}.db")
        _env.write(STEAMAPPS / "compatdata/999999/pfx/user.reg", "x" * 5000)       # uninstalled game's prefix
        _env.write(STEAMAPPS / "compatdata/504230/pfx/user.reg", "x" * 5000)       # Celeste is installed
        _env.write(STEAMAPPS / "compatdata/0/pfx/user.reg", "x")
        _env.write(_env.HOME / "Games/umu/old-game/drive_c/x.dat", "x" * 5000)     # Gameshelf prefix nobody uses
        _env.write(_env.HOME / "Games/umu/umu-default/drive_c/x.dat", "x" * 5000)  # the shared default prefix

    def tearDown(self):
        for p in (STEAMAPPS / "compatdata", _env.HOME / "Games/umu"):
            shutil.rmtree(p, ignore_errors=True)

    def paths(self):
        return {x["path"] for x in find_leftovers(self.db)}

    def test_finds_only_real_leftovers(self):
        found = self.paths()
        self.assertIn(str(STEAMAPPS / "compatdata/999999"), found)
        self.assertIn(str(_env.HOME / "Games/umu/old-game"), found)
        self.assertNotIn(str(STEAMAPPS / "compatdata/504230"), found)     # installed game
        self.assertNotIn(str(STEAMAPPS / "compatdata/0"), found)
        self.assertNotIn(str(_env.HOME / "Games/umu/umu-default"), found)  # still used

    @mock.patch("gs_cleanup.shutil.which", return_value=None)     # no Trash available: deletes
    def test_never_removes_anything_it_didnt_list(self, _):
        game = _env.HOME / "Games/Hollow Knight"
        r = remove_leftovers(self.db, [str(game), str(_env.HOME), str(STEAMAPPS / "compatdata/504230")])
        self.assertEqual((r["removed"], r["failed"]), (0, 3))
        self.assertTrue((game / "hollow_knight.x86_64").exists())
        self.assertTrue((STEAMAPPS / "compatdata/504230").exists())

    @mock.patch("gs_cleanup.shutil.which", return_value=None)
    def test_removes_a_listed_leftover(self, _):
        p = str(STEAMAPPS / "compatdata/999999")
        r = remove_leftovers(self.db, [p])
        self.assertEqual(r["removed"], 1)
        self.assertFalse((STEAMAPPS / "compatdata/999999").exists())

    @mock.patch("gs_cleanup.shutil.which", return_value="/usr/bin/gio")
    @mock.patch("gs_cleanup.subprocess.call", return_value=1)
    def test_if_trash_fails_nothing_is_deleted_for_good(self, *_):
        r = remove_leftovers(self.db, [str(STEAMAPPS / "compatdata/999999")])
        self.assertEqual(r["failed"], 1)
        self.assertTrue((STEAMAPPS / "compatdata/999999").exists())


if __name__ == "__main__":
    unittest.main()
