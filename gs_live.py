"""Gameshelf: changing settings while a game runs, from the in-game overlay: FPS limit, MangoHud and volume."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (DATA_DIR, HOME, in_game_mode, log)

if TYPE_CHECKING:
    from gs_launch import Launcher

CHANGING = threading.Lock()
FPS_STEPS = (30, 40, 45, 60, 75, 90, 100, 120, 144, 165, 180, 240)


# =========================================================================== #
# MangoHud: each game reads its own settings file, and reads it again when it changes
# =========================================================================== #
def hud_conf(gid: str) -> Path:
    return DATA_DIR / "mangohud" / (hashlib.sha1(gid.encode()).hexdigest()[:16] + ".conf")


def own_hud_settings(exe: str | None, windows: bool) -> str:
    """Your own MangoHud settings for this game, picked in MangoHud's order (a game's own file, else the general one)."""
    folder = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "MangoHud"
    files = [folder / "MangoHud.conf", Path("/etc/MangoHud.conf")]
    if exe:
        p = Path(exe)
        files = [folder / f"wine-{p.stem}.conf"] * windows + [p.parent / "MangoHud.conf", folder / f"{p.name}.conf"] + files
    return next((t for t in map(_read, files) if t is not None), "")


def _read(f: Path) -> str | None:
    try:
        return f.read_text(errors="replace")
    except OSError:
        return None


def _setting(line: str) -> str:
    return line.split("#", 1)[0].split("=", 1)[0].strip()


def _number(text) -> int:
    try:
        return max(0, int(float(text)))
    except (TypeError, ValueError):
        return 0


def hud_text(base: str, fps: int | str, hud: bool) -> str:
    """Your own settings, with this FPS limit (0: none) and MangoHud shown or hidden."""
    lines = [ln for ln in base.splitlines() if _setting(ln) not in ("fps_limit", "no_display")]
    return "\n".join([*lines, f"fps_limit={fps}", *([] if hud else ["no_display"])]) + "\n"


def write_hud(f: Path, text: str):
    # written in place on purpose: MangoHud watches this very file, and one inside a sandbox can't see a replaced one
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "r+b" if f.exists() else "wb") as out:
        out.write(text.encode())
        out.truncate()


def prepare(gid: str, cmd: list[str], env: dict, perf: dict, tools: dict, how: dict) -> tuple[list[str], dict | None]:
    """Get a game ready for changes while it runs. MangoHud is loaded even when it's off, but hidden. Returns the command
    and what the overlay needs to know (None: leave the game as it is). Call it after apply_perf. how: the game's launch
    settings."""
    if not tools.get("mangohud") or perf.get("live") is False or in_game_mode() or env.get("MANGOHUD") == "0":
        return cmd, None                       # (in Steam's Game Mode the overlay can't open; Steam has its own menu)
    scope = bool(perf.get("gamescope") and tools.get("gamescope"))
    if scope and not perf.get("mangohud"):
        return cmd, None
    own = _read(Path(env["MANGOHUD_CONFIGFILE"])) if env.get("MANGOHUD_CONFIGFILE") else None
    base = own if own is not None else own_hud_settings(how.get("file") if how.get("type") == "file" else None, "PROTONPATH" in env or "WINEPREFIX" in env)
    options = {_setting(ln): ln.split("#", 1)[0].partition("=")[2].strip() for ln in base.splitlines()}
    # Gamescope does the limiting itself (-r), and its MangoHud is a separate program that only shows numbers
    limits = "0" if scope else str(_number(perf.get("fps_cap")) or options.get("fps_limit") or 0)
    fps = _number(re.split(r"[,+]", limits)[0])
    hud = bool(perf.get("mangohud")) and "no_display" not in options
    f = hud_conf(gid)
    write_hud(f, hud_text(base, limits, hud))
    env["MANGOHUD_CONFIGFILE"] = str(f)
    env.pop("MANGOHUD_CONFIG", None)           # it would win over the file: the limit from apply_perf is in there now
    if not scope:
        env["MANGOHUD"] = "1"
    for i in range(len(cmd) - 1):              # a Flatpak emulator only sees the folders it's given
        if os.path.basename(cmd[i]) == "flatpak" and cmd[i + 1] == "run":
            cmd = [*cmd[:i + 2], f"--filesystem={f.parent}:ro", *cmd[i + 2:]]
            break
    return cmd, {"file": f, "base": base, "fps": fps, "hud": hud, "gamescope": scope,
                 "limit": not scope and (how.get("type") != "rom" or bool(fps))}      # emulators keep the console's own speed


def hud_loaded(pids: set[int], gamescope: bool = False) -> bool:
    """Did the game really load MangoHud? (OpenGL games don't, and some emulators in Flatpak can't.)"""
    hidden = False
    for pid in pids:
        try:
            if gamescope:
                if Path(f"/proc/{pid}/comm").read_text().strip() == "mangoapp":
                    return True
            elif b"libMangoHud" in Path(f"/proc/{pid}/maps").read_bytes():
                return True
        except PermissionError:
            hidden = True                      # a sandbox that won't say: offer it rather than hide it
        except OSError:
            pass
    return hidden and not gamescope


# =========================================================================== #
# Volume (PipeWire)
# =========================================================================== #
def _run(*cmd: str) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
    except (OSError, subprocess.SubprocessError) as e:
        log("volume:", cmd[0], repr(e))
        return None
    return r.stdout if r.returncode == 0 else None


SPEAKERS = "@DEFAULT_AUDIO_SINK@"


def volume(target: str) -> int | None:
    """0 to 100 (or more, if it was turned up past that); 0 when muted."""
    m = re.search(r"Volume:\s*([\d.]+)(.*)", _run("wpctl", "get-volume", target) or "")
    return None if not m else 0 if "MUTED" in m[2] else round(float(m[1]) * 100)


def set_volume(target: str, percent: int) -> bool:
    percent = max(0, min(100, percent))
    if percent:                                # turning it up also takes it off mute
        _run("wpctl", "set-mute", target, "0")
    return _run("wpctl", "set-volume", target, f"{percent / 100:.2f}") is not None


def _inner_pids(pids: set[int]) -> dict[int, set[str]]:
    """Process numbers as a sandbox (Flatpak) sees them, with the program's name: {number: names}."""
    out: dict[int, set[str]] = {}
    for pid in pids:
        try:
            st = Path(f"/proc/{pid}/status").read_text()
        except OSError:
            continue
        ns = (re.search(r"^NSpid:\s*(.+)$", st, re.M) or ["", ""])[1].split()
        if len(ns) > 1:
            out.setdefault(int(ns[-1]), set()).add((re.search(r"^Name:\s*(.+)$", st, re.M) or ["", ""])[1])
    return out


def game_streams(pids: set[int], dump: list | None = None) -> list[str]:
    """The sounds these processes are playing, as PipeWire ids."""
    if not pids:
        return []
    if dump is None:
        try:
            dump = json.loads(_run("pw-dump") or "[]")
        except ValueError:
            return []
    props = {o.get("id"): ((o.get("info") or {}).get("props") or {}) for o in dump}
    inner, out = _inner_pids(pids), []
    for oid, p in props.items():
        if p.get("media.class") != "Stream/Output/Audio":
            continue
        client = props.get(p.get("client.id")) or {}
        said = {_number(x.get(k)) for x in (p, client) for k in ("application.process.id", "pipewire.sec.pid")}
        name = str(p.get("application.process.binary") or client.get("application.process.binary") or "")
        # a sandbox's numbers start at 1 again, so there the program's name has to fit too
        if said & pids or (name and any(name[:15] in inner.get(n, ()) for n in said)):
            out.append(str(oid))
    return out


# =========================================================================== #
# What the overlay shows and changes
# =========================================================================== #
def pids_of(launcher: "Launcher", gid: str) -> set[int]:
    p = launcher.running.get(gid)
    if p and p.poll() is None:
        return launcher.game_pids(gid)
    g = launcher.db.get(gid)
    return launcher.external_pids(g) if g else set()


def fps_steps(now: int) -> list[int]:
    """The limits to step through: up to the fastest screen that's on, a few below its rate for smooth variable refresh."""
    from gs_displays import screens  # noqa: PLC0415
    hz = max((s["hz"] or 0 for s in screens()), default=0)
    steps = {n for n in FPS_STEPS if not hz or n <= hz} | ({hz, hz - 3} if hz > 60 else set()) | {now}
    return [*sorted(steps - {0}), 0]           # 0, no limit, comes after the highest


def state(launcher: "Launcher", gid: str) -> dict:
    """What can be changed for this game right now. A setting that can't be is left out."""
    out: dict = {}
    pids = pids_of(launcher, gid)
    live = launcher.live.get(gid) if gid in launcher.running else None
    if live and hud_loaded(pids, live["gamescope"]):
        out["hud"] = live["hud"]
        if live["limit"]:
            out["fps"] = live["fps"]
            out["fps_steps"] = fps_steps(live["fps"])
    out["volume"] = volume(SPEAKERS)
    vols = [v for v in map(volume, game_streams(pids)) if v is not None]
    out["game_volume"] = max(vols) if vols else None
    return {k: v for k, v in out.items() if v is not None}


def change(launcher: "Launcher", gid: str, b: dict) -> dict:
    """Change one or more settings of a running game, until it closes. Returns what they are now."""
    out: dict = {}
    if "fps" in b or "hud" in b:
        live = launcher.live.get(gid) if gid in launcher.running else None
        if not live or ("fps" in b and not live["limit"]):
            raise RuntimeError("This can't be changed while this game is running")
        with CHANGING:
            if "fps" in b:
                live["fps"] = min(1000, _number(b["fps"]))
            if "hud" in b:
                live["hud"] = bool(b["hud"])
            write_hud(live["file"], hud_text(live["base"], live["fps"], live["hud"]))
        out.update({k: live[k] for k in ("fps", "hud") if k in b})
    if "volume" in b:
        if not set_volume(SPEAKERS, int(b["volume"])):
            raise RuntimeError("Couldn't change the volume")
        out["volume"] = volume(SPEAKERS)
    if "game_volume" in b:
        done = [set_volume(s, int(b["game_volume"])) for s in game_streams(pids_of(launcher, gid))]
        if not any(done):
            raise RuntimeError("The game isn't playing any sound right now")
        out["game_volume"] = max(0, min(100, int(b["game_volume"])))
    return out
