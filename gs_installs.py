"""Gameshelf: Installing and updating games: recomps, GitHub projects, Heroic installs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (
    CACHE_DIR,
    clean_rom_title,
    github,
    HOME,
    http_get,
    load_config,
    PLATFORMS,
    similar,
    update_config,
    warn,
)
from gs_db import (set_extra)
from gs_sources import (_jload, find_launch_candidates, heroic_roots)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher
    from gs_sources import Library


# =========================================================================== #
# 3. Recomp / GitHub-project updater
# =========================================================================== #
def guess_repo(folder_name: str) -> str | None:
    m = re.match(r"^gh-([A-Za-z0-9-]+?)-(.+)$", folder_name)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return None


def gh_api(path: str):
    return github(path)


def pick_asset(assets: list[dict], current_file: str) -> dict | None:
    def score(a):
        n = a["name"].lower()
        if re.search(r"(windows|win64|win32|\.exe$|macos|darwin|osx|\.dmg$|arm64|aarch64|\.sha256|\.sig$|source|\.flatpak$|\.deb$|\.rpm$|\.msi$|\.apk$)", n):
            return -1
        sc = 0
        if "linux" in n: sc += 5
        if "x86_64" in n or "amd64" in n or "x64" in n: sc += 3
        if n.endswith(".appimage"): sc += 12 if current_file.lower().endswith(".appimage") else 2
        if n.endswith((".tar.gz", ".tgz", ".tar.xz", ".zip")): sc += 3
        if "steamdeck" in n or "steam-deck" in n: sc += 1
        return sc
    ok = [a for a in assets if score(a) > 0]
    return max(ok, key=score) if ok else None


def check_project_update(g: dict) -> dict:
    extra = json.loads(g.get("extra") or "{}")
    repo = extra.get("gh_repo") or guess_repo(Path(g.get("path") or "").name)
    if not repo:
        return {"repo": None}
    try:
        rel = gh_api(f"repos/{repo}/releases/latest")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"repo": repo, "latest": None, "current": extra.get("gh_tag"), "update": False, "note": "no releases yet"}
        raise
    asset = pick_asset(rel.get("assets", []), json.loads(g.get("launch") or "{}").get("file", ""))
    cur = extra.get("gh_tag")
    return {"repo": repo, "latest": rel.get("tag_name"), "current": cur, "asset": asset and asset["name"],
            "asset_url": asset and asset["browser_download_url"], "notes": (rel.get("body") or "")[:1500],
            "update": bool(asset) and rel.get("tag_name") != cur}


BACKUPS = ".gameshelf-backups"        # next to the games: copies of the versions before each update


def old_backups(db: "DB") -> list[dict]:
    """Copies of a game's folder from before earlier updates. The newest one of each game is kept."""
    parents = {Path(g["path"]).parent for g in db.all() if g.get("path") and g["source"] in ("folder", "manual")}
    out = []
    for d in sorted({p / BACKUPS for p in parents if (p / BACKUPS).is_dir()}):
        by: dict[str, list] = {}
        for b in d.iterdir():
            m = re.fullmatch(r"(.+)-(\d{9,11})", b.name)
            if m and b.is_dir() and not b.is_symlink():
                by.setdefault(m.group(1), []).append((int(m.group(2)), b))
        for name, lst in by.items():
            for t, b in sorted(lst, reverse=True)[1:]:
                out.append({"kind": "Old version backup", "title": f"{name} ({time.strftime('%Y-%m-%d', time.localtime(t))})",
                            "path": str(b), "warn": False, "store": "Gameshelf"})
    return out


def install_project_update(db: "DB", g: dict) -> str:
    info = check_project_update(g)
    if not info.get("asset_url"):
        raise RuntimeError("No Linux download found in that project's latest release.")
    folder = Path(g["path"])
    data = http_get(info["asset_url"], timeout=600, raw=True)      # first, so a failed download leaves nothing behind
    backup = folder.parent / BACKUPS / f"{folder.name}-{int(time.time())}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["cp", "-a", "--reflink=auto", str(folder), str(backup)], capture_output=True, text=True)   # (Btrfs: takes no extra space)
    if r.returncode != 0:
        shutil.rmtree(backup, ignore_errors=True)
        raise RuntimeError("Couldn't back up the current version, so nothing was changed: " + (r.stderr.strip()[-200:] or "unknown error"))
    asset = info["asset"]
    if asset.lower().endswith(".appimage"):       # keep the file name the game starts with
        cur = json.loads(g.get("launch") or "{}").get("file", "")
        if cur.lower().endswith(".appimage") and Path(cur).parent == folder:
            asset = Path(cur).name
    try:
        extract_download(data, asset, folder)
    except Exception as e:
        # what's missing or half replaced comes back from the copy; files the game added stay
        ok = subprocess.run(["cp", "-a", "--reflink=auto", "--remove-destination", f"{backup}/.", str(folder)], capture_output=True).returncode == 0
        raise RuntimeError(f"The update couldn't be installed ({e}). " + ("The version you had is back." if ok else
                           f"The version you had is in {backup}.")) from e
    set_extra(db, g["id"], gh_tag=info["latest"], gh_repo=info["repo"],
              candidates=[c["path"] for c in find_launch_candidates(folder)[:12]])
    return f"Updated to {info['latest']} (old version backed up in {backup.parent.name})"


# ---------- recomp finder ----------
RECOMP_CATALOG = [   # (GitHub repo, name, the games it plays, console id)
    ("Zelda64Recomp/Zelda64Recomp", "Zelda 64: Recompiled", ["The Legend of Zelda: Majora's Mask"], "n64"),
    ("HarbourMasters/2ship2harkinian", "2 Ship 2 Harkinian", ["The Legend of Zelda: Majora's Mask"], "n64"),
    ("HarbourMasters/Shipwright", "Ship of Harkinian", ["The Legend of Zelda: Ocarina of Time"], "n64"),
    ("HarbourMasters/Starship", "Starship", ["Star Fox 64"], "n64"),
    ("HarbourMasters/SpaghettiKart", "SpaghettiKart", ["Mario Kart 64"], "n64"),
    ("coop-deluxe/sm64coopdx", "sm64coopdx", ["Super Mario 64"], "n64"),
    ("fgsfdsfgs/perfect_dark", "Perfect Dark (PC port)", ["Perfect Dark"], "n64"),
    ("open-goal/launcher", "OpenGOAL", ["Jak and Daxter: The Precursor Legacy", "Jak II", "Jak 3"], "ps2"),
    ("hedge-dev/UnleashedRecomp", "Unleashed Recompiled", ["Sonic Unleashed"], "x360"),
]
RECOMP_JOBS: dict[str, dict] = {}


def recomp_base() -> Path:
    for f in load_config().get("folders", []):
        if f.get("type") == "games" and re.search(r"recomp|port", f.get("path", ""), re.I):
            return Path(os.path.expanduser(f["path"]))
    return HOME / "Games" / "Recomp Library"


def find_recomps(db: "DB") -> list[dict]:
    allg = db.all()
    roms = [g for g in allg if g["source"] == "rom"]
    have_repos = {str(json.loads(g.get("extra") or "{}").get("gh_repo") or guess_repo(Path(g.get("path") or "").name) or "").lower() for g in allg if g.get("installed")}
    have_names = " ".join(re.sub(r"[^a-z0-9]", "", Path(g.get("path") or "").name.lower()) for g in allg if g.get("installed") and g["source"] in ("folder", "manual"))
    cache = _jload(CACHE_DIR / "recomp_releases.json", {}) or {}
    out = []
    for repo, name, plays, pid in RECOMP_CATALOG:
        installed = repo.lower() in have_repos or re.sub(r"[^a-z0-9]", "", repo.split("/")[1].lower()) in have_names
        owned = []
        for g in roms:
            ex = json.loads(g.get("extra") or "{}")
            if ex.get("pid") != pid:
                continue
            if any(similar(clean_rom_title(g["title"]), p) >= 0.86 for p in plays):
                owned.append(g)
        if not owned:
            continue
        rel = cache.get(repo)
        if not rel or time.time() - rel.get("t", 0) > 86400:
            try:
                r = gh_api(f"repos/{repo}/releases/latest")
                a = pick_asset(r.get("assets", []), "")
                rel = {"t": int(time.time()), "tag": r.get("tag_name"), "asset": a and a["name"], "url": a and a["browser_download_url"],
                       "size": a and a.get("size")}
            except Exception as e:  # noqa: BLE001
                warn(f"recomp-release-{repo}", f"couldn't check {repo} for a new release:", repr(e))
                rel = {"t": int(time.time()) - 86400 + 3600, "error": str(e)}
            cache[repo] = rel
        out.append({"repo": repo, "name": name, "plays": plays[0], "platform": PLATFORMS[pid][0], "installed": installed,
                    "roms": [{"id": g["id"], "title": g["title"], "file": json.loads(g.get("launch") or "{}").get("file")} for g in owned[:3]],
                    "tag": rel.get("tag"), "asset": rel.get("asset"), "size": rel.get("size"),
                    "available": bool(rel.get("url")), "error": rel.get("error"), "job": RECOMP_JOBS.get(repo)})
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "recomp_releases.json").write_text(json.dumps(cache))
    return out


def _leaves(m) -> bool:
    """Does this link in a .tar point outside the folder it's unpacked in?"""
    to = os.path.normpath(os.path.join(os.path.dirname(m.name), m.linkname))
    return m.linkname.startswith("/") or to == ".." or to.startswith("../")


def lay_over(src: Path, folder: Path):
    """Put a new version's files over the old one's. Links are replaced (never written through), and each file is
    swapped in whole."""
    for d, dirs, files in os.walk(src):
        to = folder / os.path.relpath(d, src)
        if to.is_symlink() or (to.exists() and not to.is_dir()):
            to.unlink()
        to.mkdir(parents=True, exist_ok=True)
        for n in [*files, *(x for x in dirs if os.path.islink(os.path.join(d, x)))]:
            a, b, part = Path(d) / n, to / n, to / f".{n}.gameshelf-part"
            part.unlink(missing_ok=True)
            if a.is_symlink():
                os.symlink(os.readlink(a), part)
            else:
                shutil.copy2(a, part)
            if b.is_dir() and not b.is_symlink():
                shutil.rmtree(b)
            os.replace(part, b)


def extract_download(data: bytes, asset: str, folder: Path):
    import tarfile
    import tempfile
    import zipfile
    folder.mkdir(parents=True, exist_ok=True)
    name = asset.lower()
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / asset
        f.write_bytes(data)
        if name.endswith(".appimage"):
            shutil.copy2(f, folder / asset)
            os.chmod(folder / asset, 0o755)
            return
        out = Path(tmp) / "x"
        if name.endswith(".zip"):
            with zipfile.ZipFile(f) as z:
                for n in z.namelist():
                    if n.startswith("/") or ".." in Path(n).parts:
                        raise RuntimeError("unsafe file in download")
                z.extractall(out)
                for info in z.infolist():      # zip loses the 'executable' bit unless we put it back
                    mode = (info.external_attr >> 16) & 0o777
                    if mode & 0o111:
                        os.chmod(out / info.filename, mode)
        else:
            with tarfile.open(f) as t:
                for m in t.getmembers():
                    if m.name.startswith("/") or ".." in Path(m.name).parts or m.islnk() or m.isdev() or (m.issym() and _leaves(m)):
                        raise RuntimeError("unsafe file in download")
                if hasattr(tarfile, "data_filter"):
                    t.extractall(out, filter="data")
                else:
                    t.extractall(out)
        kids = list(out.iterdir())
        src = kids[0] if len(kids) == 1 and kids[0].is_dir() else out
        lay_over(src, folder)


def install_recomp(db: "DB", lib: "Library", launcher: "Launcher", repo: str):
    item = next((x for x in find_recomps(db) if x["repo"] == repo), None)
    if not item or not item["available"]:
        raise RuntimeError("No Linux download is available for that project right now.")
    rel = (_jload(CACHE_DIR / "recomp_releases.json", {}) or {}).get(repo) or {}
    owner, name = repo.split("/")
    folder = recomp_base() / f"gh-{owner}-{name}"
    RECOMP_JOBS[repo] = {"state": "downloading", "t": time.time()}

    def run():
        try:
            data = http_get(rel["url"], timeout=1800, raw=True)
            RECOMP_JOBS[repo] = {"state": "installing", "t": time.time()}
            extract_download(data, rel["asset"], folder)
            cfg = load_config()
            if not any(os.path.realpath(os.path.expanduser(f.get("path", ""))) == os.path.realpath(recomp_base()) for f in cfg.get("folders", [])):
                update_config(folders=cfg.get("folders", []) + [{"path": str(recomp_base()), "type": "games"}])
            lib.scan()
            for g in db.all("source='folder'"):
                if Path(g.get("path") or "") == folder:
                    set_extra(db, g["id"], gh_repo=repo, gh_tag=rel.get("tag"))
            RECOMP_JOBS[repo] = {"state": "done", "t": time.time()}
            rom = item["roms"][0]["file"] if item["roms"] else None
            launcher.note(f"Installed {item['name']}. The first time it starts it'll ask for your {item['plays']} ROM"
                          + (f": {rom}" if rom else "") + ".")
        except Exception as e:  # noqa: BLE001
            RECOMP_JOBS[repo] = {"state": "failed", "t": time.time(), "error": str(e)}
            launcher.note(f"Couldn't install {item['name']}: {e}")
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "folder": str(folder)}


# ---------- Heroic installs ----------
def heroic_install(lib: "Library", g: dict):
    if g["source"] != "heroic":
        raise RuntimeError("That isn't a Heroic game")
    runner, app = g["id"].split(":", 2)[1:]
    url = f"heroic://launch?appName={urllib.parse.quote(app)}&runner={runner}"
    roots = heroic_roots()
    fp = any(f for _, f in roots)
    cmd = ["flatpak", "run", "com.heroicgameslauncher.hgl", url] if fp else (["heroic", url] if shutil.which("heroic") else ["xdg-open", url])
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def watch():       # pick the game up as soon as Heroic finishes installing it
        for wait in (120, 180, 300, 300, 600, 600, 900):
            time.sleep(wait)
            lib.scan()
            cur = lib.db.get(g["id"])
            if cur and cur.get("installed"):
                return
    threading.Thread(target=watch, daemon=True).start()
    return {"ok": True}
