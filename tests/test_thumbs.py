"""Small cover copies: made once, kept, sized for the card; made by the app window when the PC has no picture tool."""
import io
import os
import shutil
import time
import unittest
from unittest import mock

import _env
import gs_thumbs as T

FFMPEG = shutil.which("ffmpeg", path="/usr/local/bin:/usr/bin:/bin")


def png(w, h):
    """A real PNG (solid colour), made without any picture library."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes([200, 60, 30]) * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def jpeg_size(data: bytes):
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            return None
        marker, ln = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + ln
    return None


class Sizes(unittest.TestCase):
    def test_a_request_gets_the_next_size_up(self):
        self.assertEqual([T.size_for(x) for x in (1, 240, 241, 360, 400, 480, 900, "360", "x", None, 0)],
                         [240, 240, 360, 360, 480, 480, 640, 360, None, None, None])


class Copies(unittest.TestCase):
    def setUp(self):
        self.src = _env.write(_env.HOME / "covers/c.png", png(600, 900))
        shutil.rmtree(T.THUMB_DIR, ignore_errors=True)
        T._TOOL.clear()

    def test_a_changed_cover_gets_a_new_copy(self):
        a = T.path_for(self.src, 360)
        time.sleep(0.01)
        self.src.write_bytes(png(500, 750))
        self.assertNotEqual(a, T.path_for(self.src, 360))
        self.assertNotEqual(T.path_for(self.src, 360), T.path_for(self.src, 480))

    def check_made(self, which):
        with mock.patch.object(T, "tool", return_value=which):
            out = T.make(self.src, 360)
        self.assertIsNotNone(out)
        data = out.read_bytes()
        self.assertEqual(data[:3], b"\xff\xd8\xff")
        self.assertEqual(jpeg_size(data), (360, 540))
        self.assertLess(len(data), 60_000)
        self.assertEqual(T.existing(self.src, 360), out)
        self.assertFalse(list(out.parent.glob(".part-*")))

    def test_made_with_pillow(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow isn't installed here")
        self.check_made("pillow")

    @unittest.skipUnless(FFMPEG, "ffmpeg isn't installed here")
    def test_made_with_ffmpeg(self):
        with mock.patch.object(T.shutil, "which", side_effect=lambda n: FFMPEG if n == "ffmpeg" else None):
            self.check_made_with_cmd(FFMPEG)

    def check_made_with_cmd(self, exe):
        with mock.patch.object(T, "tool", return_value="ffmpeg"):
            real = T.subprocess.run
            def run(cmd, **kw):          # the real ffmpeg in place of the name (wherever it is in the command)
                return real([exe if c == "ffmpeg" else c for c in cmd], **kw)
            with mock.patch.object(T.subprocess, "run", side_effect=run):
                out = T.make(self.src, 360)
        self.assertEqual(jpeg_size(out.read_bytes()), (360, 540))

    @unittest.skipUnless(FFMPEG, "ffmpeg isn't installed here")
    def test_ffmpeg_never_makes_a_small_cover_bigger(self):
        small = _env.write(_env.HOME / "covers/small.png", png(200, 300))
        with mock.patch.object(T, "tool", return_value="ffmpeg"):
            real = T.subprocess.run
            with mock.patch.object(T.subprocess, "run",
                                   side_effect=lambda cmd, **kw: real([FFMPEG if c == "ffmpeg" else c for c in cmd], **kw)):
                out = T.make(small, 360)
        self.assertEqual(jpeg_size(out.read_bytes()), (200, 300))

    def test_no_tool_means_no_copy_and_nothing_queued(self):
        with mock.patch.object(T, "tool", return_value=None):
            self.assertIsNone(T.make(self.src, 360))
            m = T.Maker(workers=0)
            m.want(self.src, 360)
            self.assertTrue(m.q.empty())

    def test_until_the_exact_size_is_made_a_bigger_copy_is_used_never_a_smaller_one(self):
        self.assertEqual(T.best(self.src, 240), (None, False))
        T.save_from_window(self.src, 360, b"\xff\xd8\xff" + b"3" * 500)
        T.save_from_window(self.src, 480, b"\xff\xd8\xff" + b"4" * 500)
        self.assertEqual(T.best(self.src, 240), (T.path_for(self.src, 360), False))
        self.assertEqual(T.best(self.src, 360), (T.path_for(self.src, 360), True))
        self.assertEqual(T.best(self.src, 640), (None, False))           # only smaller ones: the original instead

    def test_a_copy_from_the_app_window_must_be_a_small_jpeg(self):
        with self.assertRaises(ValueError):
            T.save_from_window(self.src, 360, png(10, 10))
        with self.assertRaises(ValueError):
            T.save_from_window(self.src, 360, b"\xff\xd8\xff" + b"x" * (T.MAX_BYTES + 1))
        out = T.save_from_window(self.src, 360, b"\xff\xd8\xff" + b"x" * 1000)
        self.assertEqual(T.existing(self.src, 360), out)

    def test_background_maker_makes_each_copy_once(self):
        calls = []
        with mock.patch.object(T, "tool", return_value="pillow"), \
                mock.patch.object(T, "make", side_effect=lambda p, w: calls.append((p, w)) or True):
            m = T.Maker(workers=1)
            for _ in range(5):
                m.want(self.src, 360)
            for _ in range(50):
                if m.made:
                    break
                time.sleep(0.02)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
