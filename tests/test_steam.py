"""Steam: reading installed games and writing Game Mode shortcuts (shortcuts.vdf)."""
import unittest
from unittest import mock

import _env
from gs_steam import read_kv, shortcut_appid, write_kv
from gs_sources import import_steam
import gs_deck

USERCFG = _env.HOME / ".local/share/Steam/userdata/123/config"


class BinaryVdf(unittest.TestCase):
    def test_round_trip(self):
        d = {"shortcuts": {"0": {"appid": -58866900, "AppName": "Gameshelf", "Exe": '"/x/gameshelf"', "IsHidden": 0,
                                 "tags": {"0": "Gameshelf app"}}}}
        self.assertEqual(read_kv(write_kv(d))[0], d)

    def test_appid_matches_steam(self):
        # Steam's own formula: crc32(exe + name) with the top bit set
        self.assertEqual(shortcut_appid('"/usr/bin/foo"', "Foo"), shortcut_appid('"/usr/bin/foo"', "Foo"))
        self.assertTrue(shortcut_appid('"/usr/bin/foo"', "Foo") & 0x80000000)
        self.assertNotEqual(shortcut_appid('"/usr/bin/foo"', "Foo"), shortcut_appid('"/usr/bin/foo"', "Bar"))


class InstalledGames(unittest.TestCase):
    def test_finds_installed_game(self):
        titles = {g["title"] for g in import_steam()}
        self.assertIn("Celeste", titles)


class GameModeTile(unittest.TestCase):
    def setUp(self):
        for f in USERCFG.glob("**/*"):
            if f.is_file():
                f.unlink()
        wrapper = _env.HOME / ".local/bin/gameshelf"
        if wrapper.exists():
            wrapper.unlink()

    def shortcuts(self):
        return read_kv((USERCFG / "shortcuts.vdf").read_bytes())[0]["shortcuts"]

    @mock.patch("gs_deck.steam_running", return_value=False)
    def test_adds_tile_with_artwork(self, _):
        r = gs_deck.add_gameshelf_to_steam()
        uid = r["appid"]
        for name in (f"{uid}p.png", f"{uid}.png", f"{uid}_hero.png", f"{uid}_logo.png"):
            self.assertTrue((USERCFG / "grid" / name).exists(), name)
        (entry,) = self.shortcuts().values()
        self.assertEqual(entry["AppName"], "Gameshelf")
        self.assertIn("open --couch --wait", entry["LaunchOptions"])

    @mock.patch("gs_deck.steam_running", return_value=False)
    def test_exe_is_runnable_without_wrapper(self, _):
        # regression (1.11.0): "python3 gameshelf.py" was quoted as one path, which Steam can't run
        gs_deck.add_gameshelf_to_steam()
        (entry,) = self.shortcuts().values()
        self.assertNotIn(" ", entry["Exe"].strip('"'))
        self.assertIn("gameshelf.py", entry["LaunchOptions"])

    @mock.patch("gs_deck.steam_running", return_value=False)
    def test_uses_wrapper_when_installed(self, _):
        _env.write(_env.HOME / ".local/bin/gameshelf", "#!/bin/sh\n", 0o755)
        gs_deck.add_gameshelf_to_steam()
        (entry,) = self.shortcuts().values()
        self.assertTrue(entry["Exe"].endswith('.local/bin/gameshelf"'))
        self.assertEqual(entry["LaunchOptions"], "open --couch --wait")

    @mock.patch("gs_deck.steam_running", return_value=False)
    def test_adding_twice_keeps_one_tile_and_other_shortcuts(self, _):
        other = {"shortcuts": {"0": {"appid": 5, "AppName": "My Emulator", "Exe": '"/usr/bin/emu"', "tags": {}}}}
        (USERCFG / "shortcuts.vdf").write_bytes(write_kv(other))
        gs_deck.add_gameshelf_to_steam()
        gs_deck.add_gameshelf_to_steam()
        names = sorted(e["AppName"] for e in self.shortcuts().values())
        self.assertEqual(names, ["Gameshelf", "My Emulator"])

    @mock.patch("gs_deck.steam_running", return_value=True)
    def test_refuses_while_steam_is_open(self, _):
        with self.assertRaises(RuntimeError):
            gs_deck.add_gameshelf_to_steam()
        self.assertFalse((USERCFG / "shortcuts.vdf").exists())


class SteamSync(unittest.TestCase):
    """Adding your non-Steam games to Steam (Settings → Game Mode)."""

    def setUp(self):
        GameModeTile.setUp(self)
        from gs_db import DB
        from gs_util import update_config
        self.db = DB(_env.HOME / "sync-test.db")
        self.db.insert({"id": "folder:/x/Hollow Knight", "source": "folder", "store": "", "title": "Hollow Knight",
                        "platform": "pc", "installed": 1, "launch": "{}"})
        update_config(steam_sync={"enabled": True, "sources": ["folder"], "add_gameshelf": True})

    shortcuts = GameModeTile.shortcuts

    @mock.patch("gs_steam.steam_running", return_value=False)
    def test_unreadable_shortcuts_are_never_overwritten(self, _):
        from gs_steam import sync_steam
        f = USERCFG / "shortcuts.vdf"
        f.write_bytes(b"\x00not a shortcuts file")
        with self.assertRaises(RuntimeError):
            sync_steam(self.db)
        self.assertEqual(f.read_bytes(), b"\x00not a shortcuts file")

    @mock.patch("gs_steam.steam_running", return_value=False)
    def test_games_launch_through_gameshelf(self, _):
        from gs_steam import sync_steam
        sync_steam(self.db)
        by_name = {e["AppName"]: e for e in self.shortcuts().values()}
        self.assertIn('launch "folder:/x/Hollow Knight"', by_name["Hollow Knight"]["LaunchOptions"])
        self.assertNotIn(" ", by_name["Hollow Knight"]["Exe"].strip('"'))    # one runnable program, not "python3 script"

    @mock.patch("gs_deck.steam_running", return_value=False)
    @mock.patch("gs_steam.steam_running", return_value=False)
    def test_sync_and_deck_tile_give_one_gameshelf(self, *_):
        from gs_steam import sync_steam
        for step in (sync_steam, gs_deck.add_gameshelf_to_steam, sync_steam, gs_deck.add_gameshelf_to_steam):
            step(self.db) if step is sync_steam else step()
            names = sorted(e["AppName"] for e in self.shortcuts().values())
            self.assertEqual(names, ["Gameshelf", "Hollow Knight"], step.__name__)


if __name__ == "__main__":
    unittest.main()
