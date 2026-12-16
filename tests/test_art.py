"""Artwork that goes missing (cache cleaners, renamed ROMs) is fetched again."""
import json
import unittest
from unittest import mock

import _env
from gs_db import DB
from gs_metadata import Metadata, heal_missing_art

IMG = _env.HOME / ".cache/gameshelf/img"


class MissingArt(unittest.TestCase):
    def setUp(self):
        self.db = DB(_env.HOME / f"art-{self._testMethodName}.db")
        self.kept = _env.write(IMG / "kept_cover.jpg", b"\xff\xd8" + b"x" * 2000)

    def add(self, gid, **kw):
        g = {"id": gid, "source": "folder", "store": "", "title": gid, "platform": "pc", "installed": 1, "launch": "{}",
             "extra": "{}", "locked": "[]", "meta": "done"}
        g.update(kw)
        self.db.insert(g)
        return gid

    def test_missing_file_is_fetched_again(self):
        gid = self.add("folder:/g/Big Ambitions", cover=str(IMG / "gone_cover.jpg"), hero=str(self.kept))
        self.assertEqual(heal_missing_art(self.db), 1)
        g = self.db.get(gid)
        self.assertIsNone(g["cover"])
        self.assertEqual(g["hero"], str(self.kept))           # art that's still there is kept
        self.assertEqual(g["meta"], "pending")
        self.assertTrue(json.loads(g["extra"])["force_refresh"])

    def test_art_you_picked_is_left_alone(self):
        gid = self.add("folder:/g/Mine", cover="/home/me/Pictures/gone.png", locked=json.dumps(["cover"]))
        self.assertEqual(heal_missing_art(self.db), 0)
        self.assertEqual(self.db.get(gid)["cover"], "/home/me/Pictures/gone.png")

    def test_lost_copy_of_a_picked_cover_falls_back_to_the_normal_one(self):
        from gs_util import ART_DIR
        gid = self.add("folder:/g/Ocarina", cover=str(ART_DIR / "x_user_cover.jpg"), locked=json.dumps(["cover", "title"]))
        self.assertEqual(heal_missing_art(self.db), 1)
        g = self.db.get(gid)
        self.assertIsNone(g["cover"])
        self.assertEqual(json.loads(g["locked"]), ["title"])     # the title you set stays locked

    def test_web_links_and_present_files_are_fine(self):
        self.add("heroic:epic:x", source="heroic", cover="https://cdn1.epicgames.com/x.jpg")
        self.add("folder:/g/Ok", cover=str(self.kept))
        self.assertEqual(heal_missing_art(self.db), 0)

    def test_only_the_games_asked_about(self):
        a = self.add("folder:/g/A", cover=str(IMG / "gone_a.jpg"))
        b = self.add("folder:/g/B", cover=str(IMG / "gone_b.jpg"))
        heal_missing_art(self.db, [a])
        self.assertIsNone(self.db.get(a)["cover"])
        self.assertIsNotNone(self.db.get(b)["cover"])

    def test_damaged_extra_doesnt_stop_it(self):
        gid = self.add("folder:/g/Broken", cover=str(IMG / "gone.jpg"), extra="{not json")
        self.assertEqual(heal_missing_art(self.db), 1)
        self.assertIsNone(self.db.get(gid)["cover"])


class CacheFileNames(unittest.TestCase):
    @mock.patch("gs_metadata.http_get", return_value=b"\xff\xd8" + b"x" * 5000)
    def test_long_similar_paths_get_different_files(self, _):
        m = Metadata.__new__(Metadata)
        base = "rom:ps2:/home/me/Games/PS2 Games/Prince of Persia - The Sands of Time (USA) (En,Fr,De,Es,It)"
        a = m.fetch_image("https://example.com/a.jpg", base + ".iso", "cover")
        b = m.fetch_image("https://example.com/b.jpg", base + " (Rev 1).iso", "cover")
        self.assertNotEqual(a, b)


class SteamGridDBUpgrade(unittest.TestCase):
    """A new SteamGridDB key: better art for the non-Steam games you already have, never over art you picked."""

    def setUp(self):
        self.db = DB(_env.HOME / f"sgdb-{self._testMethodName}.db")

    def add(self, gid, **kw):
        g = {"id": gid, "source": "folder", "store": "", "title": gid.split("/")[-1], "platform": "pc", "installed": 1,
             "launch": "{}", "extra": "{}", "locked": "[]", "meta": "done"}
        g.update(kw)
        self.db.insert(g)
        return gid

    def test_only_weak_or_missing_art_and_never_locked_or_steam(self):
        wiki = self.add("folder:/g/Mouse", cover="/c/wiki.jpg", extra=json.dumps({"art_source": "wikipedia"}))
        boxart = self.add("rom:ps2:/g/Fatal Frame", source="rom", cover="/c/box.png", hero="/c/h.png", logo="/c/l.png",
                          extra=json.dumps({"art_source": "libretro"}))
        mine = self.add("folder:/g/Gun", cover="/c/mine.jpg", locked=json.dumps(["cover"]))
        steam = self.add("steam:409710", source="steam", steam_appid=409710, extra=json.dumps({"art_source": "steam:409710"}))
        m = Metadata(self.db)
        asked = []
        with mock.patch.object(m, "sgdb", side_effect=lambda key, title, min_match=0: asked.append((title, min_match)) or
                               {"cover": "u/c", "hero": "u/h", "logo": "u/l"}), \
                mock.patch.object(m, "fetch_image", side_effect=lambda url, gid, kind: f"/new/{gid}-{kind}"):
            self.assertEqual(m.sgdb_upgrade("KEY"), 2)
        self.assertEqual(self.db.get(wiki)["cover"], f"/new/{wiki}-cover")           # Wikipedia cover upgraded
        self.assertEqual(json.loads(self.db.get(wiki)["extra"])["art_source"], "steamgriddb")
        self.assertEqual(self.db.get(boxart)["cover"], "/c/box.png")                 # real box art kept
        self.assertEqual(self.db.get(mine)["cover"], "/c/mine.jpg")                  # your pick kept
        self.assertEqual(self.db.get(mine)["hero"], f"/new/{mine}-hero")             # but its missing background filled
        self.assertIsNone(self.db.get(steam).get("hero"))                            # Steam games: Steam's art
        self.assertTrue(all(mm == 0.8 for _t, mm in asked))
        self.assertNotIn("409710", [t for t, _ in asked])

    def test_unsure_matches_give_nothing(self):
        m = Metadata(self.db)
        with mock.patch("gs_metadata.http_get", side_effect=[{"data": [{"id": 1, "name": "Mouse Trap Deluxe Party"}]}]):
            self.assertEqual(m.sgdb("KEY", "MOUSE - P.I. for Hire", min_match=0.8), {})


if __name__ == "__main__":
    unittest.main()
