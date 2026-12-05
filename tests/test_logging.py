"""Problems get logged: expected ones (offline, a site down) once in a while, bugs with full details."""
import io
import unittest
from contextlib import redirect_stdout
from unittest import mock

import _env  # noqa: F401
import gs_util


class Warnings(unittest.TestCase):
    def test_same_problem_is_logged_once_an_hour(self):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch("gs_util.time.time", side_effect=[1e9, 1e9 + 1, 1e9 + 3601]):
            gs_util.warn("test-key", "site down")
            gs_util.warn("test-key", "site down")
            gs_util.warn("test-key", "site down")
        self.assertEqual(buf.getvalue().count("site down"), 2)

    def test_different_problems_are_each_logged(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            gs_util.warn("test-a", "problem a")
            gs_util.warn("test-b", "problem b")
        self.assertIn("problem a", buf.getvalue())
        self.assertIn("problem b", buf.getvalue())

    def test_bugs_include_the_traceback(self):
        buf = io.StringIO()
        try:
            {}["missing"]
        except KeyError as e:
            with redirect_stdout(buf):
                gs_util.bug("a test", e)
        self.assertIn("unexpected error in a test: KeyError", buf.getvalue())
        self.assertIn("Traceback", buf.getvalue())

    def test_everyday_problems_are_one_line_bugs_get_details(self):
        everyday, bug = io.StringIO(), io.StringIO()
        with redirect_stdout(everyday):
            gs_util.report("cover download failed:", OSError("network is unreachable"))
        try:
            None.title()
        except AttributeError as e:
            with redirect_stdout(bug):
                gs_util.report("cover download failed:", e)
        self.assertIn("network is unreachable", everyday.getvalue())
        self.assertNotIn("Traceback", everyday.getvalue())
        self.assertIn("Traceback", bug.getvalue())


if __name__ == "__main__":
    unittest.main()
