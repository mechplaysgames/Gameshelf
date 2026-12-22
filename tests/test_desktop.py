"""Gameshelf's own app window: downloading it, opening it, and falling back to the browser window if it can't start."""
import io
import json
import os
import unittest
from unittest import mock

import _env
import gs_app
import gs_launch
from gs_util import DATA_DIR, update_config

APP = DATA_DIR / "desktop/Gameshelf.AppImage"


class Download(unittest.TestCase):
    def setUp(self):
        for f in ("Gameshelf.AppImage", "installed.json", "failed"):
            (DATA_DIR / "desktop" / f).unlink(missing_ok=True)
        update_config(desktop_app=True)
        self.u = gs_launch.Updater.__new__(gs_launch.Updater)
        self.rel = {"assets": [{"name": "Gameshelf-Desktop-x86_64.AppImage", "size": 9, "updated_at": "2026-12-10T20:00:00Z",
                                "browser_download_url": "https://example.invalid/app"}]}

    def fetch(self, body=b"#!appimg\n"):
        return mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(body))

    def test_downloads_once_and_again_only_when_it_changes(self):
        with mock.patch.object(gs_launch, "github", return_value=self.rel), self.fetch() as op:
            self.u.desktop_update("x/y")
            self.u.desktop_update("x/y")
            self.assertEqual(op.call_count, 1)
            self.assertTrue(os.access(APP, os.X_OK))
            self.rel["assets"][0]["updated_at"] = "2026-12-11T09:00:00Z"
            self.u.desktop_update("x/y")
            self.assertEqual(op.call_count, 2)

    def test_an_incomplete_download_is_not_installed(self):
        with mock.patch.object(gs_launch, "github", return_value=self.rel), self.fetch(b"#!a"):
            with self.assertRaises(RuntimeError):
                self.u.desktop_update("x/y")
        self.assertFalse(APP.exists())

    def test_two_checks_at_once_download_once(self):
        import threading
        import time
        gate = threading.Event()

        def slow(*a, **k):
            gate.wait(2)
            return io.BytesIO(b"#!appimg\n")
        with mock.patch.object(gs_launch, "github", return_value=self.rel), mock.patch("urllib.request.urlopen", side_effect=slow) as op:
            t = threading.Thread(target=self.u.desktop_update, args=("x/y",))
            t.start()
            time.sleep(0.2)
            self.u.desktop_update("x/y")          # returns at once: the first one is still downloading
            gate.set()
            t.join()
        self.assertEqual(op.call_count, 1)

    def test_a_download_that_doesnt_match_the_checksum_is_not_installed(self):
        import hashlib
        self.rel["assets"][0]["digest"] = "sha256:" + hashlib.sha256(b"something else").hexdigest()
        with mock.patch.object(gs_launch, "github", return_value=self.rel), self.fetch():
            with self.assertRaises(RuntimeError):
                self.u.desktop_update("x/y")
        self.assertFalse(APP.exists())
        self.rel["assets"][0]["digest"] = "sha256:" + hashlib.sha256(b"#!appimg\n").hexdigest()
        with mock.patch.object(gs_launch, "github", return_value=self.rel), self.fetch():
            self.u.desktop_update("x/y")
        self.assertTrue(APP.exists())

    def test_switched_off(self):
        update_config(desktop_app=False)
        with mock.patch.object(gs_launch, "github", return_value=self.rel), self.fetch() as op:
            self.u.desktop_update("x/y")
        self.assertEqual(op.call_count, 0)


class Opening(unittest.TestCase):
    def setUp(self):
        update_config(desktop_app=True)
        (DATA_DIR / "desktop/failed").unlink(missing_ok=True)

    def test_uses_the_app_window_when_it_is_there(self):
        APP.unlink(missing_ok=True)
        self.assertIsNone(gs_app.desktop_app_command("http://127.0.0.1:1/"))
        _env.write(APP, "#!/bin/sh\nexit 0\n", 0o755)
        self.assertEqual(gs_app.desktop_app_command("http://127.0.0.1:1/", couch=True), [str(APP), "--url=http://127.0.0.1:1/", "--couch"])

    def test_falls_back_to_the_browser_window_if_the_app_cant_start(self):
        _env.write(APP, "#!/bin/sh\necho 'fuse: failed to exec fusermount' >&2\nexit 127\n", 0o755)
        with mock.patch.object(gs_app, "window_command", return_value=["true"]) as wc:
            gs_app.open_window()
        wc.assert_called_once()
        self.assertIn("fusermount", (DATA_DIR / "desktop/failed").read_text())
        self.assertIsNone(gs_app.desktop_app_command("http://127.0.0.1:1/"))     # not tried again

    def test_handing_over_to_an_open_window_is_fine(self):
        _env.write(APP, "#!/bin/sh\nexit 0\n", 0o755)
        with mock.patch.object(gs_app, "window_command", return_value=["true"]) as wc:
            gs_app.open_window()
        wc.assert_not_called()


class Overlay(unittest.TestCase):
    def test_opening_it_leaves_the_window_where_it_was(self):
        update_config(desktop_app=True)
        (DATA_DIR / "desktop/failed").unlink(missing_ok=True)
        _env.write(APP, "#!/bin/sh\nexit 0\n", 0o755)
        for port, args in ((8766, []), (9000, ["--url=http://127.0.0.1:9000/"])):
            with mock.patch.object(gs_app, "PORT", port), mock.patch.object(gs_app.subprocess, "Popen") as popen:
                self.assertTrue(gs_app.open_overlay())
            self.assertEqual(popen.call_args[0][0], [str(APP), *args, "--overlay"])

    def test_resume_never_closes_its_window(self):
        page = (_env.REPO / "overlay.html").read_text()
        self.assertIn('function resume() { location.href = "http://resume.invalid/"; }', page)     # window.close() destroys it


class ReadyInTheTray(unittest.TestCase):
    """At start-up the app window opens hidden in the tray, so opening Gameshelf later is instant."""

    def setUp(self):
        update_config(desktop_app=True, window_ready=True)
        (DATA_DIR / "desktop/failed").unlink(missing_ok=True)
        (DATA_DIR / "desktop/caps.json").unlink(missing_ok=True)
        _env.write(APP, "#!/bin/sh\nexit 0\n", 0o755)

    def run_it(self, game_mode=False):
        with mock.patch.object(gs_app.subprocess, "Popen") as popen, mock.patch.object(gs_app, "in_game_mode", return_value=game_mode):
            done = gs_app.prepare_window()
        return done, popen

    def test_only_with_a_window_that_understands_hidden(self):
        done, popen = self.run_it()                        # the window on this PC is an older version
        self.assertFalse(done)
        popen.assert_not_called()
        _env.write(DATA_DIR / "desktop/caps.json", json.dumps({"hidden": True}))
        done, popen = self.run_it()
        self.assertTrue(done)
        self.assertEqual(popen.call_args[0][0][-1], "--hidden")
        self.assertEqual(popen.call_args[0][0][0], str(APP))

    def test_not_when_switched_off_or_in_game_mode(self):
        _env.write(DATA_DIR / "desktop/caps.json", json.dumps({"hidden": True}))
        self.assertFalse(self.run_it(game_mode=True)[0])
        update_config(window_ready=False)
        self.assertFalse(self.run_it()[0])

    def test_the_window_program_handles_hidden_and_raising(self):
        js = (_env.REPO / "desktop/main.js").read_text()
        self.assertIn("if (argv.includes('--hidden')) { if (!win) createWindow(); return; }", js)
        self.assertIn("if (!startHidden) { win.show(); raise(); }", js)
        self.assertIn("w.pid === ${process.pid}", js)
        self.assertIn("caps.json", js)


if __name__ == "__main__":
    unittest.main()
