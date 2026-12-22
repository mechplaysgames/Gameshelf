"""Gameshelf: Discord status: shows the game you're playing on your Discord profile (off until you switch it on).

Talks to the Discord app on this PC over its local socket; nothing goes anywhere else. Discord needs an application ID
(a public number, not a password) to know whose status it is: discord.com/developers → New Application → Application ID."""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
import time
from pathlib import Path

from gs_util import (load_config, log)

APP_ID = ""        # Gameshelf's own Discord application, once there is one; Settings → Sources can set another
SUBDIRS = ("", "app/com.discordapp.Discord", "app/dev.vencord.Vesktop", ".flatpak/com.discordapp.Discord/xdg-run",
           ".flatpak/dev.vencord.Vesktop/xdg-run", "snap.discord")


def app_id(cfg: dict | None = None) -> str:
    d = (load_config() if cfg is None else cfg).get("discord") or {}
    return str(d.get("app_id") or APP_ID).strip()


def sockets() -> list[Path]:
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return [p for sub in SUBDIRS for i in range(3) if (p := base / sub / f"discord-ipc-{i}").exists()]


class Discord:
    def __init__(self, client_id: str, path: Path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(4)
        try:
            self.s.connect(str(path))
            self._send(0, {"v": 1, "client_id": client_id})
            r = self._recv()
            if r.get("evt") != "READY":
                raise OSError(r.get("message") or "Discord refused the application ID")
        except BaseException:
            self.s.close()
            raise
        self.n = 0

    def _send(self, op: int, obj: dict):
        b = json.dumps(obj).encode()
        self.s.sendall(struct.pack("<II", op, len(b)) + b)

    def _read(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            c = self.s.recv(n - len(out))
            if not c:
                raise OSError("Discord closed the connection")
            out += c
        return out

    def _recv(self) -> dict:
        op, n = struct.unpack("<II", self._read(8))
        if n > 1_000_000:
            raise OSError("unexpected answer from Discord")
        d = json.loads(self._read(n) or b"{}")
        if op == 2:
            raise OSError(d.get("message") or "Discord closed the connection")
        return d

    def activity(self, act: dict | None):
        self.n += 1
        self._send(1, {"cmd": "SET_ACTIVITY", "nonce": str(self.n), "args": {"pid": os.getpid(), "activity": act}})
        r = self._recv()
        if r.get("evt") == "ERROR":
            raise OSError((r.get("data") or {}).get("message") or "Discord didn't accept the status")

    def close(self):
        self.s.close()


def connect(client_id: str) -> Discord:
    err: Exception = OSError("Discord isn't running")
    for p in sockets():
        try:
            return Discord(client_id, p)
        except (OSError, ValueError) as e:
            err = e
    raise err


def status_for(g: dict, since: float) -> dict:
    return {"details": (g.get("title") or "A game").ljust(2)[:128], "state": (g.get("platform") or g.get("store") or "PC").ljust(2)[:128],
            "timestamps": {"start": int(since)}, "instance": False}


class Presence:
    def __init__(self, db, running_games, poll: float = 5.0):
        self.db, self.running_games, self.poll = db, running_games, poll
        self.conn: Discord | None = None
        self.shown: str | None = None
        self.retry = 0.0
        self.error = ""

    def start(self):
        threading.Thread(target=self.run, daemon=True, name="discord").start()
        return self

    def run(self):
        while True:
            time.sleep(self.poll)
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                log("discord:", repr(e))

    def drop(self):
        if self.conn:
            self.conn.close()
        self.conn, self.shown = None, None

    def tick(self):
        cfg = load_config()
        cid = app_id(cfg)
        ids = self.running_games() if cid and (cfg.get("discord") or {}).get("on") else []
        g = next((x for i in ids if (x := self.db.get(i)) and not x.get("hidden")), None)       # hidden games stay private
        if not g:
            self.drop()              # closing the connection clears the status
            return
        if self.shown == g["id"] or time.time() < self.retry:
            return
        try:
            self.conn = self.conn or connect(cid)
            self.conn.activity(status_for(g, time.time()))
            self.shown, self.error = g["id"], ""
        except (OSError, ValueError) as e:
            self.drop()
            self.retry = time.time() + 60
            if str(e) != self.error:
                self.error = str(e)
                log("discord:", self.error)
