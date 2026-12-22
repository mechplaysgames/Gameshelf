"""Gameshelf: Disc check: are your PS1, PS2 and PS3 game files good copies?

PS1 and PS2 images are compared with Redump's list of verified discs (as kept by the libretro project). PS3 copies that
play in RPCS3 are decrypted, so they never match Redump's encrypted ones: for those it only checks that nothing is missing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (CACHE_DIR, http_get, log)
from gs_db import (set_extra)

if TYPE_CHECKING:
    from gs_db import DB

DATS = {"ps1": "Sony - PlayStation", "ps2": "Sony - PlayStation 2"}
DAT_URL = "https://raw.githubusercontent.com/libretro/libretro-database/master/metadat/redump/"
MAX_AGE = 30 * 86400
CHUNK = 4 << 20
ROM = re.compile(r'rom \( name "(.*?)" size (\d+) crc \w+ md5 (\w{32}) sha1 (\w{40})(?: serial "([^"]*)")?')


class Stopped(Exception):
    pass


def load_dat(platform: str) -> dict:
    """{"sha1": {sha1: name}, "serial": {serial: {(size, name)}}} - downloaded once a month."""
    f = CACHE_DIR / "redump" / f"{platform}.dat"
    if not f.exists() or time.time() - f.stat().st_mtime > MAX_AGE:
        try:
            data = http_get(DAT_URL + DATS[platform].replace(" ", "%20") + ".dat", timeout=90, raw=True)
            if data.count(b"rom ( name") < 100:
                raise RuntimeError("the list of good discs came back empty")
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(f)
        except Exception as e:  # noqa: BLE001
            if not f.exists():
                raise
            log("disc check: using the list from before:", repr(e))
    by_sha, by_serial = {}, {}
    for name, size, _md5, sha, serial in ROM.findall(f.read_text(encoding="utf-8", errors="replace")):
        name = re.sub(r"\.(bin|iso)$", "", name)
        by_sha[sha.lower()] = name
        if serial:
            by_serial.setdefault(re.sub(r"[^A-Z0-9]", "", serial.upper())[:9], set()).add((int(size), name))
    return {"sha1": by_sha, "serial": by_serial}


def first_track(path: Path) -> tuple[Path, int | None]:
    """(file, bytes of it that are the disc's data track; None = all of it). Redump lists each track by itself, so a disc
    kept as one .bin with its music tracks is only compared up to where the second track starts."""
    if path.suffix.lower() != ".cue":
        cue = path.with_suffix(".cue")
        if path.suffix.lower() != ".bin" or not cue.exists():
            return path, None
        path = cue
    files, cur = [], None
    for ln in path.read_text(errors="replace").splitlines():
        if m := re.match(r'\s*FILE\s+(?:"([^"]+)"|(\S+))', ln, re.I):
            cur = {"file": path.parent / (m.group(1) or m.group(2)), "tracks": []}
            files.append(cur)
        elif cur and re.match(r"\s*TRACK\s", ln, re.I):
            cur["tracks"].append({})
        elif cur and cur["tracks"] and (m := re.match(r"\s*INDEX\s+(\d+)\s+(\d+):(\d+):(\d+)", ln, re.I)):
            cur["tracks"][-1][int(m.group(1))] = (int(m.group(2)) * 60 + int(m.group(3))) * 75 + int(m.group(4))
    if not files:
        return path, None
    second = files[0]["tracks"][1] if len(files[0]["tracks"]) > 1 else None
    if second:
        return files[0]["file"], second.get(0, second.get(1, 0)) * 2352 or None
    return files[0]["file"], None


def chd_header(p: Path) -> dict | None:
    with open(p, "rb") as f:
        h = f.read(124)
    if len(h) < 124 or h[:8] != b"MComprHD" or struct.unpack(">I", h[12:16])[0] != 5:
        return None
    return {"unit": struct.unpack(">I", h[60:64])[0], "sha1": h[64:84].hex()}


def iso_shortfall(p: Path) -> int | None:
    """Bytes missing at the end of an ISO, by the size it says it should be. None = not an ISO we can read."""
    with open(p, "rb") as f:
        f.seek(16 * 2048)
        d = f.read(2048)
    if len(d) < 2048 or d[1:6] != b"CD001":
        return None
    want = struct.unpack("<I", d[80:84])[0] * struct.unpack("<H", d[128:130])[0]
    return max(0, want - p.stat().st_size)


def mb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{max(1, round(n / 1e6))} MB"


def check_file(platform: str, path: str, serial: str | None = None, dat: dict | None = None, tick=lambda n: None) -> dict:
    """{"state": good / intact / bad / unknown, "text": ...} for one disc."""
    p = Path(path)
    if p.suffix.lower() == ".chd":
        h = chd_header(p)
        if not h:
            return {"state": "bad", "text": "This isn't a complete CHD file."}
        name = (dat or {}).get("sha1", {}).get(h["sha1"]) if h["unit"] == 2048 else None
        tool = shutil.which("chdman")
        if not tool:
            return ({"state": "intact", "text": f"Made from a verified copy: {name}. (Install chdman to also check that the file isn't damaged.)"}
                    if name else {"state": "unknown", "text": "Checking CHD files needs chdman (part of MAME tools), which isn't installed."})
        if subprocess.run([tool, "verify", "-i", str(p)], capture_output=True).returncode != 0:
            return {"state": "bad", "text": "The file is damaged: its own checksum doesn't match."}
        return ({"state": "good", "text": f"Matches a verified disc: {name}"} if name
                else {"state": "intact", "text": "The file isn't damaged. (CHD files of CDs can't be compared with Redump's list.)"})
    if platform == "ps3":
        if p.is_dir():
            root = p / "PS3_GAME" if (p / "PS3_GAME").is_dir() else p
            missing = [n for n in ("PARAM.SFO", "USRDIR/EBOOT.BIN") if not (root / n).is_file()]
            return ({"state": "bad", "text": "Missing " + " and ".join(missing)} if missing
                    else {"state": "intact", "text": "The files the game needs to start are there. (Decrypted PS3 games can't be compared with Redump's list.)"})
        if p.suffix.lower() != ".iso":
            return {"state": "unknown", "text": f"Gameshelf can't check {p.suffix or 'this kind of'} files."}
        miss = iso_shortfall(p)
        if miss is None:
            return {"state": "bad", "text": "This doesn't look like a PS3 disc image."}
        return ({"state": "bad", "text": f"Incomplete: about {mb(miss)} is missing from the end."} if miss
                else {"state": "intact", "text": "The image is complete. (Decrypted PS3 games can't be compared with Redump's list.)"})
    f, limit = first_track(p)
    if f.suffix.lower() not in (".iso", ".bin", ".img"):
        return {"state": "unknown", "text": f"Gameshelf can't check {f.suffix or 'this kind of'} files."}
    if not f.is_file():
        return {"state": "bad", "text": f"{f.name} is missing."}
    size = min(limit or f.stat().st_size, f.stat().st_size)
    h, left = hashlib.sha1(), size
    with open(f, "rb") as fh:
        while left > 0:
            b = fh.read(min(CHUNK, left))
            if not b:
                break
            h.update(b)
            left -= len(b)
            tick(len(b))
    name = (dat or {}).get("sha1", {}).get(h.hexdigest())
    if name:
        return {"state": "good", "text": f"Matches a verified disc: {name}"}
    known = (dat or {}).get("serial", {}).get(re.sub(r"[^A-Z0-9]", "", (serial or "").upper())[:9]) or set()
    sizes = {s for s, _n in known}
    if f.suffix.lower() == ".iso" and (miss := iso_shortfall(f)):
        return {"state": "bad", "text": f"Incomplete: about {mb(miss)} is missing from the end."}
    if sizes and size in sizes:
        return {"state": "bad", "text": "The right size, but the contents differ from the verified disc: it was patched (a translation or widescreen "
                                        "patch, say) or it's damaged."}
    if sizes and size % 2048 == 0 and any(s // 2352 * 2048 == size for s in sizes if s % 2352 == 0):
        return {"state": "unknown", "text": "A CD turned into an ISO: it's complete, but can't be compared with the original disc."}
    if sizes and size < min(sizes):
        return {"state": "bad", "text": f"{mb(min(sizes) - size)} smaller than the verified disc: incomplete, or shrunk on purpose."}
    return {"state": "unknown", "text": "Not in Redump's list: a changed, converted or homebrew copy. It may still play fine."}


class Checker:
    """Checks games one at a time in the background."""

    def __init__(self, db: "DB"):
        self.db = db
        self.lock = threading.Lock()
        self.queue: list[str] = []
        self.now: dict = {}
        self.thread: threading.Thread | None = None
        self.stop_ev = threading.Event()

    @staticmethod
    def discs(g: dict) -> tuple[str | None, list[str]]:
        L = json.loads(g.get("launch") or "{}")
        if L.get("type") != "rom" or L.get("platform") not in ("ps1", "ps2", "ps3"):
            return None, []
        return L["platform"], L.get("discs") or [L.get("file")]

    def games(self) -> list[dict]:
        return [g for g in self.db.all("source IN ('rom', 'manual') AND installed=1 AND hidden=0") if self.discs(g)[0]]

    def add(self, ids: list[str]):
        with self.lock:
            self.stop_ev.clear()
            self.queue += [i for i in ids if i not in self.queue and i != self.now.get("id")]
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, daemon=True, name="disc-check")
                self.thread.start()

    def stop(self):
        with self.lock:
            self.queue.clear()
            self.stop_ev.set()

    def run(self):
        dats: dict = {}
        while True:
            with self.lock:
                if not self.queue:
                    self.now, self.thread = {}, None
                    return
                gid = self.queue.pop(0)
                self.now = {"id": gid, "done": 0, "total": 0, "title": ""}
            g = self.db.get(gid)
            if not g:
                continue
            try:
                res = self.check(g, dats)
            except Stopped:
                continue
            except Exception as e:  # noqa: BLE001
                log("disc check:", g["title"], repr(e))
                res = {"state": "error", "text": f"Couldn't check it: {e}"}
            set_extra(self.db, gid, disc_check={**res, "time": int(time.time())})

    def check(self, g: dict, dats: dict) -> dict:
        plat, files = self.discs(g)
        if not plat:
            return {"state": "unknown", "text": "Only PlayStation 1, 2 and 3 games can be checked."}
        if plat in DATS and plat not in dats:
            dats[plat] = load_dat(plat)
        from gs_emu import read_disc_id  # noqa: PLC0415
        self.now.update(title=g["title"], total=sum(os.path.getsize(first_track(Path(f))[0]) for f in files
                                                    if plat != "ps3" and Path(f).is_file() and first_track(Path(f))[0].is_file()
                                                    and Path(f).suffix.lower() != ".chd"))

        def tick(n):
            if self.stop_ev.is_set():
                raise Stopped
            self.now["done"] = self.now.get("done", 0) + n
        res = []
        for f in files:
            did = read_disc_id(plat, f) or (json.loads(g.get("extra") or "{}").get("disc") if len(files) == 1 else None) or {}
            res.append(check_file(plat, f, did.get("serial"), dats.get(plat), tick))
        if len(res) == 1:
            return res[0]
        order = ["bad", "unknown", "intact", "good"]
        worst = min(res, key=lambda r: order.index(r["state"]))["state"]
        return {"state": worst, "text": "\n".join(f"Disc {i}: {r['text']}" for i, r in enumerate(res, 1))}

    def report(self) -> dict:
        rows = []
        for g in self.games():
            r = json.loads(g.get("extra") or "{}").get("disc_check")
            rows.append({"id": g["id"], "title": g["title"], "platform": g["platform"], "result": r})
        rows.sort(key=lambda r: ({"bad": 0, "error": 1, "unknown": 2, None: 3, "intact": 4, "good": 5}[(r["result"] or {}).get("state")], r["title"].lower()))
        return {"games": rows, "now": self.now, "waiting": len(self.queue)}
