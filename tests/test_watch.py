"""A game copied into one of your folders is noticed within seconds (Linux inotify)."""
import os
import threading
import time
import unittest

import _env
from gs_watch import FolderWatcher


class Watch(unittest.TestCase):
    def setUp(self):
        self.base = _env.HOME / f"watch-{self._testMethodName}"
        self.roms = self.base / "PS2 Games"
        self.games = self.base / "PC Games"
        self.roms.mkdir(parents=True)
        (self.games / "Old Game").mkdir(parents=True)
        self.calls = []
        self.hit = threading.Event()
        folders = [{"path": str(self.roms), "type": "roms", "platform": "ps2"},
                   {"path": str(self.games), "type": "games"}]
        self.w = FolderWatcher(self.changed, debounce=0.3, recheck=0.5, folders=folders)
        self.w.start()
        self.assertTrue(self.w.ready.wait(5))
        if self.w.fd < 0:
            self.skipTest("inotify not available")

    def tearDown(self):
        self.w.stop()
        self.w.join(5)

    def changed(self):
        self.calls.append(time.time())
        self.hit.set()

    def test_new_rom_is_noticed(self):
        _env.write(self.roms / "Okami.iso", "disc")
        self.assertTrue(self.hit.wait(5))

    def test_a_game_in_its_own_new_folder_is_noticed(self):
        _env.write(self.roms / "Kuon (USA)" / "Kuon.iso", "disc")
        self.assertTrue(self.hit.wait(5))

    def test_new_pc_game_folder_is_noticed(self):
        (self.games / "New Game").mkdir()
        self.assertTrue(self.hit.wait(5))

    def test_a_copy_in_progress_waits_until_it_is_quiet(self):
        for i in range(5):                     # lots of changes in a row: one rescan at the end
            _env.write(self.roms / f"part{i}.iso", "x")
            time.sleep(0.1)
        self.assertTrue(self.hit.wait(5))
        time.sleep(0.6)
        self.assertEqual(len(self.calls), 1)

    def test_saves_and_settings_written_while_playing_are_ignored(self):
        (self.roms / "PS2 Saves" / "PS2 Saves.ps2").mkdir(parents=True)
        self.assertTrue(self.hit.wait(5))      # a new folder is a rescan (it could be a game)...
        time.sleep(0.8)                        # ...and the watcher picks up the folders inside it
        self.hit.clear()
        self.calls.clear()
        _env.write(self.roms / "PS2 Saves" / "PS2 Saves.ps2" / "_pcsx2_superblock", "x")
        (self.roms / "PS2 Saves" / "PS2 Saves.ps2" / "BASLUS-20743").mkdir()
        _env.write(self.games / "Old Game" / "settings.ini", "fps=60")
        _env.write(self.games / "Old Game" / "game.log", "started")
        self.assertFalse(self.hit.wait(1.2))

    def test_a_memory_card_folder_next_to_the_games_is_left_alone(self):
        (self.roms / "Memcards.ps2").mkdir()
        self.assertTrue(self.hit.wait(5))
        time.sleep(0.8)
        self.hit.clear()
        (self.roms / "Memcards.ps2" / "BESLES-12345").mkdir()
        self.assertFalse(self.hit.wait(1.2))

    def test_a_launcher_arriving_in_a_game_folder_is_noticed(self):
        _env.write(self.games / "Old Game" / "Game.AppImage", "x")
        self.assertTrue(self.hit.wait(5))

    def test_downloads_in_progress_are_ignored(self):
        _env.write(self.roms / "Okami.iso.part", "x")
        self.assertFalse(self.hit.wait(1))

    def test_a_shortcut_to_a_game_elsewhere_is_noticed(self):
        real = _env.write(self.base / "Drive2/Jak II.iso", "disc")
        os.symlink(real, self.roms / "Jak II.iso")
        self.assertTrue(self.hit.wait(5))

    def test_a_folder_that_appears_later_is_watched(self):
        self.w.stop()
        self.w.join(5)
        late = self.base / "Drive3/Games"
        self.w = FolderWatcher(self.changed, debounce=0.3, recheck=0.3,
                               folders=[{"path": str(late), "type": "roms", "platform": "ps1"}])
        self.w.start()
        self.w.ready.wait(5)
        late.mkdir(parents=True)               # the drive mounts after Gameshelf started
        time.sleep(1.5)
        _env.write(late / "Spyro.chd", "disc")
        self.assertTrue(self.hit.wait(5))


if __name__ == "__main__":
    unittest.main()
