"""Controllers for the games Gameshelf launches.

- Steam makes a virtual copy of each controller (an "Xbox 360 pad", 28de:11ff) while it's running. Games started
  outside Steam then see two controllers for one: double presses, the wrong Player 1, or nothing at all. Gameshelf
  hides the copy (SDL's ignore list, which SDL, Wine/Proton's controller layer and the emulators all honour).
- A per-game controller mode for Windows games: Xbox (everything as an XInput pad), PlayStation (native, with PS
  prompts), DualShock 4 mode (a DualSense presented as a PS4 pad), or Steam's layout (Steam's copy only).
- Emulators: Player 1 bound to a controller number that no longer exists is moved to the first controller.
- Controller support: full / partial / keyboard and mouse only, from Steam's store data or PCGamingWiki."""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from gs_pad import BTN_GAMEPAD, has_key

STEAM_VIRTUAL = {(0x28DE, 0x11FF)}          # Steam's virtual gamepad (shows up as an X-Box 360 pad)
SONY_VID = 0x054C
MODES = {
    "auto": "Automatic",
    "xbox": "Xbox (XInput)",
    "playstation": "PlayStation (native)",
    "ds4": "PlayStation — DualShock 4 mode",
    "steam": "Steam's controller layout",
}


def controllers(root: Path = Path("/sys/class/input")) -> list[dict]:
    """Gamepads the system sees right now: name, vendor/product IDs, and whether it's Steam's virtual copy."""
    out, seen = [], set()
    for d in sorted(root.glob("event*")):
        dev = d / "device"
        try:
            if not has_key((dev / "capabilities/key").read_text(), BTN_GAMEPAD):
                continue
            vid = int((dev / "id/vendor").read_text().strip(), 16)
            pid = int((dev / "id/product").read_text().strip(), 16)
            name = (dev / "name").read_text().strip()
        except (OSError, ValueError):
            continue
        key = (vid, pid, name, (dev / "uniq").read_text().strip() if (dev / "uniq").exists() else d.name)
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name, "vid": vid, "pid": pid, "id": f"0x{vid:04x}/0x{pid:04x}",
                    "virtual": (vid, pid) in STEAM_VIRTUAL, "sony": vid == SONY_VID, "node": d.name})
    return out


def controller_env(mode: str, ctrls: list[dict] | None = None, windows: bool = True) -> tuple[dict, str]:
    """Environment for a game's launch, and a one-line note of what it does (for the log)."""
    ctrls = controllers() if ctrls is None else ctrls
    real = [c for c in ctrls if not c.get("virtual")]
    virtual = [c for c in ctrls if c.get("virtual")]
    env: dict[str, str] = {}
    notes = []
    mode = mode if mode in MODES else "auto"
    if mode == "steam" and virtual and windows:
        ids = sorted({c["id"] for c in real})
        if ids:
            env["SDL_GAMECONTROLLER_IGNORE_DEVICES"] = ",".join(ids)
            notes.append("using Steam's controller copy")
    elif real and virtual:
        env["SDL_GAMECONTROLLER_IGNORE_DEVICES"] = ",".join(sorted({c["id"] for c in virtual}))
        notes.append("hiding Steam's controller copy")
    if windows:
        if mode == "xbox":
            env["PROTON_PREFER_SDL"] = "1"
            if any(c["sony"] for c in real):
                env["PROTON_SONY_HIDRAW_XINPUT"] = "1"
            notes.append("Xbox controller mode")
        elif mode == "ds4":
            env["PROTON_SONY_DUALSENSE_AS_DUALSHOCK4"] = "1"
            notes.append("DualSense as DualShock 4")
        elif mode == "playstation":
            notes.append("PlayStation controller mode")
    return env, ", ".join(notes)


def apply_to_command(cmd: list[str], env: dict) -> list[str]:
    """Flatpak apps don't inherit the environment: pass the controller settings in with --env."""
    if cmd[:2] == ["flatpak", "run"] and env:
        return cmd[:2] + [f"--env={k}={v}" for k, v in env.items()] + cmd[2:]
    return cmd


# --------------------------------------------------------------------------- #
# Emulators: keep Player 1 on a controller that exists
# --------------------------------------------------------------------------- #
def fix_player1(ini: Path, section: str, visible: int) -> bool:
    """In PCSX2/DuckStation settings, Player 1 bound to SDL-N where N >= the number of controllers games will see
    (typically SDL-1 from when Steam's copy was SDL-0) is moved to SDL-0. Returns True if the file was changed."""
    if visible < 1 or not ini.exists():
        return False
    text = ini.read_text(errors="replace")
    lines = text.split("\n")
    start = next((i for i, l in enumerate(lines) if l.strip() == f"[{section}]"), None)
    if start is None:
        return False
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    idx = {int(m) for l in lines[start + 1:end] for m in re.findall(r"SDL-(\d+)/", l)}
    if not idx or min(idx) < visible:
        return False
    bad = min(idx)
    for i in range(start + 1, end):
        lines[i] = lines[i].replace(f"SDL-{bad}/", "SDL-0/")
    backup = ini.with_name(ini.name + ".before-controller-fix")
    if not backup.exists():
        backup.write_text(text)
    ini.write_text("\n".join(lines))
    return True


# --------------------------------------------------------------------------- #
# Controller support: full / partial / none
# --------------------------------------------------------------------------- #
def support_of(g: dict, ex: dict) -> str | None:
    """'full', 'partial', 'none' or None (unknown)."""
    man = (ex.get("features_manual") or {})
    if "controller" in man:
        return "full" if man["controller"] else "none"
    if g.get("source") == "rom":
        return "full"                       # console games are made for a controller
    f = set((ex.get("steamf") or {}).get("features") or [])
    if "controller" in f:
        return "full"
    if "controller_partial" in f:
        return "partial"
    p = ex.get("pcgw_ctl") or {}
    if p.get("support"):
        return p["support"] if p["support"] != "unknown" else None
    if (ex.get("steamf") or {}).get("t") and g.get("steam_appid"):
        return "none"                       # Steam lists no controller support for it
    return None


def _wiki_field(text: str, name: str) -> str:
    m = re.search(rf"^\|\s*{re.escape(name)}\s*=\s*([^\n|]*)", text, re.M | re.I)
    return m.group(1).strip().lower() if m else ""


def pcgw_controller(title: str, timeout: int = 15) -> dict:
    """Controller support from PCGamingWiki's page for the game (its Input section)."""
    def get(params):
        url = "https://www.pcgamingwiki.com/w/api.php?" + urllib.parse.urlencode({**params, "format": "json"})
        req = urllib.request.Request(url, headers={"User-Agent": "Gameshelf (github.com/mechplaysgames/Gameshelf)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    page = title
    j = get({"action": "parse", "page": page, "prop": "wikitext", "redirects": 1})
    if "error" in j:                        # not that exact title: search for it
        hits = get({"action": "query", "list": "search", "srsearch": title, "srlimit": 1}).get("query", {}).get("search", [])
        if not hits:
            return {"support": "unknown", "t": int(time.time())}
        page = hits[0]["title"]
        j = get({"action": "parse", "page": page, "prop": "wikitext", "redirects": 1})
    text = ((j.get("parse") or {}).get("wikitext") or {}).get("*", "")
    cs, full = _wiki_field(text, "controller support"), _wiki_field(text, "full controller")
    if cs in ("true",) and full == "true":
        support = "full"
    elif cs in ("true", "limited", "hackable"):
        support = "partial"
    elif cs == "false":
        support = "none"
    else:
        support = "unknown"
    return {"support": support, "ps": _wiki_field(text, "playstation controllers") == "true",
            "page": page, "t": int(time.time())}
