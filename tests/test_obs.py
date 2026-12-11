"""OBS recording: the WebSocket client (against a fake OBS), and recordings filed as '<Game>/<Series> - Part N'."""
import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
import unittest

import _env
from gs_db import DB
import gs_obs as O

H = _env.HOME
PASSWORD = "hunter2-obs"


class FakeOBS(threading.Thread):
    """Just enough of obs-websocket v5: handshake, password check, and the record/profile requests Gameshelf uses."""

    def __init__(self, recdir):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]
        self.recdir, self.recording, self.profile, self.calls = recdir, None, "Untitled", []

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def send(self, c, obj):
        d = json.dumps(obj).encode()
        hdr = bytes([0x81]) + (bytes([len(d)]) if len(d) < 126 else bytes([126]) + struct.pack(">H", len(d)))
        c.sendall(hdr + d)

    def recv(self, c, buf):
        def need(n):
            while len(buf[0]) < n:
                buf[0] += c.recv(4096)
            out, buf[0] = buf[0][:n], buf[0][n:]
            return out
        _b0, b1 = need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", need(2))[0]
        mask = need(4)
        return json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(need(n))))

    def serve(self, c):
        buf = [b""]
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                req += c.recv(1024)
            key = next(l.split(b":", 1)[1].strip() for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key"))
            acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
            c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())
            salt, chal = "c2FsdA==", "Y2hhbGxlbmdl"
            self.send(c, {"op": 0, "d": {"rpcVersion": 1, "authentication": {"salt": salt, "challenge": chal}}})
            ident = self.recv(c, buf)
            secret = base64.b64encode(hashlib.sha256((PASSWORD + salt).encode()).digest())
            if ident["d"].get("authentication") != base64.b64encode(hashlib.sha256(secret + chal.encode()).digest()).decode():
                c.close()
                return
            self.send(c, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
            while True:
                r = self.recv(c, buf)["d"]
                t, data, out = r["requestType"], r.get("requestData") or {}, {}
                self.calls.append(t)
                if t == "GetRecordStatus":
                    out = {"outputActive": self.recording is not None}
                elif t == "StartRecord":
                    self.recording = os.path.join(self.recdir, f"2026-12-10 20-00-{len(self.calls):02d}.mkv")
                    open(self.recording, "wb").write(b"video" * 100)
                elif t == "StopRecord":
                    out, self.recording = {"outputPath": self.recording}, None
                elif t == "GetRecordDirectory":
                    out = {"recordDirectory": self.recdir}
                elif t == "GetProfileList":
                    out = {"currentProfileName": self.profile, "profiles": ["Untitled", "No Commentary"]}
                elif t == "SetCurrentProfile":
                    self.profile = data["profileName"]
                elif t == "GetSceneCollectionList":
                    out = {"currentSceneCollectionName": "Untitled", "sceneCollections": ["Untitled"]}
                self.send(c, {"op": 7, "d": {"requestType": t, "requestId": r["requestId"],
                                             "requestStatus": {"result": True, "code": 100}, "responseData": out}})
        except (OSError, ValueError, StopIteration):
            pass


class Recording(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.videos = H / "Videos"
        cls.videos.mkdir(parents=True, exist_ok=True)
        cls.fake = FakeOBS(str(cls.videos))
        cls.fake.start()
        _env.write(H / ".config/obs-studio/plugin_config/obs-websocket/config.json",
                   json.dumps({"server_enabled": True, "server_port": cls.fake.port, "auth_required": True, "server_password": PASSWORD}))

    def test_password_is_read_from_obs_settings(self):
        with O.OBS() as obs:
            self.assertFalse(obs.call("GetRecordStatus")["outputActive"])

    def test_a_wrong_password_is_refused(self):
        with self.assertRaises((O.OBSError, OSError)):
            O.OBS(port=self.fake.port, password="nope")

    def test_playing_a_game_records_it_and_files_each_session_as_the_next_part(self):
        db = DB(H / "obs.db")
        db.insert({"id": "rom:ps1:/r/Spyro.chd", "source": "rom", "store": "", "title": "Spyro the Dragon", "platform": "ps1",
                   "installed": 1, "launch": "{}", "extra": json.dumps({"record": {"on": True, "profile": "No Commentary",
                                                                                    "series": "Spyro the Dragon PS1 No Commentary"}})})
        db.insert({"id": "folder:/g/Other", "source": "folder", "store": "", "title": "Other", "platform": "pc", "installed": 1,
                   "launch": "{}", "extra": "{}"})
        running: list[str] = []
        rec = O.Recorder(db, lambda: list(running), note=lambda m: None)
        folder = self.videos / "Spyro the Dragon"
        for part in (1, 2):
            running[:] = ["rom:ps1:/r/Spyro.chd", "folder:/g/Other"]
            rec.tick()
            self.assertEqual(self.fake.profile, "No Commentary")
            self.assertIsNotNone(self.fake.recording)
            running[:] = []
            rec.tick()
            want = folder / f"Spyro the Dragon PS1 No Commentary - Part {part}.mkv"
            for _ in range(80):
                if want.exists():
                    break
                time.sleep(0.1)
            self.assertTrue(want.exists(), list(folder.iterdir()) if folder.exists() else "no folder")
        ex = json.loads(db.get("rom:ps1:/r/Spyro.chd")["extra"])
        self.assertEqual(len(ex["recordings"]), 2)
        self.assertEqual(self.fake.calls.count("StartRecord"), 2)     # the other game isn't recorded

    def test_part_numbers_continue_from_files_already_there(self):
        f = self.videos / "Fatal Frame"
        _env.write(f / "Fatal Frame - Part 7 - Ghost.mkv")
        _env.write(f / "Something else - Part 30.mkv")
        self.assertEqual(O.next_part(f, "Fatal Frame"), 8)

    def test_profiles_are_read_from_obs_settings_folder(self):
        _env.write(H / ".config/obs-studio/basic/profiles/No_Commentary/basic.ini", "[General]\nName=No Commentary\n")
        self.assertIn("No Commentary", O.profiles())


if __name__ == "__main__":
    unittest.main()
