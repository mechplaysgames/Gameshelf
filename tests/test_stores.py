"""itch.io, Bottles, and EA / Ubisoft / Battle.net games inside Wine prefixes."""
import json
import shutil
import sqlite3
import unittest

import _env
import gs_playtime
import gs_stores as S
from gs_tuning import game_prefix

H = _env.HOME
BOTTLE = """Arch: win64
Name: My Games
External_Programs:
  1f0c-aa:
    arguments: ''
    auto_discovered: true
    executable: Hades.exe
    folder: C:\\Games\\Hades
    id: 1f0c-aa
    name: Hades
    path: C:\\Games\\Hades\\Hades.exe
    removed: false
  2b:
    executable: longgame.exe
    name: 'Someone''s Long Game'
    path: %s/drive_c/Games/A Folder With
      Spaces/longgame.exe
  3c:
    name: Old One
    path: C:\\Games\\Hades\\Hades.exe
    removed: true
Path: my-games
"""


class Stores(unittest.TestCase):
    def tearDown(self):
        for d in (".config/itch", ".var/app/com.usebottles.bottles", "Games/umu", "itch"):
            shutil.rmtree(H / d, ignore_errors=True)

    def test_nothing_installed(self):
        self.assertEqual((S.import_itch(), S.import_bottles(), S.import_wine_stores()), ([], [], []))

    def test_itch(self):
        db = H / ".config/itch/db/butler.db"
        db.parent.mkdir(parents=True)
        _env.write(H / "itch/celeste-classic/celeste.x86_64", b"\x7fELF", 0o755)
        _env.write(H / "itch/book/book.pdf")
        c = sqlite3.connect(db)
        c.executescript("""CREATE TABLE games(id INTEGER, title TEXT, short_text TEXT, classification TEXT, cover_url TEXT, still_cover_url TEXT);
            CREATE TABLE install_locations(id TEXT, path TEXT);
            CREATE TABLE caves(id TEXT, game_id INTEGER, seconds_run INTEGER, last_touched_at TEXT, install_location_id TEXT,
                               install_folder_name TEXT, custom_install_folder TEXT);""")
        c.executemany("INSERT INTO games VALUES(?,?,?,?,?,?)", [(1, "Celeste Classic", "Climb", "game", "https://x/c.gif", "https://x/c.png"),
                                                                (2, "A Book", "", "book", "", "")])
        c.execute("INSERT INTO install_locations VALUES('loc', ?)", (str(H / "itch"),))
        c.executemany("INSERT INTO caves VALUES(?,?,?,?,?,?,?)", [("c1", 1, 7200, "2026-01-02T03:04:05.678Z", "loc", "celeste-classic", ""),
                                                                  ("c2", 2, 0, None, "loc", "book", ""), ("c3", 1, 0, None, "loc", "gone", "")])
        c.commit()
        c.close()
        g, = S.import_itch()
        self.assertEqual((g["title"], g["store"], g["playtime"], g["cover"], g["last_played"]),
                         ("Celeste Classic", "itch.io", 120, "https://x/c.png", 1767323045))
        self.assertTrue(json.loads(g["launch"])["file"].endswith("celeste.x86_64"))

    def test_bottles(self):
        b = H / ".var/app/com.usebottles.bottles/data/bottles/bottles/my-games"
        _env.write(b / "bottle.yml", BOTTLE % b)
        _env.write(b / "drive_c/Games/Hades/Hades.exe", b"MZ")
        _env.write(b / "drive_c/Games/A Folder With Spaces/longgame.exe", b"MZ")
        games = {g["title"]: g for g in S.import_bottles()}
        self.assertEqual(sorted(games), ["Hades", "Someone's Long Game"])
        self.assertEqual(json.loads(games["Hades"]["launch"])["cmd"],
                         ["flatpak", "run", "--command=bottles-cli", "com.usebottles.bottles", "run", "-b", "My Games", "-p", "Hades"])
        w = gs_playtime.PlaytimeWatcher(None, None)
        self.assertIn("c:\\games\\hades\\hades.exe", w.markers(games["Hades"]))

    def test_ea_ubisoft_battlenet(self):
        p = H / "Games/umu/ea-app-1"
        ea = p / "drive_c/Program Files/EA Games/Mirrors Edge"
        _env.write(ea / "Binaries/MirrorsEdge.exe", b"MZ")
        _env.write(ea / "__Installer/Cleanup.exe", b"MZ")
        _env.write(ea / "__Installer/installerdata.xml", '<x><gameTitle locale="de_DE">Nein</gameTitle><gameTitle locale="en_US">Mirror\'s Edge™</gameTitle></x>')
        _env.write(p / "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher/games/Rayman Legends/Rayman Legends.exe", b"MZ")
        _env.write(p / "drive_c/Program Files (x86)/Diablo III/Diablo III.exe", b"MZ")
        _env.write(p / "drive_c/Program Files (x86)/Diablo III/.build.info")
        _env.write(p / "drive_c/Program Files (x86)/Battle.net/.build.info")
        _env.write(p / "drive_c/Program Files (x86)/Some Tool/tool.exe", b"MZ")
        games = {g["title"]: g for g in S.import_wine_stores()}
        self.assertEqual({t: g["store"] for t, g in games.items()}, {"Mirror's Edge": "EA", "Rayman Legends": "Ubisoft", "Diablo III": "Battle.net"})
        self.assertTrue(json.loads(games["Mirror's Edge"]["launch"])["file"].endswith("Binaries/MirrorsEdge.exe"))
        self.assertEqual(game_prefix(games["Diablo III"]), str(p))


if __name__ == "__main__":
    unittest.main()
