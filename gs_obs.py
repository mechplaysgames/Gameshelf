"""Recording with OBS: start recording when a game you've switched on starts, stop when it closes, and file the video
as "<Videos>/<Game>/<Series> - Part N.mkv".

Talks to OBS through its built-in WebSocket server (obs-websocket v5) with a small standard-library client. The password
is read from OBS's own settings, and if OBS isn't running Gameshelf starts it minimized (turning the WebSocket server on
first, if it's off)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from gs_db import set_extra
from gs_util import DATA_DIR, HOME, flatpaks, log, write_atomic

OBS_FLATPAK = "com.obsproject.Studio"
CURRENT: "Recorder | None" = None        # the running recorder, for the overlay's "● Recording"


def obs_config_dir() -> Path:
    fp = HOME / ".var/app/com.obsproject.Studio/config/obs-studio"
    return fp if fp.exists() or OBS_FLATPAK in flatpaks() else HOME / ".config/obs-studio"


def ws_settings() -> dict:
    try:
        return json.loads((obs_config_dir() / "plugin_config/obs-websocket/config.json").read_text())
    except (OSError, ValueError):
        return {}


def enable_ws_server() -> bool:
    """Turn on OBS's WebSocket server in its settings (only while OBS is closed: it rewrites the file on exit)."""
    p = obs_config_dir() / "plugin_config/obs-websocket/config.json"
    s = ws_settings()
    if s.get("server_enabled"):
        return True
    s.setdefault("server_port", 4455)
    if not s.get("server_password"):
        s["server_password"] = base64.urlsafe_b64encode(os.urandom(12)).decode()
        s["auth_required"] = True
    s["server_enabled"] = True
    s["first_load"] = False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=4))
    return True


def profiles() -> list[str]:
    """OBS profile names, from its settings folder (no connection needed)."""
    out = []
    for ini in sorted((obs_config_dir() / "basic/profiles").glob("*/basic.ini")):
        m = re.search(r"^Name=(.+)$", ini.read_text(errors="replace"), re.M)
        out.append(m.group(1).strip() if m else ini.parent.name)
    return out


def scene_collections() -> list[str]:
    out = []
    for f in sorted((obs_config_dir() / "basic/scenes").glob("*.json")):
        try:
            out.append(json.loads(f.read_text(errors="replace")).get("name") or f.stem)
        except ValueError:
            pass
    return out


# --------------------------------------------------------------------------- #
# A minimal WebSocket client for obs-websocket v5
# --------------------------------------------------------------------------- #
class OBSError(RuntimeError):
    pass


class OBS:
    def __init__(self, port: int | None = None, password: str | None = None, timeout: float = 5):
        s = ws_settings()
        self.port = port or int(s.get("server_port") or 4455)
        self.password = password if password is not None else (s.get("server_password") if s.get("auth_required", True) else "")
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           "Sec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise OBSError("OBS closed the connection")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OBSError("OBS refused the connection")
        self.buf = head.split(b"\r\n\r\n", 1)[1]
        hello = self._recv()
        ident = {"rpcVersion": 1, "eventSubscriptions": 0}
        auth = (hello.get("d") or {}).get("authentication")
        if auth:
            if not self.password:
                raise OBSError("OBS asks for a WebSocket password and none is set")
            secret = base64.b64encode(hashlib.sha256((self.password + auth["salt"]).encode()).digest())
            ident["authentication"] = base64.b64encode(hashlib.sha256(secret + auth["challenge"].encode()).digest()).decode()
        self._send({"op": 1, "d": ident})
        r = self._recv()
        if r.get("op") != 2:
            raise OBSError("OBS didn't accept the WebSocket password")
        self.n = 0

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                               else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise OBSError("OBS closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self) -> dict:
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else b""
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            op = b0 & 0x0F
            if op == 8:
                raise OBSError("OBS closed the connection")
            if op == 9:                       # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if op in (1, 2):
                return json.loads(data.decode())

    def call(self, request: str, data: dict | None = None) -> dict:
        self.n += 1
        rid = str(self.n)
        self._send({"op": 6, "d": {"requestType": request, "requestId": rid, "requestData": data or {}}})
        while True:
            r = self._recv()
            if r.get("op") == 7 and r["d"].get("requestId") == rid:
                st = r["d"].get("requestStatus") or {}
                if not st.get("result"):
                    raise OBSError(f"OBS {request}: {st.get('comment') or st.get('code')}")
                return r["d"].get("responseData") or {}


def connect(start_if_needed: bool = True, profile: str = "") -> OBS:
    """Connect to OBS; start it (minimized, with this profile) if it isn't running."""
    try:
        return OBS()
    except (OSError, OBSError) as e:
        first = e
    if not start_if_needed:
        raise OBSError(f"OBS isn't reachable ({first})")
    if not ws_settings().get("server_enabled"):
        if obs_running():
            raise OBSError("Turn on OBS's WebSocket server: OBS → Tools → WebSocket Server Settings → Enable WebSocket server")
        enable_ws_server()
    cmd = (["flatpak", "run", OBS_FLATPAK] if OBS_FLATPAK in flatpaks() else ["obs"] if shutil.which("obs") else None)
    if not cmd:
        raise OBSError("OBS isn't installed")
    args = ["--minimize-to-tray", "--disable-shutdown-check"]
    if profile:
        args += ["--profile", profile]
        if profile in scene_collections():
            args += ["--collection", profile]
    subprocess.Popen(cmd + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + 30
    while time.time() < end:
        time.sleep(1)
        try:
            return OBS()
        except (OSError, OBSError):
            continue
    raise OBSError("OBS started but its WebSocket server didn't answer")


def obs_running() -> bool:
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if re.search(rb"(^|/)obs(\x00|$)", Path(f"/proc/{d}/cmdline").read_bytes().split(b"\x00", 1)[0] + b"\x00"):
                    return True
            except OSError:
                pass
    return False


# --------------------------------------------------------------------------- #
# Episodes
# --------------------------------------------------------------------------- #
def safe_name(s: str) -> str:
    s = re.sub(r'[/\\:*?"<>|]+', " ", s).strip()
    return re.sub(r"\s+", " ", s)[:120] or "Game"


def next_part(folder: Path, series: str) -> int:
    n = 0
    if folder.is_dir():
        for f in folder.iterdir():
            if f.name.startswith(series):
                m = re.search(r"\bPart (\d+)\b", f.name)
                if m:
                    n = max(n, int(m.group(1)))
    return n + 1


def written(p: Path):
    """Wait until OBS has finished writing this recording."""
    last, stable = -1, 0
    for _ in range(60):                   # wait until the file stops growing (OBS finishing the container)
        try:
            size = p.stat().st_size
        except OSError:
            size = -1
        stable = stable + 1 if size == last and size >= 0 else 0
        if stable >= 2:
            break
        last = size
        time.sleep(1)


def file_recording(src: str, folder: Path, series: str) -> Path:
    """Move a finished recording to folder/'<series> - Part N.ext' once OBS has finished writing it."""
    p = Path(src)
    written(p)
    folder.mkdir(parents=True, exist_ok=True)
    n = next_part(folder, series)
    dest = folder / f"{series} - Part {n}{p.suffix}"
    while dest.exists():
        n += 1
        dest = folder / f"{series} - Part {n}{p.suffix}"
    shutil.move(str(p), dest)
    return dest


MIN_CHAPTER = 10        # YouTube: chapters are at least 10 seconds long, the first one is at 0:00, and there are 3 or more


def stamp(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def chapters(marks: list[float]) -> str:
    """Highlight times as YouTube chapters, ready to paste into a description."""
    out, last = ["0:00 Start"], 0.0
    for m in sorted(marks):
        if m - last >= MIN_CHAPTER:
            out.append(f"{stamp(m)} Highlight {len(out)}")
            last = m
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Watching for games to record
# --------------------------------------------------------------------------- #
class Recorder:
    """Polls what's running; starts/stops OBS for games with recording switched on."""

    def __init__(self, db, running_games, note=log, poll: float = 2.0, starting=lambda: None):
        """running_games: what's really running. starting: the game that was just launched and hasn't been seen yet."""
        self.db, self.running_games, self.note, self.poll, self.starting = db, running_games, note, poll, starting
        self.active: dict[str, dict] = {}     # game id -> {"obs": OBS, "series": ..., "folder": ...}
        self.status: dict = {}
        self.stop_ev = threading.Event()
        self.saving: list[str] = []           # games whose recording is being filed
        self.before = self._load()            # what an earlier Gameshelf was recording when it stopped
        self.adopt_until = time.time() + 60

    # ---- the recording that's running, kept on disk so a restart can carry on with it
    FILE = DATA_DIR / "recording.json"

    def _load(self) -> dict | None:
        try:
            d = json.loads(self.FILE.read_text())
            return d if d["id"] and d["series"] and d["folder"] and d["since"] > 0 else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _keep(self):
        """Remember the recording Gameshelf started, or that there's none."""
        gid, a = next(((i, x) for i, x in self.active.items() if x.get("started")), (None, None))
        try:
            if a:
                write_atomic(self.FILE, json.dumps({"id": gid, **{k: a.get(k) for k in ("series", "folder", "since", "seen", "marks")}}))
            else:
                self.FILE.unlink(missing_ok=True)
        except OSError as e:
            log("recording:", repr(e))

    def busy(self) -> bool:
        """Is a recording of Gameshelf's running, or still being filed?"""
        return bool(self.saving or self.before or any(a.get("started") for a in list(self.active.values())))

    @staticmethod
    def is_ours(st: dict, since: float) -> bool:
        """Is what OBS records now the recording Gameshelf started then? It has to be exactly as old. One you paused, or
        started yourself, isn't: when in doubt it's yours."""
        age = time.time() - since
        return bool(st.get("outputActive")) and abs((st.get("outputDuration") or 0) / 1000 - age) <= 5 + age * 0.001

    def carry_on(self) -> bool:
        """After a restart: take the recording back if it's still the same one. False: OBS didn't answer yet, look again."""
        b = self.before
        try:
            with OBS() as obs:
                st = obs.call("GetRecordStatus")
        except ConnectionRefusedError:         # OBS is closed, so nothing is being recorded
            st = {}
        except (OSError, OBSError) as e:
            if time.time() < self.adopt_until:
                return False
            log("recording: couldn't ask OBS about the one from before:", repr(e))
            st = {}
        self.before = None
        if self.is_ours(st, b["since"]):
            g = self.db.get(b["id"]) or {}
            # (the game may take a moment to be noticed again: give it that before ending the recording)
            self.active[b["id"]] = {**{k: b[k] for k in ("series", "folder", "since")}, "marks": b.get("marks") or [], "started": True,
                                    "seen": b.get("seen"), "hold": time.time() + 30}
            self.status = {"recording": b["id"], "title": g.get("title") or b["series"], "since": b["since"], "highlights": len(b.get("marks") or [])}
            log("recording: carrying on with", b["series"])
        elif st.get("outputActive"):
            self.note("OBS is still recording, but Gameshelf can't tell if it's the recording it started. Stop it in OBS when you're done.")
        self._keep()
        return True

    def start(self):
        global CURRENT
        CURRENT = self
        threading.Thread(target=self.run, daemon=True, name="obs-recorder").start()
        return self

    @staticmethod
    def settings(g: dict) -> dict:
        return (json.loads(g.get("extra") or "{}").get("record") or {})

    def run(self):
        while not self.stop_ev.wait(self.poll):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                log("recording:", repr(e))

    def tick(self):
        if self.before and not self.carry_on():
            return
        seen = set(self.running_games())
        now = seen | ({self.starting()} - {None})          # recording from the moment you press Play, however long Steam takes
        for gid, a in list(self.active.items()):
            if gid in seen and not a.get("seen"):
                a["seen"] = True
                self._keep()
            if gid not in now and time.time() >= a.get("hold", 0):
                self.end(gid)
        for gid in now - set(self.active):
            g = self.db.get(gid)
            if g and self.settings(g).get("on"):
                self.begin(g, gid in seen)

    def begin(self, g: dict, seen: bool = True):
        rs = self.settings(g)
        series = safe_name(rs.get("series") or g["title"])
        try:
            obs = connect(True, rs.get("profile") or "")
            if rs.get("profile"):
                cur = obs.call("GetProfileList").get("currentProfileName")
                if cur != rs["profile"]:
                    obs.call("SetCurrentProfile", {"profileName": rs["profile"]})
                cols = obs.call("GetSceneCollectionList")
                if rs["profile"] in cols.get("sceneCollections", []) and cols.get("currentSceneCollectionName") != rs["profile"]:
                    obs.call("SetCurrentSceneCollection", {"sceneCollectionName": rs["profile"]})
                    time.sleep(1)
            started, since = False, time.time()
            if not obs.call("GetRecordStatus").get("outputActive"):
                obs.call("StartRecord")
                started, since = True, time.time()
            folder = Path(obs.call("GetRecordDirectory").get("recordDirectory") or (HOME / "Videos")) / safe_name(g["title"])
            obs.close()
            self.active[g["id"]] = {"series": series, "folder": str(folder), "since": since, "started": started, "seen": seen}
            self._keep()
            self.status = {"recording": g["id"], "title": g["title"], "since": since}
            self.note(f"Recording {g['title']} with OBS." if started else f"OBS was already recording; leaving it to you for {g['title']}.")
        except (OSError, OBSError) as e:
            self.active[g["id"]] = {"failed": True}
            self.note(f"Couldn't start recording {g['title']}: {e}")

    def highlight(self) -> dict:
        """Mark this moment of the recording. {"at": seconds, "count": marks so far}."""
        gid, a = next(((i, x) for i, x in self.active.items() if x.get("started")), (None, None))
        if not a:
            raise RuntimeError("Gameshelf isn't recording a game right now")
        at = time.time() - a["since"]
        try:                    # OBS knows best: it leaves out pauses and its own start-up time
            with OBS() as obs:
                at = obs.call("GetRecordStatus")["outputDuration"] / 1000
        except (OSError, OBSError, KeyError, TypeError) as e:
            log("highlight: using Gameshelf's own clock:", repr(e))
        marks = a.setdefault("marks", [])
        if not marks or at - marks[-1] >= 2:         # not twice for one press
            marks.append(round(at, 1))
            self._keep()
            log(f"highlight {len(marks)} in {a['series']} at {stamp(at)}")
        self.status = {**self.status, "highlights": len(marks)}
        return {"at": at, "count": len(marks)}

    def end(self, gid: str):
        self.saving.append(gid)
        try:
            move = self._stop(gid)
        except BaseException:
            self.saving.remove(gid)
            raise

        def run():
            try:
                move()
            finally:
                self.saving.remove(gid)
        threading.Thread(target=run, daemon=True).start()

    def _stop(self, gid: str):
        """Stop recording this game. Returns what's left to do with the video."""
        nothing = lambda: None  # noqa: E731
        a = self.active.pop(gid, {})
        self.status = {}
        if a.get("failed") or not a.get("started"):
            return nothing          # nothing started, or you were already recording yourself: leave your recording alone
        self._keep()
        g = self.db.get(gid) or {"title": gid}
        never = not a.get("seen", True) and not a.get("marks")         # the game didn't start: that's a video of the desktop
        try:
            with OBS() as obs:
                if never and not self.is_ours(obs.call("GetRecordStatus"), a["since"]):
                    self.note(f"{g['title']} didn't start. OBS is left as it is, because its recording isn't the one Gameshelf started.")
                    return nothing
                out = obs.call("StopRecord").get("outputPath")
        except (OSError, OBSError) as e:
            self.note(f"Couldn't stop the recording of {g['title']}: {e}")
            return nothing
        if not out:
            return nothing

        def move():
            try:
                if never:
                    # not deleted: some games start fine without Gameshelf being able to see them
                    self.note(f"Gameshelf didn't see {g['title']} start, so it stopped recording. The video is at {out}.")
                    return
                dest = file_recording(out, Path(a["folder"]), a["series"])
                rec = {"file": str(dest), "time": int(time.time()), "minutes": int((time.time() - a["since"]) // 60)}
                if a.get("marks"):
                    rec["chapters"] = chapters(a["marks"])
                    dest.with_name(dest.stem + " - chapters.txt").write_text(rec["chapters"] + "\n")
                with self.db.lock:
                    cur = self.db.get(gid)
                    if cur:
                        set_extra(self.db, gid, recordings=[*(json.loads(cur.get("extra") or "{}").get("recordings") or []), rec][-200:])
                self.note(f"Saved the recording as {dest.name}.")
            except OSError as e:
                self.note(f"Recording saved, but couldn't move it into {a['folder']}: {e}")
        return move


def obs_state() -> dict:
    """For Settings and the game page."""
    s = ws_settings()
    return {"installed": OBS_FLATPAK in flatpaks() or bool(shutil.which("obs")), "ws_enabled": bool(s.get("server_enabled")),
            "profiles": profiles(), "running": obs_running()}
