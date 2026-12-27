"""Removing a game from the library while its play time and stats stay."""
import json
import unittest

import _env
from gs_backup import PENDING, apply_pending, make_backup, restore_backup
from gs_db import DB, can_erase, erase_game, removed_info, set_extra, set_removed
from gs_playtime import play_stats, plan_get, plan_save, year_review
from gs_sources import Library, import_roms

H = _env.HOME


def game(gid, title, source="folder", **kw):
    return {"id": gid, "source": source, "store": "", "title": title, "platform": "PC", "installed": 1, "launch": "{}",
            "extra": "{}", "locked": "[]", **kw}


class Removed(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"rm-{self._testMethodName}.db")
        self.db.insert(game("folder:/g/blitz", "Blitz: The League II", installed=0, status="beaten"))
        self.db.insert(game("folder:/g/sly", "Sly Cooper", status="backlog"))
        self.db.insert(game("folder:/g/secret", "A Hidden Game", hidden=1, playtime=500))
        self.db.update("folder:/g/blitz", playtime=840)               # 14 hours, played today

    def extra(self, gid):
        return json.loads(self.db.get(gid)["extra"])

    def test_its_time_and_status_still_count(self):
        before, year = play_stats(self.db), year_review(self.db)
        set_removed(self.db, "folder:/g/blitz", True)
        self.assertEqual(self.db.get("folder:/g/blitz")["hidden"], 1)          # out of every list
        after = play_stats(self.db)
        self.assertEqual(after, before)
        self.assertEqual((after["total_minutes"], after["statuses"]["beaten"], after["top"][0]["title"]), (840, 1, "Blitz: The League II"))
        self.assertEqual(year_review(self.db), year)
        self.assertEqual(year["minutes"], 840)

    def test_a_removed_game_isnt_one_you_still_plan_to_play(self):
        plan_save(["folder:/g/sly"])
        self.addCleanup(plan_save, [])
        self.assertEqual(len(plan_get(self.db)["items"]), 1)
        set_removed(self.db, "folder:/g/sly", True)
        s = play_stats(self.db)
        self.assertEqual((s["never_played"], s["games_owned"], s["statuses"]), (0, 1, {"beaten": 1}))
        self.assertEqual(plan_get(self.db)["items"], [])
        set_removed(self.db, "folder:/g/sly", False)
        self.assertEqual(len(plan_get(self.db)["items"]), 1)

    def test_putting_it_back(self):
        set_removed(self.db, "folder:/g/sly", True)
        self.assertTrue(removed_info(self.db.get("folder:/g/sly")))
        set_removed(self.db, "folder:/g/sly", False)
        g = self.db.get("folder:/g/sly")
        self.assertEqual((g["hidden"], g["status"], "removed" in self.extra(g["id"])), (0, "backlog", False))

    def test_erasing_forgets_everything_and_only_works_on_removed_games(self):
        gid = "folder:/g/blitz"
        self.assertFalse(can_erase(self.db.get(gid)))
        set_removed(self.db, gid, True)
        self.assertTrue(can_erase(self.db.get(gid)))
        set_removed(self.db, "folder:/g/sly", True)
        self.assertFalse(can_erase(self.db.get("folder:/g/sly")))             # still on this PC: a rescan would add it again
        erase_game(self.db, gid)
        self.assertEqual((play_stats(self.db)["total_minutes"], self.db.play_rows()), (0, []))

    def test_backup_keeps_it_on_a_pc_that_never_had_it(self):
        PENDING.unlink(missing_ok=True)
        set_removed(self.db, "folder:/g/blitz", True)
        other = DB(H / "rm-other-pc.db")
        restore_backup(other, make_backup(self.db))
        self.assertTrue(removed_info(other.get("folder:/g/blitz")))
        self.assertEqual(play_stats(other)["total_minutes"], 840)
        self.assertEqual(year_review(other)["minutes"], 840)
        self.assertEqual(sum(r[2] for r in other.play_rows()), 840)
        PENDING.unlink(missing_ok=True)

    def test_an_older_backup_puts_it_back(self):
        old = make_backup(self.db)
        set_removed(self.db, "folder:/g/blitz", True)
        restore_backup(self.db, old)
        g = self.db.get("folder:/g/blitz")
        self.assertEqual((g["hidden"], "removed" in self.extra(g["id"])), (0, False))


    def test_another_copy_of_a_removed_game_stays_its_own(self):
        PENDING.unlink(missing_ok=True)
        self.addCleanup(PENDING.unlink, missing_ok=True)
        self.db.insert(game("folder:/g/Celeste", "Celeste", installed=0, steam_appid="504230", playtime=300))
        self.db.insert(game("steam:504230", "Celeste", source="steam", steam_appid="504230", playtime=500))
        set_removed(self.db, "folder:/g/Celeste", True)
        data = make_backup(self.db)
        for have_steam in (True, False):
            other = DB(H / f"rm-copies-{have_steam}.db")
            steam = game("steam:504230", "Celeste", source="steam", steam_appid="504230")
            if have_steam:
                other.insert(steam)
            restore_backup(other, data)
            apply_pending(other)
            other.insert(steam)            # installed later
            apply_pending(other)
            a, b = other.get("folder:/g/Celeste"), other.get("steam:504230")
            self.assertEqual((a["playtime"], bool(removed_info(a)), b["playtime"], b["hidden"]), (300, True, 500, 0), have_steam)

    def test_an_older_backup_that_still_waits_doesnt_undo_it(self):
        PENDING.unlink(missing_ok=True)
        self.addCleanup(PENDING.unlink, missing_ok=True)
        other = DB(H / "rm-waiting.db")
        restore_backup(other, make_backup(self.db))
        set_removed(self.db, "folder:/g/blitz", True)
        restore_backup(other, make_backup(self.db))
        apply_pending(other)
        self.assertTrue(removed_info(other.get("folder:/g/blitz")))


class Rescans(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"rm-scan-{self._testMethodName}.db")
        self.root = H / self._testMethodName
        self.rom = _env.write(self.root / "Okami (USA).iso")
        _env.write(self.root / "Persona 4.iso")
        self.cfg = [{"path": str(self.root), "type": "roms", "platform": "ps2"}]
        self.scan()
        self.gid = next(g["id"] for g in self.db.all() if g["title"] == "Okami")

    def scan(self):
        Library(self.db).merge({"rom": import_roms(self.cfg)}, self.cfg)

    def okami(self):
        g, = [g for g in self.db.all() if g["title"] == "Okami"]
        return g

    def test_it_stays_removed(self):
        set_removed(self.db, self.gid, True)
        self.scan()
        self.assertTrue(removed_info(self.okami()))
        self.rom.unlink()                                  # deleted afterwards, with nothing played: still remembered
        self.scan()
        self.scan()
        self.assertTrue(removed_info(self.okami()))
        self.assertFalse(self.okami()["installed"])
        _env.write(self.rom)                               # a drive that comes and goes doesn't bring it back
        self.scan()
        self.assertTrue(removed_info(self.okami()))

    def test_installing_a_deleted_game_again_brings_it_back(self):
        self.db.update(self.gid, playtime=60)
        self.rom.unlink()
        self.scan()
        set_removed(self.db, self.gid, True)
        self.scan()
        self.assertTrue(removed_info(self.okami()))
        _env.write(self.rom)
        self.scan()
        g = self.okami()
        self.assertEqual((g["installed"], g["hidden"], g["playtime"]), (1, 0, 60))

    def test_a_deleted_game_installed_again_under_another_name(self):
        self.db.update(self.gid, playtime=60)
        self.rom.unlink()
        self.scan()
        set_removed(self.db, self.gid, True)
        _env.write(self.root / "Okami.iso")
        self.scan()
        g = self.okami()
        self.assertEqual((g["installed"], g["hidden"] or 0, g["playtime"], removed_info(g)), (1, 0, 60, None))

    def test_deleting_a_removed_copy_leaves_the_other_copy_alone(self):
        eu = _env.write(self.root / "Okami (Europe).iso")
        self.db.insert({**self.db.get(self.gid), "id": f"rom:ps2:{eu}", "path": str(eu), "playtime": 100,
                        "launch": json.dumps({"type": "rom", "platform": "ps2", "file": str(eu)})})
        self.db.update(self.gid, playtime=60)
        set_removed(self.db, f"rom:ps2:{eu}", True)
        eu.unlink()
        self.scan()
        self.scan()
        mine, gone = self.db.get(self.gid), self.db.get(f"rom:ps2:{eu}")
        self.assertEqual((mine["playtime"], mine["hidden"] or 0, mine["installed"]), (60, 0, 1))
        self.assertEqual((gone["playtime"], bool(removed_info(gone)), gone["installed"]), (100, True, 0))

    def test_renaming_the_file_of_a_removed_game_doesnt_bring_it_back(self):
        set_removed(self.db, self.gid, True)
        set_extra(self.db, self.gid, notes="hi")
        self.rom.rename(self.root / "Okami.iso")
        self.scan()
        self.assertTrue(removed_info(self.okami()))


if __name__ == "__main__":
    unittest.main()
