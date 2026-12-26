"""OBS recording: the WebSocket client (against a fake OBS), and recordings filed as '<Game>/<Series> - Part N'."""
import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
import types
import unittest
from unittest import mock

import _env
from gs_db import DB
import gs_obs as O
import gs_view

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
        self.began = 0.0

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
                    out = {"outputActive": self.recording is not None, "outputDuration": (time.time() - self.began) * 1000 if self.recording else 0}
                elif t == "StartRecord":
                    self.recording = os.path.join(self.recdir, f"2026-12-10 20-00-{len(self.calls):02d}.mkv")
                    self.began = time.time()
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


class StoreGames(unittest.TestCase):
    """Games Steam, Heroic or Lutris start: they can take a while to appear, or never do."""
    ID = "steam:504230"

    def setUp(self):
        self.videos = H / f"Videos-{self._testMethodName}"
        self.videos.mkdir()
        self.fake = FakeOBS(str(self.videos))
        self.fake.start()
        self.addCleanup(self.fake.srv.close)
        _env.write(H / ".config/obs-studio/plugin_config/obs-websocket/config.json",
                   json.dumps({"server_enabled": True, "server_port": self.fake.port, "auth_required": True, "server_password": PASSWORD}))
        self.db = DB(H / f"{self._testMethodName}.db")
        for gid, title in ((self.ID, "Celeste"), ("steam:620", "Portal 2")):
            self.db.insert({"id": gid, "source": "steam", "store": "Steam", "title": title, "platform": "PC", "installed": 1,
                            "launch": json.dumps({"type": "url", "url": "steam://x"}), "extra": json.dumps({"record": {"on": True}})})
        self.l = types.SimpleNamespace(running={}, watcher=types.SimpleNamespace(active={}), last_launch=0, last_launch_id=None, last_launch_store=True)
        self.notes = []
        self.addCleanup(O.Recorder.FILE.unlink, missing_ok=True)
        self.rec = self.recorder()

    def recorder(self):
        return O.Recorder(self.db, lambda: gs_view.seen_games(self.l), self.notes.append, starting=lambda: gs_view.starting_game(self.l))

    def play(self, ago=0.0, gid=ID):
        self.l.last_launch, self.l.last_launch_id = time.time() - ago, gid

    def files(self, n):
        end = time.time() + 15
        while time.time() < end and (self.rec.busy() or len(list(self.videos.glob("*/*"))) < n):
            time.sleep(0.05)
        return sorted(p.name for p in self.videos.glob("*/*"))

    def test_a_game_that_takes_long_to_appear_is_one_recording(self):
        self.play()
        self.rec.tick()
        for ago in (9, 60, 110):                       # Steam is still busy starting it
            self.play(ago)
            self.rec.tick()
            self.assertIsNotNone(self.fake.recording)
        self.assertEqual(gs_view.running_games(self.l), [])              # nothing says "Playing" all that time
        self.l.watcher.active[self.ID], self.l.last_launch = time.time(), 0
        self.rec.tick()
        self.l.watcher.active.clear()
        self.rec.tick()
        self.assertEqual(self.files(1), ["Celeste - Part 1.mkv"])
        self.assertEqual(self.fake.calls.count("StartRecord"), 1)

    def test_the_watcher_seeing_it_ends_the_wait(self):
        import gs_playtime
        self.play(20)
        self.l.running = {}
        w = gs_playtime.PlaytimeWatcher(self.db, self.l)
        self.db.update(self.ID, steam_appid="504230")
        n = []

        def nap(_s):
            n.append(1)
            if len(n) > 1:
                raise SystemExit
        with mock.patch.object(gs_playtime.time, "sleep", nap), \
                mock.patch.object(gs_playtime, "running_cmdlines", lambda: ["reaper steamlaunch appid=504230 -- game"]), self.assertRaises(SystemExit):
            w.run()
        self.assertIn(self.ID, w.active)
        self.assertIsNone(gs_view.starting_game(self.l))

    def test_a_game_that_never_starts_leaves_no_part(self):
        self.play()
        self.rec.tick()
        clip = self.fake.recording
        self.play(121)
        with mock.patch.object(O, "_trash", side_effect=lambda p: p.unlink() or True) as trash:
            self.rec.tick()
            self.assertEqual(self.files(0), [])
        trash.assert_called_once_with(O.Path(clip))
        self.assertIsNone(self.fake.recording)
        self.assertIn("Trash", self.notes[-1])
        self.assertEqual(self.rec.status, {})

    def test_a_recording_you_started_meanwhile_isnt_thrown_away(self):
        self.play()
        self.rec.tick()
        self.rec.active[self.ID]["since"] -= 121           # what's being recorded now is much newer
        self.play(121)
        with mock.patch.object(O, "_trash") as trash:
            self.rec.tick()
        trash.assert_not_called()
        self.assertIsNotNone(self.fake.recording)
        self.assertNotIn("StopRecord", self.fake.calls)

    def test_another_game_started_instead_gets_its_own_recording(self):
        self.play()
        self.rec.tick()
        self.play(gid="steam:620")
        with mock.patch.object(O, "_trash", return_value=True):
            self.rec.tick()
        self.assertEqual(self.fake.calls.count("StartRecord"), 2)
        self.assertTrue(self.rec.active["steam:620"]["started"])

    def restart_while_recording(self):
        self.play()
        self.rec.tick()
        self.l.watcher.active[self.ID], self.l.last_launch = time.time(), 0
        self.rec.tick()
        with mock.patch.object(O, "CURRENT", self.rec):
            self.rec.highlight()
        self.l.watcher.active.clear()                      # the new Gameshelf hasn't looked yet
        self.rec = self.recorder()

    def test_a_restart_carries_on_with_the_same_recording(self):
        self.restart_while_recording()
        self.assertTrue(self.rec.busy())
        self.rec.tick()
        self.assertEqual(self.rec.status["recording"], self.ID)
        self.assertIsNotNone(self.fake.recording)
        self.l.watcher.active[self.ID] = time.time()
        self.rec.tick()
        self.l.watcher.active.clear()
        self.rec.active[self.ID]["hold"] = 0
        self.rec.tick()
        self.assertEqual(self.files(2), ["Celeste - Part 1 - chapters.txt", "Celeste - Part 1.mkv"])
        self.assertEqual(self.fake.calls.count("StartRecord"), 1)
        self.assertFalse(O.Recorder.FILE.exists())

    def test_after_a_restart_your_own_recording_is_left_alone(self):
        self.restart_while_recording()
        self.fake.began -= 600                             # not as old as Gameshelf's was
        self.rec.tick()
        self.l.watcher.active[self.ID] = time.time()
        self.rec.tick()
        self.l.watcher.active.clear()
        self.rec.tick()
        self.assertIsNotNone(self.fake.recording)
        self.assertNotIn("StopRecord", self.fake.calls)
        self.assertFalse(self.rec.busy())

    def test_after_a_restart_with_obs_closed_nothing_is_left_over(self):
        self.restart_while_recording()
        with mock.patch.object(O, "OBS", side_effect=ConnectionRefusedError):
            self.rec.tick()
        self.assertEqual((self.rec.active, self.rec.busy(), O.Recorder.FILE.exists()), ({}, False, False))


if __name__ == "__main__":
    unittest.main()
