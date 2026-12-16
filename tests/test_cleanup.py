"""Leftover cleanup: only ever removes what it showed you, and only leftovers."""
import shutil
from pathlib import Path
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



class OldGeProton(unittest.TestCase):
    """Old GE-Proton versions nothing uses are offered for clean-up; the newest two and any in use are kept."""

    def test_only_unused_old_versions_are_offered(self):
        import json
        import shutil
        import tempfile
        from gs_db import DB
        from gs_sources import G
        import gs_cleanup as C
        d = Path(tempfile.mkdtemp())
        try:
            for name in ("GE-Proton11-19-x86_64", "GE-Proton11-18-x86_64", "GE-Proton11-17-x86_64", "GE-Proton11-12",
                         "GE-Proton11-12-x86_64", "GE-Proton11-5-x86_64", "GE-Proton11-3", "Proton-CachyOS Latest"):
                _env.write(d / name / "proton", "#!/bin/sh\n")
            (d / "GE-Proton10-1").mkdir()                            # not a Proton (no proton file): left alone
            db = DB(d / "lib.db")
            db.insert(G("folder", "/g/Mouse", "MOUSE", launch={"type": "file", "file": "/g/Mouse/MOUSE.exe"},
                        extra=json.dumps({"proton": str(d / "GE-Proton11-17-x86_64")})))
            _env.write(_env.HOME / ".local/share/Steam/config/config.vdf",
                       '"CompatToolMapping" { "12345" { "name" "GE-Proton11-12" "config" "" } }')
            names = sorted(x["title"] for x in C.old_ge_protons(db, d))
            self.assertEqual(names, ["GE-Proton11-3", "GE-Proton11-5-x86_64"])
        finally:
            shutil.rmtree(d, ignore_errors=True)
            (_env.HOME / ".local/share/Steam/config/config.vdf").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
