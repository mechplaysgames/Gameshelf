"""Gameshelf: Covers, artwork and descriptions."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (
    alt_titles,
    ART_DIR,
    CACHE_DIR,
    clean_rom_title,
    github,
    http_get,
    is_port,
    load_config,
    log,
    norm,
    PLATFORMS,
    report,
    sequel_numbers,
    similar,
    warn,
)
from gs_identify import (clean_company, identify_folder, identify_rom)
from gs_steam import (fill_steam_store_cache, steam_store_cache)
from gs_sources import (strip_html)
from gs_online import (steam_features)

if TYPE_CHECKING:
    from gs_db import DB


# =========================================================================== #
# Metadata: covers, artwork, descriptions
# =========================================================================== #
ART_FIELDS = ("cover", "hero", "logo")


def heal_missing_art(db: DB, ids: list[str] | None = None) -> int:
    """Artwork files can disappear (a cache cleaner, Steam clearing its own cache, a renamed ROM).
    Forget art whose file is gone and fetch it again. A cover you picked from your own files is left alone;
    if Gameshelf's copy of one is gone, the normal cover is fetched instead."""
    healed = 0
    games = [g for g in (db.get(i) for i in ids) if g] if ids is not None else db.all()
    own = (str(ART_DIR) + "/", str(CACHE_DIR / "img") + "/")      # copies Gameshelf made (also of covers you picked)
    for g in games:
        try:
            locked = set(json.loads(g.get("locked") or "[]") or [])
        except ValueError:
            locked = set()

        def gone(k):
            p = str(g.get(k) or "")
            # a cover you picked from your own files stays yours; only Gameshelf's own copy can be replaced
            return p.startswith("/") and not os.path.exists(p) and (k not in locked or p.startswith(own))
        missing = [k for k in ART_FIELDS if gone(k)]
        if not missing:
            continue
        try:
            ex = json.loads(g.get("extra") or "{}")
        except ValueError:
            ex = {}
        ex["force_refresh"] = True
        upd = {"meta": "pending", "extra": json.dumps(ex), **{k: None for k in missing}}
        if locked & set(missing):
            upd["locked"] = json.dumps(sorted(locked - set(missing)))
        db.update(g["id"], **upd)
        healed += 1
    if healed:
        log(f"{healed} game(s) had artwork files that went missing - downloading them again")
    return healed


FILLER_WORDS = {"the", "a", "an", "series", "edition", "of", "and"}


def same_words(a: str, b: str) -> bool:
    """The same title with its parts in another order, give or take filler words ('the', 'series'...).
    Both normalised. Needs 3+ real words, so short names can't match by accident."""
    wa, wb = set(a.split()), set(b.split())
    small, big = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return len(small - FILLER_WORDS) >= 3 and small <= big and not (big - small - FILLER_WORDS)


EDITION_RE = re.compile(r"(?i)\s*(?:[-:–]\s*)?\b(?:director'?s cut|ultimate edition|game of the year(?: edition)?|goty(?: edition)?|"
                        r"definitive edition|complete edition|special edition|deluxe edition|gold edition|enhanced edition|"
                        r"remastered|hd remaster|anniversary edition)\s*$")


def search_variants(title: str) -> list[str]:
    """Other ways a store or wiki might write a title: 'BloodRayne - Terminal Cut' -> 'BloodRayne: Terminal Cut', ..."""
    out = [title, re.sub(r"\s+-\s+", ": ", title, count=1), re.sub(r"[^\w\s']", " ", title),
           EDITION_RE.sub("", title)]
    return [v for v in dict.fromkeys(re.sub(r"\s+", " ", v).strip() for v in out) if v]


class Metadata(threading.Thread):
    """Fills in missing covers / art / info in the background, politely."""

    def __init__(self, db: DB):
        super().__init__(daemon=True)
        self.db = db
        self.wake = threading.Event()
        self.libretro_index: dict[str, list[str]] = {}
        self.current = ""

    # ---------- image cache ----------
    def sgdb_upgrade(self, key: str) -> int:
        """A SteamGridDB key was just added: better art for installed games that aren't on Steam. A cover is replaced
        only if there was none or it came from Wikipedia (libretro box-art scans are kept); missing backgrounds and
        logos are filled in. Art you picked yourself (locked) and titles/descriptions are never touched."""
        n = 0
        for g in self.db.all("installed=1 AND hidden=0"):
            ex = json.loads(g.get("extra") or "{}")
            if g.get("steam_appid") or str(ex.get("art_source") or "").startswith("steam:") or g["source"] == "steam":
                continue
            locked = set(json.loads(g.get("locked") or "[]"))
            want = {k for k in ("hero", "logo") if not g.get(k) and k not in locked}
            if "cover" not in locked and (not g.get("cover") or ex.get("art_source") in (None, "wikipedia")):
                want.add("cover")
            if not want:
                continue
            art = self.sgdb(key, g["title"], min_match=0.8)
            upd = {}
            for kind in want:
                p = self.fetch_image(art.get(kind), g["id"], kind) if art.get(kind) else None
                if p:
                    upd[kind] = p
            if upd:
                if "cover" in upd:
                    ex["art_source"] = "steamgriddb"
                    upd["extra"] = json.dumps(ex)
                self.db.update(g["id"], **upd)
                n += 1
        log(f"SteamGridDB: better art for {n} game(s)")
        return n

    def fetch_image(self, url: str, gid: str, kind: str) -> str | None:
        if not url:
            return None
        if not url.startswith("http"):
            return url if Path(url).exists() else None
        d = ART_DIR
        d.mkdir(parents=True, exist_ok=True)
        ext = ".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"
        # readable name + a short hash, so two games with long, similar paths can't share (overwrite) a file
        dest = d / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[:60] + "_" + hashlib.sha1(gid.encode()).hexdigest()[:8] + f"_{kind}{ext}")
        try:
            data = http_get(url, timeout=20, raw=True)
            if len(data) < 1000:
                return None
            dest.write_bytes(data)
            return str(dest)
        except Exception as e:  # noqa: BLE001
            warn("art-download", f"couldn't download art ({urllib.parse.urlparse(url).netloc}):", repr(e))
            return None

    # ---------- Steam store ----------
    def steam_search(self, title: str) -> list[dict]:
        q = urllib.parse.quote(re.sub(r"[™®©]", "", title))
        try:
            d = http_get(f"https://store.steampowered.com/api/storesearch/?term={q}&cc=us&l=english", timeout=12)
        except Exception as e:  # noqa: BLE001
            warn("steam-search", "Steam store search failed:", repr(e))
            return []
        return [i for i in d.get("items", []) if i.get("type") in ("app", "game", None)]

    def steam_match(self, title: str) -> str | None:
        n = norm(title)
        if len(n) < 6:            # 'ctr', 'dao' ... far too ambiguous to search Steam with
            return None
        need = 1.0 if " " not in n else 0.92
        best, score = None, 0.0
        for q in search_variants(title)[:3]:       # Steam's search is picky about ' - ' vs ':'
            for it in self.steam_search(q)[:10]:
                s = similar(title, it.get("name", ""))
                if s > score:
                    best, score = str(it.get("id")), s
            if score >= need:
                break
        return best if score >= need else None

    def steam_match_by_developer(self, name: str, company: str) -> tuple[str, str] | None:
        """'MOUSE' + 'Fumi Games' -> ('2416450', 'MOUSE: P.I. For Hire'): a store title that starts with the
        game's own name AND is made by the same developer."""
        cc = clean_company(company)
        if not cc or len(norm(name)) < 3:
            return None
        hits = [it for it in self.steam_search(name)[:8] if norm(it.get("name", "")).startswith(norm(name))]
        for it in hits[:3]:
            d = self.steam_details(str(it["id"]))
            time.sleep(1.0)
            devs = [clean_company(x) for x in (d.get("developers") or []) + (d.get("publishers") or [])]
            if any(x and (x == cc or x in cc or cc in x or similar(x, cc) >= 0.8) for x in devs):
                return str(it["id"]), d.get("name") or it.get("name")
        return None

    def steam_assets(self, appid: str) -> dict:
        """Current addresses of a game's Steam artwork. Newer games' images live at hashed addresses,
        so the classic /steam/apps/<id>/library_600x900.jpg can be a 404."""
        q = json.dumps({"ids": [{"appid": int(appid)}], "context": {"language": "english", "country_code": "US"},
                        "data_request": {"include_assets": True}})
        try:
            d = http_get("https://api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json=" + urllib.parse.quote(q), timeout=15)
            a = (((d.get("response") or {}).get("store_items") or [{}])[0].get("assets")) or {}
        except Exception as e:  # noqa: BLE001
            warn("steam-assets", "Steam artwork lookup failed:", repr(e))
            return {}
        fmt = a.get("asset_url_format")
        if not fmt or "${FILENAME}" not in fmt:
            return {}
        base = "https://shared.cloudflare.steamstatic.com/store_item_assets/"
        out = {}
        for kind, keys in (("cover", ("library_capsule_2x", "library_capsule")), ("hero", ("library_hero_2x", "library_hero")),
                           ("logo", ("library_logo_2x", "library_logo")), ("header", ("header",))):
            name = next((a[k] for k in keys if a.get(k)), None)
            if name:
                out[kind] = base + fmt.replace("${FILENAME}", name)
        return out

    def steam_details(self, appid: str) -> dict:
        try:
            d = http_get(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english", timeout=15)
            return (d.get(str(appid)) or {}).get("data") or {}
        except Exception as e:  # noqa: BLE001
            warn("steam-details", "Steam store details failed:", repr(e))
            return {}

    # ---------- libretro thumbnails (ROMs) ----------
    LR_SYSTEMS_FOR_PC_PORTS = ["Sony - PlayStation 2", "Sony - PlayStation", "Nintendo - Nintendo 64", "Nintendo - GameCube",
                               "Microsoft - Xbox", "Nintendo - Super Nintendo Entertainment System", "Nintendo - Game Boy Advance",
                               "Sega - Dreamcast", "Nintendo - Wii", "Sony - PlayStation 3", "Microsoft - Xbox 360",
                               "Nintendo - Nintendo DS", "Sony - PlayStation Portable"]

    @staticmethod
    def lr_repo(system: str) -> str:
        return system.replace(" ", "_")

    def libretro_names(self, system: str) -> list[str]:
        """File names in the libretro box-art collection (via its GitHub mirror), cached for 2 weeks."""
        if system in self.libretro_index:
            return self.libretro_index[system]
        cache = CACHE_DIR / "libretro" / (re.sub(r"[^A-Za-z0-9]+", "_", system) + ".json")
        names = []
        if cache.exists() and time.time() - cache.stat().st_mtime < 14 * 86400:
            names = json.loads(cache.read_text())
        else:
            try:
                api = f"https://api.github.com/repos/libretro-thumbnails/{self.lr_repo(system)}/git/trees"
                root = github(f"{api}/master")
                sha = next(t["sha"] for t in root["tree"] if t["path"] == "Named_Boxarts")
                sub = github(f"{api}/{sha}", timeout=60)
                names = sorted(t["path"][:-4] for t in sub["tree"] if t["path"].lower().endswith(".png"))
                if names:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(names))
            except Exception as e:  # noqa: BLE001
                report("libretro index failed for", system, e)
                if cache.exists():
                    names = json.loads(cache.read_text())
        self.libretro_index[system] = names
        return names

    def libretro_find(self, system: str, candidates: list[str], exact_first: str = "") -> str | None:
        names = self.libretro_names(system)
        if not names:
            return None
        if exact_first:
            want = re.sub(r'[&*/:`<>?\\|"]', "_", exact_first)
            if want in names:
                return want
        best, score = None, 0.0
        for cand in candidates:
            base = norm(clean_rom_title(cand))
            if not base or len(base) < 5:
                continue
            single = " " not in base
            for n in names:
                nn = norm(clean_rom_title(n.replace(" _ ", " & ")))   # libretro writes '&' as '_'
                if not nn or (nn[:2] != base[:2] and not same_words(base, nn)):
                    continue
                if sequel_numbers(clean_rom_title(cand)) != sequel_numbers(clean_rom_title(n)):
                    continue                      # never match a different entry in a series
                raw = difflib.SequenceMatcher(None, base, nn).ratio()
                if raw < 0.9 and same_words(base, nn):
                    raw = 0.9          # 'Legacy of Kain - Blood Omen 2' -> 'Blood Omen 2 - The Legacy of Kain Series'
                if raw < 0.9 and len(base) >= 10 and (nn.startswith(base + " ")
                                                      or (base.startswith(nn + " ") and len(nn) >= 0.75 * len(base))):
                    raw = 0.9          # 'Fatal Frame II' -> 'Fatal Frame II - Crimson Butterfly'
                if raw < 0.9 or (single and nn != base):
                    continue
                sc = raw + (0.03 if "(USA" in n else 0) - (0.02 if "(Rev" in n or "Demo" in n or "Beta" in n else 0)
                if sc > score:
                    best, score = n, sc
        return best

    def libretro_art(self, system: str, rom_name: str, title: str, extra_titles=()) -> dict:
        match = self.libretro_find(system, [rom_name, title, *extra_titles], exact_first=rom_name)
        if not match:
            return {}
        q = urllib.parse.quote
        b = f"https://raw.githubusercontent.com/libretro-thumbnails/{self.lr_repo(system)}/master"
        return {"cover": f"{b}/Named_Boxarts/{q(match)}.png", "hero": f"{b}/Named_Snaps/{q(match)}.png",
                "logo": f"{b}/Named_Logos/{q(match)}.png", "hero2": f"{b}/Named_Titles/{q(match)}.png",
                "match": f"{system}|{clean_rom_title(match).lower()}"}

    # ---------- SteamGridDB (optional, needs key) ----------
    def sgdb(self, key: str, title: str, min_match: float = 0.0) -> dict:
        hdr = {"Authorization": f"Bearer {key}"}
        try:
            s = http_get(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(title)}", headers=hdr)
            hits = s.get("data") or []
            if not hits:
                return {}
            best = max(hits[:5], key=lambda h: similar(title, h.get("name", "")))
            if similar(title, best.get("name", "")) < min_match:      # not sure it's the same game: nothing
                return {}
            gid = best["id"]
            out = {}
            for kind, path in (("cover", f"grids/game/{gid}?dimensions=600x900"), ("hero", f"heroes/game/{gid}"),
                               ("logo", f"logos/game/{gid}")):
                d = http_get(f"https://www.steamgriddb.com/api/v2/{path}", headers=hdr).get("data") or []
                if d:
                    out[kind] = d[0]["url"]
            return out
        except Exception as e:  # noqa: BLE001
            warn("steamgriddb", "SteamGridDB failed (check the API key in Settings → Artwork):", repr(e))
            return {}

    # ---------- Wikipedia (descriptions for anything) ----------
    def wiki_image(self, page: str) -> str | None:
        """The article's main image. Box art is fair-use, which Wikipedia's summary leaves out, so ask for any licence."""
        try:
            d = http_get("https://en.wikipedia.org/w/api.php?action=query&prop=pageimages&piprop=original&pilicense=any"
                         "&format=json&formatversion=2&titles=" + urllib.parse.quote(page))
            for p in (d.get("query") or {}).get("pages") or []:
                src = (p.get("original") or {}).get("source")
                if src and not src.lower().split("?")[0].endswith(".svg"):
                    return src
        except Exception as e:  # noqa: BLE001
            warn("wikipedia", "Wikipedia image lookup failed:", repr(e))
        return None

    def wikipedia(self, titles: list[str], platform: str) -> dict:
        """Description + box art from the game's Wikipedia article."""
        tries = list(dict.fromkeys(v for t in titles[:3] for v in (t, EDITION_RE.sub("", t).strip()) if v))[:4]
        for title in tries:
            try:
                q = urllib.parse.quote(f"{title} {platform if platform != 'PC' else ''} video game")
                s = http_get(f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=5")
                for hit in s.get("query", {}).get("search", []):
                    if similar(title, re.sub(r"\s*\(.*\)$", "", hit["title"])) < 0.88:
                        continue
                    d = http_get("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(hit["title"].replace(" ", "_")))
                    ext = d.get("extract", "")
                    if not re.search(r"\b(?:video )?games?\b|\bcompilation\b", (d.get("description", "") + " " + ext), re.I):
                        continue
                    img = self.wiki_image(hit["title"]) or (d.get("originalimage") or d.get("thumbnail") or {}).get("source")
                    out = {"description": ext}
                    if img and not img.lower().split("?")[0].endswith(".svg"):
                        out["cover"] = img
                    return out
            except Exception as e:  # noqa: BLE001
                warn("wikipedia", "Wikipedia lookup failed:", repr(e))
            time.sleep(0.5)
        return {}

    # ---------- main per-game routine ----------
    def enrich(self, g: dict, force=False):
        cfg = load_config()
        locked = set(json.loads(g.get("locked") or "[]"))
        extra = json.loads(g.get("extra") or "{}")
        orig_title = g["title"]
        info: dict = {}
        art: dict = {}
        is_rom = g["source"] == "rom"
        need_art = force or not g.get("cover") or (g["source"] in ("rom", "folder") and not extra.get("lr_match_done"))
        extra["lr_match_done"] = True
        need_info = force or (not g.get("description") and bool(g.get("installed")))
        if not g.get("installed") and not force:
            # owned-but-not-installed store games: keep the store's own artwork links, no lookups
            self.db.update(g["id"], meta="done" if g.get("cover") else "notfound")
            return

        port = is_port(g)
        if g["source"] in ("folder", "manual") and not extra.get("folder_id_done"):
            extra["folder_id_done"] = True
            try:
                fid = identify_folder(g)
            except Exception as e:  # noqa: BLE001
                fid = {}
                report("folder id failed for", g["title"], e)
            new_title = None
            if fid.get("steam_appid") and "steam_appid" not in locked:
                # check the id really is this game (some modified copies use other games' ids)
                fill_steam_store_cache([fid["steam_appid"]])
                sname = (steam_store_cache().get(fid["steam_appid"]) or {}).get("name", "")
                if sname and max([similar(sname, n) for n in [g["title"], *fid.get("names", [])]] + [0]) >= 0.5:
                    g["steam_appid"] = fid["steam_appid"]
                    info["steam_appid"] = fid["steam_appid"]
                    new_title = sname
            if not new_title and not port and fid.get("company") and "steam_appid" not in locked:
                for n in [*fid.get("names", []), g["title"]][:3]:
                    hit = self.steam_match_by_developer(n, fid["company"])
                    if hit:
                        g["steam_appid"], new_title = hit
                        info["steam_appid"] = hit[0]
                        break
            orig = fid.get("original") or {}
            if not new_title and port and orig.get("name") and not orig.get("multi"):
                new_title = f"{orig['name']} (PC Port)"     # 'rac-rs' -> 'Ratchet & Clank (PC Port)'
            if not new_title:
                new_title = fid.get("gog_name")
            if not new_title:
                for n in fid.get("names", []):
                    # only take a name from the files if it tells us more than the folder name does
                    if norm(n) not in norm(g["title"]) and len(n) <= 80:
                        new_title = n
                        break
            if fid.get("company") and "developer" not in locked and not g.get("developer"):
                info["developer"] = fid["company"]
            extra["folder_id"] = {k: fid.get(k) for k in ("names", "company", "steam_appid", "gog_name", "original", "project") if fid.get(k)}
            if fid.get("original"):
                extra["original"] = fid["original"]
            if new_title and "title" not in locked:
                extra["folder_id"]["title"] = new_title      # also when it already has this name: stops scans renaming it back
            if new_title and "title" not in locked and new_title.strip().casefold() != g["title"].strip().casefold():
                info["title"] = new_title
                g["title"] = new_title          # search art/info under the real name
                need_art = need_info = True
        titles = alt_titles(g)
        appid = g.get("steam_appid")
        if not appid and not is_rom and not port and (need_art or need_info):
            for t in titles[:3]:
                appid = self.steam_match(t)
                time.sleep(1.2)
                if appid:
                    break
        if appid:
            info["steam_appid"] = appid
            if need_info or not g.get("genres"):
                d = self.steam_details(appid)
                time.sleep(1.2)
                if d:
                    extra["steamf"] = steam_features(d)
                    info["description"] = d.get("short_description") or strip_html(d.get("about_the_game", ""))[:800]
                    info["developer"] = ", ".join(d.get("developers") or []) or None
                    info["publisher"] = ", ".join(d.get("publishers") or []) or None
                    info["release"] = (d.get("release_date") or {}).get("date") or None
                    info["genres"] = ", ".join(x.get("description", "") for x in d.get("genres") or []) or None
                    extra["header"] = d.get("header_image") or extra.get("header")
            cdn = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}"
            art.setdefault("cover", f"{cdn}/library_600x900_2x.jpg")
            art.setdefault("hero", f"{cdn}/library_hero.jpg")
            art.setdefault("logo", f"{cdn}/logo.png")
        if is_rom and not extra.get("rom_id_done"):
            try:
                ident = identify_rom(g)
            except Exception as e:  # noqa: BLE001
                ident = None
                report("rom id failed for", g["title"], e)
            extra["rom_id_done"] = True
            if ident:
                extra["rom_id"] = {k: ident.get(k) for k in ("name", "serial") if ident.get(k)}
                if ident.get("name"):
                    extra["rom_name"] = ident["name"]       # exact name -> exact box art match
                    if "title" not in locked:
                        info["title"] = clean_rom_title(ident["name"])
                for k_src, k_dst in (("description", "description"), ("developer", "developer"), ("publisher", "publisher"),
                                     ("genre", "genres"), ("releaseyear", "release")):
                    if ident.get(k_src):
                        info[k_dst] = ident[k_src]
                need_art = True
        if is_rom and need_art:
            system = PLATFORMS.get(extra.get("pid", ""), ("", "", [], ""))[3]
            if system:
                found = self.libretro_art(system, extra.get("rom_name", g["title"]), g["title"], titles)
                if found.get("match"):
                    extra["lr_match"] = found.pop("match")
                art.update({k: v for k, v in found.items() if k not in art})
        elif need_art and not appid and port:
            # PC ports / recomps of console games: use the original game's box art
            orig = extra.get("original") or {}
            # the identified original game only; otherwise the recomp's own names, never a bare one-word series name
            cands = [orig["title"]] if orig.get("title") else [t for t in titles if " " in norm(t)]
            systems = ([orig["system"]] if orig.get("system") else []) + [x for x in self.LR_SYSTEMS_FOR_PC_PORTS if x != orig.get("system")]
            found = {}
            for cand in cands:                       # most specific name first, searched on every console
                for system in systems:
                    found = self.libretro_art(system, "", cand)
                    if found:
                        break
                if found:
                    break
            if found:
                extra["lr_match"] = found.pop("match", None)
                art.update({k: v for k, v in found.items() if k not in art})
        if cfg.get("steamgriddb_key") and (need_art or not g.get("hero") or not g.get("logo")):
            for k, v in self.sgdb(cfg["steamgriddb_key"], g["title"]).items():
                if force or k not in art or not appid:
                    art[k] = v
        if (need_info and not info.get("description")) or (need_art and not art.get("cover")):
            otitle = (extra.get("original") or {}).get("title")
            w = self.wikipedia(([otitle] if otitle else []) + titles, g.get("platform") or "PC")
            if w.get("description") and not info.get("description"):
                info["description"] = w["description"]
            if w.get("cover") and not art.get("cover"):
                art["cover"] = w["cover"]

        wiki_tried = bool(need_info and not appid) or bool(need_art and not art.get("cover"))
        extra["art_source"] = ("steam:" + str(appid)) if appid else ("libretro" if extra.get("lr_match") else extra.get("art_source"))
        upd = {}
        for k in ("description", "developer", "publisher", "release", "genres", "steam_appid"):
            if info.get(k) and k not in locked and (force or not g.get(k)):
                upd[k] = info[k]
        if info.get("title") and info["title"] != orig_title:
            upd["title"] = info["title"]
        steam_new = None
        for kind in ("cover", "hero", "logo"):
            if kind in locked or (g.get(kind) and not force and (not str(g[kind]).startswith("http"))):
                continue
            src = art.get(kind) or g.get(kind)
            if kind == "cover" and art.get("cover", "").endswith("_2x.jpg"):
                p = self.fetch_image(art["cover"], g["id"], kind) or self.fetch_image(art["cover"].replace("_2x", ""), g["id"], kind)
            else:
                p = self.fetch_image(src, g["id"], kind) if src else None
            if not p and appid and kind in ("cover", "hero", "logo") and str(src or "").startswith("https://cdn.cloudflare.steamstatic.com"):
                if steam_new is None:
                    steam_new = self.steam_assets(appid)
                if steam_new.get(kind):
                    p = self.fetch_image(steam_new[kind], g["id"], kind)
            if kind == "cover" and not p and not wiki_tried:
                w = self.wikipedia(titles, g.get("platform") or "PC")
                wiki_tried = True
                if w.get("cover"):
                    p = self.fetch_image(w["cover"], g["id"], kind)
                    extra["art_source"] = "wikipedia"
            header_ok = g["source"] in ("steam", "heroic", "lutris") or bool(appid)
            if kind == "cover" and not p and extra.get("header") and header_ok:
                p = self.fetch_image(extra["header"], g["id"], "header")      # last resort: wide banner
            if kind == "hero" and not p and art.get("hero2"):
                p = self.fetch_image(art["hero2"], g["id"], "hero")
            if p:
                upd[kind] = p
        cur = self.db.get(g["id"])          # keep what other parts of Gameshelf saved while we were busy
        fresh = json.loads((cur or {}).get("extra") or "{}")
        for k in ("protondb", "hltb", "size", "news", "rating", "notes", "fixes", "perf", "proton", "proton_auto", "last_exit",
                  "nongame_checked", "auto_hidden", "features_manual", "kids_ok", "kids_hidden", "ps2_widescreen", "dup_ok",
                  "plan_hours", "share_hide",
                  "prefix", "args", "backup", "gh_repo", "gh_tag", "status"):
            if k in fresh:
                extra[k] = fresh[k]
        upd["extra"] = json.dumps(extra)
        upd["meta"] = "done" if (upd.get("cover") or g.get("cover")) else "notfound"
        self.db.update(g["id"], **upd)

    def run(self):
        while True:
            todo = self.db.all("meta='pending' ORDER BY installed DESC, last_played DESC LIMIT 1")
            if not todo:
                self.current = ""
                self.wake.wait(60)
                self.wake.clear()
                continue
            g = todo[0]
            self.current = g["title"]
            try:
                self.enrich(g, force=bool(json.loads(g.get("extra") or "{}").get("force_refresh")))
                if json.loads(self.db.get(g["id"]).get("extra") or "{}").pop("force_refresh", None):
                    ex = json.loads(self.db.get(g["id"])["extra"]); ex.pop("force_refresh", None)
                    self.db.update(g["id"], extra=json.dumps(ex))
            except Exception as e:  # noqa: BLE001
                report("metadata error for", g["title"], e)
                self.db.update(g["id"], meta="error")
