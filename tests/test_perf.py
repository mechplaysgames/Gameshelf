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


class Defaults(unittest.TestCase):
    """The FPS limit for every PC game, and what a game's own page does to it."""

    def test_the_default_limit_applies_to_pc_games(self):
        self.assertEqual(T.effective_perf({"fps_cap": 141}, {}, "file")["fps_cap"], 141)

    def test_an_empty_box_on_a_game_page_keeps_the_default(self):
        self.assertEqual(T.effective_perf({"fps_cap": 141, "mangohud": False}, {"fps_cap": None, "mangohud": None}, "file"),
                         {"fps_cap": 141, "mangohud": False})

    def test_a_game_can_set_its_own_limit_or_none(self):
        self.assertEqual(T.effective_perf({"fps_cap": 141}, {"fps_cap": 60}, "file")["fps_cap"], 60)
        self.assertNotIn("fps_cap", T.effective_perf({"fps_cap": 141}, {"fps_cap": 0}, "file"))

    def test_emulators_keep_their_own_speed_unless_the_game_page_says(self):
        self.assertNotIn("fps_cap", T.effective_perf({"fps_cap": 141}, {}, "rom"))
        self.assertEqual(T.effective_perf({"fps_cap": 141}, {"fps_cap": 120}, "rom")["fps_cap"], 120)

    def test_switches_on_a_game_page_still_win(self):
        self.assertFalse(T.effective_perf({"mangohud": True}, {"mangohud": False}, "file")["mangohud"])


class ShaderCache(unittest.TestCase):
    def test_each_game_gets_its_own_big_nvidia_cache(self):
        a = T.shader_cache_env({"id": "folder:/g/Mouse", "title": "MOUSE - P.I. for Hire"}, nv=True)
        b = T.shader_cache_env({"id": "steam:1", "title": "Other"}, nv=True)
        self.assertEqual(a["__GL_SHADER_DISK_CACHE_SKIP_CLEANUP"], "1")
        self.assertEqual(a["__GL_SHADER_DISK_CACHE_SIZE"], str(10 * 1024 ** 3))
        self.assertNotEqual(a["__GL_SHADER_DISK_CACHE_PATH"], b["__GL_SHADER_DISK_CACHE_PATH"])
        self.assertIn("MOUSE-P-I-for-Hire-", a["__GL_SHADER_DISK_CACHE_PATH"])
        self.assertTrue(os.path.isdir(a["__GL_SHADER_DISK_CACHE_PATH"]))

    def test_nothing_without_nvidia_or_when_switched_off(self):
        from gs_util import update_config
        self.assertEqual(T.shader_cache_env({"id": "x", "title": "X"}, nv=False), {})
        update_config(shader_cache=False)
        try:
            self.assertEqual(T.shader_cache_env({"id": "x", "title": "X"}, nv=True), {})
        finally:
            update_config(shader_cache=True)


if __name__ == "__main__":
    unittest.main()
