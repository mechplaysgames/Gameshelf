"""Display profiles: which screen counts, spotting a Sunshine stream, and what a profile changes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_displays as D
from gs_util import update_config

KDE = {"outputs": [
    {"name": "HDMI-A-1", "connected": True, "enabled": True, "priority": 2, "currentModeId": "b",
     "modes": [{"id": "a", "refreshRate": 60, "size": {"width": 1920, "height": 1080}}, {"id": "b", "refreshRate": 119.88, "size": {"width": 3840, "height": 2160}}]},
    {"name": "DP-1", "connected": True, "enabled": True, "priority": 1, "currentModeId": "1", "modes": [{"id": "1", "refreshRate": 143.99, "size": {"width": 3840, "height": 2160}}]},
    {"name": "DP-2", "connected": True, "enabled": False, "priority": 0, "modes": []}]}
UDP = "  sl  local_address rem_address   st\n  12: 00000000:{:04X} 00000000:0000 07 00000000:00000000\n"


def edid(name: str) -> bytes:
    return bytes(54) + bytes(18) + b"\0\0\0\xfc\0" + name.encode().ljust(13, b"\n")[:13] + bytes(38)


class Kde(unittest.TestCase):
    def test_an_answer_with_a_note_before_it(self):
        with mock.patch.object(D.shutil, "which", lambda n: "/x"), \
                mock.patch.object(D.subprocess, "run", lambda *a, **k: mock.Mock(stdout="some warning\n" + json.dumps(KDE))):
            self.assertEqual(len(D.kde_outputs()), 3)


class Displays(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        for c, n in (("card1-DP-1", "M32U"), ("card1-HDMI-A-1", "LG TV SSCR2")):
            _env.write(self.d / "drm" / c / "status", "connected\n")
            _env.write(self.d / "drm" / c / "edid", edid(n))
        _env.write(self.d / "drm/card1-DP-3/status", "disconnected\n")
        real = D.models
        for name, f in (("models", lambda: real(self.d / "drm")), ("kde_outputs", lambda: KDE["outputs"])):
            p = mock.patch.object(D, name, f)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(update_config, displays={})

    def test_screens(self):
        self.assertEqual([(s["name"], s["hz"], s["width"]) for s in D.screens()], [("M32U", 144, 3840), ("LG TV SSCR2", 120, 3840)])
        with mock.patch.object(D, "kde_outputs", lambda: []):
            self.assertEqual({s["name"] for s in D.screens()}, {"M32U", "LG TV SSCR2"})

    def test_streaming(self):
        _env.write(self.d / "udp", UDP.format(47989))
        self.assertFalse(D.streaming(self.d))
        _env.write(self.d / "udp6", UDP.format(47998).replace("00000000:", "0" * 32 + ":"))
        self.assertTrue(D.streaming(self.d))

    def test_what_a_profile_changes(self):
        a = D.apply_display
        self.assertEqual(a({"fps_cap": 141}, {}, {"fps_cap": 117})["fps_cap"], 117)
        self.assertEqual(a({"fps_cap": 60}, {"fps_cap": 60}, {"fps_cap": 117})["fps_cap"], 60)       # the game's own lower limit stays
        self.assertEqual(a({"fps_cap": 200}, {"fps_cap": 200}, {"fps_cap": 117})["fps_cap"], 117)
        self.assertNotIn("fps_cap", a({}, {"fps_cap": 0}, {"fps_cap": 117}))                          # "no limit" stays
        self.assertNotIn("fps_cap", a({}, {}, {"fps_cap": 117}, "rom"))                               # emulators keep their speed
        self.assertFalse(a({"hdr": True}, {"hdr": True}, {"hdr": "off"})["hdr"])
        self.assertEqual(a({"width": 3840, "height": 2160}, {}, {"width": 1920, "height": 1080})["width"], 1920)

    def test_at_launch(self):
        with mock.patch.object(D, "screens", side_effect=AssertionError("not needed")):
            self.assertEqual(D.for_launch({"fps_cap": 141}, {}), ({"fps_cap": 141}, None))            # nothing set up
        update_config(displays={"M32U": {"fps_cap": 141}, "stream": {"fps_cap": 60, "hdr": "off"}})
        with mock.patch.object(D, "streaming", lambda: False):
            self.assertEqual(D.for_launch({}, {}), ({"fps_cap": 141}, "M32U"))
        with mock.patch.object(D, "streaming", lambda: True):
            self.assertEqual(D.for_launch({"hdr": True}, {"hdr": True}), ({"fps_cap": 60, "hdr": False}, "stream"))
        with mock.patch.object(D, "streaming", lambda: False), mock.patch.object(D, "kde_outputs", lambda: KDE["outputs"][:1]):
            self.assertEqual(D.for_launch({"fps_cap": 141}, {}), ({"fps_cap": 141}, None))            # the TV has no profile


if __name__ == "__main__":
    unittest.main()
