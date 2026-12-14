"""Performance options: what each switch adds to a game's command and environment."""
import os
import unittest
from unittest import mock

import _env  # noqa: F401
import gs_tuning as T

ALL = {"mangohud": True, "gamemode": True, "gamescope": True}


class Perf(unittest.TestCase):
    def run_perf(self, perf, env=None, wayland=True, tools=ALL, nested=False):
        env = dict(env or {})
        with mock.patch.object(T, "perf_tools", return_value=tools), mock.patch.object(T, "in_game_mode", return_value=nested), \
                mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"} if wayland else {}, clear=False):
            if not wayland:
                os.environ.pop("WAYLAND_DISPLAY", None)
            cmd = T.apply_perf(["game"], env, perf)
        return cmd, env

    def test_hdr_for_a_windows_game_without_gamescope_uses_protons_wayland_mode(self):
        cmd, env = self.run_perf({"hdr": True}, {"PROTONPATH": "GE-Proton"})
        self.assertEqual(cmd, ["game"])
        for k in ("DXVK_HDR", "PROTON_ENABLE_HDR", "PROTON_ENABLE_WAYLAND", "ENABLE_HDR_WSI"):
            self.assertEqual(env.get(k), "1", k)

    def test_hdr_for_a_linux_game_doesnt_touch_proton(self):
        _cmd, env = self.run_perf({"hdr": True})
        self.assertNotIn("PROTON_ENABLE_WAYLAND", env)
        self.assertEqual(env.get("ENABLE_HDR_WSI"), "1")

    def test_hdr_on_x11_leaves_wayland_alone(self):
        _cmd, env = self.run_perf({"hdr": True}, {"PROTONPATH": "GE-Proton"}, wayland=False)
        self.assertNotIn("PROTON_ENABLE_WAYLAND", env)
        self.assertNotIn("ENABLE_HDR_WSI", env)

    def test_hdr_with_gamescope_uses_gamescopes_hdr(self):
        cmd, env = self.run_perf({"hdr": True, "gamescope": True}, {"PROTONPATH": "GE-Proton"})
        self.assertEqual(cmd[:2], ["gamescope", "-f"])
        self.assertIn("--hdr-enabled", cmd)
        self.assertNotIn("PROTON_ENABLE_WAYLAND", env)

    def test_gamemode_that_isnt_installed_is_left_out(self):
        cmd, _env2 = self.run_perf({"gamemode": True}, tools={"mangohud": True, "gamemode": False, "gamescope": True})
        self.assertEqual(cmd, ["game"])

    def test_fps_cap_without_the_overlay(self):
        _cmd, env = self.run_perf({"fps_cap": 60})
        self.assertEqual(env["MANGOHUD"], "1")
        self.assertIn("fps_limit=60", env["MANGOHUD_CONFIG"])
        self.assertIn("no_display", env["MANGOHUD_CONFIG"])


if __name__ == "__main__":
    unittest.main()
