"""Finding games: Steam, your folders, ROMs (incl. EmuDeck) and Lutris."""
import json
import unittest
from unittest import mock

import _env
from gs_db import DB
from gs_sources import Library, find_launch_candidates, folder_state, import_roms, lutris_game_file
from gs_util import update_config


class Scan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        update_config(folders=[{"path": str(_env.HOME / "Games/Hollow Knight"), "type": "game"},
                               {"path": str(_env.HOME / "Games/Sonic Unleashed Recomp"), "type": "game"},
                               {"path": str(_env.HOME / "Emulation/roms/ps2"), "type": "roms", "platform": "ps2"},
                               {"path": str(_env.HOME / "Emulation/roms/snes"), "type": "roms", "platform": "snes"}],
                      sources={"steam": True, "heroic": True, "lutris": True, "folders": True})
        cls.db = DB(_env.HOME / "scan-test.db")
        with mock.patch("gs_steam.steam_running", return_value=True):
            Library(cls.db).scan()
        cls.games = {g["title"]: g for g in cls.db.all()}

    def test_every_kind_is_found(self):
        for t in ("Celeste", "Hollow Knight", "Sonic Unleashed Recomp", "Jak and Daxter - The Precursor Legacy", "Super Metroid"):
            self.assertIn(t, self.games)

    def test_sources(self):
        self.assertEqual(self.games["Celeste"]["source"], "steam")
        self.assertEqual(self.games["Hollow Knight"]["source"], "folder")
        self.assertEqual(self.games["Super Metroid"]["source"], "rom")
        self.assertEqual(self.games["Super Metroid"]["platform"], "Super Nintendo")

    def test_each_folder_says_if_its_there_and_how_many_games(self):
        ps2, snes, gone = str(_env.HOME / "Emulation/roms/ps2"), str(_env.HOME / "Emulation/roms/snes"), str(_env.HOME / "not-mounted")
        count = {p: sum(g["source"] == "rom" and g["path"].startswith(p + "/") for g in self.games.values()) for p in (ps2, snes)}
        self.assertGreater(count[ps2], 0)
        got = folder_state(self.db, [{"path": ps2, "type": "roms", "platform": "ps2"}, {"path": snes + "/", "type": "roms", "platform": "snes"},
                                     {"path": snes, "type": "roms", "platform": "ps2"}, {"path": gone, "type": "games"}, {"path": ""}])
        self.assertEqual([(f["found"], f["games"]) for f in got], [(True, count[ps2]), (True, count[snes]), (True, 0), (False, 0), (False, 0)])

    def test_bios_files_are_not_games(self):
        self.assertFalse(any("scph" in t.lower() for t in self.games))

    def test_folder_game_launches_its_own_binary_not_the_uninstaller(self):
        launch = json.loads(self.games["Sonic Unleashed Recomp"]["launch"])
        self.assertTrue(launch.get("file", "").endswith("UnleashedRecomp"), launch)

    def test_rescan_keeps_your_changes(self):
        gid = self.games["Hollow Knight"]["id"]
        self.db.update(gid, favorite=1, status="playing")
        with mock.patch("gs_steam.steam_running", return_value=True):
            Library(self.db).scan()
        g = self.db.get(gid)
        self.assertEqual((g["favorite"], g["status"]), (1, "playing"))
        self.assertEqual(len([x for x in self.db.all() if x["title"] == "Hollow Knight"]), 1)

    def test_launch_candidates_skip_uninstallers(self):
        names = [c["path"].rsplit("/", 1)[-1] for c in find_launch_candidates(_env.HOME / "Games/Sonic Unleashed Recomp")]
        self.assertNotIn("unins000.exe", names)


class SteamOwned(unittest.TestCase):
    def test_missing_steam_info_is_rebuilt_during_the_scan(self):
        # regression (Dec 5): something emptied ~/.cache, the Steam info file went with it, and every owned but
        # not-installed Steam game vanished until Gameshelf restarted
        from gs_sources import import_steam
        lc = _env.HOME / ".local/share/Steam/appcache/librarycache"
        for a in range(1000, 1030):
            _env.write(lc / str(a) / "library_600x900.jpg", b"\xff\xd8")
        store = {}

        def fill(appids):
            store.update({a: {"ok": True, "type": 0, "name": f"Game {a}"} for a in appids})
            return len(appids)
        with mock.patch("gs_sources.steam_store_cache", side_effect=lambda: dict(store)), \
             mock.patch("gs_sources.fill_steam_store_cache", side_effect=fill) as f:
            titles = {g["title"] for g in import_steam()}
        f.assert_called_once()
        self.assertIn("Game 1000", titles)
        self.assertEqual(len([t for t in titles if t.startswith("Game ")]), 30)


class Lutris(unittest.TestCase):
    def test_uses_the_games_own_file(self):
        # regression (1.8.2): every PS2 game in a shared folder counted as "Jak II"
        iso = _env.write(_env.HOME / "PS2/Jak II (USA).iso")
        _env.write(_env.HOME / ".config/lutris/games/jak-ii-123.yml", f"game:\n  main_file: {iso}\n")
        self.assertEqual(lutris_game_file("jak-ii-123", flatpak=False), str(iso))
        self.assertIsNone(lutris_game_file("missing-456", flatpak=False))


class Roms(unittest.TestCase):
    def test_multi_disc_games_are_one_entry(self):
        d = _env.HOME / "MultiDisc"
        for n in (1, 2):
            _env.write(d / f"Final Fantasy VII (USA) (Disc {n}).chd")
        found = import_roms([{"path": str(d), "type": "roms", "platform": "ps1"}])
        self.assertEqual([g["title"] for g in found], ["Final Fantasy VII"])


if __name__ == "__main__":
    unittest.main()
