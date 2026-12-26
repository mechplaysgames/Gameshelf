"""Self-update: installing a new version, refusing bad ones, and putting the old version back if it won't start."""
import shutil
import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path

import _env
from gs_launch import Updater

APP_FILES = ["gameshelf.py", "ui.html", "phone.html", "overlay.html", "couch.html", "gameshelf.svg", "install.sh", "README.md",
             "padmap.js", *(p.name for p in _env.REPO.glob("ui*.css")), *(p.name for p in _env.REPO.glob("ui-*.js"))]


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
        self.u.launcher = mock.Mock(running={}, watcher=None, last_launch=0)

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

    def test_the_download_has_to_match_githubs_checksum(self):
        import hashlib
        from unittest import mock
        self.u.state = {}
        good = b"the real update"
        rel = {"tag_name": "v99.0.0", "assets": [{"name": "gameshelf.zip", "browser_download_url": "https://x/gameshelf.zip",
                                                  "digest": "sha256:" + hashlib.sha256(good).hexdigest()}]}
        with mock.patch("gs_launch.github", return_value=rel), mock.patch("gs_launch.edition", return_value="desktop"):
            tag, url = self.u.latest("a/b")
        self.u.verify(url, good)
        with mock.patch("gs_launch.http_get", return_value=b"something else"), mock.patch.object(self.u, "install_zip") as inst:
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                self.u._install(tag, url)
            inst.assert_not_called()
        del rel["assets"][0]["digest"]                 # GitHub didn't list one: nothing to compare with
        with mock.patch("gs_launch.github", return_value=rel), mock.patch("gs_launch.edition", return_value="desktop"):
            self.u.latest("a/b")
        self.u.verify(url, b"anything")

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


class GoingBack(unittest.TestCase):
    """Undo a bad update: tested before switching, put back if it won't start, a button to go back, and no reinstalling it."""

    def setUp(self):
        import gs_util
        self.root = Path(tempfile.mkdtemp())
        self.app = self.root / "app"
        self.prev = self.root / "app.previous"
        for d in (self.app, self.prev):
            d.mkdir()
            for p in _env.REPO.iterdir():
                if p.is_file() and (p.suffix == ".py" or p.name in APP_FILES):
                    shutil.copy2(p, d / p.name)
        gs_util.CONFIG_FILE.unlink(missing_ok=True)
        (gs_util.DATA_DIR / "update.json").unlink(missing_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def set_version(self, d: Path, v: str):
        gp = d / "gameshelf.py"
        old = gp.read_text().split('VERSION = "')[1].split('"')[0]
        gp.write_text(gp.read_text().replace(f'VERSION = "{old}"', f'VERSION = "{v}"', 1))

    def test_going_back_puts_the_old_files_back_and_skips_this_version(self):
        from unittest import mock
        import json
        import gs_launch
        from gs_util import DATA_DIR, load_config
        self.set_version(self.prev, "1.24.1")
        (self.prev / "only_in_old.py").write_text("# old\n")
        with mock.patch.object(gs_launch, "VERSION", "1.25.0"):
            self.assertEqual(gs_launch.previous_version(self.prev), "1.24.1")
            self.assertEqual(gs_launch.roll_back("test", self.prev, self.app), "1.24.1")
        self.assertIn('VERSION = "1.24.1"', (self.app / "gameshelf.py").read_text())
        self.assertTrue((self.app / "only_in_old.py").exists())
        cfg = load_config()
        self.assertEqual(cfg["skip_version"], "1.25.0")
        self.assertTrue(cfg.get("auto_update", True))             # 1.24.1 knows to skip 1.25.0 by itself
        note = json.loads((DATA_DIR / "update.json").read_text())
        self.assertEqual((note["to"], note["rolled_back"], note["ok"]), ("1.24.1", "1.25.0", True))

    def test_going_back_to_a_version_that_cant_skip_pauses_automatic_updates(self):
        from unittest import mock
        import gs_launch
        from gs_util import load_config
        self.set_version(self.prev, "1.23.0")
        with mock.patch.object(gs_launch, "VERSION", "1.24.0"):
            gs_launch.roll_back("test", self.prev, self.app)
        self.assertIs(load_config()["auto_update"], False)

    def test_no_going_back_without_an_older_version(self):
        import gs_launch
        self.set_version(self.prev, "99.0.0")
        self.assertIsNone(gs_launch.previous_version(self.prev))
        with self.assertRaises(RuntimeError):
            gs_launch.roll_back("test", self.prev, self.app)
        shutil.rmtree(self.prev)
        self.assertIsNone(gs_launch.previous_version(self.prev))

    def test_a_rolled_back_version_isnt_installed_again_unless_you_ask(self):
        from unittest import mock
        from gs_util import update_config
        update_config(skip_version="99.0.0")
        u = Updater.__new__(Updater)
        u.state = {"checked": 0, "latest": None, "error": None, "busy": False}
        with mock.patch.object(u, "latest", return_value=("v99.0.0", "url")), \
                mock.patch.object(u, "install") as inst, mock.patch.object(u, "desktop_update"):
            u.check()
            inst.assert_not_called()
            self.assertEqual(u.state["skipped"], "99.0.0")
            u.check(force=True)
            inst.assert_called_once()
        with mock.patch.object(u, "latest", return_value=("v99.0.1", "url")), \
                mock.patch.object(u, "install") as inst, mock.patch.object(u, "desktop_update"):
            u.check()                                      # a newer one than the skipped version installs as usual
            inst.assert_called_once()

    def test_self_test_passes_on_a_working_version(self):
        from gs_launch import selftest_new_version
        self.assertIsNone(selftest_new_version(self.app))

    def test_self_test_catches_a_version_whose_page_is_broken(self):
        from gs_launch import selftest_new_version
        (self.app / "ui.html").write_text("oops")
        self.assertIn("/: not a page", selftest_new_version(self.app) or "")

    def test_self_test_catches_a_missing_part_of_the_page(self):
        from gs_launch import selftest_new_version
        (self.app / "ui-pages.js").unlink()
        self.assertIn("ui-pages.js: missing", selftest_new_version(self.app) or "")

    def test_self_test_catches_a_version_whose_server_crashes(self):
        from gs_launch import selftest_new_version
        gs = self.app / "gs_server.py"
        gs.write_text(gs.read_text().replace('if u.path == "/api/status":', 'if u.path == "/api/status":\n                raise ValueError("kaboom")', 1))
        self.assertIn("/api/status", selftest_new_version(self.app) or "")

    def test_self_test_doesnt_touch_your_real_library(self):
        from gs_launch import selftest_new_version
        from gs_util import CONFIG_FILE, DB_FILE, update_config
        update_config(meta_version="0.0.1")               # the self-test runs the library upgrade - on a copy
        before = CONFIG_FILE.read_text()
        db_before = DB_FILE.read_bytes() if DB_FILE.exists() else None
        self.assertIsNone(selftest_new_version(self.app))
        self.assertEqual(CONFIG_FILE.read_text(), before)
        self.assertEqual(DB_FILE.read_bytes() if DB_FILE.exists() else None, db_before)

    def test_install_refuses_a_version_that_fails_its_self_test(self):
        z = make_zip(self.root / "u.zip", tweak=lambda d: (d / "ui.html").write_text("oops"))
        before = {p.name: p.read_bytes() for p in self.app.iterdir() if p.is_file()}
        u = Updater.__new__(Updater)
        with self.assertRaises(RuntimeError) as e:
            u.install_zip(z, self.app)
        self.assertIn("failed its check", str(e.exception))
        self.assertEqual({p.name: p.read_bytes() for p in self.app.iterdir() if p.is_file()}, before)


class CrashAfterUpdate(unittest.TestCase):
    def setUp(self):
        from gs_util import DATA_DIR
        self.note = DATA_DIR / "update.json"
        self.note.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.note.unlink(missing_ok=True)

    def check(self, note, err=RuntimeError("boom")):
        import json
        from unittest import mock
        import gs_app
        import gs_launch
        if note is None:
            self.note.unlink(missing_ok=True)
        else:
            self.note.write_text(json.dumps(note))
        with mock.patch.object(gs_launch, "previous_version", return_value="1.0.0"), \
                mock.patch.object(gs_launch, "roll_back", return_value="1.0.0") as rb:
            return gs_app.rollback_after_crash(err), rb.called

    def test_a_fresh_update_that_crashes_is_put_back(self):
        import time
        from gs_util import VERSION
        self.assertEqual(self.check({"to": VERSION, "time": time.time()}), (True, True))

    def test_not_put_back_when_its_not_a_fresh_update(self):
        import errno
        import time
        from gs_util import VERSION
        self.assertEqual(self.check(None), (False, False))                                        # no update
        self.assertEqual(self.check({"to": VERSION, "time": time.time(), "ok": True}), (False, False))   # it ran fine
        self.assertEqual(self.check({"to": VERSION, "time": time.time() - 7200}), (False, False))       # long ago
        self.assertEqual(self.check({"to": "0.0.1", "time": time.time()}), (False, False))               # another version
        self.assertEqual(self.check({"to": VERSION, "time": time.time()}, OSError(errno.EADDRINUSE, "in use")),
                         (False, False))                                                                 # already running

    def test_marked_ok_after_running_a_while(self):
        import json
        import time
        import gs_app
        from gs_util import VERSION
        self.note.write_text(json.dumps({"to": VERSION, "time": time.time()}))
        gs_app.mark_update_ok(wait=0)
        self.assertTrue(json.loads(self.note.read_text())["ok"])


if __name__ == "__main__":
    unittest.main()
