"""Nothing you've set or saved gets lost: damaged settings, renamed games, restores, interrupted updates."""
import io
import json
import os
import shutil
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

import _env
import gs_backup
import gs_cleanup
import gs_installs
import gs_launch
import gs_steam
import gs_tuning
import gs_uninstall
import gs_util
import gs_vault as V
from gs_db import DB, merge_extra, set_extra
from gs_sources import G, Library
from test_vault import CARDS1, CFG, PCSX2, Base as VaultBase


class Tmp(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gs-safe-", dir=_env.HOME))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.db = DB(self.root / "t.db")

    def extra(self, gid):
        return json.loads(self.db.get(gid)["extra"])


class Settings(unittest.TestCase):
    def setUp(self):
        gs_util.update_config(steamgriddb_key="mine")
        self.addCleanup(gs_util.update_config, steamgriddb_key="")

    def damaged(self):
        return list(gs_util.CONF_DIR.glob("config.json.damaged-*"))

    def test_damaged_settings_come_back_from_the_last_good_copy(self):
        for bad in (b'{"steamgriddb_key": "mi', b"", b"\0" * 50, b"\xff\xfe{", b"null", b"[]"):
            gs_util.CONFIG_FILE.write_bytes(bad)
            self.assertEqual(gs_util.load_config()["steamgriddb_key"], "mine", bad)
            self.assertEqual(json.loads(gs_util.CONFIG_FILE.read_text())["steamgriddb_key"], "mine")
            self.assertTrue(self.damaged())             # the damaged one is kept to look at
            for f in self.damaged():
                f.unlink()

    def test_only_you_can_read_the_settings(self):
        self.assertEqual(gs_util.CONFIG_FILE.stat().st_mode & 0o777, 0o600)

    def test_a_failed_write_leaves_the_old_file(self):
        f = gs_util.CONF_DIR / "x.txt"
        f.write_text("old")
        with mock.patch("gs_util.os.fsync", side_effect=OSError("No space left")), self.assertRaises(OSError):
            gs_util.write_atomic(f, "new")
        self.assertEqual(f.read_text(), "old")
        self.assertEqual(list(gs_util.CONF_DIR.glob(".x.txt*")), [])


class Extra(Tmp):
    def test_a_slow_job_keeps_what_was_saved_meanwhile(self):
        self.db.insert(G("folder", "a", "A", extra=json.dumps({"old": 1, "drop": 1})))
        gid = self.db.all()[0]["id"]
        before = self.extra(gid)
        after = {"old": 2, "new": 3}
        set_extra(self.db, gid, notes="typed meanwhile")
        merge_extra(self.db, gid, before, after)
        self.assertEqual(self.extra(gid), {"old": 2, "new": 3, "notes": "typed meanwhile"})

    def test_a_scan_keeps_a_note_saved_while_it_runs(self):
        g = G("folder", "/x/a", "A", path="/x/a", installed=1, extra=json.dumps({"candidates": ["/x/a/1"]}))
        self.db.insert(g)
        real = self.db.all

        def all_then_note(*a):
            rows = real(*a)
            set_extra(self.db, g["id"], notes="typed meanwhile")
            return rows
        with mock.patch.object(self.db, "all", all_then_note):
            Library(self.db).merge({"folder": [{**g, "extra": json.dumps({"candidates": ["/x/a/2"]})}]}, [])
        self.assertEqual(self.extra(g["id"]), {"candidates": ["/x/a/2"], "notes": "typed meanwhile"})


class Renamed(VaultBase):
    def test_saves_are_still_found_after_a_game_gets_another_name(self):
        first = V.backup(self.spyro, "manual", CFG)["id"]
        renamed = {**self.spyro, "title": "Spyro 1"}
        self.assertEqual([s["id"] for s in V.snapshots(renamed)], [first])
        # an older Gameshelf already started a second folder under the new name: both are found
        shutil.copytree(V.game_dir(self.spyro), V.VAULT_DIR / f"ps1/Spyro 1 [{V._tag(self.spyro)}]")
        (V.VAULT_DIR / f"ps1/Spyro 1 [{V._tag(self.spyro)}]" / first).rename(
            V.VAULT_DIR / f"ps1/Spyro 1 [{V._tag(self.spyro)}]/2030-01-01_000000.zip")
        db = mock.Mock()
        db.all.return_value = [renamed]
        V.adopt(db, only=renamed)
        self.assertEqual({s["id"] for s in V.snapshots(renamed)}, {first, "2030-01-01_000000.zip"})

    def test_a_windows_game_keeps_its_prefix_after_a_rename(self):
        g = {"id": "folder:/x/hk", "title": "hollow knight", "extra": "{}", "launch": json.dumps({"type": "file", "file": "/x/hk.exe"})}
        old = Path(gs_tuning.own_prefix_path(g))
        self.addCleanup(shutil.rmtree, old, True)
        _env.write(old / "drive_c/save", b"save")
        new = {**g, "title": "Hollow Knight: Voidheart"}
        self.assertEqual(gs_tuning.own_prefix_path(new), str(old))
        db = mock.Mock()
        db.all.return_value = [{**new, "path": None, "source": "folder"}]
        # another prefix of this game, from before the rename: not offered as a leftover to throw away
        other = old.with_name("Another-" + old.name[-6:])
        self.addCleanup(shutil.rmtree, other, True)
        _env.write(other / "drive_c/save", b"save")
        self.assertNotIn(str(other), [x["path"] for x in gs_cleanup.find_leftovers(db)])

    def test_a_restore_first_backs_up_everything_it_replaces(self):
        # a card that was switched on when it was backed up, and has changed since it was switched off
        snap = V.backup(self.zero, "manual", CFG)["id"]
        ini = PCSX2 / "inis/PCSX2.ini"
        ini.write_text(ini.read_text().replace("Slot2_Enable = true", "Slot2_Enable = false"))
        (PCSX2 / "memcards/Mcd002.ps2").write_bytes(b"card2-newer")
        r = V.restore(self.zero, snap, True, CFG)
        self.assertEqual((PCSX2 / "memcards/Mcd002.ps2").read_bytes(), b"card2-v1")
        with zipfile.ZipFile(V.game_dir(self.zero) / r["undo"]) as z:
            self.assertEqual(z.read("saves/ps2-cards/Mcd002.ps2"), b"card2-newer")

    def test_a_save_dated_1970_is_backed_up_too(self):
        os.utime(CARDS1 / "Spyro the Dragon (USA)_1.mcd", (0, 0))
        self.assertTrue(V.backup(self.spyro, "manual", CFG)["made"])


class SettingsBackup(Tmp):
    def test_profiles_and_history_of_a_game_that_isnt_there_yet_wait_with_it(self):
        g = G("folder", "/a/Celeste", "Celeste", installed=1, playtime=60, extra="{}")
        self.db.insert(g)
        with self.db.lock:
            self.db.c.execute("INSERT INTO play_log VALUES('2026-12-01', ?, 45)", (g["id"],))
            self.db.c.execute("INSERT INTO profile_data(profile, game_id, notes, favorite) VALUES('kid', ?, 'hers', 1)", (g["id"],))
            self.db.c.commit()
        data = gs_backup.make_backup(self.db)
        self.addCleanup(gs_backup.PENDING.unlink, True)
        new = DB(self.root / "new.db")
        gs_backup.restore_backup(new, data)
        there = G("folder", "/b/Celeste", "Celeste", installed=1, extra="{}")
        new.insert(there)
        self.assertEqual(gs_backup.apply_pending(new), 1)
        self.assertEqual([tuple(r) for r in new.c.execute("SELECT * FROM play_log")], [("2026-12-01", there["id"], 45)])
        self.assertEqual([tuple(r) for r in new.c.execute("SELECT game_id, notes, favorite FROM profile_data")], [(there["id"], "hers", 1)])

    def test_the_cloud_and_phones_stay_as_they_are_on_each_pc(self):
        gs_util.update_config(cloud={"provider": "drive", "pending": False}, phone={"enabled": True, "devices": {"x": {}}})
        self.addCleanup(gs_util.update_config, cloud={}, phone={})
        data = gs_backup.make_backup(self.db)
        gs_util.update_config(cloud={"provider": "drive", "pending": True}, phone={"enabled": False})
        gs_backup.restore_backup(self.db, data)
        cfg = gs_util.load_config()
        self.assertEqual((cfg["cloud"]["pending"], cfg["phone"]), (True, {"enabled": False}))


class ThrowingAway(Tmp):
    def setUp(self):
        super().setUp()
        gs_util.update_config(folders=[{"type": "roms", "platform": "ps1", "path": str(self.root / "roms")}])
        self.addCleanup(gs_util.update_config, folders=[])

    def test_a_disc_list_cant_take_files_from_elsewhere_along(self):
        mine = _env.write(self.root / "Documents/thesis.odt")
        m3u = _env.write(self.root / "roms/Game.m3u", f"Game (Disc 1).chd\n{mine}\n../Documents/thesis.odt\n")
        _env.write(self.root / "roms/Game (Disc 1).chd")
        g = G("rom", str(m3u), "Game", path=str(m3u), installed=1, launch={"type": "rom", "platform": "ps1", "file": str(m3u)})
        self.db.insert(g)
        self.assertEqual({Path(p).name for p in gs_uninstall.plan(self.db, self.db.get(g["id"]))["paths"]}, {"Game.m3u", "Game (Disc 1).chd"})

    def test_a_subfolder_with_an_unknown_game_isnt_one_games_own(self):
        f = _env.write(self.root / "roms/USA/Game.chd")
        _env.write(self.root / "roms/USA/Other Game.nds")
        g = G("rom", str(f), "Game", path=str(f), installed=1, launch={"type": "rom", "platform": "ps1", "file": str(f)})
        self.db.insert(g)
        self.assertEqual(gs_uninstall.plan(self.db, self.db.get(g["id"]))["paths"], [str(f)])

    def test_a_duplicate_doesnt_take_the_folder_around_it(self):
        apps = _env.HOME / "MyApps"
        self.addCleanup(shutil.rmtree, apps, True)
        for name in ("Celeste.AppImage", "celeste.x86_64", "Something else"):
            _env.write(apps / name)
        for i, name in enumerate(("Celeste.AppImage", "celeste.x86_64")):
            self.db.insert(G("manual", str(i), "Celeste", path=str(apps / name), installed=1, extra="{}"))
        with mock.patch("gs_cleanup._trash", lambda p: p.unlink() or True):
            r = gs_cleanup.duplicate_action(self.db, [g["id"] for g in self.db.all()], "trash")
        self.assertEqual((r["failed"], [p.name for p in apps.iterdir()]), (0, ["Something else"]))


class Dropped(Tmp):
    def setUp(self):
        super().setUp()
        self.drop, self.roms = self.root / "drop", self.root / "roms"
        self.drop.mkdir()
        self.roms.mkdir()
        gs_util.update_config(drop={"enabled": True, "path": str(self.drop)}, folders=[{"type": "roms", "platform": "ps1", "path": str(self.roms)}])
        self.addCleanup(gs_util.update_config, drop={}, folders=[])
        self.d = gs_cleanup.DropFolder(self.db, mock.Mock(), mock.Mock())
        for p in (mock.patch("gs_cleanup._trash", lambda p: p.unlink() or True), mock.patch("gs_cleanup.notify"),
                  mock.patch("gs_cleanup.detect_console", return_value="ps1")):
            p.start()
            self.addCleanup(p.stop)

    def tick(self):
        for f in self.drop.iterdir():
            os.utime(f, (time.time() - 100,) * 2)
        self.d.tick()
        self.d.tick()

    def test_every_disc_of_a_zip_is_kept(self):
        with zipfile.ZipFile(self.drop / "Game.zip", "w") as z:
            for n in (1, 2):
                z.writestr(f"Game/CD{n}/disc{n}.cue", f'FILE "disc{n}.bin" BINARY')
                z.writestr(f"Game/CD{n}/disc{n}.bin", "x" * n)
        self.tick()
        self.assertEqual(len(list((self.roms / "Game").rglob("*.bin"))), 2)

    def test_tracks_move_together_with_their_cue(self):
        _env.write(self.drop / "Game.bin")
        self.tick()                                        # (the .bin alone, before its .cue arrives, is a game of its own)
        shutil.rmtree(self.roms)
        self.roms.mkdir()
        _env.write(self.drop / "Game.bin")
        _env.write(self.drop / "Game.cue", 'FILE "Game.bin" BINARY\n')
        self.tick()
        self.assertEqual(sorted(p.name for p in (self.roms / "Game").iterdir()), ["Game.bin", "Game.cue"])
        self.assertEqual(list(self.drop.iterdir()), [])


class SteamShortcuts(Tmp):
    def test_an_unexpected_file_is_never_taken_for_an_empty_list(self):
        f = self.root / "shortcuts.vdf"
        f.write_bytes(gs_steam.write_kv({"Shortcuts": {"0": {"AppName": "Mine"}}}))
        self.assertEqual(gs_steam.read_shortcuts(f), {"0": {"AppName": "Mine"}})
        f.write_bytes(gs_steam.write_kv({"something": {"0": {"AppName": "Mine"}}}))
        with self.assertRaises(ValueError):
            gs_steam.read_shortcuts(f)


class ProjectUpdates(Tmp):
    def tar(self, *members):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for name, what in members:
                i = tarfile.TarInfo(name)
                if isinstance(what, bytes):
                    i.size, i.mode = len(what), 0o755
                    t.addfile(i, io.BytesIO(what))
                else:
                    i.type, i.linkname = tarfile.SYMTYPE, what
                    t.addfile(i)
        return buf.getvalue()

    def test_an_update_with_links_goes_over_the_old_version(self):
        d = self.root / "game"
        for v in (b"1", b"2"):
            gs_installs.extract_download(self.tar(("g/lib.so.1", v), ("g/lib.so", "lib.so.1"), ("g/run", v)), "g.tar.gz", d)
            self.assertEqual(((d / "run").read_bytes(), (d / "lib.so").read_bytes()), (v, v))
        self.assertTrue((d / "lib.so").is_symlink())
        self.assertTrue(os.access(d / "run", os.X_OK))
        self.assertEqual(len(list(d.iterdir())), 3)

    def test_a_link_out_of_the_folder_is_refused(self):
        for to in ("/etc", "../../..", "a/../../.."):
            with self.assertRaisesRegex(RuntimeError, "unsafe"):
                gs_installs.extract_download(self.tar(("g/out", to)), "g.tar.gz", self.root / "game")

    def test_a_failed_update_puts_the_old_version_back(self):
        d = self.root / "Games/port"
        _env.write(d / "run", b"old")
        g = G("folder", str(d), "Port", path=str(d), installed=1, extra="{}", launch={"type": "file", "file": str(d / "run")})
        self.db.insert(g)

        def broken(_data, _asset, folder):
            (folder / "run").write_bytes(b"half")
            raise OSError("No space left")
        info = {"asset_url": "https://x", "asset": "g.zip", "latest": "v2", "repo": "a/b"}
        with mock.patch("gs_installs.check_project_update", return_value=info), mock.patch("gs_installs.http_get", return_value=b""), \
                mock.patch("gs_installs.extract_download", broken), self.assertRaisesRegex(RuntimeError, "is back"):
            gs_installs.install_project_update(self.db, self.db.get(g["id"]))
        self.assertEqual((d / "run").read_bytes(), b"old")


class SelfUpdate(Tmp):
    def test_a_second_check_doesnt_make_it_forget_the_checksum(self):
        u = gs_launch.Updater(mock.Mock(running={}, watcher=None, last_launch=0))
        rel = lambda v: {"tag_name": v, "assets": [{"name": "gameshelf.zip", "browser_download_url": f"https://x/{v}.zip", "digest": "sha256:00"}]}  # noqa: E731
        with mock.patch("gs_launch.edition", return_value="desktop"):
            with mock.patch("gs_launch.github", return_value=rel("v98.0")):
                _tag, url = u.latest("a/b")
            with mock.patch("gs_launch.github", return_value=rel("v99.0")):
                u.latest("a/b")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            u.verify(url, b"anything")

    def test_nothing_is_installed_under_a_running_game(self):
        p = mock.Mock()
        p.poll.side_effect = [None, 0, 0]
        u = gs_launch.Updater(mock.Mock(running={"g": p}, watcher=None, last_launch=0))
        with mock.patch("gs_launch.time.sleep") as nap, mock.patch("gs_launch.http_get", side_effect=OSError("stop here")):
            with self.assertRaisesRegex(OSError, "stop here"):
                u._install("v99", "https://x")
        nap.assert_called_once()

    def test_updates_wait_for_a_stores_game_and_a_recording(self):
        import time
        from types import SimpleNamespace as NS
        game = NS(running={}, watcher=NS(active={"steam:1": time.time()}), last_launch=0)
        starting = NS(running={}, watcher=None, last_launch=time.time() - 30, last_launch_id="steam:1", last_launch_store=True)
        idle = NS(running={}, watcher=NS(active={}), last_launch=0)
        for l, rec in ((game, None), (starting, None), (idle, mock.Mock(busy=lambda: True))):
            with mock.patch("gs_obs.CURRENT", rec), mock.patch("gs_launch.time.sleep", side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    gs_launch.Updater(l).wait_for_games()
        gs_launch.Updater(idle).wait_for_games()
        naps = []                                          # something that only looks like a game doesn't hold them back for ever
        with mock.patch("gs_launch.time.monotonic", lambda: len(naps) * 3600.0), mock.patch("gs_launch.time.sleep", naps.append):
            gs_launch.Updater(game).wait_for_games()
        self.assertEqual(len(naps), 13)

    def test_an_incomplete_copy_never_replaces_the_app(self):
        app, copy = self.root / "app", self.root / "app.previous"
        _env.write(app / "gameshelf.py", "x")
        _env.write(copy / "gs_util.py", "x")
        with self.assertRaises(RuntimeError):
            gs_launch.Updater.restore(copy, app)
        self.assertTrue((app / "gameshelf.py").exists())


class Phone(Tmp):
    def test_signing_out_on_the_phone_ends_its_access(self):
        import hashlib
        import gs_sharing
        from http.server import ThreadingHTTPServer
        key = hashlib.sha256(b"tok").hexdigest()
        gs_util.update_config(phone={"devices": {key: {"name": "p", "last": int(time.time())}}})
        self.addCleanup(gs_util.update_config, phone={})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), gs_sharing.make_phone_handler(self.db, mock.Mock()))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def ask(path, data=None):
            r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}", data=data, headers={"Cookie": "gsdev=tok", "X-Gameshelf": "1"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=10) as a:
                return a.status
        self.assertEqual(ask("/p/wishlist"), 200)
        self.assertEqual(ask("/p/forget", b"{}"), 200)
        with self.assertRaises(urllib.error.HTTPError) as e:
            ask("/p/wishlist")
        self.assertEqual(e.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
