"""Gameshelf: Info from the web: ProtonDB, HowLongToBeat, Steam news, co-op/age tags, cover choices."""

from __future__ import annotations

import difflib
import json
import re
import threading
import time
import urllib.request
from typing import TYPE_CHECKING

from gs_util import (
    alt_titles,
    BROWSER_UA,
    clean_rom_title,
    http_get,
    http_post_json,
    is_port,
    load_config,
    norm,
    PLATFORMS,
    report,
    similar,
    warn,
)
from gs_db import (set_extra)
from gs_sources import (strip_html)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_metadata import Metadata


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
            except Exception as e:  # noqa: BLE001
                warn("hltb-init", "HowLongToBeat setup failed:", repr(e))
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
                report("protondb failed:", g["title"], e)
    h = ex.get("hltb") or {}
    if not h or now - h.get("t", 0) > (30 if h.get("id") else 7) * 86400:
        orig = ex.get("original") or {}
        titles = ([orig.get("name") or orig.get("title")] if orig.get("title") else []) + alt_titles(g)[:2]
        try:
            upd["hltb"] = HLTB_CLIENT.lookup(titles)
        except Exception as e:  # noqa: BLE001
            report("howlongtobeat failed:", g["title"], e)
    if upd:
        set_extra(db, g["id"], **upd)
        ex.update(upd)
    return {"protondb": ex.get("protondb") if protondb_eligible(g) else None, "hltb": ex.get("hltb")}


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
            report("cover picker steam:", e)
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
            report("cover picker sgdb:", e)
    # Wikipedia
    try:
        w = meta.wikipedia(titles, g.get("platform") or "PC")
        add(w.get("cover"), "Wikipedia", titles[0])
    except Exception as e:  # noqa: BLE001
        report("cover picker wikipedia:", e)
    return out


# ---------- Steam news ----------
def bbcode_text(s: str) -> str:
    s = re.sub(r"\[(?:img|previewyoutube|video)[^\]]*\].*?\[/(?:img|previewyoutube|video)\]", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"\[/?[a-z0-9*]+(?:=[^\]]*)?\]", " ", s, flags=re.I)
    s = re.sub(r"\{STEAM_CLAN_IMAGE\}\S*", " ", s)
    return re.sub(r"\s+", " ", strip_html(s)).strip()


def steam_news(appid: str) -> list[dict]:
    d = http_get(f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={urllib.parse.quote(str(appid))}"
                 f"&count=6&maxlength=600&feeds=steam_community_announcements&format=json", timeout=15)
    return [{"title": i.get("title"), "url": i.get("url"), "date": i.get("date"), "text": bbcode_text(i.get("contents"))[:400]}
            for i in (d.get("appnews") or {}).get("newsitems", [])]


def game_news(db: "DB", g: dict, max_age=6 * 3600) -> list[dict]:
    if not g.get("steam_appid"):
        return []
    n = json.loads(g.get("extra") or "{}").get("news") or {}
    if not n or time.time() - n.get("t", 0) > max_age:
        n = {"t": int(time.time()), "items": steam_news(g["steam_appid"])}
        set_extra(db, g["id"], news=n)
    return n["items"]


DB_REF: list = [None]


# ---------- co-op & age info from Steam ----------
def steam_features(d: dict) -> dict:
    cats = {c.get("id") for c in d.get("categories") or []}
    feats = []
    if 39 in cats or (24 in cats and 9 in cats):
        feats.append("local_coop")
    if 37 in cats or (24 in cats and 39 not in cats and 9 not in cats):
        feats.append("local_pvp")
    if 38 in cats or 48 in cats:
        feats.append("online_coop")
    if 28 in cats:
        feats.append("controller")
    elif 18 in cats:
        feats.append("controller_partial")
    genres = {x.get("description", "").lower() for x in d.get("genres") or []}
    desc = set((d.get("content_descriptors") or {}).get("ids") or [])
    try:
        age = int(d.get("required_age") or 0)
    except (TypeError, ValueError):
        age = 0
    mature = age >= 16 or bool(desc & {1, 3, 4, 5}) or bool(genres & {"violent", "gore", "sexual content", "nudity"})
    return {"features": feats, "age": age, "mature": mature, "t": int(time.time()), "v": 2}


def game_features(ex: dict) -> list[str]:
    f = set((ex.get("steamf") or {}).get("features") or [])
    for k, on in (ex.get("features_manual") or {}).items():
        f.add(k) if on else f.discard(k)
    return sorted(f)


def is_mature(g: dict, ex: dict | None = None) -> bool:
    ex = ex if ex is not None else json.loads(g.get("extra") or "{}")
    if ex.get("kids_ok"):
        return False
    if ex.get("kids_hidden"):
        return True
    return bool((ex.get("steamf") or {}).get("mature"))
