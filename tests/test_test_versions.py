"""Test versions: GitHub pre-releases that only reach copies with "Get test versions first" on."""
import unittest
import urllib.error
from unittest import mock

import _env  # noqa: F401
import gs_launch
from gs_launch import Updater


def rel(tag, pre=False, draft=False):
    return {"tag_name": tag, "prerelease": pre, "draft": draft, "zipball_url": tag,
            "assets": [{"name": "gameshelf.zip", "browser_download_url": f"https://x/{tag}.zip"}]}


ALL = [rel("desktop-app", True), rel("v1.33.0", True, draft=True), rel("v1.32.0", True), rel("v1.31.10"), rel("v1.31.9")]


class TestVersions(unittest.TestCase):
    def ask(self, on, rels=ALL, latest=True):
        def github(path, timeout=20):
            if "per_page" in path and "releases?" in path:
                return rels
            if path.endswith("releases/latest"):
                if not latest:
                    raise urllib.error.HTTPError(path, 404, "none", None, None)
                return next(r for r in rels if not r["prerelease"])
            return []
        u = Updater.__new__(Updater)
        u.state = {}
        with mock.patch.object(gs_launch, "github", github), mock.patch.object(gs_launch, "load_config", return_value={"test_updates": on}):
            return u.latest("me/app"), u.state

    def test_everyone_gets_finished_versions_only(self):
        self.assertEqual(self.ask(False), (("v1.31.10", "https://x/v1.31.10.zip"), {"test": False}))

    def test_testers_get_the_newest_and_never_the_app_window_or_a_draft(self):
        self.assertEqual(self.ask(True), (("v1.32.0", "https://x/v1.32.0.zip"), {"test": True}))

    def test_testers_get_a_finished_version_when_its_newer(self):
        self.assertEqual(self.ask(True, [rel("v1.33.0"), *ALL])[0][0], "v1.33.0")

    def test_no_releases_at_all(self):
        self.assertIsNone(self.ask(True, [rel("desktop-app", True)], latest=False)[0])


if __name__ == "__main__":
    unittest.main()
