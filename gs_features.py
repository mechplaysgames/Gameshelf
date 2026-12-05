"""Gameshelf: Game fixes, troubleshooting, recomp finder, Heroic installs, time picker, news, leftovers, phone access."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from typing import TYPE_CHECKING

from gs_util import (
    CACHE_DIR,
    clean_rom_title,
    DATA_DIR,
    HERE,
    HOME,
    http_get,
    load_config,
    log,
    norm,
    parse_vdf_text,
    PLATFORMS,
    similar,
    update_config,
    UPDATE_REPO,
    VERSION,
    which_any,
)
from gs_sources import (_jload, heroic_roots, steam_roots, steam_store_cache, strip_html)
from gs_metadata import (umu_gameid)
from gs_tools import (gh_api, guess_repo, pick_asset)
from gs_view import (grouped, IMAGE_TYPES, public, running_games)
from gs_insights import (path_bytes, set_extra)

if TYPE_CHECKING:
    from gs_db import DB
    from gs_launch import Launcher
    from gs_sources import Library


# =========================================================================== #
# 1.8: game fixes, troubleshooting, recomp finder, Heroic installs, time picker,
#      Steam news, leftover cleanup, phone access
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


def game_prefix(g: dict) -> str:
    ex = json.loads(g.get("extra") or "{}")
    return os.path.expanduser(ex.get("prefix") or load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))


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
    have_repos = {str(json.loads(g.get("extra") or "{}").get("gh_repo") or guess_repo(Path(g.get("path") or "").name) or "").lower() for g in allg}
    have_names = " ".join(re.sub(r"[^a-z0-9]", "", Path(g.get("path") or "").name.lower()) for g in allg if g["source"] in ("folder", "manual"))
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
                rel = {"t": int(time.time()) - 86400 + 3600, "error": str(e)}
            cache[repo] = rel
        out.append({"repo": repo, "name": name, "plays": plays[0], "platform": PLATFORMS[pid][0], "installed": installed,
                    "roms": [{"id": g["id"], "title": g["title"], "file": json.loads(g.get("launch") or "{}").get("file")} for g in owned[:3]],
                    "tag": rel.get("tag"), "asset": rel.get("asset"), "size": rel.get("size"),
                    "available": bool(rel.get("url")), "error": rel.get("error"), "job": RECOMP_JOBS.get(repo)})
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "recomp_releases.json").write_text(json.dumps(cache))
    return out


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
                    if m.name.startswith("/") or ".." in Path(m.name).parts or m.islnk():
                        raise RuntimeError("unsafe file in download")
                t.extractall(out)
        kids = list(out.iterdir())
        src = kids[0] if len(kids) == 1 and kids[0].is_dir() else out
        shutil.copytree(src, folder, dirs_exist_ok=True, symlinks=True)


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


# ---------- "I've got N hours" ----------
def suggest(db: "DB", hours: float) -> dict:
    mins = hours * 60
    pool = []
    for k, lst in grouped([g for g in db.all("installed=1") if not g.get("hidden")]).items():
        g = lst[0]
        if (g.get("status") or "") in ("beaten", "dropped"):
            continue
        h = json.loads(g.get("extra") or "{}").get("hltb") or {}
        pool.append((g, h))
    pick = lambda g, h, why: {**public(g), "why": why, "hltb_main": h.get("main")}   # noqa: E731
    finish, short, keep = [], [], []
    for g, h in pool:
        played = g.get("playtime") or 0
        main = (h.get("main") or 0) * 60
        if main and played > 30 and 0 < main - played <= mins:
            finish.append((main - played, pick(g, h, f"About {fmtm(main - played)} left of the main story")))
        elif main and not played and main <= mins * 1.25:
            short.append((main, pick(g, h, f"Main story is about {fmtm(main)}")))
        if g.get("status") == "playing" or (played and g.get("last_played") and time.time() - g["last_played"] < 30 * 86400):
            if not (main and played >= main):
                keep.append((-(g.get("last_played") or 0), pick(g, h, "You've been playing this" + (f" · {fmtm(max(0, main - played))} left" if main else ""))))
    srt = lambda x: [i for _, i in sorted(x, key=lambda y: y[0])][:6]   # noqa: E731
    known = sum(1 for _, h in pool if h.get("main"))
    return {"finish": srt(finish), "short": srt(short), "keep": srt(keep), "known": known, "total": len(pool)}


def fmtm(m: float) -> str:
    return f"{round(m)} min" if m < 60 else f"{m / 60:.1f}".rstrip("0").rstrip(".") + " hrs"


# ---------- Steam news ----------
def bbcode_text(s: str) -> str:
    s = re.sub(r"\[(?:img|previewyoutube|video)[^\]]*\].*?\[/(?:img|previewyoutube|video)\]", " ", s or "", flags=re.S | re.I)
    s = re.sub(r"\[/?[a-z0-9*]+(?:=[^\]]*)?\]", " ", s, flags=re.I)
    s = re.sub(r"\{STEAM_CLAN_IMAGE\}\S*", " ", s)
    return re.sub(r"\s+", " ", strip_html(s)).strip()


def steam_news(appid: str) -> list[dict]:
    d = http_get(f"https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid={urllib.parse.quote(str(appid))}"
                 f"&count=6&maxlength=600&feeds=steam_community_announcements&format=json", timeout=15)
    return [{"title": i.get("title"), "url": i.get("url"), "date": i.get("date"), "text": bbcode_text(i.get("contents"))[:400]}
            for i in (d.get("appnews") or {}).get("newsitems", [])]


def game_news(db: "DB", g: dict, max_age=6 * 3600) -> list[dict]:
    if not g.get("steam_appid"):
        return []
    n = json.loads(g.get("extra") or "{}").get("news") or {}
    if not n or time.time() - n.get("t", 0) > max_age:
        n = {"t": int(time.time()), "items": steam_news(g["steam_appid"])}
        set_extra(db, g["id"], news=n)
    return n["items"]


# ---------- leftovers ----------
def steam_libraries() -> list[Path]:
    libs = []
    for root in steam_roots():
        libs.append(root / "steamapps")
        lf = root / "steamapps/libraryfolders.vdf"
        try:
            for v in parse_vdf_text(lf.read_text(errors="ignore")).get("libraryfolders", {}).values():
                if isinstance(v, dict) and v.get("path"):
                    libs.append(Path(v["path"]) / "steamapps")
        except OSError:
            pass
    return list(dict.fromkeys(p for p in libs if p.is_dir()))


def find_leftovers(db: "DB") -> list[dict]:
    out = []
    libs = steam_libraries()
    installed = {a.stem.split("_", 1)[1] for lib in libs for a in lib.glob("appmanifest_*.acf")}
    names = steam_store_cache()
    if libs:
        for lib in libs:
            for kind, sub, warn in (("Proton prefix", "compatdata", True), ("Shader cache", "shadercache", False)):
                for d in (lib / sub).glob("*") if (lib / sub).is_dir() else []:
                    if not d.is_dir() or not d.name.isdigit() or d.name == "0" or int(d.name) >= 2 ** 31 or d.name in installed:
                        continue
                    title = (names.get(d.name) or {}).get("name") or f"Steam app {d.name}"
                    out.append({"kind": kind, "title": title, "path": str(d), "warn": warn, "store": "Steam"})
    used = {os.path.realpath(game_prefix(g)) for g in db.all() if game_exe(g)}
    used.add(os.path.realpath(os.path.expanduser(load_config().get("wineprefix") or str(HOME / "Games/umu/umu-default"))))
    umu = HOME / "Games" / "umu"
    for d in umu.glob("*") if umu.is_dir() else []:
        if d.is_dir() and os.path.realpath(d) not in used and (d / "drive_c").exists():
            out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Gameshelf"})
    hp = HOME / "Games" / "Heroic" / "Prefixes" / "default"
    if hp.is_dir():
        inst = {norm(g["title"]) for g in db.all("source='heroic' AND installed=1")}
        for d in hp.glob("*"):
            if d.is_dir() and norm(d.name) not in inst and (d / "drive_c").exists():
                out.append({"kind": "Proton prefix", "title": d.name, "path": str(d), "warn": True, "store": "Heroic"})
    for x in out:
        x["bytes"] = path_bytes(Path(x["path"]))
    return sorted([x for x in out if x["bytes"] > 0], key=lambda x: -x["bytes"])


def remove_leftovers(db: "DB", paths: list[str]) -> dict:
    allowed = {x["path"]: x for x in find_leftovers(db)}
    freed, done, failed = 0, 0, []
    gio = shutil.which("gio")
    for p in paths:
        x = allowed.get(p)
        if not x:
            failed.append(p)
            continue
        try:
            if gio:      # recoverable from the Trash; if that fails, leave it alone rather than delete for good
                if subprocess.call([gio, "trash", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) != 0:
                    failed.append(p)
                    continue
            else:
                shutil.rmtree(p)
            freed += x["bytes"]
            done += 1
        except OSError:
            failed.append(p)
    return {"removed": done, "freed": freed, "failed": len(failed), "trash": bool(gio)}


# ---------- phone access ----------
PAIRING = {"code": None, "until": 0.0, "fails": []}


def lan_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def phone_cfg() -> dict:
    return {"enabled": False, "port": 8767, "devices": {}, **(load_config().get("phone") or {})}


def phone_info() -> dict:
    p = phone_cfg()
    return {"enabled": p["enabled"], "url": f"http://{lan_ip()}:{p['port']}", "running": PHONE.running(),
            "devices": [{"id": k[:12], "name": v.get("name"), "added": v.get("added"), "last": v.get("last")} for k, v in p["devices"].items()],
            "code": PAIRING["code"] if time.time() < PAIRING["until"] else None, "until": PAIRING["until"]}


def make_phone_handler(db: "DB", launcher: "Launcher"):
    page = HERE / "phone.html"

    class P(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", headers=None):
            b = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def device(self):
            ck = dict(x.strip().split("=", 1) for x in (self.headers.get("Cookie") or "").split(";") if "=" in x)
            tok = ck.get("gsdev")
            if not tok:
                return None
            h = hashlib.sha256(tok.encode()).hexdigest()
            p = phone_cfg()
            dev = p["devices"].get(h)
            if dev and time.time() - (dev.get("last") or 0) > 3600:
                dev["last"] = int(time.time())
                update_config(phone={**p, "devices": {**p["devices"], h: dev}})
            return dev

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path in ("/", "/index.html"):
                if not page.exists():
                    return self.send(503, "<h2>Gameshelf is still setting up phone access. Refresh in a minute.</h2>", "text/html")
                return self.send(200, page.read_text().replace("__VERSION__", VERSION), "text/html; charset=utf-8",
                                 {"Cache-Control": "no-store"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            if u.path == "/p/games":
                out = []
                for k, lst in grouped([g for g in db.all() if not g.get("hidden")]).items():
                    g = lst[0]
                    pg = public(g)
                    out.append({k2: pg.get(k2) for k2 in ("id", "title", "cover", "store", "platform", "installed", "playtime",
                                                           "last_played", "favorite", "status")})
                return self.send(200, out)
            if u.path == "/p/status":
                return self.send(200, {"running": [{"id": i, "title": (db.get(i) or {}).get("title", "")} for i in running_games(launcher)],
                                       "version": VERSION})
            if u.path == "/p/wishlist":
                return self.send(200, db.wish_all())
            if u.path == "/img":
                g = db.get(q.get("id", ""))
                p = Path(g.get(q.get("k", "cover")) or "") if g and q.get("k", "cover") in ("cover", "hero", "logo") else None
                if not p or not p.is_file():
                    return self.send(404, b"", "text/plain")
                return self.send(200, p.read_bytes(), IMAGE_TYPES.get(p.suffix.lower(), "application/octet-stream"), {"Cache-Control": "max-age=86400"})
            self.send(404, {"error": "unknown"})

        def do_POST(self):
            n = min(int(self.headers.get("Content-Length") or 0), 10_000)
            try:
                b = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                b = {}
            if self.headers.get("X-Gameshelf") != "1":       # stops other websites from posting here
                return self.send(403, {"error": "forbidden"})
            if self.path == "/p/pair":
                now = time.time()
                PAIRING["fails"] = [t for t in PAIRING["fails"] if now - t < 600]
                if len(PAIRING["fails"]) >= 5:
                    return self.send(429, {"error": "Too many tries. Wait 10 minutes."})
                if not PAIRING["code"] or now > PAIRING["until"] or not secrets.compare_digest(str(b.get("code", "")).strip(), PAIRING["code"]):
                    PAIRING["fails"].append(now)
                    return self.send(403, {"error": "That code isn't right, or it expired. Get a new one in Gameshelf → Settings → Phone."})
                tok = secrets.token_urlsafe(32)
                p = phone_cfg()
                p["devices"][hashlib.sha256(tok.encode()).hexdigest()] = {"name": str(b.get("name") or "Phone")[:40], "added": int(now), "last": int(now)}
                update_config(phone=p)
                PAIRING.update(code=None, until=0)
                launcher.note(f"Paired {str(b.get('name') or 'a phone')[:40]} with Gameshelf.")
                return self.send(200, {"ok": True}, headers={"Set-Cookie": f"gsdev={tok}; Max-Age=31536000; HttpOnly; SameSite=Strict; Path=/"})
            if not self.device():
                return self.send(401, {"error": "not paired"})
            try:
                if self.path == "/p/launch":
                    g = db.get(b.get("id", ""))
                    if not g or not g.get("installed"):
                        raise RuntimeError("That game isn't installed")
                    return self.send(200, {"result": launcher.launch(g["id"]), "title": g["title"]})
                if self.path == "/p/forget":
                    return self.send(200, {"ok": True}, headers={"Set-Cookie": "gsdev=; Max-Age=0; Path=/"})
            except Exception as e:  # noqa: BLE001
                return self.send(400, {"error": str(e)})
            self.send(404, {"error": "unknown"})
    return P


def ensure_app_files():
    """Updaters before 1.8 only copied a fixed list of files: fetch any page this version needs that didn't come along."""
    for name in ("phone.html",):
        if not (HERE / name).exists():
            try:
                data = http_get(f"https://raw.githubusercontent.com/{UPDATE_REPO}/v{VERSION}/{name}", timeout=30, raw=True)
                if data.lstrip().startswith(b"<!DOCTYPE html>"):
                    (HERE / name).write_bytes(data)
                    log("fetched missing", name)
            except Exception as e:  # noqa: BLE001
                log(f"couldn't fetch {name}:", e)


class PhoneServer:
    def __init__(self):
        self.httpd, self.db, self.launcher = None, None, None

    def setup(self, db, launcher):
        self.db, self.launcher = db, launcher

    def running(self) -> bool:
        return self.httpd is not None

    def start(self):
        if self.httpd or not self.db:
            return
        p = phone_cfg()
        try:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", int(p["port"])), make_phone_handler(self.db, self.launcher))
        except OSError as e:
            log("phone access couldn't start:", e)
            self.httpd = None
            raise RuntimeError(f"Couldn't open port {p['port']}: {e}") from e
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        log("phone access on", phone_info()["url"])

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None


PHONE = PhoneServer()
