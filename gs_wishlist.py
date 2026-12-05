"""Gameshelf: Wishlist and price alerts (prices from CheapShark)."""

from __future__ import annotations

import json
import time
import urllib.request
from typing import TYPE_CHECKING

from gs_util import (CACHE_DIR, http_get, notify, report, warn)
from gs_steam import (fill_steam_store_cache, steam_store_cache, steam_users)

if TYPE_CHECKING:
    from gs_db import DB


# ---------- wishlist + price alerts (prices from CheapShark: Steam, GOG, Epic, Humble, Fanatical, ...) ----------
CS_API = "https://www.cheapshark.com/api/1.0"


def cs_stores() -> dict:
    cache = CACHE_DIR / "cheapshark_stores.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
        return json.loads(cache.read_text())
    try:
        d = {s["storeID"]: s["storeName"] for s in http_get(f"{CS_API}/stores", timeout=15)}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(d))
        return d
    except Exception as e:  # noqa: BLE001
        report("cheapshark stores failed:", e)
        return json.loads(cache.read_text()) if cache.exists() else {}


def steam_capsule(appid) -> str | None:
    return f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg" if appid else None


def cs_search(q: str) -> list[dict]:
    res = http_get(f"{CS_API}/games?title={urllib.parse.quote(q)}&limit=20", timeout=15)
    return [{"cs_id": r.get("gameID"), "title": r.get("external"), "steam_appid": r.get("steamAppID"),
             "thumb": steam_capsule(r.get("steamAppID")) or r.get("thumb"), "cheapest": float(r.get("cheapest") or 0)}
            for r in res]


def steam_account_ids64() -> list[str]:
    return list(dict.fromkeys(str(76561197960265728 + int(d.name)) for d in steam_users()))


def wishlist_check(db: "DB", alert=True) -> dict:
    rows = [r for r in db.wish_all() if r.get("cs_id")]
    stores = cs_stores()
    checked = alerts = 0
    for i in range(0, len(rows), 25):
        chunk = rows[i:i + 25]
        try:
            d = http_get(f"{CS_API}/games?ids={','.join(str(r['cs_id']) for r in chunk)}", timeout=20)
        except Exception as e:  # noqa: BLE001
            report("price check failed:", e)
            continue
        for r in chunk:
            info = d.get(str(r["cs_id"])) if isinstance(d, dict) else None
            deals = (info or {}).get("deals") or []
            if not deals:
                continue
            best = min(deals, key=lambda x: float(x.get("price") or 1e9))
            price, retail = float(best["price"]), float(best.get("retailPrice") or best["price"])
            lowest = float(((info.get("cheapestPriceEver") or {}).get("price")) or price)
            upd = {"price": price, "retail": retail, "store": stores.get(str(best.get("storeID")), "a store"),
                   "deal": best.get("dealID"), "lowest": lowest, "checked": int(time.time())}
            target = r.get("target")
            hit = price <= target + 0.001 if target else price < retail - 0.01
            if hit:
                if r.get("notified") is None or price < float(r["notified"]) - 0.01:
                    if alert:
                        off = f" ({round(100 * (1 - price / retail))}% off)" if retail > price else ""
                        notify(f"{r['title']} is ${price:.2f}{off}",
                               f"At {upd['store']}." + (f" Your target was ${target:.2f}." if target else "")
                               + (" That's its lowest price ever!" if price <= lowest + 0.01 else ""))
                        alerts += 1
                    upd["notified"] = price
            else:
                upd["notified"] = None
            db.wish_update(r["id"], **upd)
            checked += 1
        time.sleep(1)
    return {"checked": checked, "alerts": alerts}


def import_steam_wishlist(db: "DB") -> dict:
    appids = []
    for sid in steam_account_ids64():
        try:
            d = http_get(f"https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid={sid}", timeout=15)
            appids += [str(i["appid"]) for i in (d.get("response") or {}).get("items", [])]
        except Exception as e:  # noqa: BLE001
            report("steam wishlist failed:", e)
    if not appids:
        raise RuntimeError("Your Steam wishlist came back empty. If it isn't, set Steam → your profile → Edit Profile → "
                           "Privacy Settings → Game details to Public, then try again.")
    have = {str(r.get("steam_appid")) for r in db.wish_all()} | {str(g.get("steam_appid")) for g in db.all() if g.get("steam_appid")}
    new = [a for a in dict.fromkeys(appids) if a not in have]
    fill_steam_store_cache(new)
    names = steam_store_cache()
    added = 0
    for a in new:
        hit = None
        try:
            res = http_get(f"{CS_API}/games?steamAppID={a}", timeout=15)
            hit = res[0] if res else None
        except Exception as e:  # noqa: BLE001
            warn("cheapshark", "CheapShark price lookup failed:", repr(e))
        title = (names.get(a) or {}).get("name") or (hit or {}).get("external") or f"Steam app {a}"
        db.wish_add({"title": title, "steam_appid": a, "cs_id": (hit or {}).get("gameID"), "thumb": steam_capsule(a)})
        added += 1
        time.sleep(0.4)
    wishlist_check(db, alert=False)
    return {"added": added, "skipped": len(appids) - added}
