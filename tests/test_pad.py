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


class CouchOnController(unittest.TestCase):
    """Turning a controller on opens couch mode (not at start-up, not for Steam's copy, not on a quick drop-out)."""

    def setUp(self):
        self.now = [100.0]
        self.pads = []
        self.opened = []
        self.allowed = [True]
        from gs_pad import PadArrival
        self.w = PadArrival(lambda: self.opened.append(self.now[0]), should_open=lambda: self.allowed[0],
                            list_pads=lambda: list(self.pads), away=20, cooldown=300, clock=lambda: self.now[0])

    def step(self, secs=2):
        self.now[0] += secs
        return self.w.tick()

    PAD = {"id": "0x2dc8/0x310b", "name": "8BitDo Ultimate 2", "virtual": False}
    STEAM = {"id": "0x28de/0x11ff", "name": "Microsoft X-Box 360 pad 0", "virtual": True}

    def test_a_controller_already_on_at_start_doesnt_count(self):
        self.pads = [self.PAD]
        self.assertFalse(self.step())
        self.assertFalse(self.step())
        self.assertEqual(self.opened, [])

    def test_turning_it_on_opens_couch_mode_once(self):
        self.step()
        self.pads = [self.PAD, self.STEAM]
        self.assertTrue(self.step())
        self.assertFalse(self.step())
        self.assertEqual(len(self.opened), 1)

    def test_steams_virtual_copy_alone_does_nothing(self):
        self.step()
        self.pads = [self.STEAM]
        self.assertFalse(self.step())

    def test_a_quick_drop_out_isnt_turning_it_on(self):
        self.pads = [self.PAD]
        self.step()
        self.pads = []
        self.step(5)
        self.pads = [self.PAD]
        self.assertFalse(self.step(5))
        self.pads = []
        self.step(5)
        self.pads = [self.PAD]
        self.assertTrue(self.step(30))           # off for 30 s, then on: that's picking it up

    def test_waits_a_while_before_opening_again(self):
        self.step()
        self.pads = [self.PAD]
        self.assertTrue(self.step())
        self.pads = []
        self.step(30)
        self.pads = [self.PAD]
        self.assertFalse(self.step(30))          # within 5 minutes
        self.pads = []
        self.step(300)
        self.pads = [self.PAD]
        self.assertTrue(self.step(30))

    def test_not_while_a_game_runs_or_when_switched_off(self):
        self.step()
        self.allowed[0] = False
        self.pads = [self.PAD]
        self.assertFalse(self.step())
        self.pads = []
        self.step(30)
        self.allowed[0] = True
        self.pads = [self.PAD]
        self.assertTrue(self.step(30))           # a refusal doesn't start the wait


class PickedUpAfterQuiet(unittest.TestCase):
    """A receiver keeps the controller "connected" while it's off: the first press after a quiet spell opens couch mode."""

    def setUp(self):
        self.now = [1000.0]
        self.woke = []
        self.w = P.PadWatcher(lambda: None, devices=lambda: [], on_wake=self.woke.append, quiet=300,
                              info=lambda path: ("8BitDo", False), clock=lambda: self.now[0])
        self.w.names[7], self.w.heard[7] = ("8BitDo Ultimate 2", False), self.now[0]      # opened just now
        self.w.names[8], self.w.heard[8] = ("Microsoft X-Box 360 pad 0", True), self.now[0]

    def press(self, fd, after):
        self.now[0] += after
        self.w.pressed(fd)

    def test_presses_while_playing_dont_count(self):
        for _ in range(20):
            self.press(7, 30)                          # used every 30 s
        self.assertEqual(self.woke, [])

    def test_first_press_after_five_quiet_minutes(self):
        self.press(7, 10)
        self.press(7, 301)
        self.assertEqual(self.woke, ["8BitDo Ultimate 2"])
        self.press(7, 1)
        self.assertEqual(len(self.woke), 1)

    def test_left_on_since_gameshelf_started_then_picked_up(self):
        self.press(7, 600)                             # never pressed since it was opened 10 minutes ago
        self.assertEqual(self.woke, ["8BitDo Ultimate 2"])

    def test_steams_copy_never_counts(self):
        self.press(8, 900)
        self.assertEqual(self.woke, [])

    def test_wake_goes_through_the_same_checks_as_turning_it_on(self):
        from gs_pad import PadArrival
        now, opened, allowed = [0.0], [], [True]
        a = PadArrival(lambda: opened.append(now[0]), should_open=lambda: allowed[0], list_pads=lambda: [],
                       cooldown=300, clock=lambda: now[0])
        self.assertTrue(a.wake("8BitDo"))
        now[0] = 100
        self.assertFalse(a.wake("8BitDo"))             # within 5 minutes of the last time
        now[0] = 1000
        allowed[0] = False
        self.assertFalse(a.wake("8BitDo"))             # a game is running / switched off
        allowed[0] = True
        self.assertTrue(a.wake("8BitDo"))
        self.assertEqual(opened, [0.0, 1000])

    def test_hat_dpad_and_button_presses_count_but_releases_dont(self):
        fifo = str(_env.HOME / "fake-pad-2")
        if os.path.exists(fifo):
            os.unlink(fifo)
        os.mkfifo(fifo)
        hits = []
        w = P.PadWatcher(lambda: None, devices=lambda: [fifo], rescan=0.1, on_wake=hits.append, quiet=0.2,
                         info=lambda path: ("pad", False))
        w.start()
        time.sleep(0.3)
        out = os.open(fifo, os.O_WRONLY)
        try:
            time.sleep(0.3)
            os.write(out, ev(P.BTN_START, 0))                                   # a release: no
            time.sleep(0.3)
            self.assertEqual(hits, [])
            os.write(out, P.EVENT.pack(0, 0, P.EV_ABS, 0x11, -1))              # D-pad up (hat): yes
            for _ in range(20):
                if hits:
                    break
                time.sleep(0.05)
            self.assertEqual(hits, ["pad"])
        finally:
            w.stop()
            os.close(out)


if __name__ == "__main__":
    unittest.main()
