"""Opening Gameshelf: always its own app window, never a tab in your browser (unless nothing else is possible)."""
import unittest
from unittest import mock

import _env
import gs_app
from gs_app import window_command

URL = "http://127.0.0.1:8766/"


def only(exes=(), flatpaks=()):
    return (mock.patch("gs_app.shutil.which", side_effect=lambda e: f"/usr/bin/{e}" if e in exes else None),
            mock.patch("gs_app.flatpaks", return_value=set(flatpaks)))


class Window(unittest.TestCase):
    def cmd(self, exes=(), flatpaks=(), couch=False):
        a, b = only(exes, flatpaks)
        with a, b:
            return window_command(URL, couch)

    def test_chromium_app_mode_first(self):
        c = self.cmd(flatpaks={"org.chromium.Chromium", "org.mozilla.firefox"})
        self.assertEqual(c[:3], ["flatpak", "run", "org.chromium.Chromium"])
        self.assertIn(f"--app={URL}", c)

    def test_firefox_flatpak_gets_its_own_app_profile(self):
        # Bazzite: Firefox (flatpak) is the only browser
        c = self.cmd(flatpaks={"org.mozilla.firefox"})
        self.assertEqual(c[:3], ["flatpak", "run", "org.mozilla.firefox"])
        prof = c[c.index("--profile") + 1]
        self.assertIn(".var/app/org.mozilla.firefox/data/gameshelf-profile", prof)    # reachable inside its sandbox
        self.assertEqual(c[-1], URL)
        self.assertIn("Gameshelf", c)
        css = (_env.HOME / ".var/app/org.mozilla.firefox/data/gameshelf-profile/chrome/userChrome.css").read_text()
        self.assertIn("#nav-bar", css)          # no address bar
        self.assertIn("#TabsToolbar", css)      # no tabs
        prefs = (_env.HOME / ".var/app/org.mozilla.firefox/data/gameshelf-profile/user.js").read_text()
        self.assertIn("legacyUserProfileCustomizations.stylesheets\", true", prefs)

    def test_controller_mode_is_fullscreen(self):
        self.assertIn("--kiosk", self.cmd(flatpaks={"org.mozilla.firefox"}, couch=True))
        self.assertIn("--start-fullscreen", self.cmd(exes={"chromium"}, couch=True))

    def test_installed_firefox(self):
        c = self.cmd(exes={"firefox"})
        self.assertEqual(c[0], "firefox")
        self.assertIn("--profile", c)

    def test_default_browser_only_as_a_last_resort(self):
        self.assertEqual(self.cmd(), ["xdg-open", URL])

    def test_profile_isnt_rewritten_needlessly(self):
        d = _env.HOME / "ffprof"
        gs_app.firefox_profile(d)
        t = (d / "user.js").stat().st_mtime_ns
        gs_app.firefox_profile(d)
        self.assertEqual((d / "user.js").stat().st_mtime_ns, t)


if __name__ == "__main__":
    unittest.main()
