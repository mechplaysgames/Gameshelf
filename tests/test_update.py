"""Self-update: installing a new version, refusing bad ones, and putting the old version back if it won't start."""
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import _env
from gs_launch import Updater

APP_FILES = ["gameshelf.py", "ui.html", "phone.html", "overlay.html", "couch.html", "gameshelf.svg", "install.sh", "README.md"]


def make_zip(dest: Path, version="99.0.0", tweak=None) -> Path:
    """A release zip of this checkout with another version number (tweak() can break it on purpose)."""
    stage = Path(tempfile.mkdtemp()) / "gameshelf"
    stage.mkdir()
    for p in _env.REPO.iterdir():
        if p.is_file() and (p.suffix == ".py" or p.name in APP_FILES):
            shutil.copy2(p, stage / p.name)
    shutil.copytree(_env.REPO / "deck", stage / "deck")
    gp = stage / "gameshelf.py"
    gp.write_text(gp.read_text().replace(gp.read_text().split('VERSION = "')[1].split('"')[0], version, 1))
    if tweak:
        tweak(stage)
    with zipfile.ZipFile(dest, "w") as z:
        for f in stage.rglob("*"):
            z.write(f, f.relative_to(stage.parent))
    shutil.rmtree(stage.parent)
    return dest


class Updates(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.app = self.root / "app"
        self.app.mkdir()
        for p in _env.REPO.iterdir():                  # "installed" copy of the current version
            if p.is_file() and (p.suffix == ".py" or p.name in APP_FILES):
                shutil.copy2(p, self.app / p.name)
        (self.app / "EDITION").write_text("deck\n")
        (self.app / "gs_old_module.py").write_text("# from an older version\n")
        self.u = Updater.__new__(Updater)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def version(self):
        return self.app.joinpath("gameshelf.py").read_text().split('VERSION = "')[1].split('"')[0]

    def test_installs_a_newer_version(self):
        z = make_zip(self.root / "u.zip", "99.0.0")
        self.assertEqual(self.u.install_zip(z, self.app), "99.0.0")
        self.assertEqual(self.version(), "99.0.0")
        self.assertFalse((self.app / "gs_old_module.py").exists())       # leftovers from old versions go
        self.assertEqual((self.app / "EDITION").read_text(), "deck\n")    # your edition is kept
        self.assertTrue((self.root / "app.previous/gameshelf.py").exists())

    def test_two_checks_at_once_install_only_once(self):
        import threading
        from unittest import mock
        u = Updater.__new__(Updater)
        u.install_lock = threading.Lock()
        started, release = threading.Event(), threading.Event()
        calls = []

        def slow_install(tag, url):
            calls.append(tag)
            started.set()
            release.wait(2)
        with mock.patch.object(u, "_install", side_effect=slow_install):
            t = threading.Thread(target=u.install, args=("v2", "x"))
            t.start()
            started.wait(2)
            u.install("v2", "x")          # the second one returns at once
            release.set()
            t.join(2)
        self.assertEqual(calls, ["v2"])

    def test_refuses_an_older_version(self):
        z = make_zip(self.root / "u.zip", "0.0.1")
        before = self.version()
        with self.assertRaises(RuntimeError):
            self.u.install_zip(z, self.app)
        self.assertEqual(self.version(), before)

    def test_refuses_unsafe_paths(self):
        z = self.root / "evil.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("../../escape.txt", "x")
        with self.assertRaises(RuntimeError):
            self.u.install_zip(z, self.app)
        self.assertFalse((self.root.parent / "escape.txt").exists())

    def test_refuses_code_that_doesnt_compile(self):
        z = make_zip(self.root / "u.zip", tweak=lambda d: (d / "gs_util.py").write_text("def broken(:\n"))
        before = self.version()
        with self.assertRaises(RuntimeError):
            self.u.install_zip(z, self.app)
        self.assertEqual(self.version(), before)

    def test_puts_the_old_version_back_if_the_new_one_wont_start(self):
        # compiles fine but crashes on start-up
        z = make_zip(self.root / "u.zip", tweak=lambda d: (d / "gs_util.py").write_text(
            (d / "gs_util.py").read_text() + "\nraise SystemExit('boom')\n"))
        before = {p.name: p.read_bytes() for p in self.app.iterdir() if p.is_file()}
        with self.assertRaises(RuntimeError) as e:
            self.u.install_zip(z, self.app)
        self.assertIn("didn't start", str(e.exception))
        after = {p.name: p.read_bytes() for p in self.app.iterdir() if p.is_file()}
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
