"""Finding covers: reordered names, Steam's search quirks and new image addresses, Wikipedia box art."""
import unittest
from unittest import mock

import _env  # noqa: F401
from gs_metadata import Metadata, same_words, search_variants
from gs_util import norm


class Names(unittest.TestCase):
    def test_reordered_title(self):
        self.assertTrue(same_words(norm("Legacy of Kain - Blood Omen 2"), norm("Blood Omen 2 - The Legacy of Kain Series")))

    def test_not_a_different_game(self):
        self.assertFalse(same_words(norm("Legacy of Kain - Soul Reaver 2"), norm("Blood Omen 2 - The Legacy of Kain Series")))
        self.assertFalse(same_words(norm("Jak 3"), norm("Jak 3 - Combat Racing")))          # too short to trust
        self.assertFalse(same_words(norm("Crash Team Racing"), norm("Crash Team Racing Nitro-Fueled")))

    def test_search_variants(self):
        v = search_variants("BloodRayne - Terminal Cut")
        self.assertIn("BloodRayne: Terminal Cut", v)
        self.assertIn("Deus Ex - Human Revolution", search_variants("Deus Ex - Human Revolution - Director's Cut"))
        self.assertEqual(search_variants("Celeste"), ["Celeste"])

    def test_libretro_finds_the_reordered_name(self):
        m = Metadata.__new__(Metadata)
        names = ["Blood Omen 2 - The Legacy of Kain Series (USA)", "Legacy of Kain - Soul Reaver 2 (USA) (v2.00)",
                 "Legacy of Kain - Defiance (USA)"]
        with mock.patch.object(Metadata, "libretro_names", return_value=names):
            self.assertEqual(m.libretro_find("Sony - PlayStation 2", ["Legacy of Kain - Blood Omen 2"]), names[0])


class Steam(unittest.TestCase):
    def test_search_retries_with_a_colon(self):
        m = Metadata.__new__(Metadata)
        results = {"BloodRayne - Terminal Cut": [], "BloodRayne: Terminal Cut": [{"id": 1373510, "name": "BloodRayne: Terminal Cut"}]}
        with mock.patch.object(Metadata, "steam_search", side_effect=lambda q: results.get(q, [])):
            self.assertEqual(m.steam_match("BloodRayne - Terminal Cut"), "1373510")

    def test_new_image_addresses(self):
        m = Metadata.__new__(Metadata)
        resp = {"response": {"store_items": [{"assets": {"asset_url_format": "steam/apps/1373510/abc123/${FILENAME}?t=17",
                                                         "library_capsule": "library_600x900.jpg", "library_hero": "library_hero.jpg",
                                                         "header": "header.jpg"}}]}}
        with mock.patch("gs_metadata.http_get", return_value=resp):
            a = m.steam_assets("1373510")
        self.assertEqual(a["cover"], "https://shared.cloudflare.steamstatic.com/store_item_assets/steam/apps/1373510/abc123/library_600x900.jpg?t=17")
        self.assertIn("library_hero.jpg", a["hero"])

    def test_unexpected_answer_is_harmless(self):
        m = Metadata.__new__(Metadata)
        for resp in ({}, {"response": {}}, {"response": {"store_items": [{}]}}):
            with mock.patch("gs_metadata.http_get", return_value=resp):
                self.assertEqual(m.steam_assets("1"), {})


class Wikipedia(unittest.TestCase):
    def test_box_art_from_the_article(self):
        m = Metadata.__new__(Metadata)

        def fake(url, **kw):
            if "list=search" in url:
                return {"query": {"search": [{"title": "God of War Collection"}]}}
            if "page/summary" in url:
                return {"extract": "God of War Collection is a remastered compilation of video games...", "description": "2009 video game"}
            if "prop=pageimages" in url:
                self.assertIn("pilicense=any", url)          # box art is fair-use
                return {"query": {"pages": [{"original": {"source": "https://upload.wikimedia.org/wikipedia/en/x/GoWCollection.jpg"}}]}}
            return {}
        with mock.patch("gs_metadata.http_get", side_effect=fake), mock.patch("gs_metadata.time.sleep"):
            w = m.wikipedia(["God of War Collection"], "PlayStation 3")
        self.assertTrue(w["cover"].endswith("GoWCollection.jpg"))
        # collections describe themselves as "video games" (plural) - regression: was skipped
        real = fake

        def plural(url, **kw):
            if "page/summary" in url:
                return {"extract": "A compilation of two video games.", "description": "Compilation of video games"}
            return real(url, **kw)
        with mock.patch("gs_metadata.http_get", side_effect=plural), mock.patch("gs_metadata.time.sleep"):
            w = m.wikipedia(["God of War Collection"], "PlayStation 3")
        self.assertTrue(w["cover"].endswith("GoWCollection.jpg"))


class Recomps(unittest.TestCase):
    def test_pokemon_gen_1_port(self):
        from gs_identify import KNOWN_PORTS
        key = "pokemongen1pcport"
        hit = next(v for k, v in KNOWN_PORTS.items() if k in key)
        self.assertEqual(hit, ("Pokemon - Red Version", "Nintendo - Game Boy"))


class NewCoverShowsInGrid(unittest.TestCase):
    """A new cover is saved under the same file name; its address must still change, or the grid keeps the old one."""

    def test_address_changes_when_the_picture_does(self):
        import os
        import _env as E
        from gs_view import public
        f = E.write(E.HOME / ".local/share/gameshelf/art/Mouse_cover.jpg", b"\xff\xd8old")
        g = {"id": "folder:/g/Mouse", "source": "folder", "title": "Mouse", "cover": str(f), "extra": "{}", "launch": "{}",
             "collections": "[]"}
        before = public(g)["cover"]
        self.assertEqual(public(g)["cover"], before)                 # unchanged picture: same address (stays cached)
        f.write_bytes(b"\xff\xd8a different cover")
        os.utime(f, ns=(1, f.stat().st_mtime_ns + 5_000_000_000))
        self.assertNotEqual(public(g)["cover"], before)
        g["cover"] = "/nowhere/gone.jpg"
        self.assertIn("&v=", public(g)["cover"])                     # missing file still gets an address


if __name__ == "__main__":
    unittest.main()
