"""Gameshelf: ProtonDB, HowLongToBeat, disk usage, play stats, wishlist + price alerts."""

from __future__ import annotations

from datetime import date as _date, timedelta as _td
from pathlib import Path
import difflib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import TYPE_CHECKING

from gs_util import (
    alt_titles,
    CACHE_DIR,
    clean_rom_title,
    HOME,
    http_get,
    is_port,
    load_config,
    log,
    norm,
    PLATFORMS,
    similar,
    UA,
)
from gs_sources import (fill_steam_store_cache, steam_roots, steam_store_cache)
from gs_view import (public)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_metadata import Metadata


# =========================================================================== #
# 1.7: ProtonDB, HowLongToBeat, disk usage, play stats, wishlist + price alerts
# =========================================================================== #
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def http_post_json(url: str, data, headers=None, timeout=15):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                 headers={"User-Agent": UA, "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def set_extra(db: "DB", gid: str, **kv):
    """Change a few keys of a game's extra data without overwriting what other threads wrote meanwhile."""
    with db.lock:
        r = db.c.execute("SELECT extra FROM games WHERE id=?", (gid,)).fetchone()
        if not r:
            return
        ex = json.loads(r[0] or "{}")
        ex.update(kv)
        db.c.execute("UPDATE games SET extra=? WHERE id=?", (json.dumps(ex), gid))
        db.c.commit()


def notify(title: str, body: str, url: str | None = None):
    """Desktop notification (KDE/GNOME)."""
    try:
        if shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", "Gameshelf", "-i", "applications-games", title, body],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("gdbus"):
            subprocess.Popen(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications", "--object-path",
                              "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.Notify",
                              "Gameshelf", "0", "applications-games", title, body, "[]", "{}", "8000"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        log("notification failed:", e)


# ---------- ProtonDB ----------
def protondb_eligible(g: dict) -> bool:
    return bool(g.get("steam_appid")) and (g.get("platform") or "PC") == "PC" and g.get("source") != "rom" and not is_port(g)


def protondb_tier(appid: str) -> dict:
    now = int(time.time())
    try:
        d = http_get(f"https://www.protondb.com/api/v1/reports/summaries/{urllib.parse.quote(str(appid))}.json", timeout=10)
        return {"tier": d.get("tier"), "trending": d.get("trendingTier"), "reports": d.get("total"), "t": now}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"tier": None, "t": now}
        raise


# ---------- HowLongToBeat ----------
class HLTB:
    BASE = "https://howlongtobeat.com"

    def __init__(self):
        self.auth, self.t, self.lock = None, 0.0, threading.Lock()

    def _hdr(self):
        return {"User-Agent": BROWSER_UA, "Origin": self.BASE, "Referer": self.BASE + "/", "Accept": "*/*"}

    def _init(self):
        for init, search in (("/api/search/site/init", "/api/search/site"), ("/api/search/init", "/api/search")):
            try:
                req = urllib.request.Request(f"{self.BASE}{init}?t={int(time.time() * 1000)}", headers=self._hdr())
                with urllib.request.urlopen(req, timeout=12) as r:
                    d = json.loads(r.read())
                if d.get("token"):
                    return {**d, "search": search}
            except Exception:  # noqa: BLE001
                continue
        return None

    def search(self, title: str, retry=True) -> list:
        with self.lock:
            if not self.auth or time.time() - self.t > 1200:
                self.auth, self.t = self._init(), time.time()
            a = self.auth
        if not a:
            raise RuntimeError("HowLongToBeat isn't answering")
        payload = {"searchType": "games", "searchTerms": title.split(), "searchPage": 1, "size": 20,
                   "searchOptions": {"games": {"userId": 0, "platform": "", "sortCategory": "popular", "rangeCategory": "main",
                                               "rangeTime": {"min": None, "max": None},
                                               "gameplay": {"perspective": "", "flow": "", "genre": "", "difficulty": ""},
                                               "rangeYear": {"min": "", "max": ""}, "modifier": ""},
                                     "users": {"sortCategory": "postcount"}, "lists": {"sortCategory": "follows"},
                                     "filter": "", "sort": 0, "randomizer": 0},
                   "useCache": True}
        hdr = {**self._hdr(), "x-auth-token": str(a["token"])}
        if a.get("hpKey"):
            payload[a["hpKey"]] = a.get("hpVal")
            hdr.update({"x-hp-key": str(a["hpKey"]), "x-hp-val": str(a.get("hpVal"))})
        try:
            return http_post_json(self.BASE + a["search"], payload, hdr, timeout=15).get("data") or []
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404) and retry:
                with self.lock:
                    self.auth = None
                return self.search(title, False)
            raise

    def lookup(self, titles: list[str]) -> dict:
        now = int(time.time())
        hours = lambda s: round((s or 0) / 3600, 1) or None   # noqa: E731
        for t in [x for x in titles if x][:3]:
            t = re.sub(r"\s*\((?:PC Port|USA|Europe|Japan|World)[^)]*\)", "", t)
            t = re.sub(r"[^\w\s'&:-]", " ", t).strip()
            res = self.search(t)
            if not res:
                continue
            best = max(res, key=lambda r: similar(r.get("game_name", ""), t))
            if similar(best.get("game_name", ""), t) >= 0.82:
                return {"id": best.get("game_id"), "name": best.get("game_name"), "main": hours(best.get("comp_main")),
                        "plus": hours(best.get("comp_plus")), "all": hours(best.get("comp_100")), "t": now}
        return {"id": None, "t": now}


HLTB_CLIENT = HLTB()


def game_extras(db: "DB", g: dict) -> dict:
    """ProtonDB rating + HowLongToBeat times, cached on the game (looked up when you open its page)."""
    ex = json.loads(g.get("extra") or "{}")
    now, upd = time.time(), {}
    if protondb_eligible(g):
        p = ex.get("protondb") or {}
        if not p or now - p.get("t", 0) > 7 * 86400:
            try:
                upd["protondb"] = protondb_tier(g["steam_appid"])
            except Exception as e:  # noqa: BLE001
                log("protondb failed:", g["title"], e)
    h = ex.get("hltb") or {}
    if not h or now - h.get("t", 0) > (30 if h.get("id") else 7) * 86400:
        orig = ex.get("original") or {}
        titles = ([orig.get("name") or orig.get("title")] if orig.get("title") else []) + alt_titles(g)[:2]
        try:
            upd["hltb"] = HLTB_CLIENT.lookup(titles)
        except Exception as e:  # noqa: BLE001
            log("howlongtobeat failed:", g["title"], e)
    if upd:
        set_extra(db, g["id"], **upd)
        ex.update(upd)
    return {"protondb": ex.get("protondb") if protondb_eligible(g) else None, "hltb": ex.get("hltb")}


# ---------- disk usage ----------
REAL_FS = {"btrfs", "ext4", "ext3", "ext2", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "exfat", "vfat", "zfs", "bcachefs", "jfs", "reiserfs"}


def real_mounts() -> list[str]:
    out = []
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3 and parts[2] in REAL_FS:
                out.append(parts[1].replace("\\040", " "))
    except OSError:
        pass
    return sorted(set(out), key=len, reverse=True) or ["/"]


def mount_of(path: str, mounts: list[str]) -> str:
    rp = os.path.realpath(path)
    return next((m for m in mounts if rp == m or rp.startswith(m.rstrip("/") + "/")), "/")


def path_bytes(p: Path) -> int:
    try:
        if p.is_file():
            return p.stat().st_size
    except OSError:
        return 0
    total, stack = 0, [str(p)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def game_paths(g: dict) -> list[Path]:
    p = g.get("path")
    if not p:
        return []
    P = Path(os.path.expanduser(p))
    if P.is_dir():
        return [P]
    if not P.is_file():
        return []
    if P.suffix.lower() in (".cue", ".m3u", ".gdi"):      # disc images listed inside
        files = [P]
        try:
            for line in P.read_text(errors="ignore").splitlines():
                m = re.match(r'\s*FILE\s+"(.+?)"', line) if P.suffix.lower() == ".cue" else None
                name = m.group(1) if m else (line.strip() if P.suffix.lower() == ".m3u" and line.strip() and not line.startswith("#") else None)
                if P.suffix.lower() == ".gdi":
                    parts = line.split()
                    name = parts[4].strip('"') if len(parts) >= 5 else None
                if name and (P.parent / name).is_file():
                    f = P.parent / name
                    files.append(f)
                    if f.suffix.lower() == ".cue":
                        files += [x for x in game_paths({"path": str(f)})[1:]]
        except OSError:
            pass
        return files
    if g.get("source") == "manual" and P.suffix.lower() not in {e for d in PLATFORMS.values() for e in d[2]}:
        parent = P.parent
        roots = {os.path.realpath(os.path.expanduser(f.get("path", ""))) for f in load_config().get("folders", [])}
        if os.path.realpath(parent) not in roots | {str(HOME), "/", str(HOME / "Downloads"), str(HOME / "Desktop")}:
            return [parent]
    return [P]


class Sizes:
    def __init__(self, db: "DB"):
        self.db, self.busy, self.done_at = db, False, 0

    def scan(self, force=False):
        if self.busy:
            return
        self.busy = True
        try:
            seen: dict[str, int] = {}
            for g in self.db.all("installed=1"):
                ex = json.loads(g.get("extra") or "{}")
                s = ex.get("size") or {}
                if not force and s and time.time() - s.get("t", 0) < 86400:
                    continue
                total = 0
                for p in game_paths(g):
                    k = os.path.realpath(p)
                    if k not in seen:
                        seen[k] = path_bytes(p)
                    total += seen[k]
                set_extra(self.db, g["id"], size={"bytes": total, "t": int(time.time())})
        finally:
            self.busy, self.done_at = False, time.time()

    def report(self) -> dict:
        mounts = real_mounts()
        games, drives = [], {}
        for g in self.db.all("installed=1 AND hidden=0"):
            s = (json.loads(g.get("extra") or "{}").get("size") or {})
            if not s.get("bytes"):
                continue
            paths = game_paths(g)
            m = mount_of(str(paths[0]), mounts) if paths else "/"
            games.append({"id": g["id"], "title": g["title"], "store": g["store"], "platform": g["platform"], "bytes": s["bytes"],
                          "path": g.get("path"), "mount": m, "cover": public(g)["cover"], "last_played": g.get("last_played") or 0,
                          "playtime": g.get("playtime") or 0})
            drives.setdefault(m, 0)
            drives[m] += s["bytes"]
        out = []
        for m, used_by_games in drives.items():
            try:
                du = shutil.disk_usage(m)
                out.append({"mount": m, "total": du.total, "free": du.free, "used": du.used, "games": used_by_games,
                            "label": "Home drive" if os.path.realpath(str(HOME)).startswith(m.rstrip("/") + "/") or m == "/" else m})
            except OSError:
                pass
        pending = sum(1 for g in self.db.all("installed=1 AND hidden=0") if not json.loads(g.get("extra") or "{}").get("size"))
        return {"drives": sorted(out, key=lambda d: -d["games"]), "games": sorted(games, key=lambda x: -x["bytes"]),
                "busy": self.busy, "pending": pending}


# ---------- play stats ----------
def play_stats(db: "DB") -> dict:
    allg = [g for g in db.all() if not g.get("hidden")]
    played = [g for g in allg if (g.get("playtime") or 0) > 0]
    by = lambda k: sorted(((name, sum(g["playtime"] for g in played if (g.get(k) or "Other") == name))   # noqa: E731
                           for name in {(g.get(k) or "Other") for g in played}), key=lambda x: -x[1])
    with db.lock:
        rows = db.c.execute("SELECT day, game_id, minutes FROM play_log").fetchall()
    today = _date.today()
    monday = today - _td(days=today.weekday())
    weeks = []
    for i in range(11, -1, -1):
        start = monday - _td(weeks=i)
        end = start + _td(days=7)
        mins = sum(r[2] for r in rows if start.isoformat() <= r[0] < end.isoformat())
        weeks.append({"week": start.isoformat(), "minutes": mins})
    days = []
    for i in range(13, -1, -1):
        d = (today - _td(days=i)).isoformat()
        days.append({"day": d, "minutes": sum(r[2] for r in rows if r[0] == d)})
    names = {g["id"]: g for g in allg}
    recent: dict[str, int] = {}
    cut = (today - _td(days=30)).isoformat()
    for d, gid, m in rows:
        if d >= cut and gid in names:
            recent[gid] = recent.get(gid, 0) + m
    pick = lambda g: {"id": g["id"], "title": g["title"], "cover": public(g)["cover"], "platform": g["platform"],   # noqa: E731
                      "playtime": g.get("playtime") or 0, "last_played": g.get("last_played") or 0}
    statuses: dict[str, int] = {}
    for g in allg:
        if g.get("status"):
            statuses[g["status"]] = statuses.get(g["status"], 0) + 1
    return {"total_minutes": sum(g["playtime"] for g in played), "games_played": len(played),
            "games_owned": len({g["title"].lower() for g in allg}),
            "never_played": sum(1 for g in allg if g.get("installed") and not g.get("playtime") and not g.get("last_played")),
            "top": [pick(g) for g in sorted(played, key=lambda g: -g["playtime"])[:12]],
            "month": sorted(({**pick(names[k]), "minutes": v} for k, v in recent.items()), key=lambda x: -x["minutes"])[:8],
            "by_platform": by("platform")[:10], "by_store": by("store")[:10], "weeks": weeks, "days": days,
            "tracking_since": min((r[0] for r in rows), default=None), "statuses": statuses}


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
        log("cheapshark stores failed:", e)
        return json.loads(cache.read_text()) if cache.exists() else {}


def steam_capsule(appid) -> str | None:
    return f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg" if appid else None


def cs_search(q: str) -> list[dict]:
    res = http_get(f"{CS_API}/games?title={urllib.parse.quote(q)}&limit=20", timeout=15)
    return [{"cs_id": r.get("gameID"), "title": r.get("external"), "steam_appid": r.get("steamAppID"),
             "thumb": steam_capsule(r.get("steamAppID")) or r.get("thumb"), "cheapest": float(r.get("cheapest") or 0)}
            for r in res]


def steam_account_ids64() -> list[str]:
    out = []
    for root in steam_roots():
        for d in (root / "userdata").glob("*"):
            if d.name.isdigit() and d.name != "0":
                out.append(str(76561197960265728 + int(d.name)))
    return list(dict.fromkeys(out))


def wishlist_check(db: "DB", alert=True) -> dict:
    rows = [r for r in db.wish_all() if r.get("cs_id")]
    stores = cs_stores()
    checked = alerts = 0
    for i in range(0, len(rows), 25):
        chunk = rows[i:i + 25]
        try:
            d = http_get(f"{CS_API}/games?ids={','.join(str(r['cs_id']) for r in chunk)}", timeout=20)
        except Exception as e:  # noqa: BLE001
            log("price check failed:", e)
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
            log("steam wishlist failed:", e)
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
        except Exception:  # noqa: BLE001
            pass
        title = (names.get(a) or {}).get("name") or (hit or {}).get("external") or f"Steam app {a}"
        db.wish_add({"title": title, "steam_appid": a, "cs_id": (hit or {}).get("gameID"), "thumb": steam_capsule(a)})
        added += 1
        time.sleep(0.4)
    wishlist_check(db, alert=False)
    return {"added": added, "skipped": len(appids) - added}


def cover_choices(meta: "Metadata", g: dict, query: str = "") -> list[dict]:
    """Box art options for the 'Change cover' picker, from every source we know."""
    if not g:
        return []
    ex = json.loads(g.get("extra") or "{}")
    orig = ex.get("original") or {}
    titles = [query] if query else list(dict.fromkeys(([orig["title"]] if orig.get("title") else []) + alt_titles(g)[:3]))
    out, seen = [], set()

    def add(url, source, label):
        if url and url not in seen:
            seen.add(url)
            out.append({"url": url, "source": source, "label": label})
    # console box art (libretro)
    systems = []
    if g["source"] == "rom" and ex.get("pid") in PLATFORMS:
        systems = [PLATFORMS[ex["pid"]][3]]
    elif orig.get("system"):
        systems = [orig["system"]]
    elif is_port(g) or query:
        systems = meta.LR_SYSTEMS_FOR_PC_PORTS[:7]
    for system in systems:
        scored = []
        for n in meta.libretro_names(system):
            nn = norm(clean_rom_title(n.replace(" _ ", " & ")))
            sc = max((difflib.SequenceMatcher(None, norm(clean_rom_title(t)), nn).ratio() for t in titles if t), default=0)
            if sc >= 0.72:
                scored.append((sc + (0.02 if "(USA" in n else 0), n))
        for sc, n in sorted(scored, reverse=True)[:6]:
            b = f"https://raw.githubusercontent.com/libretro-thumbnails/{meta.lr_repo(system)}/master/Named_Boxarts/"
            add(b + urllib.parse.quote(n) + ".png", system.split(" - ")[-1], clean_rom_title(n.replace(" _ ", " & ")))
    # Steam
    if g["source"] != "rom" or query:
        try:
            for it in meta.steam_search(titles[0])[:8]:
                add(f"https://cdn.cloudflare.steamstatic.com/steam/apps/{it['id']}/library_600x900.jpg", "Steam", it["name"])
        except Exception as e:  # noqa: BLE001
            log("cover picker steam:", e)
    # SteamGridDB (needs a key in settings)
    key = load_config().get("steamgriddb_key")
    if key:
        hdr = {"Authorization": f"Bearer {key}"}
        try:
            hits = http_get(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(titles[0])}", headers=hdr).get("data") or []
            for h in hits[:2]:
                for gr in (http_get(f"https://www.steamgriddb.com/api/v2/grids/game/{h['id']}?dimensions=600x900", headers=hdr).get("data") or [])[:8]:
                    add(gr.get("url"), "SteamGridDB", h.get("name", ""))
        except Exception as e:  # noqa: BLE001
            log("cover picker sgdb:", e)
    # Wikipedia
    try:
        w = meta.wikipedia(titles, g.get("platform") or "PC")
        add(w.get("cover"), "Wikipedia", titles[0])
    except Exception as e:  # noqa: BLE001
        log("cover picker wikipedia:", e)
    return out
