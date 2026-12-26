"""Every page only calls functions it defines (or the browser provides). Couch mode once called toast(), which it
never defined, so Play there stopped with an error before starting the game."""
import unittest

import _env
from page_calls import missing

# words the check can't tell from calls: CSS in inline styles (calc(, var(...), and words in messages followed by "("
NOT_CALLS = {
    "couch.html": {"async", "calc", "inset", "log", "min", "repeat", "screen", "sounds", "translate", "translateY", "var"},
    "ui.html": {"async", "automatically", "away", "by", "card", "code", "date", "download", "esc", "file", "found", "game", "here",
                "host", "it", "itself", "library", "limit", "menu", "min", "minmax", "not", "online", "played", "prefix",
                "calc", "fix", "gradient", "highlight", "hsl", "overlay", "screen", "search", "shortcuts", "project", "repeat", "size", "start", "syncing", "too", "tool", "upscaling", "var", "version", "week"},
    "phone.html": {"esc", "phone", "var"},
    "overlay.html": set(),
    "padmap.js": set(),
}


class Pages(unittest.TestCase):
    def test_no_page_calls_a_function_that_doesnt_exist(self):
        for name, ok in NOT_CALLS.items():
            with self.subTest(page=name):
                self.assertEqual(sorted(set(missing(str(_env.REPO / name))) - ok), [])

    def test_the_check_catches_a_missing_function(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write("<div id=toast></div><script>function play() { toast('Starting'); start(); }\nfunction start() {}</script>")
        self.assertEqual(missing(f.name), ["toast"])


if __name__ == "__main__":
    unittest.main()
