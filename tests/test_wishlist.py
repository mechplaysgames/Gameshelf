"""Wishlist: which price counts, when you get an alert, and importing from Steam. CheapShark and Steam are faked."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _env  # noqa: F401
import gs_wishlist as W
from gs_db import DB


def deals(*prices, retail="20.00", lowest="5.00"):
    return {"deals": [{"storeID": str(i + 1), "dealID": f"d{i}", "price": p, "retailPrice": retail} for i, p in enumerate(prices)],
            "cheapestPriceEver": {"price": lowest}}


class Wishlist(unittest.TestCase):
    def setUp(self):
        self.db = DB(Path(tempfile.mkdtemp()) / "library.db")
        self.sent = []
        for p in (mock.patch.object(W, "notify", lambda *a: self.sent.append(a)), mock.patch.object(W.time, "sleep"),
                  mock.patch.object(W, "cs_stores", return_value={"1": "Steam", "2": "GOG"})):
            p.start()
            self.addCleanup(p.stop)

    def add(self, target=None):
        self.db.wish_add({"title": "Celeste", "cs_id": "7", "target": target})

    def check(self, info, **kw):
        with mock.patch.object(W, "http_get", return_value={"7": info}):
            r = W.wishlist_check(self.db, **kw)
        return r, self.db.wish_all()[0]

    def test_the_cheapest_store_counts(self):
        self.add()
        r, row = self.check(deals("15.00", "9.99"))
        self.assertEqual((r["checked"], row["price"], row["retail"], row["store"], row["deal"]), (1, 9.99, 20.0, "GOG", "d1"))

    def test_one_alert_per_sale_and_another_when_it_gets_cheaper(self):
        self.add()
        self.assertEqual(self.check(deals("10.00"))[0]["alerts"], 1)
        self.assertIn("50% off", self.sent[0][0])
        self.assertEqual(self.check(deals("10.00"))[0]["alerts"], 0)
        self.assertEqual(self.check(deals("5.00"))[0]["alerts"], 1)
        self.assertIn("lowest price ever", self.sent[1][1])
        self.assertEqual(self.check(deals("20.00"))[0]["alerts"], 0)         # the sale is over...
        self.assertEqual(self.check(deals("10.00"))[0]["alerts"], 1)         # ...so the next one counts again

    def test_a_target_price_waits_for_that_price(self):
        self.add(target=8)
        self.assertEqual(self.check(deals("10.00"))[0]["alerts"], 0)
        self.assertEqual(self.check(deals("8.00"))[0]["alerts"], 1)
        self.assertIn("Your target was $8.00", self.sent[0][1])

    def test_no_connection_leaves_the_last_price(self):
        self.add()
        self.check(deals("10.00"))
        with mock.patch.object(W, "http_get", side_effect=OSError("offline")):
            self.assertEqual(W.wishlist_check(self.db), {"checked": 0, "alerts": 0})
        self.assertEqual(self.db.wish_all()[0]["price"], 10.0)

    def test_import_from_steam_skips_what_you_have(self):
        self.db.wish_add({"title": "Celeste", "steam_appid": "504230"})

        def web(url, **kw):
            if "GetWishlist" in url:
                return {"response": {"items": [{"appid": 504230}, {"appid": 367520}]}}
            if "steamAppID=367520" in url:
                return [{"gameID": "9", "external": "Hollow Knight"}]
            return {"9": deals("15.00")}
        with mock.patch.object(W, "http_get", side_effect=web), mock.patch.object(W, "steam_account_ids64", return_value=["1"]), \
             mock.patch.object(W, "fill_steam_store_cache"), mock.patch.object(W, "steam_store_cache", return_value={}):
            self.assertEqual(W.import_steam_wishlist(self.db), {"added": 1, "skipped": 1})
        self.assertEqual({r["title"] for r in self.db.wish_all()}, {"Celeste", "Hollow Knight"})
        self.assertEqual(self.sent, [])                  # importing isn't the moment for a pile of alerts

    def test_an_empty_steam_wishlist_says_why(self):
        with mock.patch.object(W, "http_get", return_value={"response": {}}), \
             mock.patch.object(W, "steam_account_ids64", return_value=["1"]):
            self.assertRaisesRegex(RuntimeError, "Privacy Settings", W.import_steam_wishlist, self.db)


if __name__ == "__main__":
    unittest.main()
