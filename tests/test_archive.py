"""Zipped ROMs and PS3 games kept as folders: found by the scan, and started the right way."""
import json
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import _env
import gs_archive as A
from gs_db import DB
from gs_identify import identify_rom
from gs_launch import Launcher
from gs_sources import Library, import_roms
from gs_util import update_config


def zipped(p: Path, files: dict) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items():
            z.writestr(n, d)
    return p


def sfo(**kv) -> bytes:
    keys, data, table = b"", b"", b""
    for k, v in sorted(kv.items()):
        v = v.encode() + b"\0"
        table += struct.pack("<HHIII", len(keys), 0x0204, len(v), len(v), len(data))
        keys, data = keys + k.encode() + b"\0", data + v
    at = 20 + len(table)
    return b"\0PSF" + struct.pack("<IIII", 0x101, at, at + len(keys), len(kv)) + table + keys + data


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="gs-zip-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.rmtree(A.UNPACKED, ignore_errors=True)
        A.LISTINGS.unlink(missing_ok=True)

    def scan(self, pid, folder=None):
        return import_roms([{"type": "roms", "platform": pid, "path": str(folder or self.root)}])

    def launcher(self, pid, emulator):
        update_config(emulators={pid: emulator})
        self.addCleanup(update_config, emulators={})
        db = DB(self.root / "t.db")
        return db, Launcher(db)


class Scanning(Base):
    def test_zipped_and_plain_roms_are_found_once_each(self):
        zipped(self.root / "Zelda (USA).zip", {"Zelda (USA).sfc": b"z"})
        zipped(self.root / "Mario (USA).zip", {"Mario (USA).sfc": b"m"})
        _env.write(self.root / "Mario (USA).sfc", b"m")
        got = {g["title"]: json.loads(g["launch"])["file"] for g in self.scan("snes")}
        self.assertEqual(sorted(got), ["Mario", "Zelda"])
        self.assertTrue(got["Mario"].endswith(".sfc"))          # unpacked already: that one is used
        self.assertTrue(got["Zelda"].endswith(".zip"))

    def test_archives_without_a_game_for_this_console_are_left_out(self):
        zipped(self.root / "Texture pack.zip", {"a/b.png": b"x"})
        zipped(self.root / "Manuals.zip", {"readme.txt": b"x", "__MACOSX/._Zelda.sfc": b"x"})
        zipped(self.root / "All of them.zip", {f"Game {i}.sfc": b"x" for i in range(A.MAX_GAMES + 1)})
        _env.write(self.root / "broken.zip", b"not a zip")
        self.assertEqual(self.scan("snes"), [])

    def test_discs_in_separate_zips_are_one_game(self):
        for n in (1, 2):
            zipped(self.root / f"Final Fantasy VII (USA) (Disc {n}).zip", {f"d{n}.cue": f'FILE "d{n}.bin" BINARY', f"d{n}.bin": b"x"})
        g, = self.scan("ps1")
        self.assertEqual(len(json.loads(g["launch"])["discs"]), 2)

    def test_whats_inside_is_remembered(self):
        zipped(self.root / "Zelda.zip", {"Zelda.sfc": b"z"})
        self.scan("snes")
        with mock.patch.object(A, "_list_zip", side_effect=AssertionError("looked again")):
            self.assertEqual(len(self.scan("snes")), 1)

    def test_a_zipped_cartridge_is_identified_by_its_stored_checksum(self):
        p = zipped(self.root / "z.zip", {"whatever.sfc": b"hello"})
        g = {"extra": json.dumps({"pid": "snes"}), "launch": json.dumps({"file": str(p)})}
        with mock.patch("gs_identify.load_dat", return_value=[{"crc": "3610A686", "name": "Hello (USA)"}]):
            self.assertEqual(identify_rom(g)["name"], "Hello (USA)")

    @unittest.skipUnless(A.sevenzip(), "7z isn't installed")
    def test_7z(self):
        rom = _env.write(self.root / "src/Metroid (USA).nds", b"m" * 5000)
        subprocess.run([A.sevenzip(), "a", str(self.root / "Metroid (USA).7z"), str(rom)], check=True, stdout=subprocess.DEVNULL)
        shutil.rmtree(self.root / "src")
        g, = self.scan("nds")
        self.assertEqual(g["title"], "Metroid")
        self.assertEqual(A.prepare(self.root / "Metroid (USA).7z", "nds").read_bytes(), b"m" * 5000)

    def test_without_7z_a_7z_file_is_shown_and_play_says_what_is_missing(self):
        _env.write(self.root / "Metroid.7z", b"7z")
        with mock.patch.object(A, "sevenzip", return_value=None):
            self.assertEqual(len(self.scan("nds")), 1)
            with self.assertRaisesRegex(RuntimeError, "needs 7z"):
                A.prepare(self.root / "Metroid.7z", "nds")


class Unpacking(Base):
    def test_one_file_is_named_like_the_archive_so_its_saves_match(self):
        z = zipped(self.root / "Tetris (World).zip", {"TETRIS.nds": b"t"})
        f = A.prepare(z, "nds")
        self.assertEqual((f.name, f.read_bytes()), ("Tetris (World).nds", b"t"))
        self.assertEqual(A.actual(str(z)), str(f))

    def test_a_disc_keeps_its_names_and_two_discs_get_a_playlist(self):
        one = zipped(self.root / "One.zip", {"x/Crash.cue": 'FILE "Crash.bin" BINARY', "x/Crash.bin": b"c"})
        self.assertEqual(A.prepare(one, "ps1").name, "Crash.cue")
        two = zipped(self.root / "FF.zip", {f"FF (Disc {n}).{e}": b"c" for n in (1, 2) for e in ("cue", "bin")})
        f = A.prepare(two, "ps1")
        self.assertEqual(f.read_text().split("\n")[:2], ["FF (Disc 1).cue", "FF (Disc 2).cue"])

    def test_unpacked_once_and_again_when_the_archive_changes_keeping_saves(self):
        z = zipped(self.root / "Pokemon.zip", {"Pokemon.nds": b"v1"})
        f = A.prepare(z, "nds")
        with mock.patch.object(A, "_extract", side_effect=AssertionError("unpacked again")):
            A.prepare(z, "nds")
        _env.write(f.parent / "Pokemon.sav", b"my save")
        self.assertEqual(A.copies(), [])                       # it has a save in it: not offered for clean-up
        zipped(z, {"Pokemon.nds": b"version two"})
        self.assertEqual(A.prepare(z, "nds").read_bytes(), b"version two")
        self.assertEqual((f.parent / "Pokemon.sav").read_bytes(), b"my save")

    def test_unsafe_and_broken_archives_are_refused_and_leave_nothing(self):
        bad = zipped(self.root / "bad.zip", {"../../evil.nds": b"x"})
        with self.assertRaisesRegex(RuntimeError, "unsafe"):
            A.prepare(bad, "nds")
        with self.assertRaisesRegex(RuntimeError, "damaged"):
            A.prepare(_env.write(self.root / "junk.zip", b"junk"), "nds")
        self.assertEqual(list(A.UNPACKED.iterdir()), [])

    def test_no_room(self):
        z = zipped(self.root / "Big.zip", {"Big.iso": b"\0" * (60 << 20)})
        with mock.patch("gs_archive.shutil.disk_usage", return_value=mock.Mock(free=1 << 20)), \
                self.assertRaisesRegex(RuntimeError, "free on your home drive"):
            A.prepare(z, "ps2")


class Playing(Base):
    def play(self, pid, emulator, z):
        db, la = self.launcher(pid, emulator)
        g, = self.scan(pid)
        db.insert(g)
        la.unpack(db.get(g["id"]))
        return la.build(db.get(g["id"]))[0]

    def test_retroarch_gets_the_zip_itself(self):
        z = zipped(self.root / "Zelda.zip", {"Zelda.sfc": b"z"})
        cmd = self.play("snes", "flatpak run org.libretro.RetroArch -L snes9x {rom}", z)
        self.assertEqual(cmd[-1], str(z))
        self.assertFalse(A.UNPACKED.exists() and list(A.UNPACKED.iterdir()))

    def test_other_emulators_get_the_unpacked_game_and_may_read_its_folder(self):
        z = zipped(self.root / "Jak.zip", {"Jak.iso": b"j"})
        cmd = self.play("ps2", "flatpak run net.pcsx2.PCSX2 -fullscreen -- {rom}", z)
        self.assertEqual(Path(cmd[-1]).read_bytes(), b"j")
        self.assertIn(f"--filesystem={Path(cmd[-1]).parent}", cmd)

    def test_pressing_play_twice_while_it_unpacks_starts_it_once(self):
        zipped(self.root / "Jak.zip", {"Jak.iso": b"j"})
        db, la = self.launcher("ps2", "true {rom}")
        g, = self.scan("ps2")
        db.insert(g)
        go, started = threading.Event(), []

        def slow(gid, g):
            started.append(gid)
            go.wait(5)
            return "launched"
        with mock.patch.object(la, "_launch", side_effect=slow):
            t = threading.Thread(target=la.launch, args=(g["id"],))
            t.start()
            while not started:
                pass
            self.assertEqual(la.launch(g["id"]), "already running")
            go.set()
            t.join(5)
        self.assertEqual(len(started), 1)


class PS3Folders(Base):
    def make(self, name, title="Demon's Souls\u2122", serial="BLUS30443", disc=True):
        d = self.root / name / ("PS3_GAME" if disc else "")
        _env.write(d / "PARAM.SFO", sfo(TITLE=title, TITLE_ID=serial, APP_VER="01.00"))
        _env.write(d / "USRDIR/EBOOT.BIN", b"x")
        return self.root / name

    def test_disc_folders_and_installed_games_are_found(self):
        a = self.make("Demons Souls (USA)")
        _env.write(a / "PS3_GAME/extra.pkg", b"x")              # not a game of its own
        self.make("BLUS30443-[whatever]", serial="BLUS30443")
        self.make("sub/NPUB30001", "Flower", "NPUB30001", disc=False)
        _env.write(self.root / "Other.iso", b"x")
        got = {g["title"]: g for g in self.scan("ps3")}
        self.assertEqual(sorted(got), ["Demon's Souls", "Demons Souls", "Flower", "Other"])
        g = got["Demons Souls"]
        self.assertEqual(json.loads(g["launch"]), {"type": "rom", "platform": "ps3", "file": str(a)})
        self.assertEqual(json.loads(g["extra"])["disc"]["serial"], "BLUS30443")

    def test_a_damaged_info_file_doesnt_stop_the_scan(self):
        d = self.make("Broken Game")
        (d / "PS3_GAME/PARAM.SFO").write_bytes(b"\0PSF")
        self.assertEqual([g["title"] for g in self.scan("ps3")], ["Broken Game"])

    def test_rpcs3_is_given_the_folder(self):
        d = self.make("Demons Souls")
        db, la = self.launcher("ps3", "rpcs3 --no-gui {rom}")
        g, = self.scan("ps3")
        db.insert(g)
        self.assertEqual(la.build(db.get(g["id"]))[0], ["rpcs3", "--no-gui", str(d)])

    def test_it_stays_in_the_library_after_a_rescan_and_goes_with_its_folder(self):
        d = self.make("Demons Souls")
        db = DB(self.root / "t.db")
        cfg = [{"type": "roms", "platform": "ps3", "path": str(self.root)}]
        for _ in range(2):
            Library(db).merge({"rom": import_roms(cfg)}, cfg)
            self.assertEqual([g["installed"] for g in db.all()], [1])
        shutil.rmtree(d)
        Library(db).merge({"rom": import_roms(cfg)}, cfg)
        self.assertEqual(db.all(), [])


if __name__ == "__main__":
    unittest.main()
