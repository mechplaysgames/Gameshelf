"""Save backups for Dolphin, PPSSPP, Ryujinx, RetroArch, mGBA and melonDS games."""
import json
import shutil
import struct
import unittest

import _env
import gs_saveplaces as P
import gs_vault as V
from gs_db import DB
from test_archive import zipped
from test_vault import game

H = _env.HOME
ROMS = H / "roms-for-saves"
DOLPHIN, PPSSPP = H / ".local/share/dolphin-emu", H / ".config/ppsspp/PSP/SAVEDATA"
RYU, RA = H / ".config/Ryujinx/bis/user/save", H / ".config/retroarch"
CFG = {"emulators": {"gc": "dolphin-emu -b -e {rom}", "wii": "dolphin-emu -b -e {rom}", "psp": "PPSSPPSDL {rom}", "switch": "ryujinx {rom}",
                     "snes": "retroarch -L x {rom}", "ps1": "retroarch -L swanstation {rom}", "gba": "mgba-qt -f {rom}", "nds": "melonDS {rom}",
                     "3ds": "azahar {rom}"}}


def extra_data(program: int, kind=1, index=0) -> bytes:
    return struct.pack("<Q", program) + b"U" * 16 + bytes(8) + bytes([kind, 0]) + struct.pack("<H", index) + bytes(100)


class Base(unittest.TestCase):
    def setUp(self):
        for d in (V.VAULT_DIR, ROMS, DOLPHIN, H / ".config/dolphin-emu", H / ".config/ppsspp", H / ".config/Ryujinx", RA, H / ".config/mgba"):
            shutil.rmtree(d, ignore_errors=True)


class Finding(Base):
    def test_gamecube_saves_by_game_code_and_shared_cards_only_when_used(self):
        mine = _env.write(DOLPHIN / "GC/USA/Card A/01-GALE-SuperSmashBros.gci", b"me")
        _env.write(DOLPHIN / "GC/USA/Card A/01-GZLE-gczelda.gci", b"zelda")
        _env.write(DOLPHIN / "GC/MemoryCardA.USA.raw", b"card")
        for name, data in (("m.iso", b"GALE01"), ("m.rvz", b"RVZ\x01".ljust(0x58, b"\0") + b"GALE01"), ("m.ciso", b"CISO".ljust(0x8000, b"\0") + b"GALE01")):
            sc = V.scope(game("rom:gc:m", "Melee", "gc", str(_env.write(ROMS / name, data))), CFG)
            self.assertEqual(sc["own"], ["gc/USA/Card A/01-GALE-SuperSmashBros.gci"], name)
            self.assertEqual(sc["backup"], sc["own"])
            self.assertEqual(sc["paths"][sc["own"][0]], mine)
        _env.write(H / ".config/dolphin-emu/Dolphin.ini", "[Core]\nSlotA = 1\n")
        self.assertIn("gc/MemoryCardA.USA.raw", V.scope(game("rom:gc:m", "Melee", "gc", str(ROMS / "m.iso")), CFG)["backup"])
        self.assertTrue(V.shared("gc", "gc/MemoryCardA.USA.raw"))

    def test_wii(self):
        _env.write(DOLPHIN / "Wii/title/00010000/52534245/data/save.bin", b"brawl")
        _env.write(DOLPHIN / "Wii/title/00010000/524d4345/data/save.bin", b"kart")
        sc = V.scope(game("rom:wii:b", "Brawl", "wii", str(_env.write(ROMS / "b.wbfs", b"WBFS".ljust(0x200, b"\0") + b"RSBE01"))), CFG)
        self.assertEqual(sc["own"], ["wii/52534245"])
        self.assertEqual(V.describe(sc["own"][0]), "Wii save RSBE")

    def test_psp_unknown_disc_keeps_everything_until_it_has_been_played(self):
        _env.write(PPSSPP / "ULUS10041S0/DATA.BIN", b"a")
        _env.write(PPSSPP / "ULUS10336DATA/DATA.BIN", b"b")
        g = game("rom:psp:x", "Some Game", "psp", str(_env.write(ROMS / "x.cso", b"CISO")))
        sc = V.scope(g, CFG)
        self.assertEqual((sc["own"], len(sc["backup"])), ([], 2))
        g["extra"] = json.dumps({"vault_items": ["psp/ULUS10336DATA"]})
        self.assertEqual(V.scope(g, CFG)["backup"], ["psp/ULUS10336DATA"])

    def test_retroarch_saves_are_named_after_the_game_also_when_zipped_or_sorted_by_core(self):
        _env.write(RA / "saves/Snes9x/Zelda (USA).srm", b"z")
        _env.write(RA / "saves/Snes9x/Zelda (USA) 2.srm", b"other")
        _env.write(RA / "saves/Snes9x/Zelda (USA).png", b"not a save")
        g = game("rom:snes:z", "Zelda", "snes", str(ROMS / "Zelda (USA).zip"))
        self.assertEqual(V.scope(g, CFG)["backup"], ["retroarch/Snes9x/Zelda (USA).srm"])
        _env.write(RA / "saves/Crash.srm", b"c")                 # a PS1 game played in RetroArch
        self.assertEqual(V.scope(game("rom:ps1:c", "Crash", "ps1", str(ROMS / "Crash.cue")), CFG)["own"], ["retroarch/Crash.srm"])

    def test_retroarch_own_save_folder_and_next_to_the_game(self):
        _env.write(RA / "retroarch.cfg", f'savefile_directory = "{ROMS}/saves"\n')
        _env.write(ROMS / "saves/Zelda.srm", b"z")
        g = game("rom:snes:z", "Zelda", "snes", str(ROMS / "Zelda.sfc"))
        self.assertEqual(V.scope(g, CFG)["own"], ["retroarch/Zelda.srm"])
        _env.write(RA / "retroarch.cfg", 'savefiles_in_content_dir = "true"\n')
        _env.write(ROMS / "Zelda.srm", b"z")
        self.assertEqual(V.scope(g, CFG)["paths"], {"retroarch/Zelda.srm": ROMS / "Zelda.srm"})

    def test_saves_next_to_the_game(self):
        _env.write(ROMS / "Metroid.sav", b"m")
        _env.write(ROMS / "Metroid.gba", b"rom")
        self.assertEqual(V.scope(game("rom:gba:m", "Metroid", "gba", str(ROMS / "Metroid.gba")), CFG)["backup"], ["beside/Metroid.sav"])

    def test_saves_in_an_unpacked_copy(self):
        import gs_archive
        z = zipped(ROMS / "Pokemon.zip", {"Pokemon.nds": b"p"})
        f = gs_archive.prepare(z, "nds")
        _env.write(f.parent / "Pokemon.sav", b"s")
        self.assertEqual(V.scope(game("rom:nds:p", "Pokemon", "nds", str(z)), CFG)["own"], ["beside-unpacked/Pokemon.sav"])

    def test_an_emulator_gameshelf_doesnt_know(self):
        r = V.backup(game("rom:3ds:x", "X", "3ds", str(ROMS / "x.3ds")), cfg=CFG)
        self.assertFalse(r["made"])
        self.assertIn("doesn't know where", r["why"])
        self.assertIsNone(P.system_of("3ds", CFG))


class Restoring(Base):
    def test_a_gamecube_save_comes_back_and_the_other_game_keeps_its_own(self):
        mine = _env.write(DOLPHIN / "GC/USA/Card A/01-GALE-Smash.gci", b"v1")
        other = _env.write(DOLPHIN / "GC/USA/Card A/01-GZLE-zelda.gci", b"z1")
        g = game("rom:gc:m", "Melee", "gc", str(_env.write(ROMS / "m.iso", b"GALE01")))
        snap = V.backup(g, cfg=CFG)["id"]
        mine.write_bytes(b"v2 longer")
        other.write_bytes(b"z2 longer")
        V.restore(g, snap, cfg=CFG)
        self.assertEqual((mine.read_bytes(), other.read_bytes()), (b"v1", b"z2 longer"))

    def test_a_switch_save_goes_to_this_pcs_folder_for_that_game(self):
        zelda, mario = 0x01007EF00011E000, 0x0100000000010000
        _env.write(RYU / "0000000000000001/0/save", b"zelda from the old PC")
        _env.write(RYU / "0000000000000001/ExtraData0", extra_data(zelda))
        g = game("rom:switch:z", "Zelda", "switch", f"/x/Zelda [{zelda:016X}].nsp")
        self.assertEqual(V.scope(g, CFG)["own"], ["switch/0000000000000001"])
        snap = V.backup(g, cfg=CFG)["id"]
        shutil.rmtree(RYU)                                             # the new PC: number 1 is Mario here
        _env.write(RYU / "0000000000000001/0/save", b"mario")
        _env.write(RYU / "0000000000000001/ExtraData0", extra_data(mario))
        with self.assertRaisesRegex(RuntimeError, "Start the game, save once"):
            V.restore(g, snap, cfg=CFG)
        _env.write(RYU / "0000000000000002/0/save", b"new")
        mine = extra_data(zelda).replace(b"U" * 16, b"N" * 16)
        _env.write(RYU / "0000000000000002/ExtraData0", mine)
        V.restore(g, snap, cfg=CFG)
        self.assertEqual((RYU / "0000000000000001/0/save").read_bytes(), b"mario")
        self.assertEqual((RYU / "0000000000000002/0/save").read_bytes(), b"zelda from the old PC")
        self.assertEqual((RYU / "0000000000000002/ExtraData0").read_bytes(), mine)

    def test_backups_from_another_pc_find_their_game(self):
        _env.write(RA / "saves/Zelda (USA).srm", b"z")
        old = game("rom:snes:/home/old/SNES/Zelda (USA).sfc", "Zelda", "snes", "/home/old/SNES/Zelda (USA).sfc")
        V.backup(old, cfg=CFG)
        db = DB(ROMS / "adopt.db") if ROMS.mkdir(parents=True, exist_ok=True) is None else None
        new = {**game("rom:snes:/roms/Zelda (USA).sfc", "Zelda", "snes", "/roms/Zelda (USA).sfc"), "store": "Emulated", "installed": 1}
        europe = {**game("rom:snes:/roms/Zelda (Europe).sfc", "Zelda", "snes", "/roms/Zelda (Europe).sfc"), "store": "Emulated", "installed": 1}
        db.insert(new)
        db.insert(europe)
        self.assertEqual(V.adopt(db), 1)
        self.assertEqual(len(V.snapshots(new)), 1)
        self.assertEqual(V.snapshots(europe), [])                    # the other region has its own saves
        self.assertEqual(V.adopt(db), 0)
        _env.write(RA / "saves/Zelda (USA).srm", b"newer save")
        V.restore(new, V.snapshots(new)[0]["id"], cfg=CFG)
        self.assertEqual((RA / "saves/Zelda (USA).srm").read_bytes(), b"z")


if __name__ == "__main__":
    unittest.main()
