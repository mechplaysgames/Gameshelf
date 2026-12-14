"""Controllers: Steam's virtual copy hidden, controller modes, emulator Player 1, and controller support info."""
import io
import json
import unittest
from unittest import mock

import _env
import gs_controllers as C
from gs_online import steam_features

H = _env.HOME
PAD_CAPS = " ".join([format(1 << (304 - 4 * 64), "x"), "0", "0", "0", "0"])     # BTN_GAMEPAD set


def sysfs(root, devices):
    for i, (name, vid, pid) in enumerate(devices):
        d = root / f"event{i + 2}/device"
        _env.write(d / "capabilities/key", PAD_CAPS)
        _env.write(d / "id/vendor", f"{vid:04x}\n")
        _env.write(d / "id/product", f"{pid:04x}\n")
        _env.write(d / "name", name + "\n")
    _env.write(root / "event1/device/capabilities/key", "10000 0 0 0")                 # a keyboard
    return root


class Detect(unittest.TestCase):
    def test_finds_your_controller_and_steams_copy(self):
        root = sysfs(H / "sys1", [("8BitDo Ultimate 2 Wireless Controller", 0x2DC8, 0x310B), ("Microsoft X-Box 360 pad 0", 0x28DE, 0x11FF)])
        cs = C.controllers(root)
        self.assertEqual([(c["name"][:6], c["virtual"]) for c in cs], [("8BitDo", False), ("Micros", True)])
        self.assertEqual(cs[0]["id"], "0x2dc8/0x310b")


class Env(unittest.TestCase):
    PADS = [{"id": "0x2dc8/0x310b", "virtual": False, "sony": False}, {"id": "0x28de/0x11ff", "virtual": True, "sony": False}]
    SONY = [{"id": "0x054c/0x0ce6", "virtual": False, "sony": True}, {"id": "0x28de/0x11ff", "virtual": True, "sony": False}]

    def test_automatic_hides_steams_copy_only_when_a_real_controller_is_there(self):
        env, note = C.controller_env("auto", self.PADS)
        self.assertEqual(env, {"SDL_GAMECONTROLLER_IGNORE_DEVICES": "0x28de/0x11ff"})
        self.assertIn("hiding", note)
        self.assertEqual(C.controller_env("auto", [self.PADS[1]])[0], {})          # only Steam's: keep it
        self.assertEqual(C.controller_env("auto", [self.PADS[0]])[0], {})          # Steam not running

    def test_modes(self):
        self.assertEqual(C.controller_env("xbox", self.SONY)[0],
                         {"SDL_GAMECONTROLLER_IGNORE_DEVICES": "0x28de/0x11ff", "PROTON_PREFER_SDL": "1", "PROTON_SONY_HIDRAW_XINPUT": "1"})
        self.assertNotIn("PROTON_SONY_HIDRAW_XINPUT", C.controller_env("xbox", self.PADS)[0])
        self.assertEqual(C.controller_env("ds4", self.SONY)[0]["PROTON_SONY_DUALSENSE_AS_DUALSHOCK4"], "1")
        self.assertEqual(C.controller_env("steam", self.PADS)[0], {"SDL_GAMECONTROLLER_IGNORE_DEVICES": "0x2dc8/0x310b"})

    def test_emulators_get_no_proton_settings(self):
        env, _ = C.controller_env("xbox", self.PADS, windows=False)
        self.assertEqual(env, {"SDL_GAMECONTROLLER_IGNORE_DEVICES": "0x28de/0x11ff"})

    def test_flatpak_apps_get_it_passed_in(self):
        cmd = C.apply_to_command(["flatpak", "run", "--filesystem=/g", "net.pcsx2.PCSX2", "--", "x.iso"], {"A": "1"})
        self.assertEqual(cmd[:4], ["flatpak", "run", "--env=A=1", "--filesystem=/g"])
        self.assertEqual(C.apply_to_command(["duckstation", "x.chd"], {"A": "1"}), ["duckstation", "x.chd"])


class Player1(unittest.TestCase):
    def test_player_1_on_a_controller_that_isnt_there_moves_to_the_first(self):
        ini = _env.write(H / "pcsx2/PCSX2.ini", "[Pad1]\nType = DualShock2\nUp = SDL-1/DPadUp\nCross = SDL-1/A\n\n[Pad2]\nUp = SDL-1/DPadUp\n")
        self.assertTrue(C.fix_player1(ini, "Pad1", visible=1))
        t = ini.read_text()
        self.assertIn("Up = SDL-0/DPadUp\nCross = SDL-0/A", t)
        self.assertIn("[Pad2]\nUp = SDL-1/DPadUp", t)                       # Player 2 left alone
        self.assertTrue(ini.with_name("PCSX2.ini.before-controller-fix").exists())
        self.assertFalse(C.fix_player1(ini, "Pad1", visible=1))              # already right

    def test_two_controllers_leave_it_alone(self):
        ini = _env.write(H / "pcsx2b/PCSX2.ini", "[Pad1]\nUp = SDL-1/DPadUp\n")
        self.assertFalse(C.fix_player1(ini, "Pad1", visible=2))


class Support(unittest.TestCase):
    def test_where_it_comes_from(self):
        self.assertEqual(C.support_of({"source": "rom"}, {}), "full")
        self.assertEqual(C.support_of({"source": "steam", "steam_appid": "1"}, {"steamf": {"features": ["controller"], "t": 1}}), "full")
        self.assertEqual(C.support_of({"source": "steam", "steam_appid": "1"}, {"steamf": {"features": ["controller_partial"], "t": 1}}), "partial")
        self.assertEqual(C.support_of({"source": "steam", "steam_appid": "1"}, {"steamf": {"features": [], "t": 1}}), "none")
        self.assertEqual(C.support_of({"source": "folder"}, {"pcgw_ctl": {"support": "partial"}}), "partial")
        self.assertIsNone(C.support_of({"source": "folder"}, {"pcgw_ctl": {"support": "unknown"}}))
        self.assertEqual(C.support_of({"source": "rom"}, {"features_manual": {"controller": False}}), "none")   # you know better

    def test_steam_partial_support(self):
        self.assertIn("controller_partial", steam_features({"categories": [{"id": 18}]})["features"])
        self.assertEqual(steam_features({"categories": [{"id": 18}, {"id": 28}]})["features"], ["controller"])

    def test_pcgamingwiki_page(self):
        page = {"parse": {"wikitext": {"*": "{{Input\n|controller support        = true\n|full controller           = true\n"
                                              "|playstation controllers   = true\n}}"}}}
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(page).encode())):
            r = C.pcgw_controller("Gex Trilogy")
        self.assertEqual((r["support"], r["ps"]), ("full", True))
        page["parse"]["wikitext"]["*"] = "|controller support = hackable\n|full controller = unknown\n"
        with mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(page).encode())):
            self.assertEqual(C.pcgw_controller("Diablo")["support"], "partial")


if __name__ == "__main__":
    unittest.main()
