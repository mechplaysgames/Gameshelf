"""Save vault: PS1/PS2/PS3 save backups before each launch, and putting one game's saves back without touching others."""
import json
import shutil
import time
import unittest
import zipfile

import _env
import gs_vault as V

H = _env.HOME
CFG = {"emulators": {"ps1": f"{H}/Applications/DuckStation.AppImage {{rom}}",
                     "ps2": "flatpak run net.pcsx2.PCSX2 {rom}",
                     "ps3": f"{H}/Applications/rpcs3.AppImage --no-gui {{rom}}"}}
DUCK = H / ".local/share/duckstation"
CARDS1 = H / "Games/EmuDeck/Emulation/saves/duckstation/saves"
PCSX2 = H / ".var/app/net.pcsx2.PCSX2/config/PCSX2"
RPCS3 = H / ".config/rpcs3"


def game(gid, title, platform, file="", serial=None, extra=None):
    ex = dict(extra or {})
    if serial:
        ex["disc"] = {"serial": serial}
    return {"id": gid, "title": title, "source": "rom", "platform": platform,
            "launch": json.dumps({"type": "rom", "platform": platform, "file": file}), "extra": json.dumps(ex)}


class Base(unittest.TestCase):
    def setUp(self):
        for d in (V.VAULT_DIR, DUCK, CARDS1, PCSX2, RPCS3):
            shutil.rmtree(d, ignore_errors=True)
        # DuckStation keeps cards in a folder given relative to its settings folder (like EmuDeck sets it up)
        _env.write(DUCK / "settings.ini", "[MemoryCards]\nCard1Type = PerGameTitle\n"
                   "Directory = ../../../../../../" + str(CARDS1).lstrip("/") + "\n")
        _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", b"spyro-v1")
        _env.write(CARDS1 / "Spyro 2 - Ripto's Rage! (USA)_1.mcd", b"spyro2-v1")
        _env.write(CARDS1 / "shared_card_1.mcd", b"shared-v1")
        # PCSX2: a folder card (one sub-folder per save) and a file card switched on, one card switched off
        _env.write(PCSX2 / "inis/PCSX2.ini", "[Folders]\nMemoryCards = memcards\n[MemoryCards]\nSlot1_Enable = true\n"
                   "Slot1_Filename = PS2 Saves Folder.ps2\nSlot2_Enable = true\nSlot2_Filename = Mcd002.ps2\n"
                   "Multitap1_Slot2_Enable = false\nMultitap1_Slot2_Filename = Mcd-Off.ps2\n")
        fc = PCSX2 / "memcards/PS2 Saves Folder.ps2"
        _env.write(fc / "_pcsx2_superblock", b"sb")
        _env.write(fc / "BASLUS-20624Save1/data", b"zero-v1")
        _env.write(fc / "BASCUS-97199RATCHET/data", b"ratchet-v1")
        _env.write(PCSX2 / "memcards/Mcd002.ps2", b"card2-v1")
        _env.write(PCSX2 / "memcards/Mcd-Off.ps2", b"off")
        # RPCS3 savedata
        sd = RPCS3 / "dev_hdd0/home/00000001/savedata"
        _env.write(sd / "BLUS30443DEMONSS005/SAVE.DAT", b"demons-v1")
        _env.write(sd / "BLUS30358-SAW/SAVE.DAT", b"saw-v1")
        self.spyro = game("rom:ps1:spyro", "Spyro the Dragon", "ps1", "/x/PS1 Games/Spyro the Dragon")
        self.zero = game("rom:ps2:zero", "Fatal Frame", "ps2", "/x/Fatal Frame.iso", serial="SLUS-20624")
        self.demons = game("rom:ps3:ds", "Demon's Souls", "ps3", "/x/Demons Souls", serial="BLUS30443")


class Finding(Base):
    def test_duckstation_card_folder_comes_from_its_settings(self):
        self.assertEqual(V.roots("ps1", CFG)["ps1-cards"], CARDS1)

    def test_a_ps1_game_owns_its_title_card_not_others_or_the_shared_one(self):
        sc = V.scope(self.spyro, CFG)
        self.assertEqual(sc["own"], ["ps1-cards/Spyro the Dragon (USA)_1.mcd"])
        self.assertEqual(len(sc["backup"]), 3)               # all small cards are kept, for the whole picture

    def test_ps2_saves_are_found_by_disc_id_in_folder_cards_only_on_enabled_cards(self):
        sc = V.scope(self.zero, CFG)
        self.assertEqual(sc["own"], ["ps2-cards/PS2 Saves Folder.ps2/BASLUS-20624Save1"])
        self.assertNotIn("ps2-cards/Mcd-Off.ps2", sc["backup"])
        self.assertIn("ps2-cards/Mcd002.ps2", sc["backup"])

    def test_ps3_backs_up_only_the_games_own_folders(self):
        sc = V.scope(self.demons, CFG)
        self.assertEqual(sc["backup"], ["ps3-00000001/BLUS30443DEMONSS005"])

    def test_a_ps3_game_with_no_known_disc_id_is_skipped(self):
        g = game("rom:ps3:x", "Mystery", "ps3", "/x/none")
        r = V.backup(g, cfg=CFG)
        self.assertFalse(r["made"])
        self.assertIn("disc ID", r["why"])


class BackingUp(Base):
    def test_backup_and_no_duplicate_when_nothing_changed(self):
        self.assertTrue(V.backup(self.spyro, cfg=CFG)["made"])
        r = V.backup(self.spyro, cfg=CFG)
        self.assertFalse(r["made"])
        self.assertIn("unchanged", r["why"])
        _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", b"spyro-v2")
        self.assertTrue(V.backup(self.spyro, cfg=CFG)["made"])
        self.assertEqual(len(V.snapshots(self.spyro)), 2)

    def test_only_the_newest_ten_are_kept(self):
        for i in range(13):
            _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", f"v{i}".encode())
            V.backup(self.spyro, cfg=CFG)
        snaps = V.snapshots(self.spyro)
        self.assertEqual(len(snaps), V.KEEP)
        with zipfile.ZipFile(V.game_dir(self.spyro) / snaps[0]["id"]) as z:
            self.assertEqual(z.read("saves/ps1-cards/Spyro the Dragon (USA)_1.mcd"), b"v12")

    def test_learns_what_a_play_changed_but_not_pcsx2s_own_bookkeeping(self):
        sc = V.scope(self.zero, CFG)
        before = V.signature(sc["paths"])
        time.sleep(0.02)
        fc = PCSX2 / "memcards/PS2 Saves Folder.ps2"
        _env.write(fc / "_pcsx2_superblock", b"sb2")
        _env.write(fc / "BASLUS-20624Save2/data", b"new save")
        _env.write(PCSX2 / "memcards/Mcd002.ps2", b"card2-v2")
        after = V.signature(V.scope(self.zero, CFG)["paths"])
        self.assertEqual(V.learn(self.zero, before, after),
                         ["ps2-cards/Mcd002.ps2", "ps2-cards/PS2 Saves Folder.ps2/BASLUS-20624Save2"])


class Restoring(Base):
    def test_puts_back_only_this_games_card_and_can_be_undone(self):
        first = V.backup(self.spyro, cfg=CFG)["id"]
        _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", b"spyro-broken")
        _env.write(CARDS1 / "Spyro 2 - Ripto's Rage! (USA)_1.mcd", b"spyro2-v2")     # another game moved on meanwhile
        r = V.restore(self.spyro, first, cfg=CFG)
        self.assertEqual((CARDS1 / "Spyro the Dragon (USA)_1.mcd").read_bytes(), b"spyro-v1")
        self.assertEqual((CARDS1 / "Spyro 2 - Ripto's Rage! (USA)_1.mcd").read_bytes(), b"spyro2-v2")   # untouched
        self.assertEqual(r["restored"], ["ps1-cards/Spyro the Dragon (USA)_1.mcd"])
        V.restore(self.spyro, r["undo"], cfg=CFG)          # undo: the broken one comes back
        self.assertEqual((CARDS1 / "Spyro the Dragon (USA)_1.mcd").read_bytes(), b"spyro-broken")
        self.assertFalse(list(CARDS1.glob(".gameshelf-*")))

    def test_ps2_folder_card_save_goes_back_without_touching_other_games(self):
        first = V.backup(self.zero, cfg=CFG)["id"]
        fc = PCSX2 / "memcards/PS2 Saves Folder.ps2"
        _env.write(fc / "BASLUS-20624Save1/data", b"zero-broken")
        _env.write(fc / "BASLUS-20624Save1/extra", b"junk")
        _env.write(fc / "BASCUS-97199RATCHET/data", b"ratchet-v2")
        pl = V.plan(self.zero, first, cfg=CFG)
        self.assertEqual(pl["shared"], [])
        V.restore(self.zero, first, cfg=CFG)
        self.assertEqual((fc / "BASLUS-20624Save1/data").read_bytes(), b"zero-v1")
        self.assertFalse((fc / "BASLUS-20624Save1/extra").exists())        # the folder is as it was
        self.assertEqual((fc / "BASCUS-97199RATCHET/data").read_bytes(), b"ratchet-v2")

    def test_a_learned_file_card_is_flagged_as_shared(self):
        g = game("rom:ps2:zero", "Fatal Frame", "ps2", "/x/Fatal Frame.iso", serial="SLUS-20624",
                 extra={"vault_items": ["ps2-cards/Mcd002.ps2"]})
        first = V.backup(g, cfg=CFG)["id"]
        self.assertEqual(V.plan(g, first, cfg=CFG)["shared"], ["ps2-cards/Mcd002.ps2"])

    def test_a_save_made_since_is_taken_away_only_if_its_named_after_the_game(self):
        first = V.backup(self.zero, cfg=CFG)["id"]
        fc = PCSX2 / "memcards/PS2 Saves Folder.ps2"
        _env.write(fc / "BASLUS-20624Save2/data", b"later save")
        pl = V.plan(self.zero, first, cfg=CFG)
        self.assertEqual(pl["remove"], ["ps2-cards/PS2 Saves Folder.ps2/BASLUS-20624Save2"])
        g = game("rom:ps1:spyro", "Spyro the Dragon", "ps1", "/x/Spyro the Dragon",
                 extra={"vault_items": ["ps1-cards/shared_card_2.mcd"]})
        s1 = V.backup(g, cfg=CFG)["id"]
        _env.write(CARDS1 / "shared_card_2.mcd", b"new shared card")
        self.assertEqual(V.plan(g, s1, cfg=CFG)["remove"], [])          # never a shared card

    def test_restoring_the_oldest_backup_when_the_vault_is_full(self):
        for i in range(V.KEEP):
            _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", f"v{i}".encode())
            V.backup(self.spyro, cfg=CFG)
        oldest = V.snapshots(self.spyro)[-1]["id"]
        _env.write(CARDS1 / "Spyro the Dragon (USA)_1.mcd", b"now")
        V.restore(self.spyro, oldest, cfg=CFG)
        self.assertEqual((CARDS1 / "Spyro the Dragon (USA)_1.mcd").read_bytes(), b"v0")
        self.assertEqual(len(V.snapshots(self.spyro)), V.KEEP)

    def test_refuses_a_backup_with_unsafe_names(self):
        first = V.backup(self.spyro, cfg=CFG)["id"]
        z = V.game_dir(self.spyro) / first
        with zipfile.ZipFile(z, "a") as zf:
            zf.writestr("saves/ps1-cards/../../../escape.mcd", b"x")
        with self.assertRaises(RuntimeError):
            V.restore(self.spyro, first, cfg=CFG)
        self.assertFalse((CARDS1.parent.parent / "escape.mcd").exists())

    def test_a_backup_that_isnt_there(self):
        with self.assertRaises(RuntimeError):
            V.restore(self.spyro, "nope.zip", cfg=CFG)


if __name__ == "__main__":
    unittest.main()
