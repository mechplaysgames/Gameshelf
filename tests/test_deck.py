"""Steam Deck edition: Game Mode detection, battery saver, EmuDeck folders and emulator AppImages."""
import os
import unittest
from unittest import mock

import _env
import gs_util
from gs_deck import appimage_emulators, deck_setup, emudeck_rom_folders, emulation_roots
from gs_util import load_config, update_config


class GameMode(unittest.TestCase):
    def test_detects_gamescope_session(self):
        for env in ({"XDG_CURRENT_DESKTOP": "gamescope"}, {"SteamGamepadUI": "1"},
                    {"GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0", "SteamDeck": "1"}):
            with mock.patch.dict(os.environ, env):
                self.assertTrue(gs_util.in_game_mode(), env)

    def test_desktop_is_not_game_mode(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}):
            self.assertFalse(gs_util.in_game_mode())


class BatterySaver(unittest.TestCase):
    def tearDown(self):
        update_config(battery_saver=None)

    def test_default_on_for_deck_build_only(self):
        update_config(battery_saver=None)
        with mock.patch("gs_util.edition", return_value="deck"):
            self.assertTrue(gs_util.battery_saver_on())
        with mock.patch("gs_util.edition", return_value="desktop"), mock.patch("gs_util.on_deck_hardware", return_value=False):
            self.assertFalse(gs_util.battery_saver_on())

    def test_your_choice_wins(self):
        update_config(battery_saver=False)
        with mock.patch("gs_util.edition", return_value="deck"):
            self.assertFalse(gs_util.battery_saver_on())


class EmuDeck(unittest.TestCase):
    def test_finds_rom_folders_and_skips_empty_ones(self):
        (_env.HOME / "Emulation/roms/gba").mkdir(parents=True, exist_ok=True)   # EmuDeck makes empty ones for every system
        found = {f["platform"]: f["path"] for f in emudeck_rom_folders()}
        self.assertEqual(found.get("ps2"), str(_env.HOME / "Emulation/roms/ps2"))
        self.assertIn("snes", found)
        self.assertNotIn("gba", found)

    def test_home_emulation_folder_is_a_root(self):
        self.assertIn(_env.HOME / "Emulation", emulation_roots())

    def test_appimage_emulator_commands(self):
        cmds = appimage_emulators()
        self.assertIn("ps2", cmds)
        self.assertIn("pcsx2-Qt.AppImage", cmds["ps2"])
        self.assertIn("{rom}", cmds["ps2"])

    def test_setup_adds_folders_and_emulators_once(self):
        update_config(folders=[], emulators={})
        deck_setup()
        deck_setup()
        paths = [f["path"] for f in load_config()["folders"]]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertIn(str(_env.HOME / "Emulation/roms/ps2"), paths)
        self.assertIn("pcsx2", load_config()["emulators"]["ps2"].lower())

    def test_setup_keeps_an_emulator_you_picked(self):
        update_config(emulators={"ps2": "flatpak run net.pcsx2.PCSX2 {rom}"})
        deck_setup()
        self.assertEqual(load_config()["emulators"]["ps2"], "flatpak run net.pcsx2.PCSX2 {rom}")


if __name__ == "__main__":
    unittest.main()
