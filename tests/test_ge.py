"""New GE-Proton releases fetched ahead of time, and a launch that's waiting for Proton to download is reported."""
import hashlib
import io
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

import _env  # noqa: F401
import gs_ge as G

ASSETS = [  # how GE-Proton 11-19 was published (Dec 14 2026)
    {"name": "GE-Proton11-19-aarch64.sha512sum", "browser_download_url": "u/a.sha", "size": 160},
    {"name": "GE-Proton11-19-aarch64.tar.gz", "browser_download_url": "u/a.tgz", "size": 682739098},
    {"name": "GE-Proton11-19-x86_64.sha512sum", "browser_download_url": "u/x.sha", "size": 159},
    {"name": "GE-Proton11-19-x86_64.tar.gz", "browser_download_url": "u/x.tgz", "size": 599002993},
]


class Picking(unittest.TestCase):
    def test_the_download_for_this_pc_and_the_folder_name_umu_looks_for(self):
        r = G.pick(ASSETS, "x86_64")
        self.assertEqual((r["name"], r["tar"], r["sha"]), ("GE-Proton11-19-x86_64", "u/x.tgz", "u/x.sha"))
        self.assertEqual(G.pick(ASSETS, "aarch64")["name"], "GE-Proton11-19-aarch64")

    def test_older_releases_without_a_processor_in_the_name(self):
        old = [{"name": "GE-Proton10-3.tar.gz", "browser_download_url": "t"}, {"name": "GE-Proton10-3.sha512sum", "browser_download_url": "s"}]
        self.assertEqual(G.pick(old, "x86_64")["name"], "GE-Proton10-3")

    def test_no_checksum_no_download(self):
        self.assertIsNone(G.pick([a for a in ASSETS if not a["name"].startswith("GE-Proton11-19-x86_64.sha")], "x86_64"))


class Installing(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.compat, self.dl = self.d / "compatibilitytools.d", self.d / "dl"
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for name, data in (("GE-Proton11-19/proton", b"#!/bin/sh\n"), ("GE-Proton11-19/files/lib/x.so", b"lib")):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o755
                t.addfile(info, io.BytesIO(data))
        self.tar = self.d / "GE-Proton11-19-x86_64.tar.gz"
        self.tar.write_bytes(buf.getvalue())
        self.sha = self.d / "GE-Proton11-19-x86_64.sha512sum"
        self.sha.write_text(hashlib.sha512(buf.getvalue()).hexdigest() + "  GE-Proton11-19-x86_64.tar.gz\n")
        self.rel = {"name": "GE-Proton11-19-x86_64", "tar": self.tar.as_uri(), "sha": self.sha.as_uri(),
                    "size": self.tar.stat().st_size, "file": "GE-Proton11-19-x86_64.tar.gz"}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    @unittest.skipUnless(shutil.which("tar", path="/usr/bin:/bin"), "needs tar")
    def test_downloaded_checked_and_unpacked_where_umu_looks(self):
        from unittest import mock
        with mock.patch.dict("os.environ", {"PATH": "/usr/bin:/bin"}):    # (exactly as it was afterwards)
            self.assertTrue(G.install(self.rel, self.compat, self.dl))
        self.assertTrue((self.compat / "GE-Proton11-19-x86_64/proton").exists())
        self.assertTrue(G.installed("GE-Proton11-19-x86_64", self.compat))
        self.assertEqual([p.name for p in self.compat.iterdir()], ["GE-Proton11-19-x86_64"])    # nothing left over
        self.assertFalse((self.dl / self.rel["file"]).exists())                                    # download removed

    def test_a_damaged_download_isnt_installed_and_is_fetched_again(self):
        self.sha.write_text("0" * 128 + "  x\n")
        with self.assertRaises(RuntimeError):
            G.install(self.rel, self.compat, self.dl)
        self.assertFalse(G.installed("GE-Proton11-19-x86_64", self.compat))
        self.assertFalse((self.dl / self.rel["file"]).exists())


class Waiting(unittest.TestCase):
    def log(self, text):
        p = Path(tempfile.mkdtemp()) / "game.log"
        p.write_text(text)
        return p

    def test_still_downloading_proton(self):
        p = self.log("# MOUSE\nINFO: umu-launcher version 1.4.4\nINFO: Downloading GE-Proton11-19-x86_64.sha512sum...\n"
                     "INFO: Downloading GE-Proton11-19-x86_64.tar.gz...\n")
        self.assertEqual(G.waiting_for_proton(p), "GE-Proton11-19")

    def test_started_after_the_download(self):
        p = self.log("INFO: Downloading GE-Proton11-19-x86_64.tar.gz...\nINFO: GE-Proton11-19-x86_64 is up to date\n"
                     "fsync: up and running.\n")
        self.assertIsNone(G.waiting_for_proton(p))
        self.assertIsNone(G.waiting_for_proton(Path("/nonexistent.log")))


if __name__ == "__main__":
    unittest.main()
