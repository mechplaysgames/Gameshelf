"""Gameshelf: Steam Game Mode shortcuts, performance toggles, project updates, save backups, playtime watcher."""

from __future__ import annotations

from pathlib import Path
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zlib
from typing import TYPE_CHECKING

from gs_util import (flatpaks, HERE, HOME, http_get, in_game_mode, load_config, log)
from gs_sources import (find_launch_candidates, steam_roots)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher


# =========================================================================== #
# 1. Steam Game Mode shortcuts (non-Steam games, with artwork)
# =========================================================================== #
def running_cmdlines() -> list[str]:
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                c = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore").lower().strip()
                if c:
                    out.append(c)
            except OSError:
                pass
    return out


def write_kv(d: dict) -> bytes:
    out = bytearray()
    for k, v in d.items():
        kb = str(k).encode("utf-8") + b"\0"
        if isinstance(v, dict):
            out += b"\x00" + kb + write_kv(v)
        elif isinstance(v, int):
            out += b"\x02" + kb + struct.pack("<i", v - (1 << 32) if v >= (1 << 31) else v)
        else:
            out += b"\x01" + kb + str(v).encode("utf-8") + b"\0"
    return bytes(out) + b"\x08"


def read_kv(data: bytes, i: int = 0):
    out = {}
    while i < len(data):
        t = data[i]; i += 1
        if t in (0x08, 0x0B):
            return out, i
        j = data.index(b"\0", i); key = data[i:j].decode("utf-8", "replace"); i = j + 1
        if t == 0x00:
            out[key], i = read_kv(data, i)
        elif t == 0x01:
            j = data.index(b"\0", i); out[key] = data[i:j].decode("utf-8", "replace"); i = j + 1
        elif t == 0x02:
            out[key] = struct.unpack_from("<i", data, i)[0]; i += 4
        elif t == 0x03:
            out[key] = struct.unpack_from("<f", data, i)[0]; i += 4
        elif t == 0x07:
            out[key] = struct.unpack_from("<Q", data, i)[0]; i += 8
        else:
            raise ValueError(f"unknown KV type {t}")
    return out, i


def shortcut_appid(exe: str, name: str) -> int:
    return (zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF) | 0x80000000


def steam_running() -> bool:
    for c in running_cmdlines():
        if re.search(r"(^|/)steam(\.sh)?( |$)|steamwebhelper|ubuntu12_32/steam", c):
            return True
    return False


def steam_launch(args: str) -> tuple[str, str]:
    """(Exe, LaunchOptions) for a Steam shortcut that runs `gameshelf <args>`.
    Steam wants a single program path in Exe, so without the ~/.local/bin wrapper Exe is Python
    and the script goes in the launch options."""
    w = HOME / ".local/bin/gameshelf"
    if w.exists():
        return f'"{w}"', args
    return f'"{sys.executable}"', f'"{HERE / "gameshelf.py"}" {args}'


def is_gameshelf_tile(v: dict) -> bool:
    """The 'Gameshelf' shortcut itself (from Steam sync or the Steam Deck setup)."""
    tags = set((v.get("tags") or {}).values())
    return v.get("AppName") == "Gameshelf" and bool(tags & {"Gameshelf", "Gameshelf app"} or
                                                    "gameshelf" in (str(v.get("Exe", "")) + str(v.get("LaunchOptions", ""))).lower())


def gameshelf_cmd() -> str:
    w = HOME / ".local/bin/gameshelf"
    return str(w) if w.exists() else f"{sys.executable} {HERE / 'gameshelf.py'}"


def sync_steam(db: "DB", dry=False, auto=False) -> dict:
    if not dry and steam_running():
        if auto:
            return {"skipped": "steam running"}
        raise RuntimeError("Close Steam first (Steam menu → Exit) — it overwrites its shortcut list while running. Then click Sync again.")
    cfg = load_config()
    sc = cfg.get("steam_sync") or {}
    srcs = set(sc.get("sources") or [])
    users = []
    for root in steam_roots():
        users += [d for d in (root / "userdata").glob("*") if d.name.isdigit() and d.name != "0" and (d / "config").is_dir()]
    if not users:
        raise RuntimeError("Couldn't find your Steam user folder. Open Steam once, then try again.")
    games = [g for g in db.all("installed=1 AND hidden=0") if g["source"] in srcs]
    seen_names: dict[str, int] = {}
    for g in games:
        n = seen_names.get(g["title"].lower(), 0)
        seen_names[g["title"].lower()] = n + 1
        if n:
            g["title"] = f"{g['title']} ({g.get('platform') or g.get('store')})" if n == 1 else f"{g['title']} ({n + 1})"
    entries = []
    for g in games:
        name = g["title"]
        exe, opts = steam_launch(f'launch "{g["id"]}"')
        e = {"appid": 0, "AppName": name, "Exe": exe, "StartDir": f'"{HOME}"', "icon": "",
             "ShortcutPath": "", "LaunchOptions": opts, "IsHidden": 0, "AllowDesktopConfig": 1,
             "AllowOverlay": 1, "OpenVR": 0, "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0,
             "LastPlayTime": 0, "FlatpakAppID": "", "tags": {"0": "Gameshelf", "1": g.get("platform") or "PC"}}
        uid = shortcut_appid(exe, name)
        e["appid"] = uid
        entries.append((e, g, uid))
    if sc.get("add_gameshelf", True):
        exe, opts = steam_launch("open --couch --wait")
        e = {"appid": 0, "AppName": "Gameshelf", "Exe": exe, "StartDir": f'"{HOME}"',
             "icon": str(HOME / ".local/share/icons/hicolor/scalable/apps/gameshelf.svg"), "ShortcutPath": "",
             "LaunchOptions": opts, "IsHidden": 0, "AllowDesktopConfig": 1, "AllowOverlay": 1, "OpenVR": 0,
             "Devkit": 0, "DevkitGameID": "", "DevkitOverrideAppID": 0, "LastPlayTime": 0, "FlatpakAppID": "",
             "tags": {"0": "Gameshelf"}}
        uid = shortcut_appid(exe, "Gameshelf")
        e["appid"] = uid
        entries.append((e, None, uid))
    if dry:
        return {"games": len(entries), "users": len(users)}
    for u in users:
        cfgdir = u / "config"
        f = cfgdir / "shortcuts.vdf"
        existing = {}
        if f.exists():
            try:
                existing = read_kv(f.read_bytes())[0].get("shortcuts", {})
            except Exception:  # noqa: BLE001
                existing = {}
            shutil.copy2(f, cfgdir / "shortcuts.vdf.gameshelf-backup")
        # keep everything that isn't ours
        keep = [v for v in existing.values() if isinstance(v, dict) and "Gameshelf" not in (v.get("tags") or {}).values()]
        mine = [e for e, _, _ in entries]
        if any(is_gameshelf_tile(v) for v in keep):    # the Steam Deck tile is already there: don't add a second one
            mine = [e for e in mine if e["AppName"] != "Gameshelf" or e["tags"].get("1")]
        allv = keep + mine
        f.write_bytes(write_kv({"shortcuts": {str(i): v for i, v in enumerate(allv)}}))
        grid = cfgdir / "grid"
        grid.mkdir(exist_ok=True)
        for e, g, uid in entries:
            if not g:
                continue
            extra = json.loads(g.get("extra") or "{}")
            for key, suffix in (("cover", "p"), ("hero", "_hero"), ("logo", "_logo")):
                src = g.get(key)
                if src and Path(src).exists():
                    shutil.copy2(src, grid / f"{uid}{suffix}{Path(src).suffix.lower() or '.jpg'}")
            wide = extra.get("header") if extra.get("header") and Path(str(extra.get("header"))).exists() else g.get("hero")
            if wide and Path(wide).exists():
                shutil.copy2(wide, grid / f"{uid}{Path(wide).suffix.lower() or '.jpg'}")
    return {"games": len(entries), "users": len(users), "steam_running": False}


# =========================================================================== #
# 2. Performance toggles (MangoHud, GameMode, gamescope / FSR, HDR, FPS cap)
# =========================================================================== #
def perf_tools() -> dict:
    return {"mangohud": bool(shutil.which("mangohud")), "gamemode": bool(shutil.which("gamemoderun")),
            "gamescope": bool(shutil.which("gamescope"))}


def apply_perf(cmd: list[str], env: dict, perf: dict) -> list[str]:
    tools = perf_tools()
    if perf.get("mangohud") and tools["mangohud"]:
        env["MANGOHUD"] = "1"
    nested = in_game_mode()                     # already inside gamescope (Steam Game Mode): don't nest another
    if perf.get("fps_cap") and tools["mangohud"] and (not perf.get("gamescope") or nested):
        env["MANGOHUD"] = "1"
        extra = "" if perf.get("mangohud") else ",no_display"     # cap the frame rate without showing the overlay
        env["MANGOHUD_CONFIG"] = (env.get("MANGOHUD_CONFIG", "") + f",fps_limit={int(perf['fps_cap'])}{extra}").strip(",")
    if perf.get("gamescope") and tools["gamescope"] and not nested:
        gs_cmd = ["gamescope", "-f"]
        if perf.get("width") and perf.get("height"):
            gs_cmd += ["-W", str(perf["width"]), "-H", str(perf["height"])]
        if perf.get("render_width") and perf.get("render_height"):
            gs_cmd += ["-w", str(perf["render_width"]), "-h", str(perf["render_height"])]
        if perf.get("fsr"):
            gs_cmd += ["-F", "fsr"]
        if perf.get("fps_cap"):
            gs_cmd += ["-r", str(int(perf["fps_cap"]))]
        if perf.get("hdr"):
            gs_cmd += ["--hdr-enabled"]
            env["DXVK_HDR"] = "1"
        if perf.get("mangohud") and tools["mangohud"]:
            gs_cmd += ["--mangoapp"]
            env.pop("MANGOHUD", None)
        cmd = gs_cmd + ["--"] + cmd
    elif perf.get("hdr"):
        env["DXVK_HDR"] = "1"
        env["PROTON_ENABLE_HDR"] = "1"
    if perf.get("gamemode") and tools["gamemode"]:
        cmd = ["gamemoderun"] + cmd
    return cmd


# =========================================================================== #
# 3. Recomp / GitHub-project updater
# =========================================================================== #
def guess_repo(folder_name: str) -> str | None:
    m = re.match(r"^gh-([A-Za-z0-9-]+?)-(.+)$", folder_name)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return None


def gh_api(path: str):
    return http_get(f"https://api.github.com/{path}", timeout=20, headers={"Accept": "application/vnd.github+json"})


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


def install_project_update(db: "DB", g: dict) -> str:
    import tarfile
    import tempfile
    import zipfile
    info = check_project_update(g)
    if not info.get("asset_url"):
        raise RuntimeError("No Linux download found in that project's latest release.")
    folder = Path(g["path"])
    backup = folder.parent / ".gameshelf-backups" / f"{folder.name}-{int(time.time())}"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, backup, symlinks=True)
    data = http_get(info["asset_url"], timeout=600, raw=True)
    name = info["asset"].lower()
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / info["asset"]
        f.write_bytes(data)
        if name.endswith(".appimage"):
            cur = json.loads(g.get("launch") or "{}").get("file", "")
            dest = Path(cur) if cur.lower().endswith(".appimage") and Path(cur).parent == folder else folder / info["asset"]
            shutil.copy2(f, dest)
            os.chmod(dest, 0o755)
        else:
            out = Path(tmp) / "x"
            if name.endswith(".zip"):
                with zipfile.ZipFile(f) as z:
                    for n in z.namelist():
                        if n.startswith("/") or ".." in Path(n).parts:
                            raise RuntimeError("unsafe file in download")
                    z.extractall(out)
            else:
                with tarfile.open(f) as t:
                    for m in t.getmembers():
                        if m.name.startswith("/") or ".." in Path(m.name).parts or m.islnk():
                            raise RuntimeError("unsafe file in download")
                    t.extractall(out)
            kids = list(out.iterdir())
            src = kids[0] if len(kids) == 1 and kids[0].is_dir() else out
            shutil.copytree(src, folder, dirs_exist_ok=True, symlinks=True)
    extra = json.loads(g.get("extra") or "{}")
    extra["gh_tag"] = info["latest"]
    extra["gh_repo"] = info["repo"]
    extra["candidates"] = [c["path"] for c in find_launch_candidates(folder)[:12]]
    db.update(g["id"], extra=json.dumps(extra))
    return f"Updated to {info['latest']} (old version backed up in {backup.parent.name})"


# =========================================================================== #
# 4. Save backups (Ludusavi)
# =========================================================================== #
BACKUP_DIR = HOME / "Games" / "Save Backups"


def ludusavi_cmd() -> list[str] | None:
    if shutil.which("ludusavi"):
        return ["ludusavi"]
    if "com.github.mtkennerly.ludusavi" in flatpaks():
        return ["flatpak", "run", "com.github.mtkennerly.ludusavi"]
    return None


def save_backup(g: dict, restore=False) -> str:
    from gs_extras import cloud_upload  # noqa: PLC0415 (avoid import cycle)
    cmd = ludusavi_cmd()
    if not cmd:
        raise RuntimeError("Save backups need Ludusavi - install it from ⚙ Settings → Saves.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    extra = json.loads(g.get("extra") or "{}")
    name = extra.get("ludusavi_name") or g["title"]
    args = cmd + (["restore"] if restore else ["backup"]) + ["--force", "--path", str(BACKUP_DIR)]
    L = json.loads(g.get("launch") or "{}")
    if not restore and (L.get("file", "").lower().endswith(".exe")):
        args += ["--wine-prefix", os.path.expanduser(extra.get("prefix") or load_config().get("wineprefix"))]
    r = subprocess.run(args + [name], capture_output=True, text=True, timeout=90)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        if re.search(r"no info|unknown game|not found|no games", out, re.I):
            raise RuntimeError(f"Ludusavi doesn't know where '{name}' keeps its saves.")
        raise RuntimeError(out[-300:] or "Ludusavi failed")
    if not restore and (load_config().get("cloud") or {}).get("auto", True):
        cloud_upload(delay=90)
    return "Saves restored" if restore else "Saves backed up"


# =========================================================================== #
# 7. Live playtime for games launched outside Gameshelf (Steam, Heroic, Lutris, ...)
# =========================================================================== #
class PlaytimeWatcher(threading.Thread):
    TICK = 20

    def __init__(self, db: "DB", launcher: "Launcher"):
        super().__init__(daemon=True)
        self.db, self.launcher = db, launcher
        self.active: dict[str, float] = {}

    def markers(self, g: dict) -> list[str]:
        out = []
        if g["source"] == "steam" and g.get("steam_appid"):
            out.append(f"appid={g['steam_appid']} ")
        p = g.get("path")
        if p and len(p) > 12 and g["source"] != "steam":
            out.append(p.lower() if g["source"] in ("rom", "manual") and Path(p).suffix else p.lower().rstrip("/") + "/")
        if g["source"] == "steam" and p and len(p) > 12:
            out.append(p.lower() + "/")
        return out

    @staticmethod
    def shared_dirs(games: list[dict]) -> set[str]:
        """Folders that hold more than one game (or are library folders): seeing them running says nothing."""
        paths = sorted({(g.get("path") or "").lower().rstrip("/") for g in games if g.get("path")})
        out = {os.path.expanduser(f.get("path", "")).lower().rstrip("/") + "/" for f in load_config().get("folders", [])}
        out |= {str(HOME).lower() + "/", str(HOME).lower() + "/games/"}
        for i, p in enumerate(paths):
            if i + 1 < len(paths) and paths[i + 1].startswith(p + "/"):
                out.add(p + "/")
        return out

    def run(self):
        while True:
            time.sleep(self.TICK)
            try:
                procs = " \n ".join(c + " " for c in running_cmdlines())
                now = time.time()
                games = self.db.all("installed=1")
                shared = self.shared_dirs(games)
                for g in games:
                    if g["id"] in self.launcher.running:
                        continue
                    on = any(m in procs for m in self.markers(g) if m not in shared)
                    if on:
                        last = self.active.get(g["id"])
                        if last:
                            mins_add = (now - last) / 60
                            ex = json.loads(g.get("extra") or "{}")
                            ex["pt_frac"] = ex.get("pt_frac", 0) + mins_add
                            whole = int(ex["pt_frac"])
                            ex["pt_frac"] -= whole
                            self.db.update(g["id"], playtime=(g.get("playtime") or 0) + whole,
                                           last_played=int(now), extra=json.dumps(ex))
                        else:
                            self.db.update(g["id"], last_played=int(now))
                        self.active[g["id"]] = now
                    else:
                        self.active.pop(g["id"], None)
            except Exception as e:  # noqa: BLE001
                log("playtime watcher:", e)
