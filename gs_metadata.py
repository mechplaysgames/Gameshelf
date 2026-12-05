"""Gameshelf: Covers, artwork and descriptions; Proton fixes and version selection."""

from __future__ import annotations

from pathlib import Path
import difflib
import json
import re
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
    parse_vdf_text,
    PLATFORMS,
    sequel_numbers,
    similar,
)
from gs_identify import (clean_company, identify_folder, identify_rom)
from gs_sources import (fill_steam_store_cache, steam_roots, steam_store_cache, strip_html)

if TYPE_CHECKING:
    from gs_db import DB


# =========================================================================== #
# Metadata: covers, artwork, descriptions
# =========================================================================== #
class Metadata(threading.Thread):
    """Fills in missing covers / art / info in the background, politely."""

    def __init__(self, db: DB):
        super().__init__(daemon=True)
        self.db = db
        self.wake = threading.Event()
        self.libretro_index: dict[str, list[str]] = {}
        self.current = ""

    # ---------- image cache ----------
    def fetch_image(self, url: str, gid: str, kind: str) -> str | None:
        if not url:
            return None
        if not url.startswith("http"):
            return url if Path(url).exists() else None
        d = CACHE_DIR / "img"
        d.mkdir(parents=True, exist_ok=True)
        ext = ".png" if url.lower().split("?")[0].endswith(".png") else ".jpg"
        dest = d / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[:80] + f"_{kind}{ext}")
        try:
            data = http_get(url, timeout=20, raw=True)
            if len(data) < 1000:
                return None
            dest.write_bytes(data)
            return str(dest)
        except Exception:  # noqa: BLE001
            return None

    # ---------- Steam store ----------
    def steam_search(self, title: str) -> list[dict]:
        q = urllib.parse.quote(re.sub(r"[™®©]", "", title))
        try:
            d = http_get(f"https://store.steampowered.com/api/storesearch/?term={q}&cc=us&l=english", timeout=12)
        except Exception:  # noqa: BLE001
            return []
        return [i for i in d.get("items", []) if i.get("type") in ("app", "game", None)]

    def steam_match(self, title: str) -> str | None:
        n = norm(title)
        if len(n) < 6:            # 'ctr', 'dao' ... far too ambiguous to search Steam with
            return None
        need = 1.0 if " " not in n else 0.92
        best, score = None, 0.0
        for it in self.steam_search(title)[:10]:
            s = similar(title, it.get("name", ""))
            if s > score:
                best, score = str(it.get("id")), s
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

    def steam_details(self, appid: str) -> dict:
        try:
            d = http_get(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english", timeout=15)
            return (d.get(str(appid)) or {}).get("data") or {}
        except Exception:  # noqa: BLE001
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
                root = http_get(f"{api}/master", timeout=20, headers={"Accept": "application/vnd.github+json"})
                sha = next(t["sha"] for t in root["tree"] if t["path"] == "Named_Boxarts")
                sub = http_get(f"{api}/{sha}", timeout=60, headers={"Accept": "application/vnd.github+json"})
                names = sorted(t["path"][:-4] for t in sub["tree"] if t["path"].lower().endswith(".png"))
                if names:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(json.dumps(names))
            except Exception as e:  # noqa: BLE001
                log("libretro index failed for", system, e)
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
                if not nn or nn[:2] != base[:2]:
                    continue
                if sequel_numbers(clean_rom_title(cand)) != sequel_numbers(clean_rom_title(n)):
                    continue                      # never match a different entry in a series
                raw = difflib.SequenceMatcher(None, base, nn).ratio()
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
    def sgdb(self, key: str, title: str) -> dict:
        hdr = {"Authorization": f"Bearer {key}"}
        try:
            s = http_get(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(title)}", headers=hdr)
            hits = s.get("data") or []
            if not hits:
                return {}
            gid = max(hits[:5], key=lambda h: similar(title, h.get("name", "")))["id"]
            out = {}
            for kind, path in (("cover", f"grids/game/{gid}?dimensions=600x900"), ("hero", f"heroes/game/{gid}"),
                               ("logo", f"logos/game/{gid}")):
                d = http_get(f"https://www.steamgriddb.com/api/v2/{path}", headers=hdr).get("data") or []
                if d:
                    out[kind] = d[0]["url"]
            return out
        except Exception:  # noqa: BLE001
            return {}

    # ---------- Wikipedia (descriptions for anything) ----------
    def wikipedia(self, titles: list[str], platform: str) -> dict:
        """Description + box art from the game's Wikipedia article."""
        for title in titles[:3]:
            try:
                q = urllib.parse.quote(f"{title} {platform if platform != 'PC' else ''} video game")
                s = http_get(f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&format=json&srlimit=5")
                for hit in s.get("query", {}).get("search", []):
                    if similar(title, re.sub(r"\s*\(.*\)$", "", hit["title"])) < 0.88:
                        continue
                    d = http_get("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(hit["title"].replace(" ", "_")))
                    ext = d.get("extract", "")
                    if not re.search(r"\b(video )?game\b", (d.get("description", "") + " " + ext), re.I):
                        continue
                    img = (d.get("originalimage") or d.get("thumbnail") or {}).get("source")
                    out = {"description": ext}
                    if img and not img.lower().split("?")[0].endswith(".svg"):
                        out["cover"] = img
                    return out
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)
        return {}

    # ---------- main per-game routine ----------
    def enrich(self, g: dict, force=False):
        from gs_extras import steam_features  # noqa: PLC0415 (avoid import cycle)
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
                log("folder id failed for", g["title"], e)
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
                log("rom id failed for", g["title"], e)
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
        for kind in ("cover", "hero", "logo"):
            if kind in locked or (g.get(kind) and not force and (not str(g[kind]).startswith("http"))):
                continue
            src = art.get(kind) or g.get(kind)
            if kind == "cover" and art.get("cover", "").endswith("_2x.jpg"):
                p = self.fetch_image(art["cover"], g["id"], kind) or self.fetch_image(art["cover"].replace("_2x", ""), g["id"], kind)
            else:
                p = self.fetch_image(src, g["id"], kind) if src else None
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
                log("metadata error for", g["title"], e)
                self.db.update(g["id"], meta="error")


# =========================================================================== #
# Proton: per-game fixes (umu GAMEID) and automatic version selection
# =========================================================================== #
def installed_protons() -> list[tuple[str, str]]:
    """[(display name, PROTONPATH value)] best-first. Names umu understands are downloaded on demand."""
    out = [("GE-Proton (latest)", "GE-Proton"), ("UMU-Proton (latest)", "UMU-Latest")]
    found = []
    for root in steam_roots():
        libs = [root / "steamapps"]
        lf = root / "steamapps/libraryfolders.vdf"
        if lf.exists():
            try:
                libs += [Path(v["path"]) / "steamapps" for v in parse_vdf_text(lf.read_text(errors="ignore"))
                         .get("libraryfolders", {}).values() if isinstance(v, dict) and v.get("path")]
            except OSError:
                pass
        for lib in libs:
            for d in (lib / "common").glob("Proton*"):
                if (d / "proton").exists():
                    found.append((d.name, str(d)))
        for d in (root / "compatibilitytools.d").glob("*"):
            if (d / "proton").exists():
                found.append((d.name, str(d)))
    for d in (HOME / ".local/share/umu/compatibilitytools").glob("*") if (HOME / ".local/share/umu/compatibilitytools").is_dir() else []:
        if (d / "proton").exists():
            found.append((d.name, str(d)))

    def rank(item):
        n = item[0].lower()
        if "experimental" in n:
            return (0, 0)
        if "hotfix" in n:
            return (3, 0)
        nums = [int(x) for x in re.findall(r"\d+", n)] or [0]
        return (1 if "ge" not in n else 2, -nums[0], -(nums[1] if len(nums) > 1 else 0))
    seen = set()
    for name, path in sorted(found, key=rank):
        if name not in seen:
            seen.add(name); out.append((name, path))
    return out


class UmuDB:
    """umu-database: maps games from GOG / Epic / Amazon / etc. to the GAMEID that umu's per-game fixes use."""
    URL = "https://raw.githubusercontent.com/Open-Wine-Components/umu-database/main/umu-database.csv"

    def __init__(self):
        self.rows: list[dict] = []
        self.loaded = 0.0

    def load(self):
        if self.rows and time.time() - self.loaded < 86400:
            return
        import csv
        import io
        cache = CACHE_DIR / "umu-database.csv"
        text = ""
        if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
            text = cache.read_text(errors="ignore")
        else:
            try:
                text = http_get(self.URL, timeout=20, raw=True).decode("utf-8", "ignore")
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(text)
            except Exception as e:  # noqa: BLE001
                log("umu-database download failed:", e)
                text = cache.read_text(errors="ignore") if cache.exists() else ""
        self.rows = [r for r in csv.DictReader(io.StringIO(text)) if r.get("UMU_ID")]
        self.loaded = time.time()

    def lookup(self, title: str, store: str = "", codename: str = "", exe: str = "") -> str | None:
        self.load()
        st = {"Epic": "egs", "GOG": "gog", "Amazon": "amazon"}.get(store, "")
        if codename and st:
            for r in self.rows:
                if r["STORE"].lower() == st and r["CODENAME"] == codename:
                    return r["UMU_ID"]
        exe_l = Path(exe).name.lower() if exe else ""
        best, score = None, 0.0
        for r in self.rows:
            if exe_l and exe_l in (r.get("EXE_STRINGS (Optional)") or "").lower():
                return r["UMU_ID"]
            sc = similar(title, r["TITLE"])
            if sc > score:
                best, score = r["UMU_ID"], sc
        return best if score >= 0.92 else None


UMUDB = UmuDB()


def umu_gameid(g: dict, exe: str = "") -> str:
    extra = json.loads(g.get("extra") or "{}")
    if extra.get("umu_id"):
        return extra["umu_id"]
    if g.get("steam_appid"):
        return f"umu-{g['steam_appid']}"   # umu applies Steam-keyed fixes from the Steam app id
    try:
        found = UMUDB.lookup(g["title"], g.get("store", ""), exe=exe)
    except Exception:  # noqa: BLE001
        found = None
    return found or "umu-default"
