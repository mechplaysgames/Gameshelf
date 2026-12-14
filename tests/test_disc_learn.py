"""PS2 disc IDs learned from PCSX2's log: only the ID of the game's own disc (the log can be from another game)."""
import json
import unittest

import _env
from gs_db import DB
from gs_sources import G
import gs_emu as E

LOG = """[    0.4021] Opening CDVD...
[    0.4034] isoFile open ok: /games/The Simpsons - Hit & Run.iso
[    0.4473] Disc changed to The Simpsons - Hit & Run.iso.
[    0.4473]   Serial: SLUS-20624
[    0.4473]   CRC: FC99EC8C
"""


class FromLog(unittest.TestCase):
    def test_the_id_of_this_games_disc(self):
        self.assertEqual(E.ps2_id_from_log(LOG, "/games/The Simpsons - Hit & Run.iso"),
                         {"serial": "SLUS-20624", "crc": "FC99EC8C"})

    def test_not_another_games_id(self):
        self.assertIsNone(E.ps2_id_from_log(LOG, "/games/Def Jam Vendetta Recomp/Def Jam - Vendetta (USA).chd"))

    def test_the_newest_boot_of_this_disc_after_others(self):
        log = LOG + ("[ 9.0] Disc changed to Def Jam - Vendetta (USA).chd.\n[ 9.0]   Serial: SLUS-20587\n[ 9.0]   CRC: 1BDA8E0A\n")
        self.assertEqual(E.ps2_id_from_log(log, "/g/Def Jam - Vendetta (USA).chd"), {"serial": "SLUS-20587", "crc": "1BDA8E0A"})
        self.assertEqual(E.ps2_id_from_log(log, "/games/The Simpsons - Hit & Run.iso")["serial"], "SLUS-20624")

    def test_a_log_that_never_names_a_disc_teaches_nothing(self):
        self.assertIsNone(E.ps2_id_from_log("  Serial: SLUS-20624\n  CRC: FC99EC8C\n", "/g/x.chd"))


class Migration(unittest.TestCase):
    def test_a_learned_id_that_belongs_to_another_games_image_is_dropped(self):
        from gs_migrate import drop_misread_disc_ids
        from unittest import mock
        db = DB()
        def add(gid, title, f, disc):
            db.insert(G("rom", gid, title, platform="ps2", launch={"type": "rom", "platform": "ps2", "file": f},
                        extra=json.dumps({"disc": disc})))
        add("simpsons", "The Simpsons Hit & Run", "/g/simpsons.iso", {"serial": "SLUS-20624"})
        add("defjam", "Def Jam Vendetta", "/g/defjam.chd", {"serial": "SLUS-20624"})
        add("zero", "Fatal Frame", "/g/zero.chd", {"serial": "SLUS-20388"})
        reads = {"/g/simpsons.iso": {"serial": "SLUS-20624"}}
        with mock.patch.object(E, "read_disc_id", side_effect=lambda p, f: reads.get(f)):
            self.assertEqual(drop_misread_disc_ids(db), (1, False))    # (the test files don't exist)
        ex = lambda gid: json.loads(db.get(next(g["id"] for g in db.all() if g["id"].endswith(gid)))["extra"])  # noqa: E731
        self.assertNotIn("disc", ex("defjam"))
        self.assertEqual(ex("simpsons")["disc"]["serial"], "SLUS-20624")
        self.assertEqual(ex("zero")["disc"]["serial"], "SLUS-20388")     # learned, but nobody else has it


if __name__ == "__main__":
    unittest.main()
