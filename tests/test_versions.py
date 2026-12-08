"""Versions: copies of the same game (other stores, ROMs, PC ports) share one card; you can link or split them."""
import json
import unittest

import _env  # noqa: F401  (sets up the fake home before gs_* modules load)
from gs_view import grouped


def game(gid, title, source="steam", **extra):
    return {"id": gid, "title": title, "source": source, "store": source, "platform": "PC", "installed": 1,
            "steam_appid": None, "launch": "{}", "path": "", "extra": json.dumps(extra), "playtime": 0, "last_played": 0}


def groups_of(games):
    return sorted(sorted(g["id"] for g in lst) for lst in grouped(games).values())


class Versions(unittest.TestCase):
    def test_short_names_match_exactly(self):
        gs = [game("a", "ELEX"), game("b", "ELEX", "heroic"), game("c", "ELEX II")]
        self.assertEqual(groups_of(gs), [["a", "b"], ["c"]])

    def test_edition_names_still_match(self):
        gs = [game("a", "Dragon Age: Origins - Ultimate Edition"), game("b", "Dragon Age: Origins (PC Port)", "folder"),
              game("c", "Dragon Age II")]
        self.assertEqual(groups_of(gs), [["a", "b"], ["c"]])

    def test_same_title_on_pc_and_ps2(self):
        gs = [game("a", "Grand Theft Auto III"), game("b", "Grand Theft Auto III", "rom"),
              game("c", "Grand Theft Auto: Vice City")]
        self.assertEqual(groups_of(gs), [["a", "b"], ["c"]])

    def test_you_can_link_two_games(self):
        gs = [game("a", "Spyro the Dragon", "rom", link_group="k1"), game("b", "Spyro Reignited Trilogy", link_group="k1")]
        self.assertEqual(groups_of(gs), [["a", "b"]])

    def test_you_can_split_a_wrong_match(self):
        gs = [game("a", "Divinity: Original Sin - Enhanced Edition"),
              game("b", "Divinity: Original Sin (Classic)", version_split=True)]
        self.assertEqual(groups_of(gs), [["a"], ["b"]])


if __name__ == "__main__":
    unittest.main()
