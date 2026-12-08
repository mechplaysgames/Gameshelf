"""Gameshelf: noticing new games right away. Watches your game and ROM folders with Linux's inotify
(no extra packages), so a game you copy in shows up within seconds instead of at the next 15-minute scan."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import struct
import threading
import time
from pathlib import Path
from typing import Callable

from gs_util import PLATFORMS, load_config, log, report

IN_CLOSE_WRITE, IN_MOVED_FROM, IN_MOVED_TO, IN_CREATE, IN_DELETE = 0x8, 0x40, 0x80, 0x100, 0x200
IN_DELETE_SELF, IN_MOVE_SELF, IN_Q_OVERFLOW, IN_IGNORED, IN_ISDIR = 0x400, 0x800, 0x4000, 0x8000, 0x40000000
IN_NONBLOCK, IN_CLOEXEC = 0o4000, 0o2000000
MASK = IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF
EVENT = struct.Struct("iIII")
MAX_WATCHES = 3000
# how deep new games can appear: a ROM in a game's folder inside the ROM folder; a game's own folder in a games folder
DEPTH = {"roms": 2, "games": 1, "game": 0}
# files that can be a game: disc images and ROMs (any system), archives for the drop-in folder, and launchers
ROM_EXTS = {e for _n, _r, exts, _d in PLATFORMS.values() for e in exts} | {".zip", ".7z", ".rar"}
LAUNCHERS = {".exe", ".appimage", ".sh", ".x86_64", ".bat", ".desktop"}
# files still being downloaded or copied by other programs
PARTIAL = (".part", ".tmp", ".crdownload", ".!qb", ".download", ".partial", "~")


BUSY = ("save", "memcard", "bios", "screenshot", "snaps", "cache", "shader", "logs")


def busy_folder(name: str) -> bool:
    """Folders emulators write to while you play (memory cards, saves, caches): not where games appear."""
    n = name.lower()
    return n.endswith((".ps2", ".mcd")) or any(b in n for b in BUSY)


class FolderWatcher(threading.Thread):
    """Calls on_change() once things have been quiet for `debounce` seconds after a change in a game folder."""

    def __init__(self, on_change: Callable[[], None], debounce: float = 10, recheck: float = 60, folders=None):
        super().__init__(daemon=True, name="folder-watcher")
        self.on_change = on_change
        self.debounce = debounce
        self.recheck = recheck
        self.folders = folders          # for tests; normally read from the config
        self.libc = None
        self.fd = -1
        self.watches: dict[int, tuple[str, str, int]] = {}
        self.setup_key = None
        self.stop_flag = threading.Event()
        self.ready = threading.Event()

    # ---- inotify
    def _open(self) -> bool:
        try:
            self.libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
            self.fd = self.libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
        except (OSError, AttributeError):
            self.fd = -1
        if self.fd < 0:
            log("folder watcher: inotify isn't available here - new games show up at the next regular scan")
            return False
        return True

    def _folder_cfgs(self):
        return self.folders if self.folders is not None else load_config().get("folders") or []

    def _wanted(self) -> list[tuple[str, str, int]]:
        """The folders to watch (real path, kind of library folder, how deep): each library folder and its
        sub-folders down to where new games appear."""
        out, seen = [], set()
        for fc in self._folder_cfgs():
            root = Path(os.path.expanduser(fc.get("path") or ""))
            depth = DEPTH.get(fc.get("type"), 1)
            if not root.is_dir():
                continue
            stack = [(root, 0)]
            while stack and len(out) < MAX_WATCHES:
                d, lvl = stack.pop()
                real = os.path.realpath(d)
                if real in seen:
                    continue
                seen.add(real)
                out.append((real, fc.get("type") or "games", lvl))
                if lvl < depth:
                    try:
                        stack += [(Path(e.path), lvl + 1) for e in os.scandir(d)
                                  if not e.name.startswith(".") and e.is_dir() and not busy_folder(e.name)]
                    except OSError:
                        pass
        return out

    def _setup(self, force=False):
        """Watch what should be watched: keep existing watches, add new folders, drop ones that are gone."""
        wanted = self._wanted()
        key = tuple(sorted(w[0] for w in wanted))
        if key == self.setup_key and not force:
            return
        have = {d: wd for wd, (d, _k, _l) in self.watches.items()}
        want = {d: (kind, lvl) for d, kind, lvl in wanted}
        for d, wd in have.items():
            if d not in want:
                self.watches.pop(wd, None)          # forget it first: its IN_IGNORED is expected then
                self.libc.inotify_rm_watch(self.fd, wd)
        for d, (kind, lvl) in want.items():
            if d in have and have[d] in self.watches:
                self.watches[have[d]] = (d, kind, lvl)
                continue
            wd = self.libc.inotify_add_watch(self.fd, os.fsencode(d), MASK)
            if wd >= 0:
                self.watches[wd] = (d, kind, lvl)
        self.setup_key = key

    def _read(self) -> tuple[bool, bool]:
        """(a game folder changed, the set of folders to watch changed)"""
        changed = rewatch = False
        try:
            data = os.read(self.fd, 64 * 1024)
        except BlockingIOError:
            return False, False
        i = 0
        while i + EVENT.size <= len(data):
            wd, mask, _cookie, ln = EVENT.unpack_from(data, i)
            name = data[i + EVENT.size:i + EVENT.size + ln].rstrip(b"\0").decode(errors="replace")
            i += EVENT.size + ln
            if mask & IN_Q_OVERFLOW:
                changed = rewatch = True
                continue
            if mask & (IN_IGNORED | IN_DELETE_SELF | IN_MOVE_SELF):
                if wd in self.watches:          # a watched folder went away (deleted, unmounted, moved)
                    if mask & IN_IGNORED:
                        self.watches.pop(wd, None)
                    rewatch = True
                continue
            if wd not in self.watches:
                continue                        # left over from a folder we stopped watching
            if name.startswith(".") or name.lower().endswith(PARTIAL):
                continue
            where, kind, lvl = self.watches[wd]
            if self.relevant(mask, name, where, kind, lvl):
                changed = True
                rewatch = rewatch or bool(mask & IN_ISDIR)
        return changed, rewatch

    @staticmethod
    def relevant(mask: int, name: str, where: str, kind: str, lvl: int) -> bool:
        """Does this change mean a game was added or removed? Saves, logs and settings that games and emulators
        write while you play don't."""
        is_dir = bool(mask & IN_ISDIR)
        added_or_removed = mask & (IN_CREATE | IN_MOVED_TO | IN_DELETE | IN_MOVED_FROM)
        suffix = os.path.splitext(name)[1].lower()
        if kind == "roms":
            if is_dir:      # a game's own folder (or a disc folder in it), not save folders further down
                return bool(added_or_removed) and lvl <= 1
            if suffix not in ROM_EXTS:
                return False
            if mask & IN_CREATE:            # a copy just started: wait for it to finish (or a new shortcut)
                return os.path.islink(os.path.join(where, name))
            return bool(mask & (IN_CLOSE_WRITE | IN_MOVED_TO | IN_DELETE | IN_MOVED_FROM))
        # folders of games: a game's folder appearing/going, or its launcher arriving
        if lvl == 0:
            return bool(added_or_removed) and (is_dir or os.path.islink(os.path.join(where, name)))
        if is_dir or suffix not in LAUNCHERS:
            return False
        return bool(mask & (IN_CLOSE_WRITE | IN_MOVED_TO | IN_DELETE | IN_MOVED_FROM))

    # ---- loop
    def run(self):
        if not self._open():
            self.ready.set()
            return
        try:
            self._setup(force=True)
            self.ready.set()
            pending_since = 0.0
            last_event = 0.0
            last_check = time.time()
            while not self.stop_flag.is_set():
                wait = 1.0
                if pending_since:               # wake up right when the quiet period is over
                    wait = min(wait, max(0.05, self.debounce - (time.time() - last_event)))
                r, _, _ = select.select([self.fd], [], [], wait)
                now = time.time()
                if r:
                    changed, rewatch = self._read()
                    if rewatch:
                        self._setup(force=True)
                    if changed:
                        pending_since = pending_since or now
                        last_event = now
                if pending_since and now - last_event >= self.debounce:
                    pending_since = 0.0
                    try:
                        self.on_change()
                    except Exception as e:  # noqa: BLE001
                        report("folder watcher: rescan failed:", e)
                if now - last_check >= self.recheck:      # a drive mounted, a folder was added in Settings...
                    last_check = now
                    self._setup()
        except Exception as e:  # noqa: BLE001
            report("folder watcher stopped:", e)
        finally:
            if self.fd >= 0:
                os.close(self.fd)

    def stop(self):
        self.stop_flag.set()
