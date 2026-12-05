"""Upgrade steps: what happens to your library when Gameshelf updates from an older version."""
import json
import unittest

import _env
from gs_db import DB
import gs_migrate
from gs_migrate import STEPS, migrate

IMG = str(_env.HOME / ".local/share/gameshelf/img/x.jpg")     # art Gameshelf downloaded itself


def game(gid, source="folder", **kw):
    g = {"id": gid, "source": source, "store": "", "title": gid, "platform": "pc", "installed": 1, "launch": "{}",
         "extra": "{}", "locked": "[]"}
    g.update(kw)
    return g


class Migrations(unittest.TestCase):
    def setUp(self):
        self.path = _env.HOME / f"migrate-{self._testMethodName}.db"
        self.db = DB(self.path)

    def tearDown(self):
        self.db.c.close()
        for f in self.path.parent.glob(self.path.name + "*"):
            f.unlink()

    def add(self, **g):
        self.db.insert(g)
        return g["id"]

    def test_steps_are_oldest_first(self):
        versions = [v for v, _ in STEPS]
        self.assertEqual(versions, sorted(versions))

    def test_nothing_runs_on_the_same_version(self):
        self.assertEqual(migrate(self.db, "1.12.1", "1.12.1"), [])

    def test_only_newer_steps_run(self):
        ran = migrate(self.db, "1.8.1", "1.12.1")
        self.assertEqual(ran, ["reset_shared_folder_playtime", "rename_recomps", "move_art_out_of_cache",
                              "reidentify_coverless_folders"])

    def test_repeated_step_runs_once(self):
        ran = migrate(self.db, "1.0.0", "1.12.1")
        self.assertEqual(ran.count("rename_recomps"), 1)
        self.assertEqual(len(ran), len({s for _, s in STEPS}))

    def test_one_broken_step_doesnt_stop_the_rest(self):
        def boom(db):
            raise RuntimeError("broken")
        old = gs_migrate.STEPS
        gs_migrate.STEPS = [((1, 1, 0), boom)] + old
        try:
            ran = migrate(self.db, "1.0.0", "1.12.1")
        finally:
            gs_migrate.STEPS = old
        self.assertNotIn("boom", ran)
        self.assertIn("rename_recomps", ran)

    def test_damaged_game_data_doesnt_crash(self):
        self.add(**game("folder:/g/Broken Recomp", extra="{not json", locked="also not json", cover=IMG))
        self.add(**game("rom:/r/x.iso", source="rom", extra="[1,2]", locked="null"))
        ran = migrate(self.db, "1.0.0", "1.12.1")
        self.assertEqual(len(ran), len({s for _, s in STEPS}))

    def test_things_you_set_are_kept(self):
        gid = self.add(**game("folder:/g/Sonic Unleashed Recomp", title="My Sonic", cover="/home/me/cover.png",
                              steam_appid="12345", description="mine", locked=json.dumps(["title", "cover", "steam_appid", "description"])))
        migrate(self.db, "1.0.0", "1.12.1")
        g = self.db.get(gid)
        self.assertEqual((g["title"], g["cover"], g["steam_appid"], g["description"]),
                         ("My Sonic", "/home/me/cover.png", "12345", "mine"))

    def test_automatic_art_is_refetched(self):
        gid = self.add(**game("folder:/g/Hollow Knight", cover=IMG, hero=IMG, steam_appid="367520", meta="done"))
        migrate(self.db, "1.2.0", "1.12.1")
        g = self.db.get(gid)
        self.assertIsNone(g["cover"])
        self.assertEqual(g["meta"], "pending")

    def test_steam_games_keep_their_appid(self):
        gid = self.add(**game("steam:504230", source="steam", steam_appid="504230", cover=IMG))
        migrate(self.db, "1.0.0", "1.12.1")
        self.assertEqual(self.db.get(gid)["steam_appid"], "504230")

    def test_recomps_get_renamed_but_normal_games_dont(self):
        port = self.add(**game("folder:/g/Sonic Unleashed Recomp", title="Sonic Unleashed Recomp",
                               extra=json.dumps({"folder_id_done": True}), meta="done"))
        normal = self.add(**game("folder:/g/Hollow Knight", title="Hollow Knight", extra=json.dumps({"folder_id_done": True}), meta="done",
                                 cover="/x/hk.jpg"))
        migrate(self.db, "1.9.0", "1.12.1")
        self.assertFalse(json.loads(self.db.get(port)["extra"])["folder_id_done"])
        self.assertEqual(self.db.get(port)["meta"], "pending")
        self.assertTrue(json.loads(self.db.get(normal)["extra"])["folder_id_done"])

    def test_stale_banner_cover_is_dropped(self):
        gid = self.add(**game("folder:/g/Game", cover="/x/123_header.jpg", extra=json.dumps({"header": "/x/123_header.jpg"})))
        migrate(self.db, "1.5.0", "1.12.1")
        g = self.db.get(gid)
        self.assertIsNone(g["cover"])
        self.assertNotIn("header", json.loads(g["extra"]))

    def test_art_that_wasnt_found_is_tried_again(self):
        gid = self.add(**game("steam:1", source="steam", meta="notfound"))
        migrate(self.db, "1.12.0", "1.12.1")
        self.assertEqual(self.db.get(gid)["meta"], "pending")

    def test_art_moves_out_of_the_cache_folder(self):
        from gs_util import ART_DIR, CACHE_DIR
        old = _env.write(CACHE_DIR / "img" / "x_cover.jpg", b"\xff\xd8art")
        hdr = _env.write(CACHE_DIR / "img" / "x_header.jpg", b"\xff\xd8hdr")
        gid = self.add(**game("folder:/g/X", cover=str(old), extra=json.dumps({"header": str(hdr)})))
        keep = self.add(**game("steam:1", source="steam", cover="/home/me/.local/share/Steam/appcache/librarycache/1/a.jpg"))
        migrate(self.db, "1.12.5", "1.12.6")
        g = self.db.get(gid)
        self.assertEqual(g["cover"], str(ART_DIR / "x_cover.jpg"))
        self.assertEqual(json.loads(g["extra"])["header"], str(ART_DIR / "x_header.jpg"))
        self.assertEqual((ART_DIR / "x_cover.jpg").read_bytes(), b"\xff\xd8art")
        self.assertFalse((CACHE_DIR / "img").exists())
        self.assertTrue(self.db.get(keep)["cover"].startswith("/home/me/.local/share/Steam"))   # Steam's own art stays

    def test_folder_games_without_a_cover_are_looked_at_again(self):
        gid = self.add(**game("folder:/g/Pokemon Gen 1 PC Port", extra=json.dumps({"folder_id_done": True}), meta="notfound"))
        has = self.add(**game("folder:/g/Ok", extra=json.dumps({"folder_id_done": True}), cover="/x/ok.jpg", meta="done"))
        migrate(self.db, "1.13.0", "1.13.1")
        self.assertFalse(json.loads(self.db.get(gid)["extra"])["folder_id_done"])
        self.assertEqual(self.db.get(gid)["meta"], "pending")
        self.assertTrue(json.loads(self.db.get(has)["extra"])["folder_id_done"])


if __name__ == "__main__":
    unittest.main()
