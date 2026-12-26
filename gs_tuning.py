"""Gameshelf: Making Windows games run well: Proton/umu, performance toggles, game fixes, runtimes, troubleshooting."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from gs_util import (
    CACHE_DIR,
    DATA_DIR,
    HOME,
    http_get,
    in_game_mode,
    load_config,
    log,
    report,
    similar,
    update_config,
    warn,
    which_any,
)
from gs_db import (merge_extra)
from gs_steam import (steam_library_dirs, steam_roots)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher


# =========================================================================== #
# Proton: per-game fixes (umu GAMEID) and automatic version selection
# =========================================================================== #
def installed_protons() -> list[tuple[str, str]]:
    """[(display name, PROTONPATH value)] best-first. Names umu understands are downloaded on demand."""
    out = [("GE-Proton (latest)", "GE-Proton"), ("UMU-Proton (latest)", "UMU-Latest")]
    found = []
    for root in steam_roots():
        libs = [root / "steamapps"] + steam_library_dirs(root)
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
        self.failed = 0.0       # when the download last failed (offline: don't make every launch wait for it)

    def load(self):
        if self.rows and time.time() - self.loaded < 86400:
            return
        import csv
        import io
        cache = CACHE_DIR / "umu-database.csv"
        text = ""
        if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
            text = cache.read_text(errors="ignore")
        elif time.time() - self.failed < 900:
            return
        else:
            try:
                text = http_get(self.URL, timeout=20, raw=True).decode("utf-8", "ignore")
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(text)
            except Exception as e:  # noqa: BLE001
                self.failed = time.time()
                report("umu-database download failed:", e)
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
        exe_l = "/" + exe.replace("\\", "/").lower().lstrip("/") if exe else ""
        best, score = None, 0.0
        for r in self.rows:
            known = (r.get("EXE_STRINGS (Optional)") or "").strip().lower()
            if exe_l and known and exe_l.endswith("/" + known):      # "Strangers Wrath HD/Launcher.exe": not just any Launcher.exe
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
    except Exception as e:  # noqa: BLE001
        warn("umu-db", "umu fixes database lookup failed:", repr(e))
        found = None
    return found or "umu-default"


# =========================================================================== #
# 2. Performance toggles (MangoHud, GameMode, gamescope / FSR, HDR, FPS cap)
# =========================================================================== #
def perf_tools() -> dict:
    return {"mangohud": bool(shutil.which("mangohud")), "gamemode": bool(shutil.which("gamemoderun")),
            "gamescope": bool(shutil.which("gamescope"))}


def effective_perf(defaults: dict, game: dict, kind: str | None = None) -> dict:
    """A game's performance options: its own, else the defaults. An empty setting on the game's page (None) means
    "use the default"; an FPS limit of 0 means "no limit for this game". The default FPS limit is for PC games only:
    emulators keep the console's own speed (a game page can still set one)."""
    d = dict(defaults or {})
    if kind == "rom":
        d.pop("fps_cap", None)
    out = {**d, **{k: v for k, v in (game or {}).items() if v is not None}}
    if not out.get("fps_cap"):
        out.pop("fps_cap", None)
    return out


def nvidia() -> bool:
    return Path("/proc/driver/nvidia/version").exists()


def shader_cache_env(g: dict, nv: bool | None = None) -> dict:
    """NVIDIA keeps one shared shader cache (about 1 GB) and deletes old shaders when it's full, so games recompile
    (and stutter) again. Gameshelf gives each game its own cache folder, a 10 GB limit, and no clean-up. Steam does
    the folder part for its own games; this is for the games Gameshelf starts."""
    if not (nvidia() if nv is None else nv) or load_config().get("shader_cache", True) is False:
        return {}
    import hashlib  # noqa: PLC0415
    from gs_util import CACHE_DIR  # noqa: PLC0415
    slug = re.sub(r"[^A-Za-z0-9]+", "-", g.get("title") or "game").strip("-")[:40] or "game"
    folder = CACHE_DIR / "shadercache" / f"{slug}-{hashlib.sha1(g['id'].encode()).hexdigest()[:6]}"
    folder.mkdir(parents=True, exist_ok=True)
    return {"__GL_SHADER_DISK_CACHE": "1", "__GL_SHADER_DISK_CACHE_PATH": str(folder),
            "__GL_SHADER_DISK_CACHE_SIZE": str(10 * 1024**3), "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP": "1"}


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
        if os.environ.get("WAYLAND_DISPLAY"):          # HDR outside gamescope needs a Wayland window (KDE Plasma 6)
            env["ENABLE_HDR_WSI"] = "1"                # NVIDIA: the Vulkan HDR layer
            if "PROTONPATH" in env:
                env["PROTON_ENABLE_WAYLAND"] = "1"     # Proton's own Wayland driver; without it the game can't see HDR
    if perf.get("gamemode") and tools["gamemode"]:
        cmd = ["gamemoderun"] + cmd
    return cmd


# =========================================================================== #
# Game fixes and troubleshooting
# =========================================================================== #
FIXES = {   # key: (label, help, environment)
    "dx8": ("DirectX 8 mode", "Ignore a DirectX 8 wrapper bundled with the game and use Proton's own (fixes 'DirectX error' / D3DX crashes in old games like BloodRayne).", {"PROTON_DXVK_D3D8": "1"}),
    "wined3d": ("OpenGL renderer (WineD3D)", "Draw with WineD3D instead of DXVK. Slower, but fixes some old games that crash or show a black screen.", {"PROTON_USE_WINED3D": "1"}),
    "nosync": ("Turn off esync/fsync", "Fixes some games that freeze or crash at startup.", {"PROTON_NO_ESYNC": "1", "PROTON_NO_FSYNC": "1", "PROTON_NO_NTSYNC": "1"}),
    "cpu4": ("Limit to 4 CPU cores", "Old games sometimes crash on CPUs with many cores.", {"WINE_CPU_TOPOLOGY": "4:0,1,2,3"}),
    "laa": ("More memory for 32-bit games", "Lets old 32-bit games use up to 4 GB (fixes out-of-memory crashes, common with mods).", {"PROTON_FORCE_LARGE_ADDRESS_AWARE": "1"}),
    "heap": ("Delay memory freeing", "Works around crashes in some older games that use memory after freeing it.", {"PROTON_HEAP_DELAY_FREE": "1"}),
}
RUNTIMES = {   # winetricks verb: what it is
    "d3dx9": "DirectX 9 extras (D3DX)", "d3dcompiler_47": "DirectX shader compiler", "vcrun2005": "Visual C++ 2005",
    "vcrun2008": "Visual C++ 2008", "vcrun2010": "Visual C++ 2010", "vcrun2013": "Visual C++ 2013",
    "vcrun2022": "Visual C++ 2015–2022", "xact": "XAudio / XACT (old game sound)", "physx": "NVIDIA PhysX",
    "dotnet48": ".NET Framework 4.8", "quartz": "DirectShow (old video playback)", "corefonts": "Microsoft fonts",
}
DLL_VERBS = [(r"d3dx9_\d+", "d3dx9"), (r"d3dcompiler_4[37]", "d3dcompiler_47"), (r"msvc[rp]80", "vcrun2005"),
             (r"msvc[rp]90", "vcrun2008"), (r"msvc[rp]100", "vcrun2010"), (r"msvc[rp]120", "vcrun2013"),
             (r"msvcp140|vcruntime140|concrt140|mfc140", "vcrun2022"), (r"xactengine|x3daudio|xaudio2_[0-7]", "xact"),
             (r"physxloader|physxcore|nxcooking|physx", "physx"), (r"mscoree", "dotnet48"), (r"quartz|qasf|amstream", "quartz")]
RUNTIME_JOBS: dict[str, dict] = {}


def game_exe(g: dict) -> Path | None:
    L = json.loads(g.get("launch") or "{}")
    f = L.get("file")
    return Path(f) if f and f.lower().endswith((".exe", ".bat", ".msi")) else None


def shared_prefix() -> str:
    return os.path.expanduser(load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))


def own_prefix_path(g: dict) -> str:
    """Where a game's own Wine prefix lives: ~/Games/umu/<title>-<short id>."""
    import hashlib  # noqa: PLC0415
    slug = re.sub(r"[^A-Za-z0-9]+", "-", g.get("title") or "game").strip("-")[:40] or "game"
    base, tag = HOME / "Games/umu", hashlib.sha1(g["id"].encode()).hexdigest()[:6]
    new = base / f"{slug}-{tag}"
    if not new.is_dir() and base.is_dir():         # made when the game had another name: its saves are in there
        new = next((d for d in sorted(base.glob(f"*-{tag}")) if d.is_dir()), new)
    return str(new)


def game_prefix(g: dict) -> str:
    """The Wine prefix a Windows game uses: the one you picked, else its own one; games that were already set up in
    the shared prefix before 1.21 keep using it (extra.prefix_shared) until you move them."""
    ex = json.loads(g.get("extra") or "{}")
    if ex.get("prefix"):
        return os.path.expanduser(ex["prefix"])
    if ex.get("found_prefix"):         # an EA, Ubisoft or Battle.net game: the prefix its store's app is in
        return ex["found_prefix"]
    if ex.get("prefix_shared") or load_config().get("prefix_per_game") is False:
        return shared_prefix()
    return own_prefix_path(g)


def keep_existing_games_in_shared_prefix(db) -> int:
    """Once, when per-game prefixes arrive: Windows games that already ran (their saves and fixes live in the shared
    prefix) keep using it, so nothing that works changes. Returns how many were kept."""
    if load_config().get("prefix_per_game_since"):
        return 0
    n = 0
    for g in db.all():
        ex = json.loads(g.get("extra") or "{}")
        if not game_exe(g) or ex.get("prefix") or ex.get("prefix_shared"):
            continue
        if g.get("playtime") or g.get("last_played") or ex.get("proton_auto") or ex.get("last_exit") or ex.get("fixes"):
            ex["prefix_shared"] = True
            db.update(g["id"], extra=json.dumps(ex))
            n += 1
    from gs_util import update_config  # noqa: PLC0415
    update_config(prefix_per_game_since=int(time.time()))
    return n


def keep_used_prefix(db, gid: str):
    """After recovering the library: a Windows game that was played but has no prefix of its own was in the shared one
    (older backups don't say so). A new, empty prefix would look like its saves are gone."""
    g = db.get(gid)
    ex = json.loads(g.get("extra") or "{}")
    if game_exe(g) and (g.get("playtime") or g.get("last_played")) and game_prefix(g) == own_prefix_path(g) \
            and not Path(own_prefix_path(g)).is_dir() and Path(shared_prefix()).is_dir():
        ex["prefix_shared"] = True
        db.update(gid, extra=json.dumps(ex))


def move_to_own_prefix(db, g: dict) -> str:
    """Give a game that uses the shared prefix its own, starting as a copy of the shared one (saves and settings come
    along; on Btrfs the copy takes no extra space until something changes)."""
    ex = json.loads(g.get("extra") or "{}")
    before = dict(ex)
    src, dest = shared_prefix(), own_prefix_path(g)
    if not ex.get("prefix_shared") and not ex.get("prefix"):
        return dest
    if Path(src).is_dir() and not Path(dest).exists():
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        part = f"{dest}.copying"                    # (half a copy must never pass for the real thing)
        shutil.rmtree(part, ignore_errors=True)
        r = subprocess.run(["cp", "-a", "--reflink=auto", src, part], capture_output=True, text=True)
        if r.returncode == 0:
            os.replace(part, dest)
        else:
            shutil.rmtree(part, ignore_errors=True)
            raise RuntimeError("Couldn't copy the shared Wine prefix: " + (r.stderr.strip()[-200:] or "unknown error"))
    ex.pop("prefix_shared", None)
    ex.pop("prefix", None)
    merge_extra(db, g["id"], before, ex)
    return dest


def bundled_d3d8(exe: Path) -> str:
    """'on' = the game ships its own d3d8.dll and it's in use, 'off' = set aside, '' = none."""
    if (exe.parent / "d3d8.dll").exists():
        return "on"
    return "off" if any(exe.parent.glob("d3d8.dll.*")) else ""


def apply_fixes(g: dict, extra: dict, env: dict, exe: Path, dry=False):
    fixes = extra.get("fixes") or {}
    for k, on in fixes.items():
        if on and k in FIXES:
            env.update(FIXES[k][2])
    d, off = exe.parent / "d3d8.dll", exe.parent / "d3d8.dll.gameshelf-off"
    if dry:          # just showing the command (debug info): don't touch the game's files
        return
    try:
        if fixes.get("dx8") and d.exists():
            d.rename(off)
        elif not fixes.get("dx8") and off.exists() and not d.exists():
            off.rename(d)
    except OSError as e:
        log("dx8 fix:", e)


def install_runtimes(db: "DB", launcher: "Launcher", gid: str, verbs: list[str]):
    g = db.get(gid)
    verbs = [v for v in verbs if v in RUNTIMES]
    exe = game_exe(g) if g else None
    umu = which_any("umu-run")
    if not g or not verbs:
        raise RuntimeError("Nothing to install")
    if not exe or not umu:
        raise RuntimeError("This only works for Windows games Gameshelf starts itself (with umu-run).")
    ex = json.loads(g.get("extra") or "{}")
    prefix = game_prefix(g)
    env = dict(os.environ, WINEPREFIX=prefix, GAMEID=umu_gameid(g, str(exe)))
    env["PROTONPATH"] = launcher.pick_proton(g, ex, load_config())[1]
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    logp = DATA_DIR / "logs" / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[-70:] + "-winetricks.log")
    RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "running", "t": time.time()}

    def run():
        with open(logp, "w") as lf:
            rc = subprocess.call([umu, "winetricks", "-q", *verbs], env=env, stdout=lf, stderr=subprocess.STDOUT)
        names = ", ".join(RUNTIMES[v] for v in verbs)
        if rc == 0:
            cfg = load_config()
            pv = cfg.get("prefix_verbs") or {}
            pv[prefix] = sorted(set(pv.get(prefix, [])) | set(verbs))
            update_config(prefix_verbs=pv)
            RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "done", "t": time.time()}
            launcher.note(f"Installed {names} for {g['title']}. Try launching it again.")
        else:
            RUNTIME_JOBS[gid] = {"verbs": verbs, "state": "failed", "t": time.time(), "log": str(logp)}
            launcher.note(f"Installing {names} for {g['title']} didn't finish (see its log).")
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


def fixes_state(g: dict) -> dict:
    ex = json.loads(g.get("extra") or "{}")
    exe = game_exe(g)
    prefix = game_prefix(g) if exe else None
    return {"supported": bool(exe), "fixes": ex.get("fixes") or {},
            "available": [{"key": k, "label": v[0], "help": v[1]} for k, v in FIXES.items()],
            "runtimes": [{"verb": k, "label": v} for k, v in RUNTIMES.items()],
            "installed": (load_config().get("prefix_verbs") or {}).get(prefix, []) if prefix else [],
            "bundled_d3d8": bundled_d3d8(exe) if exe else "", "job": RUNTIME_JOBS.get(g["id"]),
            "steam_hint": g["source"] == "steam"}


# ---------- troubleshooting ----------
def _tail(p: Path, n=200_000) -> str:
    try:
        with open(p, "rb") as f:
            f.seek(max(0, p.stat().st_size - n))
            return f.read().decode(errors="ignore")
    except OSError:
        return ""


def troubleshoot(db: "DB", g: dict) -> dict:
    ex = json.loads(g.get("extra") or "{}")
    last = ex.get("last_exit") or {}
    exe = game_exe(g)
    L = json.loads(g.get("launch") or "{}")
    own = L.get("type") in ("file", "rom", "command")
    texts, sources = [], []
    if last.get("log") and Path(last["log"]).exists():
        texts.append(_tail(Path(last["log"])))
        sources.append("Gameshelf's launch log")
    folder = exe.parent if exe else (Path(g["path"]) if g.get("path") and Path(g["path"]).is_dir() else None)
    since = (last.get("time") or 0) - (last.get("seconds") or 0) - 120 if last.get("time") else time.time() - 14 * 86400
    if folder:
        for p in sorted([*folder.glob("*.txt"), *folder.glob("*.log"), *folder.glob("*/*.log")])[:80]:
            try:
                if p.stat().st_size < 2_000_000 and re.search(r"error|crash|log", p.name, re.I) and p.stat().st_mtime >= since:
                    texts.append(_tail(p, 20_000))
                    sources.append(p.name)
            except OSError:
                pass
    blob = "\n".join(texts)
    findings = []

    def add(title, detail, fixes=None):
        findings.append({"title": title, "detail": detail, "fixes": fixes or []})
    d3d8 = bundled_d3d8(exe) if exe else ""
    if re.search(r"D3DXERR|88760B5\d|d3dx9_\d+\.dll", blob, re.I) or (d3d8 == "on" and re.search(r"DirectX error", blob)):
        fx = []
        if d3d8 == "on":
            fx.append({"label": "Turn on DirectX 8 mode", "action": {"type": "fix", "key": "dx8"}})
        fx.append({"label": "Install DirectX 9 extras (D3DX)", "action": {"type": "runtimes", "verbs": ["d3dx9"]}})
        add("A DirectX helper library failed", "The game (or the DirectX wrapper it ships with) needs Microsoft's D3DX library, and Proton's "
            "built-in replacement couldn't handle it." + (" This game ships its own d3d8.dll, so DirectX 8 mode is the quickest fix." if d3d8 == "on" else ""), fx)
    missing = set()
    for m in re.finditer(r"(?:import_dll|load_dll|Library|could not load|not found)[^\n]{0,80}?\b([\w-]+\.dll)\b", blob, re.I):
        dll = m.group(1).lower()
        for pat, verb in DLL_VERBS:
            if re.fullmatch(pat + r"\.dll", dll):
                missing.add(verb)
    missing -= {"d3dx9"} if any(f["title"].startswith("A DirectX helper") for f in findings) else set()
    if missing:
        add("Missing Windows components", "The log shows the game looking for files from: " + ", ".join(RUNTIMES[v] for v in sorted(missing)) + ".",
            [{"label": "Install " + ", ".join(RUNTIMES[v] for v in sorted(missing)), "action": {"type": "runtimes", "verbs": sorted(missing)}}])
    if re.search(r"vkCreateInstance|VK_ERROR_(?!OUT_OF_DATE)|No Vulkan|Failed to create Vulkan|vulkan.*(?:failed|not supported)", blob, re.I):
        add("Vulkan couldn't start", "Proton draws games with Vulkan, and that failed. Updating Bazzite usually fixes the driver; meanwhile the OpenGL renderer can get the game running.",
            [{"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}])
    if re.search(r"(?:e|f|nt)sync[^\n]{0,60}(?:fail|error|could not)", blob, re.I):
        add("A sync problem", "The log mentions esync/fsync errors.", [{"label": "Turn off esync/fsync", "action": {"type": "fix", "key": "nosync"}}])
    if re.search(r"out of memory|bad_alloc|virtual memory|Not enough memory", blob, re.I):
        add("Ran out of memory", "Old 32-bit games can only use 2 GB unless told otherwise.", [{"label": "Give it more memory", "action": {"type": "fix", "key": "laa"}}])
    if re.search(r"page fault on (?:read|write|execute) access|Unhandled exception|EXCEPTION_ACCESS_VIOLATION", blob) and not findings:
        add("The game crashed", "It hit a memory error. With old games this often comes from having lots of CPU cores, or from the renderer.",
            [{"label": "Limit to 4 CPU cores", "action": {"type": "fix", "key": "cpu4"}},
             {"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}])
    if re.search(r"DirectX error|Direct3D[^\n]{0,40}(?:fail|error)|D3DERR", blob) and not findings:
        add("A DirectX error", "The game reported a graphics error.", [{"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}}]
            + ([{"label": "Turn on DirectX 8 mode", "action": {"type": "fix", "key": "dx8"}}] if d3d8 == "on" else []))
    if re.search(r"(?:Downloading|download)[^\n]*(?:failed|error)|urlopen error|Could not resolve host", blob, re.I):
        add("A download failed", "umu couldn't download Proton or its runtime. Check your internet connection and try again.")
    if g["source"] == "rom" and re.search(r"bios|firmware|keys", blob, re.I):
        add("The emulator needs BIOS or firmware files", "Open Settings → Emulators to see what's missing.", [{"label": "Check emulators", "action": {"type": "emulators"}}])
    if g["source"] == "rom" and re.search(r"No such file or directory|not installed|command not found|error: app/", blob, re.I):
        add("The emulator didn't start", "The emulator for this system may not be installed.", [{"label": "Check emulators", "action": {"type": "emulators"}}])
    fast_fail = last.get("code") not in (0, None) and (last.get("seconds") or 999) < 60
    if not findings and fast_fail and exe:
        add("Closed right away, no clear cause in the logs", "These usually help old Windows games, in this order.",
            [{"label": "Try the next Proton version", "action": {"type": "proton_next"}},
             {"label": "Use the OpenGL renderer", "action": {"type": "fix", "key": "wined3d"}},
             {"label": "Limit to 4 CPU cores", "action": {"type": "fix", "key": "cpu4"}}])
    for f in findings:     # hide fixes that are already on
        f["fixes"] = [x for x in f["fixes"] if not (x["action"].get("type") == "fix" and (ex.get("fixes") or {}).get(x["action"]["key"]))]
    excerpt = [ln for ln in blob.splitlines() if re.search(r"err:|error|fail|exception|fault|missing|not found", ln, re.I)
               and not re.search(r"unable to use parent for game drive|fixme:|ProtonFixes.*(?:WARN|INFO)", ln)][-25:]
    store_note = None if own else (f"{g['title']} is started by {g['store']}, so Gameshelf can't see its logs. In {g['store']}, these launch "
                                   "options often help old games: PROTON_USE_WINED3D=1 %command% (OpenGL renderer).")
    return {"findings": findings, "excerpt": "\n".join(excerpt), "sources": sources, "note": store_note,
            "last": last, "can_fix": bool(exe)}
