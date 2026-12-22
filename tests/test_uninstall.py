"""Uninstalling from a game's page: the right files go to the Trash, and nothing else ever does."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_uninstall as U
from gs_db import DB
from gs_sources import G, import_folder_games, import_roms
from gs_util import update_config


class Uninstall(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gs-un-", dir=_env.HOME))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.roms, self.games, self.bin = self.root / "PS1 Games", self.root / "PC", self.root / "bin"
        self.bin.mkdir()
        self.folders = [{"type": "roms", "platform": "ps1", "path": str(self.roms)}, {"type": "games", "path": str(self.games)}]
        update_config(folders=self.folders)
        self.addCleanup(update_config, folders=[])
        self.db = DB(self.root / "t.db")
        self.trash_works = True
        for p in (mock.patch.object(U, "_trash", self.trash), mock.patch.object(U, "_back_up_saves"),
                  mock.patch("gs_uninstall.shutil.which", lambda n: "/usr/bin/gio" if n == "gio" else None)):
            p.start()
            self.addCleanup(p.stop)

    def trash(self, p):
        if self.trash_works:
            shutil.move(str(p), self.bin / p.name)
        return self.trash_works

    def scan(self):
        for g in import_roms(self.folders) + import_folder_games(self.folders):
            if not self.db.get(g["id"]):
                self.db.insert(g)
        return {g["title"]: g for g in self.db.all()}

    def go(self, g, **kw):
        return U.uninstall(self.db, None, g, U.plan(self.db, g).get("paths"), **kw)

    def test_a_disc_game_goes_with_all_its_tracks_and_leaves_the_others(self):
        for n in ("Crash", "Spyro"):
            _env.write(self.roms / f"{n}.cue", f'FILE "{n} (Track 1).bin" BINARY\nFILE "{n} (Track 2).bin" BINARY\n')
            for t in (1, 2):
                _env.write(self.roms / f"{n} (Track {t}).bin", b"x" * 100)
        g = self.scan()["Crash"]
        self.assertEqual(len(self.db.all()), 2)                        # a track isn't a game of its own
        self.assertEqual(len(U.plan(self.db, g)["paths"]), 3)
        self.go(g)
        self.assertEqual(sorted(p.name for p in self.roms.iterdir()), ["Spyro (Track 1).bin", "Spyro (Track 2).bin", "Spyro.cue"])
        self.assertIsNone(self.db.get(g["id"]))

    def test_every_disc_goes_and_a_games_own_subfolder_goes_whole(self):
        for n in (1, 2):
            _env.write(self.roms / f"FF7 (Disc {n}).chd", b"x")
            _env.write(self.roms / f"FF8/FF8 (Disc {n}).chd", b"x")
        _env.write(self.roms / "FF8/cover.jpg", b"x")
        got = self.scan()
        self.assertEqual(len(U.plan(self.db, got["FF7"])["paths"]), 2)
        self.assertEqual(U.plan(self.db, got["FF8"])["paths"], [str(self.roms / "FF8")])
        _env.write(self.roms / "FF8/FF8.srm", b"save")                 # a save in there: only the discs go
        self.assertEqual(len(U.plan(self.db, got["FF8"])["paths"]), 2)

    def test_what_you_set_is_kept(self):
        _env.write(self.roms / "Crash.chd", b"x")
        g = self.scan()["Crash"]
        self.db.update(g["id"], favorite=1, playtime=60)
        self.go(self.db.get(g["id"]))
        g = self.db.get(g["id"])
        self.assertEqual((g["installed"], g["favorite"], g["playtime"]), (0, 1, 60))

    def test_a_shortcut_goes_but_not_the_game_it_points_to(self):
        real = self.root / "Projects/MyPort"
        _env.write(real / "play.sh", "#!/bin/bash\n", 0o755)
        self.games.mkdir()
        (self.games / "My Port").symlink_to(real)
        g = self.scan()["My Port"]
        pl = U.plan(self.db, g)
        self.assertEqual((pl["bytes"], pl["shortcuts"][0]["to"]), (0, str(real)))
        self.go(g)
        self.assertTrue((real / "play.sh").exists())
        self.assertFalse((self.games / "My Port").is_symlink())

    def test_deleting_for_good_only_unlinks_a_shortcut(self):
        real = _env.write(self.root / "Projects/P/play.sh", "#!/bin/bash\n", 0o755).parent
        self.games.mkdir()
        (self.games / "P").symlink_to(real)
        self.go(self.scan()["P"], permanent=True)
        self.assertTrue((real / "play.sh").exists())

    def test_folders_with_other_games_or_your_own_folders_are_refused(self):
        _env.write(self.games / "Pack/a.x86_64", b"\x7fELF", 0o755)
        self.scan()
        self.db.insert(G("manual", "in", "Inside", launch={"type": "file", "file": "x"}, path=str(self.games / "Pack/sub/other.exe")))
        _env.write(self.games / "Pack/sub/other.exe", b"MZ")
        g = next(x for x in self.db.all("source='folder'"))
        self.assertEqual(U.plan(self.db, g)["how"], "no")
        with self.assertRaises(RuntimeError):
            self.go(g)
        for p in (self.games, _env.HOME, _env.HOME / "Games", self.root):
            bad = {**g, "path": str(p)}
            self.assertEqual(U.plan(self.db, bad)["how"], "no", p)
        self.assertTrue((self.games / "Pack/a.x86_64").exists())

    def test_a_game_that_is_its_own_library_folder(self):
        d = _env.write(self.root / "Solo/solo.x86_64", b"\x7fELF", 0o755).parent
        self.folders = [{"type": "game", "path": str(d)}]
        update_config(folders=self.folders)
        self.go(self.scan()["Solo"])
        self.assertFalse(d.exists())
        from gs_util import load_config
        self.assertEqual(load_config()["folders"], [])

    def test_no_trash_on_that_drive_asks_before_deleting(self):
        f = _env.write(self.roms / "Crash.chd", b"x")
        g = self.scan()["Crash"]
        self.trash_works = False
        self.assertEqual(self.go(g), {"no_trash": True})
        self.assertTrue(f.exists() and self.db.get(g["id"])["installed"])
        self.go(g, permanent=True)
        self.assertFalse(f.exists())

    def test_only_what_you_were_shown_goes(self):
        f = _env.write(self.roms / "Crash.chd", b"x")
        g = self.scan()["Crash"]
        with self.assertRaisesRegex(RuntimeError, "changed in the meantime"):
            U.uninstall(self.db, None, g, ["/something/else"])
        self.assertTrue(f.exists())

    def test_store_games_open_their_store(self):
        g = G("steam", "504230", "Celeste", launch={"type": "url", "url": "x"})
        self.db.insert(g)
        lib = mock.Mock()
        with mock.patch("gs_uninstall.subprocess.Popen") as p, mock.patch.object(U, "_watch") as w:
            U.uninstall(self.db, lib, self.db.get(g["id"]))
        self.assertEqual(p.call_args[0][0], ["xdg-open", "steam://uninstall/504230"])
        w.assert_called_once()
        lib.scan.side_effect = lambda: self.db.update(g["id"], installed=0)
        U._watch(self.db, lib, g["id"], waits=(0.01, 0.01, 0.01))
        time.sleep(0.3)
        self.assertEqual(lib.scan.call_count, 1)


if __name__ == "__main__":
    unittest.main()
