"""Changing settings while a game runs: the FPS limit, MangoHud and volume in the in-game overlay."""
import json
import os
import types
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_live as L

TOOLS = {"mangohud": True, "gamemode": True, "gamescope": True}


class Live(unittest.TestCase):
    def prepare(self, perf, env=None, cmd=("game",), how=None, tools=TOOLS, gid="manual:1"):
        env = dict(env or {})
        with mock.patch.object(L, "in_game_mode", return_value=False):
            cmd, live = L.prepare(gid, list(cmd), env, perf, tools, how or {"type": "file", "file": "/games/x/Game.exe"})
        return cmd, env, live

    def launcher(self, live, gid="manual:1"):
        p = types.SimpleNamespace(poll=lambda: None)
        return types.SimpleNamespace(live={gid: live}, running={gid: p}, game_pids=lambda g: {os.getpid()})

    def test_mangohud_is_loaded_hidden_so_it_can_be_shown_later(self):
        _cmd, env, live = self.prepare({})
        self.assertEqual(env["MANGOHUD"], "1")
        self.assertEqual(Path(env["MANGOHUD_CONFIGFILE"]).read_text().split(), ["fps_limit=0", "no_display"])
        self.assertEqual((live["fps"], live["hud"], live["limit"]), (0, False, True))

    def test_the_limit_moves_from_the_environment_to_the_file(self):
        _cmd, env, live = self.prepare({"fps_cap": 60, "mangohud": True}, {"MANGOHUD_CONFIG": "fps_limit=60"})
        self.assertNotIn("MANGOHUD_CONFIG", env)          # it would win over every change in the file
        self.assertEqual(Path(env["MANGOHUD_CONFIGFILE"]).read_text().split(), ["fps_limit=60"])
        self.assertEqual(live["fps"], 60)

    def test_your_own_mangohud_settings_stay(self):
        d = _env.HOME / ".config/MangoHud"
        conf = _env.write(d / "MangoHud.conf", "gpu_temp\nfps_limit=90,60 # mine\n")
        self.addCleanup(conf.unlink)
        _cmd, env, live = self.prepare({"mangohud": True})
        self.assertEqual(Path(env["MANGOHUD_CONFIGFILE"]).read_text().splitlines(), ["gpu_temp", "fps_limit=90,60"])
        self.assertEqual(live["fps"], 90)
        L.change(self.launcher(live), "manual:1", {"fps": 45, "hud": False})
        self.assertEqual(live["file"].read_text().splitlines(), ["gpu_temp", "fps_limit=45", "no_display"])
        game = _env.write(d / "wine-Game.conf", "cpu_temp\n")
        self.addCleanup(game.unlink)
        _cmd, env, _live = self.prepare({}, {"PROTONPATH": "x"})
        self.assertIn("cpu_temp", Path(env["MANGOHUD_CONFIGFILE"]).read_text())

    def test_a_change_keeps_the_same_file(self):
        """MangoHud watches the file itself; in a sandbox a replaced one would never be seen."""
        _cmd, _env_, live = self.prepare({"fps_cap": 120})
        before = live["file"].stat().st_ino
        self.assertEqual(L.change(self.launcher(live), "manual:1", {"fps": 0}), {"fps": 0})
        self.assertEqual(live["file"].stat().st_ino, before)
        self.assertEqual(live["file"].read_text().split(), ["fps_limit=0", "no_display"])

    def test_left_alone(self):
        for perf, env, tools in (({"live": False}, {}, TOOLS), ({}, {}, {**TOOLS, "mangohud": False}),
                                 ({}, {"MANGOHUD": "0"}, TOOLS), ({"gamescope": True}, {}, TOOLS)):
            _cmd, after, live = self.prepare(perf, env, tools=tools)
            self.assertIsNone(live)
            self.assertEqual(after, env)

    def test_gamescope_only_switches_mangohud(self):
        _cmd, env, live = self.prepare({"gamescope": True, "mangohud": True, "fps_cap": 60})
        self.assertNotIn("MANGOHUD", env)
        self.assertFalse(live["limit"])
        with self.assertRaises(RuntimeError):
            L.change(self.launcher(live), "manual:1", {"fps": 30})

    def test_emulators(self):
        rom = {"type": "rom", "file": "/roms/a.iso"}
        cmd, env, live = self.prepare({}, cmd=["gamemoderun", "flatpak", "run", "org.emu", "/roms/a.iso"], how=rom)
        self.assertEqual(cmd[1:5], ["flatpak", "run", f"--filesystem={Path(env['MANGOHUD_CONFIGFILE']).parent}:ro", "org.emu"])
        self.assertFalse(live["limit"])                   # the console's own speed
        self.assertTrue(self.prepare({"fps_cap": 60}, how=rom)[2]["limit"])

    def test_only_what_works_is_offered(self):
        _cmd, _e, live = self.prepare({"fps_cap": 50})
        la = self.launcher(live)
        with mock.patch.object(L, "hud_loaded", return_value=False):
            self.assertEqual(L.state(la, "manual:1"), {})            # an OpenGL game, and no PipeWire
        with mock.patch.object(L, "hud_loaded", return_value=True), mock.patch("gs_displays.screens", return_value=[{"hz": 144}]):
            st = L.state(la, "manual:1")
        self.assertEqual((st["fps"], st["hud"]), (50, False))
        self.assertEqual(st["fps_steps"][-3:], [141, 144, 0])
        self.assertIn(50, st["fps_steps"])
        self.assertNotIn(165, st["fps_steps"])

    def test_the_games_own_sound(self):
        node = lambda i, cls, **p: {"id": i, "info": {"props": {"media.class": cls, **p}}}      # noqa: E731
        dump = [node(1, "Stream/Output/Audio", **{"application.process.id": "500"}),
                node(2, "Stream/Output/Audio", **{"application.process.id": 501}),
                node(3, "Stream/Input/Audio", **{"application.process.id": 500}),
                {"id": 40, "info": {"props": {"pipewire.sec.pid": 500}}}, node(4, "Stream/Output/Audio", **{"client.id": 40}),
                node(5, "Stream/Output/Audio", **{"application.process.id": 7, "application.process.binary": "retroarch"}),
                node(6, "Stream/Output/Audio", **{"application.process.id": 7, "application.process.binary": "firefox"}), {"id": 9}]
        with mock.patch.object(L, "_inner_pids", return_value={7: {"retroarch"}}):
            self.assertEqual(L.game_streams({500}, dump), ["1", "4", "5"])

    def test_volume(self):
        calls = []

        def run(*cmd):
            calls.append(cmd)
            return "Volume: 0.35 [MUTED]\n" if cmd[1] == "get-volume" and cmd[2] == "7" else "Volume: 0.35\n"
        with mock.patch.object(L, "_run", run):
            self.assertEqual((L.volume("5"), L.volume("7")), (35, 0))
            calls.clear()
            self.assertEqual(L.change(types.SimpleNamespace(), "", {"volume": 250})["volume"], 35)
        self.assertEqual(calls[:2], [("wpctl", "set-mute", L.SPEAKERS, "0"), ("wpctl", "set-volume", L.SPEAKERS, "1.00")])


if __name__ == "__main__":
    unittest.main()
