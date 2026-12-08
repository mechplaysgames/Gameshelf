"""Launching: the command Gameshelf runs for each kind of game."""
import json
import os
import unittest
from unittest import mock

import _env
from gs_launch import Launcher
from gs_util import update_config


def game(launch, **kw):
    g = {"id": "x", "source": "folder", "store": "", "title": "Test Game", "platform": "pc", "launch": json.dumps(launch),
         "extra": "{}", "steam_appid": None}
    g.update(kw)
    return g


class Commands(unittest.TestCase):
    def setUp(self):
        self.l = Launcher.__new__(Launcher)

    def build(self, g):
        return self.l.build(g, dry=True)

    def test_emulator_template(self):
        update_config(emulators={"ps2": '"/apps/pcsx2.AppImage" -batch -fullscreen -- {rom}'})
        cmd, _, cwd = self.build(game({"type": "rom", "platform": "ps2", "file": "/roms/ps2/Jak (USA).iso"}))
        self.assertEqual(cmd, ["/apps/pcsx2.AppImage", "-batch", "-fullscreen", "--", "/roms/ps2/Jak (USA).iso"])
        self.assertEqual(cwd, "/roms/ps2")

    def test_flatpak_emulator_gets_access_to_the_game_folder(self):
        update_config(emulators={"ps1": "flatpak run org.duckstation.DuckStation {rom}"})
        cmd, _, _ = self.build(game({"type": "rom", "platform": "ps1", "file": "/mnt/sd/roms/ps1/Spyro.chd"}))
        self.assertEqual(cmd[:3], ["flatpak", "run", "--filesystem=/mnt/sd/roms/ps1"])
        self.assertEqual(cmd[-1], "/mnt/sd/roms/ps1/Spyro.chd")

    def test_flatpak_emulator_also_gets_the_drive_a_shortcut_points_to(self):
        real = _env.write(_env.HOME / "Drive2/ps2/Okami.iso")
        link = _env.HOME / "Games/PS2 Shortcuts/Okami.iso"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
        update_config(emulators={"ps2": "flatpak run net.pcsx2.PCSX2 {rom}"})
        cmd, _, _ = self.build(game({"type": "rom", "platform": "ps2", "file": str(link)}))
        self.assertIn(f"--filesystem={link.parent}", cmd)
        self.assertIn(f"--filesystem={os.path.realpath(real.parent)}", cmd)

    def test_multi_disc_games_get_a_playlist(self):
        update_config(emulators={"ps1": "duckstation {rom}"})
        cmd, _, _ = self.build(game({"type": "rom", "platform": "ps1", "file": "/r/FF7 (Disc 1).chd",
                                     "discs": ["/r/FF7 (Disc 1).chd", "/r/FF7 (Disc 2).chd"]}, title="Final Fantasy VII"))
        self.assertTrue(cmd[-1].endswith(".m3u"))
        with open(cmd[-1]) as f:
            self.assertEqual(f.read().split(), ["/r/FF7", "(Disc", "1).chd", "/r/FF7", "(Disc", "2).chd"])

    def test_missing_emulator_says_what_to_do(self):
        update_config(emulators={"snes": ""})
        with self.assertRaises(RuntimeError) as e:
            self.build(game({"type": "rom", "platform": "snes", "file": "/r/x.sfc"}))
        self.assertIn("Settings → Emulators", str(e.exception))

    def test_native_linux_game(self):
        f = _env.HOME / "Games/Hollow Knight/hollow_knight.x86_64"
        cmd, _, cwd = self.build(game({"type": "file", "file": str(f)}, extra=json.dumps({"args": "--windowed -x"})))
        self.assertEqual(cmd, [str(f), "--windowed", "-x"])
        self.assertEqual(cwd, str(f.parent))

    @mock.patch("gs_launch.which_any", return_value="/usr/bin/umu-run")
    def test_windows_game_runs_through_umu_with_a_prefix(self, _):
        exe = _env.write(_env.HOME / "Games/Old Game/game.exe", b"MZ")
        with mock.patch.object(Launcher, "pick_proton", return_value=("GE-Proton", "GE-Proton")):
            cmd, env, _ = self.build(game({"type": "file", "file": str(exe)}, steam_appid="12345"))
        self.assertEqual(cmd, ["/usr/bin/umu-run", str(exe)])
        self.assertEqual(env["GAMEID"], "umu-12345")
        self.assertEqual(env["PROTONPATH"], "GE-Proton")
        self.assertTrue(os.path.isdir(env["WINEPREFIX"]))

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(RuntimeError) as e:
            self.build(game({"type": "file", "file": "/nope/game.x86_64"}))
        self.assertIn("Can't find", str(e.exception))

    def test_custom_command(self):
        cmd, _, cwd = self.build(game({"type": "command", "command": "mygame --fast", "cwd": "/opt/mygame"}))
        self.assertEqual((cmd, cwd), (["mygame", "--fast"], "/opt/mygame"))


if __name__ == "__main__":
    unittest.main()


class SteamStyleLaunchOptions(unittest.TestCase):
    """Extra launch options: plain text goes after the game; %command% wraps it like Steam."""
    def setUp(self):
        self.l = Launcher.__new__(Launcher)

    def build(self, args):
        g = game({"type": "command", "command": "mygame --start"}, extra=json.dumps({"args": args}))
        return self.l.build(g, dry=True)

    def test_plain_options_go_after_the_game(self):
        cmd, _, _ = self.build("-windowed -skipintro")
        self.assertEqual(cmd, ["mygame", "--start", "-windowed", "-skipintro"])

    def test_command_placeholder_wraps_the_game_and_sets_variables(self):
        cmd, env, _ = self.build("ENABLE_GAMESCOPE_WSI=0 gamescope -r 60 -f -- %command% -nointro")
        self.assertEqual(cmd, ["gamescope", "-r", "60", "-f", "--", "mygame", "--start", "-nointro"])
        self.assertEqual(env["ENABLE_GAMESCOPE_WSI"], "0")

    def test_variables_only(self):
        cmd, env, _ = self.build("PROTON_LOG=1 %command%")
        self.assertEqual(cmd, ["mygame", "--start"])
        self.assertEqual(env["PROTON_LOG"], "1")

    def test_store_launches_are_left_alone(self):
        g = game({"type": "url", "url": "steam://rungameid/1"}, extra=json.dumps({"args": "mangohud %command%"}))
        cmd, _, _ = self.l.build(g, dry=True)
        self.assertEqual(cmd, ["xdg-open", "steam://rungameid/1"])

    def test_no_second_gamescope_in_game_mode(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "gamescope"}):
            cmd, env, _ = self.build("ENABLE_GAMESCOPE_WSI=0 gamescope -r 60 -- mangohud %command%")
        self.assertEqual(cmd, ["mangohud", "mygame", "--start"])
        self.assertEqual(env["ENABLE_GAMESCOPE_WSI"], "0")
