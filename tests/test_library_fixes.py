"""Finding, starting and quitting games: bugs found in the December 2026 check, each with the case that broke."""
import json
import os
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import _env
import gs_archive
import gs_emu
import gs_playtime
import gs_tuning
from gs_db import DB, set_extra
from gs_launch import Launcher
from gs_sources import Library, find_launch_candidates, import_heroic, import_roms
from gs_util import BIOS_RE, update_config

H = _env.HOME


def until(what, seconds=10):
    end = time.time() + seconds
    while time.time() < end and not what():
        time.sleep(0.05)
    return what()


class Finding(unittest.TestCase):
    def test_bioshock_is_a_game_and_a_bios_is_not(self):
        for n in ("BioShock (USA).iso", "BioShock 2.iso"):
            self.assertFalse(BIOS_RE.match(n), n)
        for n in ("bios.bin", "ps2-bios-usa.bin", "bios_CD_U.bin", "Xbox BIOS.bin", "gba_bios.bin", "scph1001.bin", "dc_boot.bin"):
            self.assertTrue(BIOS_RE.match(n), n)

    def test_games_with_crash_or_clean_in_their_name_are_found(self):
        d = H / "Crash Twinsanity"
        for n in ("CrashTwinsanity.exe", "CrashReportClient.exe", "UnityCrashHandler64.exe", "crashpad_handler.exe", "cleanup.exe"):
            _env.write(d / n, b"MZ")
        self.assertEqual([Path(c["path"]).name for c in find_launch_candidates(d)], ["CrashTwinsanity.exe"])
        _env.write(H / "Clean Slate/CleanSlate.exe", b"MZ")
        self.assertTrue(find_launch_candidates(H / "Clean Slate"))

    def test_a_change_during_a_scan_is_looked_at_afterwards(self):
        lib = Library(DB(H / "again.db"))
        runs, inside, go = [], threading.Event(), threading.Event()

        def merge(*_a):
            runs.append(1)
            inside.set()
            go.wait(10)
        update_config(folders=[])
        with mock.patch.object(lib, "merge", merge):
            t = threading.Thread(target=lib.scan)
            t.start()
            self.assertTrue(inside.wait(20))
            lib.scan()                      # returns at once: a scan is running
            go.set()
            t.join(20)
        self.assertEqual(len(runs), 2)

    def test_heroic_games_get_their_folder_from_the_installed_list(self):
        r = H / ".config/heroic"
        _env.write(r / "store_cache/gog_library.json", json.dumps({"games": [{"app_name": "77", "title": "Gog Game", "install": {}}]}))
        _env.write(r / "gog_store/installed.json", json.dumps({"installed": [{"appName": "77", "install_path": "/games/Gog Game"}]}))
        g = next(x for x in import_heroic() if x["title"] == "Gog Game")
        self.assertEqual((g["installed"], g["path"]), (1, "/games/Gog Game"))


class Subfolders(unittest.TestCase):
    """roms/ps2/RPG with several games in it used to show up as one game called RPG."""
    def titles(self, pid, *names):
        root = H / f"sub-{self._testMethodName}-{pid}"
        for n in names:
            _env.write(root / n)
        return sorted(g["title"] for g in import_roms([{"path": str(root), "type": "roms", "platform": pid}]))

    def test_different_games_are_all_shown(self):
        self.assertEqual(self.titles("ps2", "RPG/Final Fantasy X (USA).iso", "RPG/Final Fantasy XII (USA).iso", "RPG/Okami.iso"),
                         ["Final Fantasy X", "Final Fantasy XII", "Okami"])
        self.assertEqual(self.titles("genesis", "USA/Sonic.bin", "USA/Columns.bin"), ["Columns", "Sonic"])

    def test_discs_versions_and_tracks_stay_one_game(self):
        self.assertEqual(self.titles("ps1", "FF7/Final Fantasy VII (Disc 1).chd", "FF7/Final Fantasy VII (Disc 2).chd",
                                     "Parasite Eve/disc1.chd", "Parasite Eve/disc2.chd", "RPGs/Lunar CD1.chd", "RPGs/Lunar CD2.chd", "RPGs/Suikoden.chd",
                                     "Crash/Crash.cue", "Crash/Crash (Track 1).bin", "Crash/Crash (Track 2).bin"),
                         ["Crash", "Final Fantasy VII", "Lunar CD1", "Suikoden", "disc1"])
        self.assertEqual(self.titles("ps2", "Okami/Okami (USA).iso", "Okami/Okami (Europe).iso"), ["Okami"])

    def test_a_longer_title_is_another_game(self):
        self.assertEqual(self.titles("gba", "RPG/Golden Sun (USA).gba", "RPG/Golden Sun - The Lost Age (USA).gba"),
                         ["Golden Sun", "Golden Sun - The Lost Age"])
        self.assertEqual(self.titles("ps2", *(f"USA/{n} (USA).iso" for n in (
            "Grand Theft Auto", "Grand Theft Auto - San Andreas", "Tomb Raider", "Tomb Raider - Anniversary", "Custom Robo", "Custom Robo V2"))),
            ["Custom Robo", "Custom Robo V2", "Grand Theft Auto", "Grand Theft Auto - San Andreas", "Tomb Raider", "Tomb Raider - Anniversary"])

    def test_updates_dlc_patches_and_regions_arent(self):
        self.assertEqual(self.titles("3ds", *(f"RPGs/Okami{x}.3ds" for x in (
            "", " (USA) (Rev 1)", " Europe", " DLC 2", " Update 3", " v1.1", " - English Patch", " [T-En by X]")), "RPGs/Persona.3ds"), ["Okami", "Persona"])
        self.assertEqual(self.titles("ps1", "RPGs/Lunar (USA) (Disc 1).chd", "RPGs/Lunar (USA) (Disc 2).chd", "RPGs/Lunar - Bonus Disc.chd",
                                     "RPGs/Lunar 2.chd"), ["Lunar", "Lunar 2"])

    def split(self, name, old_title, start, *files):
        """A library from 1.34, where one entry (starting `start`) stood for all these files. The library after a rescan."""
        root = H / f"sub-{name}"
        for i, f in enumerate(files):
            _env.write(root / f, "x" * (i + 1))
        cfg, db = [{"path": str(root), "type": "roms", "platform": "gba"}], DB(H / f"sub-{name}.db")
        p = root / start
        gid = f"rom:gba:{p}"
        db.insert({"id": gid, "source": "rom", "title": old_title, "platform": "Game Boy Advance", "installed": 1, "path": str(p), "playtime": 90,
                   "last_played": 5, "favorite": 1, "status": "playing", "cover": "/art.png", "hero": "/hero.png", "collections": '["Favs"]', "added_at": 7,
                   "extra": '{"notes": "hi", "rating": 4, "pid": "gba"}', "launch": json.dumps({"type": "rom", "platform": "gba", "file": str(p)})})
        for _ in range(2):                    # and it stays that way
            Library(db).merge({"rom": import_roms(cfg)}, cfg)
        return gid, db

    def check_kept(self, g):
        self.assertEqual([g[k] for k in ("playtime", "last_played", "favorite", "status", "cover", "hero", "collections", "added_at", "installed")],
                         [90, 5, 1, "playing", "/art.png", "/hero.png", '["Favs"]', 7, 1])
        ex = json.loads(g["extra"])
        self.assertEqual((ex["notes"], ex["rating"]), ("hi", 4))

    def test_two_golden_suns_that_were_one_entry_called_rpg(self):
        gid, db = self.split("rpg", "RPG", "RPG/Golden Sun - The Lost Age (USA).gba", "RPG/Golden Sun (USA).gba", "RPG/Golden Sun - The Lost Age (USA).gba")
        rows = {g["title"]: g for g in db.all()}
        self.assertEqual(sorted(rows), ["Golden Sun", "Golden Sun - The Lost Age"])
        self.assertEqual(rows["Golden Sun - The Lost Age"]["id"], gid)            # the one it started
        self.check_kept(rows["Golden Sun - The Lost Age"])
        self.assertFalse(rows["Golden Sun"]["playtime"] or rows["Golden Sun"]["favorite"])

    def test_the_entry_stays_with_its_file_when_another_file_starts_now(self):
        gid, db = self.split("keep-id", "Golden Sun", "RPG/Golden Sun (USA).gba", "RPG/Golden Sun (USA).gba", "RPG/Golden Sun - The Lost Age (USA).gba",
                             "RPG/Zelda.gba", "RPG/Golden Sun (Europe).gba")          # the biggest is the European one
        g = next(x for x in db.all() if x["title"] == "Golden Sun")
        self.assertEqual(g["id"], gid)
        self.check_kept(g)
        self.assertEqual(len(db.all()), 3)

    def test_an_update_that_was_an_entry_joins_its_game(self):
        gid, db = self.split("join", "Okami DLC 2", "RPG/Okami DLC 2.gba", "RPG/Okami DLC 2.gba", "RPG/Zelda.gba")
        root = H / "sub-join"
        base = _env.write(root / "RPG/Okami.gba", "x" * 50)
        cfg = [{"path": str(root), "type": "roms", "platform": "gba"}]
        db.insert({"id": f"rom:gba:{base}", "source": "rom", "title": "Okami", "platform": "Game Boy Advance", "installed": 1, "path": str(base),
                   "extra": '{"pid": "gba", "notes": "mine"}', "launch": "{}", "playtime": 10})
        db.update(gid, hidden=1)
        for i, minutes in ((gid, 7), (f"rom:gba:{base}", 5)):
            db.c.execute("INSERT INTO profile_data(profile, game_id, playtime, notes) VALUES('kid', ?, ?, ?)", (i, minutes, f"kid {minutes}"))
        Library(db).merge({"rom": import_roms(cfg)}, cfg)
        rows = {g["title"]: g for g in db.all()}
        self.assertEqual(sorted(rows), ["Okami", "Zelda"])                      # no "not installed" leftover
        g = rows["Okami"]
        self.assertEqual((g["playtime"], g["favorite"], g["hidden"] or 0), (100, 1, 0))      # hiding the DLC didn't hide the game
        self.assertEqual(json.loads(g["extra"])["notes"], "mine\n\nhi")
        kid = [tuple(r) for r in db.c.execute("SELECT game_id, playtime, notes FROM profile_data WHERE profile='kid'")]
        self.assertEqual(kid, [(g["id"], 12, "kid 5\nkid 7")])
        Library(db).merge({"rom": import_roms(cfg)}, cfg)
        self.assertEqual(db.get(g["id"])["playtime"], 100)                      # once

    def test_switch_updates_and_dlc_stay_with_their_game(self):
        self.assertEqual(self.titles("switch", "Zelda/Zelda [0100F2C0115B6000][v0].nsp", "Zelda/Zelda Upd [0100F2C0115B6800][v65536].nsp",
                                     "Zelda/Zelda DLC [0100F2C0115B7001][v0].nsp"), ["Zelda"])
        self.assertEqual(len(self.titles("switch", "Mix/Zelda [0100F2C0115B6000].nsp", "Mix/Mario [0100000000010000].nsp",
                                         "Plain/base.nsp", "Plain/update.nsp")), 4)          # Zelda, Zelda + Mario, Plain

    def test_the_folders_entry_keeps_everything_you_set(self):
        root = H / "sub-keep"
        big = _env.write(root / "RPG/Okami.iso", "x" * 50)
        _env.write(root / "RPG/Persona 4.iso", "x")
        cfg = [{"path": str(root), "type": "roms", "platform": "ps2"}]
        db = DB(H / "sub-keep.db")
        old = {"id": f"rom:ps2:{big}", "source": "rom", "title": "RPG", "platform": "PlayStation 2", "installed": 1, "path": str(big), "playtime": 90,
               "favorite": 1, "cover": "/my.png", "locked": '["cover"]', "collections": '["Favs"]', "extra": '{"notes": "hi", "pid": "ps2"}',
               "launch": json.dumps({"type": "rom", "platform": "ps2", "file": str(big)})}
        db.insert(old)
        Library(db).merge({"rom": import_roms(cfg)}, cfg)
        rows = {g["title"]: g for g in db.all()}
        self.assertEqual(sorted(rows), ["Okami", "Persona 4"])
        g = rows["Okami"]
        self.assertEqual([g[k] for k in ("id", "playtime", "favorite", "cover", "collections")], [old["id"], 90, 1, "/my.png", '["Favs"]'])
        self.assertEqual(json.loads(g["extra"])["notes"], "hi")
        self.assertEqual((rows["Persona 4"]["playtime"], rows["Persona 4"]["installed"]), (0, 1))

    def test_the_entry_stays_when_another_disc_was_the_biggest(self):
        root = H / "sub-discs"
        _env.write(root / "RPG/Lunar (Disc 1).chd", "x")
        d2 = _env.write(root / "RPG/Lunar (Disc 2).chd", "x" * 50)       # with Suikoden there, this is what the old entry was
        _env.write(root / "RPG/Suikoden.chd", "x")
        found = {g["title"]: g for g in import_roms([{"path": str(root), "type": "roms", "platform": "ps1"}])}
        self.assertEqual(found["Lunar"]["id"], f"rom:ps1:{d2}")
        self.assertTrue(json.loads(found["Lunar"]["launch"])["file"].endswith("(Disc 1).chd"))

    def test_uninstalling_one_leaves_the_others(self):
        import gs_uninstall
        root = H / "sub-uninstall"
        a, b = _env.write(root / "RPG/Okami.iso"), _env.write(root / "RPG/Persona 4.iso")
        cfg = [{"path": str(root), "type": "roms", "platform": "ps2"}]
        update_config(folders=cfg)
        db = DB(H / "sub-uninstall.db")
        Library(db).merge({"rom": import_roms(cfg)}, cfg)
        g = next(x for x in db.all() if x["title"] == "Okami")
        self.assertEqual(gs_uninstall.plan(db, g)["paths"], [str(a)])
        self.assertTrue(b.exists())


class Rescans(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"fix-{self._testMethodName}.db")
        self.root = H / self._testMethodName
        self.rom = _env.write(self.root / "Okami (USA).iso")
        self.cfg = [{"path": str(self.root), "type": "roms", "platform": "ps2"}]
        self.lib = Library(self.db)
        self.scan()

    def scan(self):
        self.lib.merge({"rom": import_roms(self.cfg)}, self.cfg)

    def test_a_renamed_rom_keeps_its_collections_cover_and_stays_hidden(self):
        self.db.update(self.db.all()[0]["id"], collections='["Favs"]', hidden=1, locked='["cover"]', cover="/my/cover.png")
        self.rom.rename(self.root / "Okami.iso")
        self.scan()
        g, = self.db.all()
        self.assertTrue(g["id"].endswith("/Okami.iso"))
        self.assertEqual((g["collections"], g["hidden"], g["locked"], g["cover"]), ('["Favs"]', 1, '["cover"]', "/my/cover.png"))

    def test_a_note_saved_while_scanning_is_kept(self):
        gid = self.db.all()[0]["id"]
        found = import_roms(self.cfg)
        found[0]["extra"] = json.dumps({**json.loads(found[0]["extra"]), "discs": 7})       # something to write
        real = self.db.all

        def all_then_note(*a):
            rows = real(*a)
            set_extra(self.db, gid, notes="stuck at the boss")      # right after the scan read the library
            return rows
        with mock.patch.object(self.db, "all", all_then_note):
            self.lib.merge({"rom": found}, self.cfg)
        ex = json.loads(self.db.get(gid)["extra"])
        self.assertEqual((ex.get("notes"), ex.get("discs")), ("stuck at the boss", 7))


class Starting(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"start-{self._testMethodName}.db")
        self.l = Launcher(self.db)

    def add(self, launch, gid="folder:/games/T", **kw):
        self.db.insert({"id": gid, "source": "folder", "store": "", "title": "T", "platform": "pc", "installed": 1, "extra": "{}",
                        "launch": json.dumps(launch), **kw})
        return gid

    def test_only_emulators_that_read_playlists_get_one(self):
        L = {"type": "rom", "platform": "ps2", "file": "/r/a/X (Disc 1).iso", "discs": ["/r/a/X (Disc 1).iso", "/r/b/X (Disc 2).iso"]}
        g = self.db.get(self.add(L))
        update_config(emulators={"ps2": "flatpak run net.pcsx2.PCSX2 -- {rom}"})
        cmd = self.l.build(g, dry=True)[0]
        self.assertEqual(cmd[-1], "/r/a/X (Disc 1).iso")
        self.assertIn("--filesystem=/r/b", cmd)          # so you can change to disc 2 in PCSX2's menu
        update_config(emulators={"ps2": "retroarch -L pcsx2 {rom}"})
        self.assertTrue(self.l.build(g, dry=True)[0][-1].endswith(".m3u"))

    def test_disc_1_starts_when_one_zip_holds_two(self):
        a, b = _env.write(H / "best/Game (Disc 1).iso", "x"), _env.write(H / "best/Game (Disc 2).iso", "xxxx")
        self.assertEqual(gs_archive._best([b, a], "ps2"), a)

    def test_a_missing_rom_or_program_says_so(self):
        update_config(emulators={"ps2": "no-such-emulator {rom}"}, controller_fixes=False, backup_before_launch=False)
        with self.assertRaisesRegex(RuntimeError, "Can't find /nope/x.iso"):
            self.l.launch(self.add({"type": "rom", "platform": "ps2", "file": "/nope/x.iso"}, "rom:1"))
        rom = _env.write(H / "there/x.iso")
        with self.assertRaisesRegex(RuntimeError, "no-such-emulator.*Settings → Emulators"):
            self.l.launch(self.add({"type": "rom", "platform": "ps2", "file": str(rom)}, "rom:2"))

    def test_starting_again_while_the_last_run_is_being_wrapped_up(self):
        gid = self.add({"type": "command", "command": "sleep 0.2"})
        hold, reached = threading.Event(), threading.Event()

        def slow(*_a, **_k):
            reached.set()
            hold.wait(10)
        with mock.patch("gs_launch.add_history", slow):
            self.l.launch(gid)
            first = self.l.waiter
            self.assertTrue(reached.wait(10))
            self.db.update(gid, launch=json.dumps({"type": "command", "command": "sleep 60"}))
            self.l.launch(gid)
            hold.set()
            first.join(10)
        self.assertIn(gid, self.l.running)               # the second run can still be quit
        self.assertEqual(self.l.stop(gid, grace=1), "stopped")

    def test_quitting_a_windows_game_early_doesnt_blame_proton(self):
        exe = _env.write(H / "Win/game.exe", b"MZ")
        gid = self.add({"type": "file", "file": str(exe)}, steam_appid="1")
        umu = _env.write(H / "bin2/umu-run", "#!/bin/sh\nsleep 60\n", 0o755)
        update_config(controller_fixes=False, backup_before_launch=False)
        with mock.patch("gs_launch.which_any", return_value=str(umu)):
            self.l.launch(gid)
        self.assertEqual(self.l.stop(gid, grace=2), "stopped")
        self.l.waiter.join(10)
        ex = json.loads(self.db.get(gid)["extra"])
        self.assertIn("last_exit", ex)
        self.assertFalse((ex.get("proton_auto") or {}).get("failed"))

    def test_an_emulator_opened_by_itself_can_be_quit(self):
        rom = _env.write(H / "quit/Okami (USA).iso")
        gid = self.add({"type": "rom", "platform": "ps2", "file": str(rom)}, "rom:q", path=str(rom))
        p = subprocess.Popen(["tail", "-f", str(rom)], stdout=subprocess.DEVNULL)
        try:
            self.assertTrue(until(lambda: p.pid in self.l.external_pids(self.db.get(gid))))
        finally:
            p.kill()
            p.wait()

    def test_a_bottles_game_is_matched_in_its_own_bottle_only(self):
        pfx = H / "bottles/A"
        exe = _env.write(pfx / "drive_c/Games/Thing/thing.exe", b"MZ")
        gid = self.add({"type": "cmd", "cmd": ["true"]}, "bottles:q", path=str(exe))
        arg = "C:\\Games\\Thing\\thing.exe"
        mine, other = (subprocess.Popen(["perl", "-e", "sleep 60", arg], env={**os.environ, "WINEPREFIX": str(x)}) for x in (pfx, H / "bottles/B"))
        try:
            self.assertTrue(until(lambda: mine.pid in self.l.external_pids(self.db.get(gid))))
            self.assertNotIn(other.pid, self.l.external_pids(self.db.get(gid)))
        finally:
            for p in (mine, other):
                p.kill()
                p.wait()


class Counting(unittest.TestCase):
    def tick(self, procs, launch):
        """What the watcher adds in two looks, a minute apart."""
        db = DB(H / f"count-{self._testMethodName}.db")
        db.insert({"id": "folder:/games/Some Game", "source": "folder", "title": "Some Game", "installed": 1, "path": "/games/Some Game",
                   "launch": json.dumps(launch), "extra": "{}"})
        w = gs_playtime.PlaytimeWatcher(db, mock.Mock(running={}))
        clock = [1000.0]

        class Done(BaseException):
            pass
        looks = []

        def sleep(_s):
            looks.append(1)
            clock[0] += 60
            if len(looks) > 3:
                raise Done
        with mock.patch("gs_playtime.running_cmdlines", return_value=procs), mock.patch("gs_playtime.time.sleep", sleep), \
             mock.patch("gs_playtime.time.monotonic", lambda: clock[0]):
            with self.assertRaises(Done):
                w.run()
        return db.get("folder:/games/Some Game")["playtime"], w

    def test_a_game_started_from_steams_shortcut_isnt_counted_twice(self):
        procs = ["python3 /home/d/.local/share/gameshelf/app/gameshelf.py launch folder:/games/some game", "/games/some game/game.x86_64"]
        minutes, w = self.tick(procs, {"type": "file", "file": "/games/Some Game/game.x86_64"})
        self.assertEqual(minutes, 0)                    # the process Steam started counts it
        self.assertIn("folder:/games/Some Game", w.active)      # still shown as playing

    def test_a_game_started_elsewhere_still_counts(self):
        self.assertEqual(self.tick(["/games/some game/game.x86_64"], {"type": "file", "file": "x"})[0], 2)

    def test_one_launcher_for_several_lutris_games_isnt_them_all_running(self):
        db = DB(H / "lutris-shared.db")
        exe = _env.write(H / "lutris/bnet/Battle.net.exe", b"MZ")
        for i in (1, 2):
            db.insert({"id": f"lutris:{i}", "source": "lutris", "title": f"Game {i}", "installed": 1, "path": str(exe), "launch": "{}", "extra": "{}"})
        w = gs_playtime.PlaytimeWatcher(db, mock.Mock(running={}))
        nap = mock.Mock(side_effect=[None, SystemExit])
        with mock.patch("gs_playtime.running_cmdlines", return_value=[str(exe).lower()]), mock.patch("gs_playtime.time.sleep", nap):
            with self.assertRaises(SystemExit):
                w.run()
        self.assertEqual(w.active, {})


class Setup(unittest.TestCase):
    def test_a_common_exe_name_doesnt_get_another_games_fixes(self):
        db = gs_tuning.UmuDB()
        db.rows, db.loaded = [{"TITLE": "Oddworld: Stranger's Wrath HD", "STORE": "none", "CODENAME": "none", "UMU_ID": "umu-15750",
                               "EXE_STRINGS (Optional)": "Strangers Wrath HD/Launcher.exe"}], time.time()
        self.assertIsNone(db.lookup("Some Other Game", exe="/games/Some Other Game/Launcher.exe"))
        self.assertEqual(db.lookup("x", exe="/games/Strangers Wrath HD/Launcher.exe"), "umu-15750")

    def test_offline_launches_dont_each_wait_for_the_fixes_list(self):
        db = gs_tuning.UmuDB()
        with mock.patch("gs_tuning.http_get", side_effect=OSError("offline")) as get, mock.patch("gs_tuning.CACHE_DIR", H / "nocache"):
            db.load()
            db.load()
        self.assertEqual(get.call_count, 1)

    def test_duckstation_flatpak_settings_folder(self):
        base = H / ".var/app/org.duckstation.DuckStation"
        self.assertEqual(gs_emu._config_dir("duckstation", "flatpak", None), base / "config/duckstation")


if __name__ == "__main__":
    unittest.main()
