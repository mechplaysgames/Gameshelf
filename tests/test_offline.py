"""Games on a drive that isn't mounted yet stay put; games that are really gone (or renamed) are cleaned up."""
import json
import shutil
import time
import unittest

import _env
from gs_db import DB
from gs_sources import SHRINK_GRACE, Library, offline, wait_for_drives
from gs_util import update_config


class Offline(unittest.TestCase):
    def setUp(self):
        self.base = _env.HOME / f"offline-{self._testMethodName}"
        self.drive = self.base / "Drive1/PS2 Games"          # the real files, on a second drive
        self.lib = self.base / "Games/PS2 Games"               # the folder Gameshelf scans: shortcuts to the drive
        self.lib.mkdir(parents=True)
        self.names = ["Okami", "Jak II", "Sly 2", "Ratchet & Clank", "Bully", "Manhunt"]
        for n in self.names:
            real = _env.write(self.drive / f"{n}.iso")
            (self.lib / f"{n}.iso").symlink_to(real)
        self.folders = [{"path": str(self.lib), "type": "roms", "platform": "ps2"}]
        update_config(folders=self.folders, sources={"steam": False, "heroic": False, "lutris": False, "folders": True})
        self.db = DB(self.base / "lib.db")
        self.libr = Library(self.db)
        self.libr.scan()

    def titles(self, installed_only=False):
        return {g["title"] for g in self.db.all("source='rom'" + (" AND installed=1" if installed_only else ""))}

    def unmount(self):
        shutil.move(str(self.drive.parent), str(self.base / "unmounted"))

    def mount(self):
        shutil.move(str(self.base / "unmounted"), str(self.drive.parent))

    def test_unmounted_drive_leaves_games_alone(self):
        _env.write(self.lib / "Fatal Frame Recomp/Fatal Frame (USA).iso")   # a real file on this drive: still found
        self.libr.scan()
        gid = next(g["id"] for g in self.db.all("source='rom'") if g["title"] == "Okami")
        self.db.update(gid, extra=json.dumps({**json.loads(self.db.get(gid)["extra"]), "args": "-fullscreen"}))
        added = {g["id"]: g["added_at"] for g in self.db.all("source='rom'")}
        self.unmount()
        self.assertTrue(offline(self.lib / "Okami.iso", [self.lib]))
        self.libr.scan()
        self.assertEqual(self.titles(installed_only=True), set(self.names) | {"Fatal Frame"})   # nothing deleted or hidden
        self.mount()
        self.libr.scan()
        self.assertEqual({g["id"]: g["added_at"] for g in self.db.all("source='rom'")}, added)   # not re-added as new
        self.assertEqual(json.loads(self.db.get(gid)["extra"])["args"], "-fullscreen")

    def test_a_deleted_game_is_removed(self):
        (self.lib / "Bully.iso").unlink()
        (self.drive / "Bully.iso").unlink()
        self.libr.scan()
        self.assertNotIn("Bully", self.titles())

    def test_launch_options_count_as_your_data(self):
        gid = next(g["id"] for g in self.db.all("source='rom'") if g["title"] == "Sly 2")
        self.db.update(gid, extra=json.dumps({**json.loads(self.db.get(gid)["extra"]), "args": "-nogui"}))
        (self.lib / "Sly 2.iso").unlink()
        self.libr.scan()
        kept = self.db.get(gid)
        self.assertIsNotNone(kept)
        self.assertEqual(kept["installed"], 0)

    def test_renamed_folder_leaves_no_ghost(self):
        _env.write(self.lib / "Kuon (USA)/Kuon (USA).iso")
        self.libr.scan()
        old = next(g for g in self.db.all("source='rom'") if g["title"] == "Kuon")
        self.db.update(old["id"], playtime=42)
        (self.lib / "Kuon (USA)").rename(self.lib / "Kuon")
        (self.lib / "Kuon/Kuon (USA).iso").rename(self.lib / "Kuon/Kuon.iso")
        self.libr.scan()
        kuons = [g for g in self.db.all("source='rom'") if g["title"] == "Kuon"]
        self.assertEqual(len(kuons), 1)                       # no "not installed" ghost of the old path
        self.assertEqual(kuons[0]["playtime"], 42)            # play time came along
        self.assertTrue(kuons[0]["path"].endswith("Kuon/Kuon.iso"))

    def test_bin_next_to_its_cue_is_one_game(self):
        _env.write(self.lib / "Oni/Oni.bin")
        self.libr.scan()
        old = next(g for g in self.db.all("source='rom'") if g["title"] == "Oni")
        self.db.update(old["id"], favorite=1)
        _env.write(self.lib / "Oni/Oni.cue", 'FILE "Oni.bin" BINARY')   # the .cue appears: it's the file to launch now
        self.libr.scan()
        onis = [g for g in self.db.all("source='rom'") if g["title"] == "Oni"]
        self.assertEqual(len(onis), 1)
        self.assertTrue(onis[0]["path"].endswith("Oni.cue"))
        self.assertEqual(onis[0]["favorite"], 1)

    def test_game_folder_that_is_a_shortcut_is_found(self):
        real = _env.write(self.drive / "Crash Bandicoot - The Wrath of Cortex/Crash.bin")
        _env.write(real.with_suffix(".cue"), 'FILE "Crash.bin" BINARY')
        (self.lib / "Crash Bandicoot - The Wrath of Cortex").symlink_to(real.parent)
        self.libr.scan()
        crash = [g for g in self.db.all("source='rom' AND installed=1") if g["title"].startswith("Crash")]
        self.assertEqual(len(crash), 1)
        self.assertTrue(crash[0]["path"].endswith("Crash.cue"))

    def test_sudden_drop_waits_before_removing(self):
        for n in self.names[1:]:                              # 5 of 6 files vanish at once (not shortcuts this time)
            (self.lib / f"{n}.iso").unlink()
        self.libr.scan()
        self.assertEqual(self.titles(), set(self.names))      # held: looks like a drive problem
        key = f"rom:{self.lib}"
        self.libr.shrunk_since[key] = time.time() - SHRINK_GRACE - 1
        self.libr.scan()
        self.assertEqual(self.titles(), {"Okami"})            # still gone after the grace period: removed

    def test_first_scan_waits_for_the_drive(self):
        self.assertTrue(wait_for_drives(self.db, self.folders, timeout=1, step=0.1))
        self.unmount()
        t = time.time()
        self.assertFalse(wait_for_drives(self.db, self.folders, timeout=0.5, step=0.1))
        self.assertGreaterEqual(time.time() - t, 0.5)
        self.mount()


if __name__ == "__main__":
    unittest.main()
