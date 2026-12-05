"""Turning file and folder names into proper game titles."""
import unittest

import _env  # noqa: F401  (sets up a fake home first)
from gs_util import camel_split, clean_rom_title, expand_abbrev, is_port, norm, pretty_folder, similar
from gs_cleanup import NON_GAME_RE


class RomTitles(unittest.TestCase):
    def test_region_tags_and_articles(self):
        self.assertEqual(clean_rom_title("Legend of Zelda, The - Breath of the Wild (World) (En,Ja) (Rev 3)"),
                         "The Legend of Zelda - Breath of the Wild")
        self.assertEqual(clean_rom_title("Super Metroid (Japan, USA) (En,Ja)"), "Super Metroid")
        self.assertEqual(clean_rom_title("Halo 2.xiso"), "Halo 2")
        self.assertEqual(clean_rom_title("Final_Fantasy_X [SLUS-20312]"), "Final Fantasy X")
        self.assertEqual(clean_rom_title("Donkey Kong Bananza + Update 3.2.0 + DLC"), "Donkey Kong Bananza")
        self.assertEqual(clean_rom_title("Mario + Rabbids Kingdom Battle"), "Mario + Rabbids Kingdom Battle")

    def test_never_empty(self):
        self.assertEqual(clean_rom_title("(USA)"), "(USA)")


class FolderTitles(unittest.TestCase):
    def test_github_style_names(self):
        self.assertEqual(pretty_folder("blitz-theleague-recomp"), "Blitz Theleague Recomp")
        self.assertEqual(pretty_folder("gh-someone-sm64-port"), "Sm64 Port")
        self.assertEqual(pretty_folder("Hollow Knight"), "Hollow Knight")

    def test_camel_and_abbrev(self):
        self.assertEqual(camel_split("ConkerBFDReloaded"), "Conker BFD Reloaded")
        self.assertEqual(expand_abbrev("rac 2"), "Ratchet & Clank 2")


class Matching(unittest.TestCase):
    def test_norm_ignores_punctuation_and_case(self):
        self.assertEqual(norm("Ratchet & Clank: Going Commando"), norm("ratchet and clank going commando"))

    def test_sequels_are_not_the_same_game(self):
        self.assertLess(similar("Jak II", "Jak 3"), similar("Jak II", "Jak 2"))


class Ports(unittest.TestCase):
    def test_recomps_count_as_ports(self):
        self.assertTrue(is_port({"source": "folder", "title": "Sonic Unleashed Recomp"}))
        self.assertTrue(is_port({"source": "folder", "title": "Ratchet & Clank (PC Port)"}))
        self.assertFalse(is_port({"source": "folder", "title": "Hollow Knight"}))
        self.assertFalse(is_port({"source": "steam", "title": "Some Recomp"}))   # only your own folders


class NonGames(unittest.TestCase):
    def test_launchers_and_tools_are_hidden(self):
        for t in ("Steamworks Common Redistributables", "Proton 9.0", "Wallpaper Engine", "Celeste Original Soundtrack",
                  "PCSX2", "Lossless Scaling"):
            self.assertTrue(NON_GAME_RE.search(t), t)

    def test_real_games_are_kept(self):
        for t in ("Celeste", "Legendary Tales", "Lutris Quest", "Portal 2", "Dolphin Island", "Editor Wars"):
            self.assertFalse(NON_GAME_RE.search(t), t)


class AddOns(unittest.TestCase):
    def test_steam_add_ons_of_games_you_own(self):
        from gs_cleanup import is_addon
        owned = {"DOOM Eternal", "Serious Sam HD: The First Encounter", "Half-Life 2", "Cyberpunk 2077"}
        for t in ("DOOM Eternal: The Ancient Gods - Part One", "DOOM Eternal: The Ancient Gods Expansion Pack",
                  "Cyberpunk 2077: Phantom Liberty Upgrade", "DOOM Eternal - Original Game Soundtrack"):
            self.assertTrue(is_addon(t, owned), t)
        for t in ("Half-Life 2: Episode One", "Serious Sam HD: The Second Encounter", "DOOM Eternal",
                  "Cyberpunk 2077: Phantom Liberty", "Packmaster: Expansion Pack"):     # last: base not owned
            self.assertFalse(is_addon(t, owned), t)


class HidingNonGames(unittest.TestCase):
    def setUp(self):
        from gs_db import DB
        self.db = DB(_env.HOME / f"nongames-{self._testMethodName}.db")

    def add(self, gid, title, **kw):
        g = {"id": gid, "source": "steam", "store": "Steam", "title": title, "platform": "pc", "installed": 0,
             "launch": "{}", "extra": "{}"}
        g.update(kw)
        self.db.insert(g)
        return gid

    def test_add_on_is_hidden_and_you_can_bring_it_back(self):
        import json
        from gs_cleanup import hide_non_games
        from gs_db import set_extra
        self.add("steam:782330", "DOOM Eternal")
        dlc = self.add("steam:1", "DOOM Eternal: The Ancient Gods - Part One", extra=json.dumps({"nongame_checked": True}))
        self.assertEqual(hide_non_games(self.db), 1)        # checked again with the new rules
        self.assertEqual(self.db.get(dlc)["hidden"], 1)
        self.db.update(dlc, hidden=0)
        set_extra(self.db, dlc, auto_hidden=False)          # what un-hiding in the app does
        self.assertEqual(hide_non_games(self.db), 0)
        self.assertEqual(self.db.get(dlc)["hidden"], 0)

    def test_something_you_unhid_before_stays(self):
        import json
        from gs_cleanup import hide_non_games
        self.add("steam:782330", "DOOM Eternal")
        kept = self.add("steam:2", "Lossless Scaling", extra=json.dumps({"nongame_checked": True, "auto_hidden": False}))
        hide_non_games(self.db)
        self.assertEqual(self.db.get(kept)["hidden"], 0)


if __name__ == "__main__":
    unittest.main()
