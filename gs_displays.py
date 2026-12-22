"""Gameshelf: Display profiles: different limits for each screen, and for streaming to a TV with Sunshine."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from gs_util import (HOME, load_config, log)

STREAM = "stream"
DRM = Path("/sys/class/drm")
SUNSHINE_CONF = (HOME / ".var/app/dev.lizardbyte.app.Sunshine/config/sunshine/sunshine.conf", HOME / ".config/sunshine/sunshine.conf")


def edid_name(data: bytes) -> str | None:
    """The model name a screen reports about itself ("LG TV SSCR2", "M32U")."""
    for off in (54, 72, 90, 108):
        d = data[off:off + 18]
        if len(d) == 18 and d[:3] == b"\0\0\0" and d[3] == 0xFC:
            return d[5:].split(b"\n")[0].decode("cp437", "replace").strip() or None
    return None


def models(root: Path = DRM) -> dict[str, str]:
    """{"DP-1": model name} for the screens that are plugged in."""
    out = {}
    for d in sorted(root.glob("card*-*")) if root.is_dir() else []:
        try:
            if (d / "status").read_text().strip() == "connected":
                out[d.name.split("-", 1)[1]] = edid_name((d / "edid").read_bytes()) or ""
        except OSError:
            pass
    return out


def kde_outputs() -> list[dict]:
    """KDE's own list of screens: which are on, the main one, their size and refresh rate."""
    if not shutil.which("kscreen-doctor"):
        return []
    try:
        r = subprocess.run(["kscreen-doctor", "-j"], capture_output=True, text=True, timeout=5)
        t = r.stdout
        return json.loads(t[t.index("{"):]).get("outputs") or []
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log("displays: couldn't ask KDE:", repr(e))
        return []


def screens() -> list[dict]:
    """The screens that are on, the main one first."""
    names = models()
    out = []
    for o in kde_outputs():
        if not o.get("connected", True) or not o.get("enabled", True):
            continue
        mode = next((m for m in o.get("modes") or [] if m.get("id") == o.get("currentModeId")), {})
        size = mode.get("size") or {}
        out.append({"connector": o.get("name") or "", "priority": o.get("priority") or 99, "hz": round(mode.get("refreshRate") or 0) or None,
                    "width": size.get("width"), "height": size.get("height")})
    if not out:                       # not KDE: just what's plugged in
        out = [{"connector": c, "priority": i, "hz": None, "width": None, "height": None} for i, c in enumerate(names)]
    for s in out:
        s["name"] = names.get(s["connector"]) or s["connector"]
        s["key"] = s["name"]          # the model, so it's still the same screen on another port
    return sorted(out, key=lambda s: s["priority"])


def sunshine_port() -> int:
    for f in SUNSHINE_CONF:
        try:
            m = re.search(r"^\s*port\s*=\s*(\d+)", f.read_text(errors="replace"), re.M)
        except OSError:
            continue
        if m:
            return int(m.group(1))
    return 47989


def streaming(proc: Path = Path("/proc/net")) -> bool:
    """Is Sunshine streaming right now? It opens its video port when a stream starts and closes it when the last one ends."""
    want = f"{sunshine_port() + 9:04X}"
    for n in ("udp", "udp6"):
        try:
            lines = (proc / n).read_text().splitlines()[1:]
        except OSError:
            continue
        if any(ln.split()[1].rsplit(":", 1)[-1] == want for ln in lines if len(ln.split()) > 1):
            return True
    return False


def current() -> str | None:
    """The profile that counts now: streaming, else the main screen."""
    if streaming():
        return STREAM
    s = screens()
    return s[0]["key"] if s else None


def apply_display(perf: dict, own: dict, prof: dict, kind: str | None = None) -> dict:
    """perf: the options worked out from your defaults and the game's page (own: only the page's). A screen's FPS limit is
    a ceiling: a lower limit from the game's page stays, and 0 there ("no limit") wins. "HDR off" beats the game's page,
    since that's about what the screen can show."""
    out = dict(perf)
    if prof.get("fps_cap") and kind != "rom" and own.get("fps_cap") != 0:
        out["fps_cap"] = min(int(prof["fps_cap"]), int(own["fps_cap"])) if own.get("fps_cap") else int(prof["fps_cap"])
    if prof.get("hdr") == "off":
        out["hdr"] = False
    if prof.get("width") and prof.get("height"):       # used by games that run in Gamescope
        out["width"], out["height"] = int(prof["width"]), int(prof["height"])
    if prof.get("mangohud"):
        out["mangohud"] = True
    return out


def for_launch(perf: dict, own: dict, kind: str | None = None) -> tuple[dict, str | None]:
    """The options for a game that's about to start, and the profile used."""
    all_ = load_config().get("displays") or {}
    if not any(any(p.values()) for p in all_.values() if isinstance(p, dict)):
        return perf, None             # nothing set up: don't even look at the screens
    key = current()
    prof = all_.get(key or "") or {}
    return (apply_display(perf, own, prof, kind), key) if any(prof.values()) else (perf, None)


def report() -> dict:
    now, seen = streaming(), []
    for s in screens():
        seen.append({k: s[k] for k in ("key", "name", "connector", "hz", "width", "height")})
    cfg = load_config().get("displays") or {}
    known = {s["key"] for s in seen}
    seen += [{"key": k, "name": k, "off": True} for k in cfg if k not in known and k != STREAM]
    return {"screens": seen, "streaming": now, "current": STREAM if now else (seen[0]["key"] if seen and not seen[0].get("off") else None),
            "sunshine": any(f.parent.is_dir() for f in SUNSHINE_CONF), "profiles": cfg}
