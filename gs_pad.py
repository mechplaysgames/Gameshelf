"""Listening for the overlay's controller combo (hold Select + Start) while a game is running.

Reads controllers straight from Linux's input devices (/dev/input/event*), the same events games get, so it works while
the game has focus. Standard library only. Your desktop session gives you read access to game controllers (systemd's
"uaccess"), so no extra permissions are needed. Nothing is grabbed: the game still gets every button press."""
from __future__ import annotations

import os
import select
import struct
import threading
import time
from pathlib import Path

from gs_util import log

EV_KEY = 0x01
BTN_GAMEPAD = 0x130          # BTN_SOUTH / A: every gamepad has it
BTN_SELECT, BTN_START, BTN_MODE = 0x13A, 0x13B, 0x13C
EVENT = struct.Struct("llHHi")          # struct input_event: timeval, type, code, value
COMBOS = {"select+start": {BTN_SELECT, BTN_START}, "guide": {BTN_MODE}, "guide+select": {BTN_MODE, BTN_SELECT}}


def has_key(caps_hex: str, code: int) -> bool:
    """sysfs capabilities/key is a list of hex words, most significant first."""
    words = caps_hex.split()
    bits = struct.calcsize("l") * 8          # each word is an unsigned long
    idx, bit = divmod(code, bits)
    if idx >= len(words):
        return False
    return bool(int(words[-1 - idx], 16) >> bit & 1)


def gamepads(root: Path = Path("/sys/class/input")) -> list[str]:
    out = []
    for d in sorted(root.glob("event*")):
        try:
            caps = (d / "device/capabilities/key").read_text()
        except OSError:
            continue
        if has_key(caps, BTN_GAMEPAD):
            out.append(f"/dev/input/{d.name}")
    return out


class Combo:
    """Fires once when every button of the combo has been held for `hold` seconds; again only after letting go."""

    def __init__(self, buttons: set[int], hold: float = 1.0):
        self.buttons, self.hold = set(buttons), hold
        self.down: set[int] = set()
        self.since: float | None = None
        self.fired = False

    def feed(self, code: int, value: int, now: float):
        if code not in self.buttons:
            return
        if value:                     # 1 = pressed, 2 = auto-repeat
            self.down.add(code)
        else:
            self.down.discard(code)
        if self.down >= self.buttons:
            if self.since is None:
                self.since = now
        else:
            self.since, self.fired = None, False

    def check(self, now: float) -> bool:
        if self.since is not None and not self.fired and now - self.since >= self.hold:
            self.fired = True
            return True
        return False


class PadArrival:
    """Calls on_arrive() when a real controller is turned on or plugged in (not Steam's virtual copy), so Gameshelf can
    open couch mode. Reads the system's device list (/sys), so it needs no extra permissions.

    Controllers already connected when Gameshelf starts don't count, nor does a controller that drops out for less than
    `away` seconds (a wireless hiccup). After opening, it waits `cooldown` seconds before doing it again."""

    def __init__(self, on_arrive, should_open=lambda: True, list_pads=None, interval: float = 2.0, away: float = 20.0,
                 cooldown: float = 300.0, clock=time.monotonic):
        if list_pads is None:
            from gs_controllers import controllers  # noqa: PLC0415
            list_pads = controllers
        self.on_arrive, self.should_open, self.list_pads = on_arrive, should_open, list_pads
        self.interval, self.away, self.cooldown, self.clock = interval, away, cooldown, clock
        self.present: set[str] | None = None        # None until the first look
        self.gone_at: dict[str, float] = {}
        self.last_open = -1e18
        self.stop_ev = threading.Event()

    @staticmethod
    def _key(c: dict) -> str:
        return f"{c.get('id')}|{c.get('name')}"

    def real(self) -> set[str]:
        return {self._key(c) for c in self.list_pads() if not c.get("virtual")}

    def tick(self) -> bool:
        """One look at the controllers. True if couch mode was opened."""
        now = self.clock()
        cur = self.real()
        if self.present is None:                    # what's there at start-up doesn't count
            self.present = cur
            return False
        for k in self.present - cur:
            self.gone_at[k] = now
        arrived = [k for k in cur - self.present if k not in self.gone_at or now - self.gone_at[k] >= self.away]
        for k in cur - self.present:
            self.gone_at.pop(k, None)
        self.present = cur
        if not arrived or now - self.last_open < self.cooldown:
            return False
        try:
            if not self.should_open():
                return False
            self.last_open = now
            log("controller turned on:", arrived[0].split("|", 1)[-1], "- opening couch mode")
            self.on_arrive()
            return True
        except Exception as e:  # noqa: BLE001
            log("couch mode on controller:", repr(e))
            return False

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="pad-arrival").start()
        return self

    def stop(self):
        self.stop_ev.set()

    def run(self):
        while not self.stop_ev.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                log("couch mode on controller:", repr(e))
            self.stop_ev.wait(self.interval)


class PadWatcher:
    """Calls on_combo() when the combo is held on any controller and should_listen() says yes (a game is running)."""

    def __init__(self, on_combo, should_listen=lambda: True, combo: str = "select+start", hold: float = 1.0,
                 devices=gamepads, rescan: float = 5.0):
        self.on_combo, self.should_listen, self.devices, self.rescan = on_combo, should_listen, devices, rescan
        self.combo_buttons = COMBOS.get(combo, COMBOS["select+start"])
        self.hold = hold
        self.fds: dict[int, tuple[str, Combo]] = {}
        self.stop_ev = threading.Event()
        self.warned = False

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="pad-combo").start()
        return self

    def stop(self):
        self.stop_ev.set()

    def _open_new(self):
        have = {path for path, _ in self.fds.values()}
        denied = 0
        for path in self.devices():
            if path in have:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                denied += 1
                continue
            self.fds[fd] = (path, Combo(self.combo_buttons, self.hold))
        if denied and not self.fds and not self.warned:
            self.warned = True
            log("overlay combo: can't read the controllers (no permission to /dev/input) - the overlay won't open from the controller")

    def _close(self, fd):
        self.fds.pop(fd, None)
        try:
            os.close(fd)
        except OSError:
            pass

    def run(self):
        last_scan = 0.0
        while not self.stop_ev.is_set():
            now = time.monotonic()
            if now - last_scan >= self.rescan:
                self._open_new()
                last_scan = now
            if not self.fds:
                self.stop_ev.wait(1)
                continue
            try:
                r, _, _ = select.select(list(self.fds), [], [], 0.1)
            except (OSError, ValueError):
                for fd in list(self.fds):
                    self._close(fd)
                continue
            now = time.monotonic()
            for fd in r:
                try:
                    data = os.read(fd, EVENT.size * 64)
                except OSError:            # unplugged
                    self._close(fd)
                    continue
                if not data:
                    self._close(fd)
                    continue
                combo = self.fds[fd][1]
                for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    _s, _us, typ, code, val = EVENT.unpack_from(data, off)
                    if typ == EV_KEY:
                        combo.feed(code, val, now)
            for _path, combo in list(self.fds.values()):
                if combo.check(now):
                    try:
                        if self.should_listen():
                            self.on_combo()
                    except Exception as e:  # noqa: BLE001
                        log("overlay:", repr(e))
