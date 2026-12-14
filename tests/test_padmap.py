"""Controllers the browser doesn't recognise: their raw button order from Linux, turned into the standard layout."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _env
import gs_controllers as C


def caps(codes) -> str:
    """A sysfs capabilities string (64-bit words, most significant first) with these bits set."""
    words = [0] * (max(codes) // 64 + 1)
    for c in codes:
        words[c // 64] |= 1 << (c % 64)
    return " ".join(f"{w:x}" for w in reversed(words))


XPAD_KEYS = [0x130, 0x131, 0x133, 0x134, 0x136, 0x137, 0x13A, 0x13B, 0x13C, 0x13D, 0x13E]
XPAD_ABS = [0, 1, 2, 3, 4, 5, 0x10, 0x11]


class Layout(unittest.TestCase):
    def test_xbox_style_pad_matches_chromiums_own_xinput_order(self):
        L = C.raw_layout(caps(XPAD_KEYS), caps(XPAD_ABS))
        # the same raw numbers Chromium's built-in mapping for Xbox-style pads uses on Linux
        self.assertEqual(L["buttons"], {"a": 0, "b": 1, "x": 2, "y": 3, "lb": 4, "rb": 5, "select": 6, "start": 7,
                                        "guide": 8, "ls": 9, "rs": 10})
        self.assertEqual(L["axes"], {"lx": 0, "ly": 1, "rx": 3, "ry": 4, "lt": 2, "rt": 5, "hatx": 6, "haty": 7})
        self.assertEqual((L["nbuttons"], L["naxes"]), (11, 8))

    def test_pad_with_dpad_buttons_and_right_stick_on_z(self):
        L = C.raw_layout(caps([0x130, 0x131, 0x132, 0x133, 0x134, 0x135, 0x13A, 0x13B, 0x220, 0x221, 0x222, 0x223]),
                         caps([0, 1, 2, 5, 9, 10]))
        self.assertEqual(L["buttons"]["x"], 3)                 # BTN_C (0x132) sits between B and X
        self.assertEqual([L["buttons"][k] for k in ("up", "down", "left", "right")], [8, 9, 10, 11])
        self.assertEqual(L["axes"], {"lx": 0, "ly": 1, "rx": 2, "ry": 3, "lt": 5, "rt": 4})

    def test_buttons_below_the_joystick_range_come_last(self):
        keys, _ = C.joydev_order(caps([0x101, 0x130, 0x131]), caps([0, 1]))
        self.assertEqual(keys, [0x130, 0x131, 0x101])

    def test_layouts_of_connected_controllers_skip_steams_copy(self):
        root = Path(tempfile.mkdtemp())
        try:
            def dev(n, vid, pid, name):
                d = root / f"event{n}/device"
                _env.write(d / "capabilities/key", caps(XPAD_KEYS))
                _env.write(d / "capabilities/abs", caps(XPAD_ABS))
                _env.write(d / "id/vendor", f"{vid:04x}\n")
                _env.write(d / "id/product", f"{pid:04x}\n")
                _env.write(d / "name", name + "\n")
            dev(9, 0x2DC8, 0x310B, "8BitDo Ultimate 2 Wireless Controller")
            dev(30, 0x28DE, 0x11FF, "Microsoft X-Box 360 pad 0")
            out = C.layouts(root)
            self.assertEqual(list(out), ["2dc8:310b"])
            self.assertEqual(out["2dc8:310b"]["buttons"]["start"], 7)
        finally:
            shutil.rmtree(root)


JS = r"""
const fs = require("fs");
const listeners = {};
global.window = global; window.addEventListener = (k, f) => (listeners[k] = f);
global.fetch = () => Promise.resolve({ json: () => Promise.resolve(LAYOUTS) });
const LAYOUTS = %s;
eval(fs.readFileSync(%s, "utf8"));
const btns = (pressed, n) => Array.from({ length: n }, (_, i) => ({ pressed: pressed.includes(i), value: pressed.includes(i) ? 1 : 0 }));
setTimeout(() => {
  const raw = { id: "8BitDo 8BitDo Ultimate 2 Wireless Controller for PC (Vendor: 2dc8 Product: 310b)", mapping: "",
                buttons: btns([0, 7], 11), axes: [0.9, 0, -1, 0, 0, 1, 0, -1] };
  const std = { id: "Xbox (STANDARD GAMEPAD Vendor: 045e Product: 028e)", mapping: "standard", buttons: btns([1], 17), axes: [0, 0, 0, 0] };
  const unknown = { id: "Odd pad (Vendor: 1234 Product: 5678)", mapping: "", buttons: btns([0], 4), axes: [] };
  const r = GSPad.read(raw);
  const on = (q) => q.buttons.map((v, i) => (v ? i : null)).filter((x) => x !== null);
  console.log(JSON.stringify({ raw: on(r), rawAxes: r.axes, std: on(GSPad.read(std)), unknown: GSPad.read(unknown) }));
}, 20);
"""


# the tests run with an empty PATH (so real tools on this machine are never used): look for Node where it's installed
NODE = shutil.which("node", path="/usr/local/bin:/usr/bin:/bin:/opt/node22/bin:/opt/hostedtoolcache/node")


@unittest.skipUnless(NODE, "needs Node.js to run padmap.js")
class PadmapJs(unittest.TestCase):
    def test_raw_controller_becomes_standard(self):
        L = C.raw_layout(caps(XPAD_KEYS), caps(XPAD_ABS))
        script = JS % (json.dumps({"2dc8:310b": L}), json.dumps(str(_env.REPO / "padmap.js")))
        out = json.loads(subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30).stdout)
        # raw A (0) and Start (7), right trigger axis pressed, D-pad hat up  ->  standard A, RT, Start, up
        self.assertEqual(out["raw"], [0, 7, 9, 12])
        self.assertEqual(out["rawAxes"], [0.9, 0, 0, 0])
        self.assertEqual(out["std"], [1])                         # recognised controllers pass straight through
        self.assertIsNone(out["unknown"])                         # an unknown layout is ignored, not guessed


if __name__ == "__main__":
    unittest.main()
