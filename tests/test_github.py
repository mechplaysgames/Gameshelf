"""Talking to GitHub politely: remembered answers, "changed since?" requests, and waiting out the hourly limit."""
import io
import json
import time
import unittest
import urllib.error
from unittest import mock

import _env  # noqa: F401
import gs_util


class FakeResp(io.BytesIO):
    def __init__(self, body, etag=None):
        super().__init__(json.dumps(body).encode())
        self.headers = {"ETag": etag} if etag else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, headers=None):
    return urllib.error.HTTPError("https://api.github.com/x", code, "rate limit exceeded" if code == 403 else "x",
                                  headers or {}, None)


class GitHub(unittest.TestCase):
    def setUp(self):
        gs_util._GH.update(cache={}, until=0.0)
        gs_util.GH_CACHE.unlink(missing_ok=True)

    def test_unchanged_answers_are_reused(self):
        sent = []

        def fake(req, timeout=0):
            sent.append(dict(req.header_items()))
            if len(sent) == 1:
                return FakeResp({"tag_name": "v1.13.1"}, etag='"abc"')
            raise http_error(304)
        with mock.patch("gs_util.urllib.request.urlopen", side_effect=fake):
            a = gs_util.github("repos/x/y/releases/latest")
            b = gs_util.github("repos/x/y/releases/latest")
        self.assertEqual(a, b)
        self.assertEqual(sent[1].get("If-none-match"), '"abc"')       # a "changed since?" request: free

    def test_waits_out_the_hourly_limit(self):
        reset = str(int(time.time()) + 1200)
        with mock.patch("gs_util.urllib.request.urlopen", return_value=FakeResp({"v": 1}, etag='"e"')):
            gs_util.github("repos/a/b/releases/latest")
        calls = []

        def limited(req, timeout=0):
            calls.append(req.full_url)
            raise http_error(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})
        with mock.patch("gs_util.urllib.request.urlopen", side_effect=limited), mock.patch("gs_util.log"):
            self.assertEqual(gs_util.github("repos/a/b/releases/latest"), {"v": 1})     # remembered answer
            with self.assertRaises(RuntimeError) as e:                                  # never asked before
                gs_util.github("repos/c/d/releases/latest")
            self.assertIn("hourly limit", str(e.exception))
            gs_util.github("repos/a/b/releases/latest")
        self.assertEqual(len(calls), 1)           # nothing more was asked until the reset

    def test_not_found_is_still_an_error(self):
        with mock.patch("gs_util.urllib.request.urlopen", side_effect=http_error(404)):
            with self.assertRaises(urllib.error.HTTPError):
                gs_util.github("repos/no/such/releases/latest")

    def test_answers_survive_a_restart(self):
        with mock.patch("gs_util.urllib.request.urlopen", return_value=FakeResp({"v": 2}, etag='"z"')):
            gs_util.github("repos/a/b/tags")
        gs_util._GH["cache"] = None                       # as if Gameshelf restarted
        with mock.patch("gs_util.urllib.request.urlopen", side_effect=http_error(304)):
            self.assertEqual(gs_util.github("repos/a/b/tags"), {"v": 2})


if __name__ == "__main__":
    unittest.main()
