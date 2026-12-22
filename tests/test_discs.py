"""Disc check against a small made-up Redump list."""
import hashlib
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_discs as D
from gs_db import DB
from gs_sources import G


def iso(blocks=40, fill=b"a"):
    """A tiny ISO 9660 image that says how big it is."""
    b = bytearray(fill * (blocks * 2048))
    b[16 * 2048:17 * 2048] = bytes(2048)
    b[16 * 2048 + 1:16 * 2048 + 6] = b"CD001"
    b[16 * 2048 + 80:16 * 2048 + 84] = struct.pack("<I", blocks)
    b[16 * 2048 + 128:16 * 2048 + 130] = struct.pack("<H", 2048)
    return bytes(b)


def dat(*rows):
    return {"sha1": {hashlib.sha1(d).hexdigest(): n for n, _s, d in rows}, "serial": {s: {(len(d), n)} for n, s, d in rows}}


class Discs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def f(self, name, data):
        return str(_env.write(self.d / name, data))

    def test_iso(self):
        good = iso()
        db = dat(("Jak II (USA)", "SCUS97265", good))
        self.assertEqual(D.check_file("ps2", self.f("a.iso", good), "SCUS-97265", db), {"state": "good", "text": "Matches a verified disc: Jak II (USA)"})
        r = D.check_file("ps2", self.f("b.iso", good[:-4096]), "SCUS-97265", db)
        self.assertEqual(r["state"], "bad")
        self.assertIn("Incomplete", r["text"])
        self.assertIn("patched", D.check_file("ps2", self.f("c.iso", good[:-1] + b"z"), "SCUS-97265", db)["text"])
        self.assertEqual(D.check_file("ps2", self.f("d.iso", iso(41)), None, db)["state"], "unknown")

    def test_music_tracks_are_left_out(self):
        data = b"d" * (2352 * 300)
        self.f("game.bin", data + b"m" * (2352 * 200))
        cue = self.f("game.cue", 'FILE "game.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n  TRACK 02 AUDIO\n'
                                 "    INDEX 00 00:04:00\n    INDEX 01 00:06:00\n")
        db = dat(("Ape Escape (USA)", "SCUS94423", data))
        for p in (cue, str(self.d / "game.bin")):
            self.assertEqual(D.check_file("ps1", p, None, db)["state"], "good", p)

    def test_ps3(self):
        root = self.d / "BLUS30358"
        _env.write(root / "PS3_GAME/PARAM.SFO")
        self.assertIn("EBOOT.BIN", D.check_file("ps3", str(root))["text"])
        _env.write(root / "PS3_GAME/USRDIR/EBOOT.BIN")
        self.assertEqual(D.check_file("ps3", str(root))["state"], "intact")
        self.assertEqual(D.check_file("ps3", self.f("g.iso", iso()[:-2048]))["state"], "bad")

    def test_chd_of_a_dvd(self):
        raw = hashlib.sha1(b"disc").digest()
        h = b"MComprHD" + struct.pack(">II", 124, 5) + bytes(40) + struct.pack(">II", 4096, 2048) + raw + bytes(40)
        p = self.f("a.chd", h)
        with mock.patch.object(D.shutil, "which", lambda n: None):
            self.assertIn("Jak 3", D.check_file("ps2", p, None, {"sha1": {raw.hex(): "Jak 3"}, "serial": {}})["text"])
        self.assertEqual(D.check_file("ps2", self.f("b.chd", b"MCompr"))["state"], "bad")

    def test_reading_the_list_and_checking_in_the_background(self):
        good = iso()
        sha = hashlib.sha1(good).hexdigest().upper()
        text = "clrmamepro (\n)\n" + "".join(f'game (\n\trom ( name "Filler {i}.iso" size 1 crc 0 md5 {i:032d} sha1 {i:040d} serial "X-{i}" )\n)\n' for i in range(120))
        text += f'game (\n\trom ( name "Jak (USA) (v1.0).iso" size {len(good)} crc 1C6ED37F md5 {"A" * 32} sha1 {sha} serial "SCUS-97124" )\n)\n'
        db = DB(self.d / "t.db")
        g = G("rom", "jak", "Jak", store="", platform="PlayStation 2", launch={"type": "rom", "platform": "ps2", "file": self.f("jak.iso", good)}, added_at=1)
        g["installed"] = 1
        db.insert(g)
        with mock.patch.object(D, "CACHE_DIR", self.d / "cache"), mock.patch.object(D, "http_get", lambda *a, **k: text.encode()):
            c = D.Checker(db)
            c.add([g["id"]])
            end = time.time() + 10
            while (c.thread or c.queue) and time.time() < end:
                time.sleep(0.02)
        row, = c.report()["games"]
        self.assertEqual((row["result"]["state"], row["result"]["text"]), ("good", "Matches a verified disc: Jak (USA) (v1.0)"))


if __name__ == "__main__":
    unittest.main()
