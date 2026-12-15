"""Gameshelf: small copies of covers, so the library and couch mode don't decode full-size art for every card.

A cover is shown about 160-260 px wide, but the files are 600x900 or bigger (~300 KB each). The pages ask for
/img?...&w=360 (the card's width times the screen's pixel density, rounded up to one of SIZES); Gameshelf answers
with a small JPEG it made once and keeps in ~/.cache/gameshelf/thumbs. Until a copy exists the full-size file is
sent (and the copy is made in the background).

The copies are made with whatever this PC has: Pillow, ImageMagick or ffmpeg. With none of those, the app window
makes them itself (it can draw a picture smaller) and sends them here (/api/thumb).
"""

from __future__ import annotations

import hashlib
import os
import queue
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from gs_util import CACHE_DIR, log

THUMB_DIR = CACHE_DIR / "thumbs"
SIZES = (240, 360, 480, 640)
QUALITY = 82
MAX_BYTES = 400_000            # a copy sent by the app window bigger than this isn't a thumbnail


def size_for(w) -> int | None:
    """The allowed width for a request (the next size up), or None."""
    try:
        w = int(w)
    except (TypeError, ValueError):
        return None
    return next((s for s in SIZES if w <= s), SIZES[-1]) if w > 0 else None


def path_for(src: Path, w: int) -> Path:
    """Where the copy of this file at this width lives. A changed file gets a new name (size and change time)."""
    try:
        st = src.stat()
        stamp = f"{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        stamp = "?"
    h = hashlib.sha1(f"{src}|{stamp}|{w}".encode()).hexdigest()[:24]
    return THUMB_DIR / h[:2] / f"{h}-{w}.jpg"


def existing(src: Path, w: int) -> Path | None:
    t = path_for(src, w)
    return t if t.is_file() else None


def best(src: Path, w: int) -> tuple[Path | None, bool]:
    """(the copy to send, whether it's the exact size). Until the exact size is made, the next bigger copy that exists
    is still far smaller than the original, and never blurry; a smaller one is never used."""
    t = existing(src, w)
    if t:
        return t, True
    for bigger in (s for s in SIZES if s > w):
        t = existing(src, bigger)
        if t:
            return t, False
    return None, False


_TOOL: list = []


def tool() -> str | None:
    """Which picture tool this PC has: "pillow", "magick", "convert", "ffmpeg", or None (the app window makes copies)."""
    if not _TOOL:
        found = None
        try:
            import PIL.Image  # noqa: F401, PLC0415
            found = "pillow"
        except ImportError:
            for name in ("magick", "convert", "ffmpeg"):
                if shutil.which(name):
                    found = name
                    break
        _TOOL.append(found)
    return _TOOL[0]


def make(src: Path, w: int) -> Path | None:
    """Make the small copy now (a JPEG `w` px wide). Returns its path, or None if it couldn't be made."""
    out = path_for(src, w)
    if out.is_file():
        return out
    t = tool()
    if not t or not src.is_file():
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".jpg", dir=out.parent, prefix=".part-")
    os.close(fd)
    try:
        if t == "pillow":
            from PIL import Image  # noqa: PLC0415
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((w, w * 4))
                im.save(tmp, "JPEG", quality=QUALITY)
        else:
            cmd = {"magick": [t, str(src), "-resize", f"{w}x>", "-quality", str(QUALITY), tmp],
                   "convert": [t, str(src), "-resize", f"{w}x>", "-quality", str(QUALITY), tmp],
                   # ffmpeg: never make it bigger than the original; -q:v 3 is about JPEG quality 85
                   "ffmpeg": [t, "-loglevel", "error", "-y", "-i", str(src), "-vf", f"scale='min({w},iw)':-2",
                              "-frames:v", "1", "-q:v", "3", tmp]}[t]
            nice = shutil.which("nice")
            subprocess.run(([nice, "-n", "10"] if nice else []) + cmd, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=True)
        if os.path.getsize(tmp) < 200:
            raise ValueError("empty picture")
        os.replace(tmp, out)
        return out
    except Exception as e:  # noqa: BLE001
        log(f"couldn't make a small copy of {src.name}:", repr(e)[:200])
        return None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_from_window(src: Path, w: int, data: bytes) -> Path:
    """A copy the app window made (when this PC has no picture tool)."""
    if not (data[:3] == b"\xff\xd8\xff" and 200 < len(data) <= MAX_BYTES):
        raise ValueError("not a small JPEG")
    out = path_for(src, w)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".jpg", dir=out.parent, prefix=".part-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, out)
    return out


class Maker:
    """Makes copies in the background, one or two at a time, at low priority: what a page asked for first,
    then (once, after start-up) the library's covers so scrolling never waits."""

    def __init__(self, workers: int = 2):
        self.q: queue.Queue = queue.Queue()
        self.pending: set = set()
        self.lock = threading.Lock()
        self.made = 0
        for i in range(workers):
            threading.Thread(target=self._run, daemon=True, name=f"thumbs-{i}").start()

    def want(self, src: Path, w: int):
        if not tool():
            return
        key = (str(src), w)
        with self.lock:
            if key in self.pending:
                return
            self.pending.add(key)
        self.q.put(key)

    def _run(self):
        while True:
            src, w = self.q.get()
            try:
                if make(Path(src), w):
                    self.made += 1
            finally:
                with self.lock:
                    self.pending.discard((src, w))

    def warm(self, covers: list[str], w: int = 360):
        """Queue copies of these covers that don't exist yet (after start-up, so the library is ready to scroll)."""
        n = 0
        for c in covers:
            p = Path(c)
            if p.is_file() and not existing(p, w):
                self.want(p, w)
                n += 1
        if n:
            log(f"making small copies of {n} covers in the background ({tool()})")
        return n


MAKER: list[Maker] = []


def maker() -> Maker:
    if not MAKER:
        MAKER.append(Maker())
    return MAKER[0]


def tidy(keep_days: int = 60):
    """Copies not used for a while (old versions of changed covers) are removed; they're made again if needed."""
    import time  # noqa: PLC0415
    cutoff = time.time() - keep_days * 86400
    n = 0
    for f in THUMB_DIR.glob("*/*.jpg") if THUMB_DIR.is_dir() else []:
        try:
            if f.stat().st_atime < cutoff and f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n
