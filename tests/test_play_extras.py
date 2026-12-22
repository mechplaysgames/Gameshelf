"""Launch history, highlights and chapters, Discord status, RPCS3 sound accuracy."""
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_discord
import gs_emu
import gs_launch
import gs_obs
from gs_db import DB
from gs_pad import COMBOS, Combo
from gs_sources import G
from gs_util import update_config


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.db = DB(self.d / "t.db")
        g = G("manual", "1", "My Game", store="", platform="PC", launch={"type": "command", "command": "sh -c 'echo hello'"}, added_at=1)
        g["installed"] = 1
        self.db.insert(g)
        self.gid = g["id"]

    def extra(self):
        return json.loads(self.db.get(self.gid)["extra"])


class History(Base):
    def test_a_real_launch_is_remembered(self):
        L = gs_launch.Launcher(self.db)
        L.launch(self.gid)
        end = time.time() + 15
        while not self.extra().get("launches") and time.time() < end:
            time.sleep(0.05)
        x, = self.extra()["launches"]
        self.assertEqual((x["code"], x["forced"]), (0, False))
        self.assertIn("hello", gs_launch.history_log(self.gid, x["start"]))

    def test_only_the_last_ten_are_kept(self):
        log = _env.write(self.d / "x.log", "text")
        for t in range(1000, 1013):
            gs_launch.add_history(self.db, self.gid, t, {"code": 0, "seconds": 5}, log)
        self.assertEqual([x["start"] for x in self.extra()["launches"]], list(range(1012, 1002, -1)))
        self.assertIsNone(gs_launch.history_log(self.gid, 1002))
        self.assertEqual(gs_launch.history_log(self.gid, 1003), "text")

    def test_long_logs_are_shortened(self):
        log = _env.write(self.d / "x.log", "START" + "x" * 2_000_000 + "END")
        gs_launch.add_history(self.db, self.gid, 5, {}, log)
        t = gs_launch.history_log(self.gid, 5)
        self.assertLess(len(t), 500_000)
        self.assertTrue(t.startswith("START") and t.endswith("END"))


class FakeOBS:
    at = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def call(self, what, data=None):
        return {"GetRecordStatus": {"outputDuration": FakeOBS.at * 1000}, "StopRecord": {"outputPath": FakeOBS.out}}[what]


class Highlights(Base):
    def test_chapters(self):
        self.assertEqual(gs_obs.chapters([754, 5, 760, 3725]), "0:00 Start\n12:34 Highlight 1\n1:02:05 Highlight 2")

    def test_marks_end_up_next_to_the_video(self):
        FakeOBS.out = str(_env.write(self.d / "raw.mkv", "video"))
        r = gs_obs.Recorder(self.db, lambda: [])
        with self.assertRaises(RuntimeError):
            r.highlight()
        r.active[self.gid] = {"series": "My Game", "folder": str(self.d / "v"), "since": time.time(), "started": True}
        with mock.patch.object(gs_obs, "OBS", FakeOBS), mock.patch.object(gs_obs.time, "sleep", lambda s: None):
            for FakeOBS.at in (60, 60.5, 300):
                n = r.highlight()["count"]
            self.assertEqual(n, 2)
            r.end(self.gid)
            end = time.time() + 10
            while not self.extra().get("recordings") and time.time() < end:
                threading.Event().wait(0.02)
        want = "0:00 Start\n1:00 Highlight 1\n5:00 Highlight 2"
        self.assertEqual(self.extra()["recordings"][0]["chapters"], want)
        self.assertEqual((self.d / "v/My Game - Part 1 - chapters.txt").read_text(), want + "\n")
        self.assertEqual(gs_obs.next_part(self.d / "v", "My Game"), 2)

    def test_combo(self):
        c = Combo(COMBOS["select+rb"], 0.3)
        c.feed(0x13A, 1, 1.0)
        c.feed(0x137, 1, 1.1)
        self.assertFalse(c.check(1.2))
        self.assertTrue(c.check(1.5))
        self.assertFalse(c.check(1.6))


class DiscordStatus(Base):
    def test_shows_and_clears(self):
        got, run = [], self.d / "run"
        run.mkdir()
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(run / "discord-ipc-0"))
        s.listen(1)

        def serve():
            c, _ = s.accept()
            f = c.makefile("rb")
            while h := f.read(8):
                op, n = struct.unpack("<II", h)
                got.append((op, json.loads(f.read(n))))
                b = json.dumps({"evt": "READY"} if op == 0 else {"evt": None}).encode()
                c.sendall(struct.pack("<II", 1, len(b)) + b)
            got.append("closed")
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        ids = [self.gid]
        p = gs_discord.Presence(self.db, lambda: ids)
        self.addCleanup(s.close)
        self.addCleanup(update_config, discord={})
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(run)}):
            p.tick()                                   # off: nothing happens
            self.assertEqual(got, [])
            update_config(discord={"on": True, "app_id": "123"})
            self.db.update(self.gid, hidden=1)
            p.tick()                                   # hidden games stay private
            self.assertEqual(got, [])
            self.db.update(self.gid, hidden=0)
            p.tick()
            p.tick()
            self.assertEqual(got[0], (0, {"v": 1, "client_id": "123"}))
            self.assertEqual(got[1][1]["args"]["activity"]["details"], "My Game")
            self.assertEqual(len(got), 2)
            ids.clear()
            p.tick()
            t.join(5)
            self.assertEqual(got[-1], "closed")


class Rpcs3Sound(unittest.TestCase):
    def test_only_that_line_changes(self):
        path = next(p for k, _l, _o, p in gs_emu.SETTINGS["rpcs3"] if k == "xfloat")
        cfg = "Core:\n  PPU Decoder: Recompiler (LLVM)\n  SPU XFloat Accuracy: Approximate\nVideo:\n  Renderer: Vulkan\n"
        self.assertEqual(gs_emu.yml_flat(cfg)[path], "Approximate")
        self.assertEqual(gs_emu.yml_set(cfg, {path: "Accurate"}), cfg.replace("Approximate", "Accurate"))


if __name__ == "__main__":
    unittest.main()
