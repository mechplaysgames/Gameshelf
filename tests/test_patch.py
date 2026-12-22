"""ROM patcher: each format on small made-up games. The original must never change."""
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

import _env  # noqa: F401
import gs_patch as P

OLD = bytes(range(256)) * 40
NEW = OLD[:100] + b"HELLO" + OLD[105:5000] + b"\7" * 300 + OLD[5300:] + b"tail"


def num(n: int) -> bytes:
    out = b""
    while True:
        x, n = n & 0x7F, n >> 7
        if not n:
            return out + bytes([0x80 | x])
        out += bytes([x])
        n -= 1


def crc(b):
    return struct.pack("<I", zlib.crc32(b))


def bps(old, new, body):
    p = b"BPS1" + num(len(old)) + num(len(new)) + num(0) + body + crc(old) + crc(new)
    return p + crc(p)


def act(kind, n, extra=b""):
    return num((n - 1) << 2 | kind) + extra


BPS = bps(OLD, NEW, act(0, 100) + act(1, 5, b"HELLO") + act(0, 4895) + act(1, 1, b"\7")
          + act(3, 299, num(5000 << 1))                       # copies the byte it has just written, 299 times
          + act(2, len(OLD) - 5300, num(5300 << 1)) + act(1, 4, b"tail"))


def ips():
    return (b"PATCH" + (100).to_bytes(3, "big") + b"\0\5HELLO" + (5000).to_bytes(3, "big") + b"\0\0" + (300).to_bytes(2, "big") + b"\7"
            + len(OLD).to_bytes(3, "big") + b"\0\4tail" + b"EOF")


def ups():
    n = max(len(OLD), len(NEW))
    x = bytes(a ^ b for a, b in zip(OLD.ljust(n, b"\0"), NEW.ljust(n, b"\0")))
    body, at, i = b"", 0, 0
    while i < n:
        if not x[i]:
            i += 1
            continue
        j = i
        while j < n and x[j]:
            j += 1
        body += num(i - at) + x[i:j] + b"\0"
        at = i = j + 1
    p = b"UPS1" + num(len(OLD)) + num(len(NEW)) + body + crc(OLD) + crc(NEW)
    return p + crc(p)


def ppf3(old, changes, undo=False):
    p = b"PPF30\2" + b"A fix".ljust(50) + bytes([0, 1, undo, 0]) + old[0x9320:0x9320 + 1024]
    for off, d in changes:
        p += struct.pack("<QB", off, len(d)) + d + (old[off:off + len(d)] if undo else b"")
    return p + b"@BEGIN_FILE_ID.DIZhello@END_FILE_ID.DIZ"


class Patches(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rom = Path(self.tmp.name) / "Game (Japan).gba"
        self.rom.write_bytes(OLD)

    def test_formats(self):
        for name, data in (("ips", ips()), ("bps", BPS), ("ups", ups())):
            with self.subTest(name):
                out = P.patch_rom(str(self.rom), f"English v1.1.{name}", data)
                self.assertEqual(out.read_bytes(), NEW)
                self.assertTrue(out.name.startswith("Game (Japan) [English v1.1"))
                self.assertEqual(self.rom.read_bytes(), OLD)

    @unittest.skipUnless(shutil.which("xdelta3"), "xdelta3 isn't installed")
    def test_xdelta(self):
        d = Path(self.tmp.name)
        (d / "new").write_bytes(NEW)
        subprocess.run(["xdelta3", "-e", "-s", str(self.rom), str(d / "new"), str(d / "p.xdelta")], check=True)
        data = (d / "p.xdelta").read_bytes()
        self.assertEqual(P.patch_rom(str(self.rom), "p.xdelta", data).read_bytes(), NEW)
        self.rom.write_bytes(OLD[::-1])
        with self.assertRaisesRegex(P.PatchError, "different version"):
            P.patch_rom(str(self.rom), "p.xdelta", data)

    def test_ppf_on_a_disc_with_a_cue(self):
        old = bytes(range(251)) * 200
        d = Path(self.tmp.name)
        (d / "Disc.bin").write_bytes(old)
        (d / "Disc.cue").write_text('FILE "Disc.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n')
        for undo in (False, True):
            cue = P.patch_rom(str(d / "Disc.cue"), "Fix.ppf", ppf3(old, [(10, b"abc"), (49000, b"zz")], undo))
            new = d / cue.read_text().split('"')[1]
            self.assertEqual(new.read_bytes(), old[:10] + b"abc" + old[13:49000] + b"zz" + old[49002:])
        with self.assertRaisesRegex(P.PatchError, "different version"):
            P.patch_rom(str(d / "Disc.cue"), "Fix.ppf", ppf3(old[1:] + b"x", [(1, b"a")]))

    def test_problems_leave_nothing_behind(self):
        for name, data, why in (("wrong game", bps(OLD[1:], NEW, act(0, 4)), "different version"), ("damaged", BPS[:-9] + b"x" + BPS[-8:], "damaged"),
                                ("cut short", ips()[:12], "short|damaged"), ("not a patch", b"PK\3\4", "isn't a patch")):
            with self.subTest(name), self.assertRaisesRegex(P.PatchError, why):
                P.patch_rom(str(self.rom), "x.bps", data)
        self.assertEqual([f.name for f in Path(self.tmp.name).iterdir()], [self.rom.name])
        with self.assertRaisesRegex(P.PatchError, "compressed"):
            P.patch_rom(str(self.rom.with_suffix(".chd")), "x.ips", ips())


if __name__ == "__main__":
    unittest.main()
