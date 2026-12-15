"""Gameshelf: get each new GE-Proton before a game needs it.

Windows games use "GE-Proton (latest)". When a new GE-Proton comes out, umu downloads it (~500 MB) the next time a
game starts, and the game shows nothing until that's done - it looks frozen, and quitting it cancels the download.
umu only downloads when Steam's compatibility tools folder has no folder named exactly like the newest release
(e.g. ~/.local/share/Steam/compatibilitytools.d/GE-Proton11-19). So Gameshelf downloads the new release in the
background (resuming if interrupted), checks it against the release's SHA-512, and unpacks it there; then games start
straight away. It also tells a game page when a launch is waiting for such a download (waiting_for_proton).
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

from gs_util import CACHE_DIR, HOME, UA, github, load_config, log

REPO = "GloriousEggroll/proton-ge-custom"
COMPAT = HOME / ".local/share/Steam/compatibilitytools.d"      # where umu looks for the newest GE-Proton
DL_DIR = CACHE_DIR / "proton"
LOCK = threading.Lock()
STATE: dict = {"busy": False, "last": None, "error": None}


ARCHES = ("x86_64", "aarch64")


def pick(assets: list[dict], arch: str | None = None) -> dict | None:
    """The download for this PC's processor. Releases come as GE-Proton11-19-x86_64.tar.gz and ...-aarch64.tar.gz
    (older ones without the suffix); umu names the folder after the file: GE-Proton11-19-x86_64."""
    arch = arch or platform.machine()
    tars = [a for a in assets if a["name"].endswith(".tar.gz")]
    tar = next((a for a in tars if a["name"].endswith(f"-{arch}.tar.gz")), None) or \
        next((a for a in tars if not any(a["name"].endswith(f"-{x}.tar.gz") for x in ARCHES)), None)
    if not tar:
        return None
    stem = tar["name"][: -len(".tar.gz")]
    sha = next((a for a in assets if a["name"] == f"{stem}.sha512sum"), None)
    if not sha:
        return None
    return {"name": stem, "tar": tar["browser_download_url"], "size": tar.get("size"), "sha": sha["browser_download_url"],
            "file": tar["name"]}


def latest() -> dict | None:
    """{"name": "GE-Proton11-19-x86_64", "tar": url, "size": n, "sha": url} of the newest release, or None."""
    return pick(github(f"repos/{REPO}/releases/latest").get("assets", []))


def installed(name: str, compat: Path = COMPAT) -> bool:
    return (compat / name / "proton").exists()


def _download(url: str, dest: Path, size: int | None):
    """Download to dest, carrying on from where an earlier, interrupted download stopped."""
    have = dest.stat().st_size if dest.exists() else 0
    if size and have >= size:
        return
    hdr = {"User-Agent": UA}
    if have:
        hdr["Range"] = f"bytes={have}-"
    with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60) as r:
        mode = "ab" if have and r.status == 206 else "wb"    # the server may not resume: start over
        with open(dest, mode) as f:
            shutil.copyfileobj(r, f, 1 << 20)


def _sha512(p: Path) -> str:
    h = hashlib.sha512()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def install(rel: dict, compat: Path = COMPAT, dl_dir: Path = DL_DIR) -> bool:
    """Download, check and unpack this release where umu finds it. True if it's there now."""
    if installed(rel["name"], compat):
        return True
    dl_dir.mkdir(parents=True, exist_ok=True)
    tar = dl_dir / rel["file"]
    log(f"downloading {rel['name']} in the background, so games don't wait for it")
    _download(rel["tar"], tar, rel.get("size"))
    with urllib.request.urlopen(urllib.request.Request(rel["sha"], headers={"User-Agent": UA}), timeout=30) as r:
        want = r.read().decode(errors="replace").split()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{128}", want) or _sha512(tar) != want:
        tar.unlink(missing_ok=True)                 # damaged: start again next time
        raise RuntimeError(f"{rel['name']} didn't match its checksum - it'll be downloaded again")
    compat.mkdir(parents=True, exist_ok=True)
    tmp = compat / f".gameshelf-{rel['name']}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        subprocess.run(["tar", "-xzf", str(tar), "-C", str(tmp)], check=True, timeout=1800,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        tops = [d for d in tmp.iterdir() if (d / "proton").exists()]     # whatever the folder inside is called
        if len(tops) != 1:
            raise RuntimeError(f"{rel['name']}'s download doesn't look like Proton")
        top = tops[0]
        if installed(rel["name"], compat):            # umu got there first meanwhile
            return True
        os.replace(top, compat / rel["name"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tar.unlink(missing_ok=True)
    log(f"{rel['name']} is ready - games using GE-Proton (latest) start without waiting for it")
    return True


def prefetch() -> str:
    """Make sure the newest GE-Proton is there (run in the background). Returns what happened."""
    if load_config().get("proton_prefetch", True) is False:
        return "switched off"
    if not LOCK.acquire(blocking=False):
        return "already downloading"
    STATE["busy"] = True
    try:
        rel = latest()
        if not rel:
            return "no release found"
        if installed(rel["name"]):
            STATE.update(last=rel["name"], error=None)
            return f"{rel['name']} already there"
        install(rel)
        STATE.update(last=rel["name"], error=None)
        return f"installed {rel['name']}"
    except Exception as e:  # noqa: BLE001
        STATE["error"] = str(e)[:200]
        log("GE-Proton download:", repr(e)[:200])
        return f"failed: {e}"
    finally:
        STATE["busy"] = False
        LOCK.release()


def prefetch_in_background():
    threading.Thread(target=prefetch, daemon=True, name="ge-proton").start()


DOWNLOADING = re.compile(r"Downloading (GE-Proton[\w.-]*?)(?:-x86_64)?\.(?:tar\.gz|sha512sum)")


def waiting_for_proton(launch_log: Path) -> str | None:
    """A game that was just started and is still waiting for umu to download Proton: its name ("GE-Proton11-19")."""
    try:
        with open(launch_log, "rb") as f:
            f.seek(max(0, os.path.getsize(launch_log) - 4096))
            tail = f.read().decode(errors="replace")
    except OSError:
        return None
    lines = [ln for ln in tail.splitlines() if ln.strip()]
    if not lines:
        return None
    m = DOWNLOADING.search(lines[-1])                # still the last thing umu said: the game hasn't started yet
    return m.group(1) if m else None
