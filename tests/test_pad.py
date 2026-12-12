"""The overlay's controller combo: hold Select + Start for a second while a game is running."""
import os
import threading
import time
import unittest

import _env
import gs_pad as P


def ev(code, value, typ=P.EV_KEY):
    return P.EVENT.pack(0, 0, typ, code, value)


class ComboLogic(unittest.TestCase):
    def test_fires_once_after_holding_both(self):
        c = P.Combo({P.BTN_SELECT, P.BTN_START}, hold=1.0)
        c.feed(P.BTN_SELECT, 1, 0.0)
        self.assertFalse(c.check(5.0))                 # one button alone does nothing
        c.feed(P.BTN_START, 1, 5.0)
        self.assertFalse(c.check(5.5))                 # not held long enough yet
        self.assertTrue(c.check(6.01))
        self.assertFalse(c.check(9.0))                 # only once per hold
        c.feed(P.BTN_START, 0, 9.1)
        c.feed(P.BTN_START, 1, 9.2)
        self.assertTrue(c.check(10.3))                 # again after letting go

    def test_a_quick_press_doesnt_count(self):
        c = P.Combo({P.BTN_SELECT, P.BTN_START}, hold=1.0)
        c.feed(P.BTN_SELECT, 1, 0.0)
        c.feed(P.BTN_START, 1, 0.1)
        c.feed(P.BTN_START, 0, 0.4)
        self.assertFalse(c.check(2.0))

    def test_sysfs_key_capabilities(self):
        # BTN_GAMEPAD (0x130 = 304) is bit 48 of the 5th word from the right on 64-bit
        words = ["0"] * 5
        words[0] = format(1 << (304 - 4 * 64), "x")
        self.assertTrue(P.has_key(" ".join(words), P.BTN_GAMEPAD))
        self.assertFalse(P.has_key("0 0 0 0 0", P.BTN_GAMEPAD))

    def test_only_gamepads_are_picked(self):
        root = _env.HOME / "sysinput"
        pad = ["0"] * 5
        pad[0] = format(1 << (304 - 4 * 64), "x")
        _env.write(root / "event3/device/capabilities/key", " ".join(pad))
        _env.write(root / "event1/device/capabilities/key", "10000 0 0 0")          # a keyboard
        self.assertEqual(P.gamepads(root), ["/dev/input/event3"])


class Watching(unittest.TestCase):
    def test_holding_the_combo_on_a_controller_opens_the_overlay_only_while_a_game_runs(self):
        fifo = str(_env.HOME / "fake-pad")
        if os.path.exists(fifo):
            os.unlink(fifo)
        os.mkfifo(fifo)
        hits, playing = [], [False]
        w = P.PadWatcher(lambda: hits.append(time.time()), should_listen=lambda: playing[0], hold=0.3,
                         devices=lambda: [fifo], rescan=0.1)
        w.start()
        time.sleep(0.3)
        out = os.open(fifo, os.O_WRONLY)
        try:
            os.write(out, ev(P.BTN_SELECT, 1) + ev(P.BTN_START, 1))
            time.sleep(0.7)
            self.assertEqual(hits, [])                 # no game running: nothing happens
            os.write(out, ev(P.BTN_START, 0) + ev(P.BTN_SELECT, 0))
            playing[0] = True
            os.write(out, ev(P.BTN_SELECT, 1) + ev(P.BTN_START, 1))
            for _ in range(30):
                if hits:
                    break
                time.sleep(0.05)
            self.assertEqual(len(hits), 1)
        finally:
            w.stop()
            os.close(out)


if __name__ == "__main__":
    unittest.main()
