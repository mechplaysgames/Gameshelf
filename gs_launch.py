"""Gameshelf: Launching games and the self-updater."""

from __future__ import annotations

import json
import os
import re
import shlex
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gs_db import (set_extra)
from gs_util import (
    DATA_DIR,
    edition,
    github,
    HERE,
    HOME,
    http_get,
    in_game_mode,
    load_config,
    log,
    names_file,
    PLATFORMS,
    report,
    retroarch_core,
    update_config,
    UPDATE_REPO,
    VERSION,
    which_any,
)
from gs_sources import (_kind)
from gs_tuning import (apply_fixes, apply_perf, effective_perf, FIXES, installed_protons, perf_tools, shader_cache_env, umu_gameid)
from gs_saves import (cloud_after_backup, ludusavi_cmd, save_backup)
import gs_archive

if TYPE_CHECKING:
    from gs_db import DB


# =========================================================================== #
# Launching
# =========================================================================== #
def split_launch_options(raw: str) -> tuple[list[str], list[str], dict]:
    """Extra launch options, Steam-style. Plain text ('-windowed') goes after the game.
    With %command%, 'VAR=1 wrapper --flag %command% -arg' sets VAR=1, runs the game inside
    'wrapper --flag', and passes -arg to the game. Returns (game args, wrapper, env)."""
    if not (raw or "").strip():
        return [], [], {}
    toks = shlex.split(raw)
    if "%command%" not in toks:
        return toks, [], {}
    i = toks.index("%command%")
    pre, post = toks[:i], [t for t in toks[i + 1:] if t != "%command%"]
    env = {}
    while pre and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", pre[0]):
        k, v = pre.pop(0).split("=", 1)
        env[k] = v
    return post, pre, env


def reads_playlists(command: str) -> bool:
    """Can this emulator open an .m3u playlist? PCSX2, Flycast and these others can't: they get the first disc."""
    return bool(re.search(r"retroarch", command, re.I)) or not re.search(r"pcsx2|flycast|xemu|ppsspp|rpcs3", command, re.I)


HISTORY_KEEP = 10
HISTORY_LOG_MAX = 400_000      # the start and the end of a very long log are what matter


def history_dir(gid: str) -> Path:
    return DATA_DIR / "logs/history" / re.sub(r"[^A-Za-z0-9]+", "_", gid)[-80:]


def add_history(db: "DB", gid: str, start: int, entry: dict, logpath: Path):
    """Remember this launch (the last 10 per game), with a copy of its log."""
    d = history_dir(gid)
    d.mkdir(parents=True, exist_ok=True)
    try:
        with open(logpath, "rb") as f:
            data = f.read(HISTORY_LOG_MAX // 2)
            size = os.fstat(f.fileno()).st_size
            if size > HISTORY_LOG_MAX:
                f.seek(-HISTORY_LOG_MAX // 2, os.SEEK_END)
                data += b"\n\n... (the middle of this long log was left out) ...\n\n"
            data += f.read()
        (d / f"{start}.log").write_bytes(data)
    except OSError as e:
        log("launch history: couldn't keep the log:", repr(e))
    with db.lock:
        g = db.get(gid)
        if not g:
            return
        old = json.loads(g.get("extra") or "{}").get("launches") or []
        keep = [{"start": start, **entry}, *old][:HISTORY_KEEP]
        set_extra(db, gid, launches=keep)
    names = {f"{x['start']}.log" for x in keep}
    for f in d.glob("*.log"):
        if f.name not in names:
            f.unlink(missing_ok=True)


def history_log(gid: str, start) -> str | None:
    f = history_dir(gid) / f"{int(start)}.log"
    return f.read_text(errors="replace") if f.is_file() else None


class Launcher:
    FAIL_SECONDS = 25      # a Windows game that dies faster than this (with an error) "didn't start"
    SAVE_EVERY = 60        # seconds between saving a running game's play time
    preparing: set[str] = set()     # games being got ready right now (a second Play mustn't start them twice)
    GOOD_SECONDS = 90      # ...and one that runs this long "works" with that Proton

    def __init__(self, db: DB):
        self.db = db
        self.running: dict[str, subprocess.Popen] = {}
        self.tags: dict[str, str] = {}      # game id -> marker put in the game's environment (see stop)
        self.started: dict[str, float] = {}  # game id -> when it was launched (for the overlay)
        self.live: dict[str, dict] = {}      # game id -> what the overlay can change while it runs (gs_live)
        self.events: list[dict] = []

    def note(self, msg: str):
        self.events.append({"t": time.time(), "msg": msg})
        self.events = self.events[-20:]
        log(msg)

    def pick_proton(self, g: dict, extra: dict, cfg: dict) -> tuple[str, str]:
        """(name, PROTONPATH) for this launch: your choice > what worked before > next one to try."""
        protons = installed_protons()
        if extra.get("proton"):
            val = extra["proton"]
            return next(((n, p) for n, p in protons if p == val or n == val), (val, val))
        auto = extra.get("proton_auto") or {}
        if auto.get("good"):
            hit = next(((n, p) for n, p in protons if p == auto["good"]), None)
            if hit:
                return hit
        default = cfg.get("proton") or "GE-Proton"
        order = sorted(protons, key=lambda x: x[1] != default)
        for n, p in order:
            if p not in auto.get("failed", []):
                return n, p
        return order[0]

    def build(self, g: dict, dry=False) -> tuple[list[str], dict, str | None]:
        cmd, env, cwd = self._build(g, dry)
        L = json.loads(g.get("launch") or "{}")
        _, wrap, _ = split_launch_options(json.loads(g.get("extra") or "{}").get("args", ""))
        if wrap and wrap[0] == "gamescope" and in_game_mode():
            # already inside gamescope (Steam Game Mode): a second one won't start, so skip it
            wrap = wrap[wrap.index("--") + 1:] if "--" in wrap else []
        if wrap and L.get("type") in ("file", "rom", "command"):
            cmd = wrap + cmd
        return cmd, env, cwd

    def _build(self, g: dict, dry=False) -> tuple[list[str], dict, str | None]:
        cfg = load_config()
        L = json.loads(g.get("launch") or "{}")
        extra = json.loads(g.get("extra") or "{}")
        args, wrap, wrap_env = split_launch_options(extra.get("args", ""))
        env = dict(os.environ)
        env.update(wrap_env)
        t = L.get("type")
        if t == "url":
            return ["xdg-open", L["url"]], env, None
        if t == "cmd":
            return list(L["cmd"]), env, None
        if t == "rom":
            tmpl = cfg["emulators"].get(L["platform"], "")
            if not tmpl:
                raise RuntimeError(f"No emulator set for {PLATFORMS[L['platform']][0]}. Add one in Settings → Emulators.")
            # zipped ROMs: the unpacked copy (launch() made sure it's there), or the archive if the emulator opens those
            real_file = (lambda f: f) if gs_archive.opens_archives(L["platform"], tmpl) else gs_archive.actual
            rom, discs = real_file(L["file"]), [real_file(d) for d in L.get("discs") or []]
            dirs = {str(Path(rom).parent)}
            if len(discs) > 1:
                dirs |= {str(Path(d).parent) for d in discs}
            if len(discs) > 1 and reads_playlists(tmpl):
                # multi-disc game: an .m3u playlist lets the emulator swap discs
                m3u_dir = DATA_DIR / "m3u"
                m3u_dir.mkdir(parents=True, exist_ok=True)
                m3u = m3u_dir / (re.sub(r"[^A-Za-z0-9 ._-]+", "_", g["title"])[:80] + ".m3u")
                m3u.write_text("\n".join(discs) + "\n")
                rom = str(m3u)
                dirs.add(str(m3u_dir))
            parts = []
            for tok in shlex.split(tmpl):
                tok = re.sub(r"\{core:([^}]+)\}", lambda m: retroarch_core(m.group(1)), tok)
                parts.append(tok.replace("{rom}", rom))
            if parts[:2] == ["flatpak", "run"]:
                # sandboxed emulators can't always see ~/Games: give this one access to the game's folder(s), and to
                # the real folder when the game (or its folder) is a shortcut to another drive
                for f in [real_file(L["file"]), *discs]:
                    real = Path(os.path.realpath(f))
                    if real != Path(f):
                        dirs.add(str(real.parent))
                for d in sorted(dirs):
                    parts.insert(2, f"--filesystem={d}")
            return parts + args, env, str(Path(L["file"]).parent)
        if t == "file":
            f = Path(L["file"])
            if not f.exists():
                raise RuntimeError(f"Can't find {f}")
            cwd = str(f.parent)
            kind = _kind(f) or ("exe" if f.suffix.lower() in (".exe", ".msi", ".bat") else None)
            if kind == "exe" or f.suffix.lower() in (".msi", ".bat"):
                umu = which_any("umu-run")
                from gs_tuning import game_prefix  # noqa: PLC0415
                env["WINEPREFIX"] = game_prefix(g)
                Path(env["WINEPREFIX"]).mkdir(parents=True, exist_ok=True)
                apply_fixes(g, extra, env, f, dry)
                if umu:
                    env["GAMEID"] = umu_gameid(g, str(f))
                    pname, ppath = self.pick_proton(g, extra, cfg)
                    env["PROTONPATH"] = ppath
                    env["GAMESHELF_PROTON_NAME"] = pname
                    if env["GAMEID"] != "umu-default":
                        env.setdefault("STORE", {"Epic": "egs", "GOG": "gog", "Amazon": "amazon"}.get(g.get("store", ""), "none"))
                    return [umu, str(f)] + args, env, cwd
                if shutil.which("wine"):
                    return ["wine", str(f)] + args, env, cwd
                raise RuntimeError("Windows games need umu-run (Bazzite includes it) or wine.")
            if kind == "sh":
                return ["bash", str(f)] + args, env, cwd
            if not os.access(f, os.X_OK):
                os.chmod(f, f.stat().st_mode | 0o111)
            return [str(f)] + args, env, cwd
        if t == "command":
            return shlex.split(L["command"]) + args, env, L.get("cwd")
        raise RuntimeError("This game has no launch method - edit it to pick one.")

    def learn(self, g: dict, proton: str, pname: str, rc: int, secs: int):
        """Remember which Proton works for this game; move on to the next one if it crashed at startup."""
        extra = json.loads(g.get("extra") or "{}")
        auto = extra.setdefault("proton_auto", {"failed": []})
        auto.setdefault("failed", [])
        if secs >= self.GOOD_SECONDS:
            if auto.get("good") != proton:
                auto["good"] = proton
                self.note(f"{g['title']} works with {pname} — it'll use that from now on.")
        elif secs < self.FAIL_SECONDS and rc not in (0, None) and auto.get("good") != proton:
            if proton not in auto["failed"]:
                auto["failed"].append(proton)
            nxt = self.pick_proton(g, extra, load_config())[0]
            if len(auto["failed"]) >= len(installed_protons()):
                auto["failed"] = []
                self.note(f"{g['title']} didn't start with any Proton version. Check ✎ Edit → Launch.")
            else:
                self.note(f"{g['title']} closed right away on {pname}. Next launch will try {nxt}.")
        auto["last"] = pname
        set_extra(self.db, g["id"], proton_auto=auto)

    def launch(self, gid: str) -> str:
        g = self.db.get(gid)
        if not g:
            raise RuntimeError("Game not found")
        if gid in self.running and self.running[gid].poll() is None:
            return "already running"
        with self.db.lock:
            if gid in self.preparing:
                return "already running"
            self.preparing.add(gid)
        try:
            return self._launch(gid, g)
        finally:
            self.preparing.discard(gid)

    def unpack(self, g: dict):
        """A zipped ROM whose emulator can't open archives: make the unpacked copy first."""
        L = json.loads(g.get("launch") or "{}")
        if L.get("type") != "rom":
            return
        f = L.get("file") or ""
        if not os.path.exists(f) and not (gs_archive.is_archive(f) and gs_archive.unpacked(f)):
            raise RuntimeError(f"Can't find {f}")
        zipped = [f for f in dict.fromkeys([L.get("file") or "", *(L.get("discs") or [])]) if gs_archive.is_archive(f)]
        if zipped and not gs_archive.opens_archives(L["platform"], load_config()["emulators"].get(L["platform"], "")):
            for f in zipped:
                gs_archive.prepare(f, L["platform"], self.note)

    def _launch(self, gid: str, g: dict) -> str:
        t0 = time.monotonic()
        steps: list[tuple[str, float]] = []
        mark = lambda name: steps.append((name, time.monotonic()))  # noqa: E731 - how long each step took (log)
        self.unpack(g)
        mark("unpacking")
        cmd, env, cwd = self.build(g)
        mark("command and Proton")
        L0 = json.loads(g.get("launch") or "{}")
        cfg = load_config()
        extra0 = json.loads(g.get("extra") or "{}")
        if L0.get("type") in ("file", "rom", "command"):
            perf = effective_perf(cfg.get("perf_defaults") or {}, extra0.get("perf") or {}, L0.get("type"))
            try:
                import gs_displays  # noqa: PLC0415
                perf, screen = gs_displays.for_launch(perf, extra0.get("perf") or {}, L0.get("type"))
                if screen:
                    log("display profile:", g["title"], "-", screen, {k: perf.get(k) for k in ("fps_cap", "hdr", "width", "height") if perf.get(k) is not None})
            except Exception as e:  # noqa: BLE001
                log("display profile:", repr(e))
            before = env.get("MANGOHUD_CONFIG")
            cmd = apply_perf(cmd, env, perf)
            self.live.pop(gid, None)
            try:
                import gs_live  # noqa: PLC0415
                if not before:                # (your own launch options keep deciding what MangoHud does)
                    cmd, live = gs_live.prepare(gid, cmd, env, perf, perf_tools(), L0)
                    if live:
                        self.live[gid] = live
            except Exception as e:  # noqa: BLE001
                log("in-game settings:", repr(e))
            env.update({k: v for k, v in shader_cache_env(g).items() if k not in env})
        mark("performance options")
        if cfg.get("controller_fixes", True) and L0.get("type") in ("file", "rom", "command"):
            try:                              # Steam's controller copy hidden, the game's controller mode, Player 1
                from gs_controllers import apply_to_command, controller_env, controllers, fix_player1  # noqa: PLC0415
                ctrls = controllers()
                cenv, cnote = controller_env(extra0.get("controller_mode") or "auto", ctrls,
                                             windows="PROTONPATH" in env or "WINEPREFIX" in env)
                env.update(cenv)
                cmd = apply_to_command(cmd, cenv)
                if L0.get("type") == "rom" and L0.get("platform") in ("ps1", "ps2"):
                    from gs_emu import setup as emu_setup  # noqa: PLC0415
                    s = emu_setup(L0["platform"], cfg)
                    visible = len([c for c in ctrls if not c["virtual"]]) if "SDL_GAMECONTROLLER_IGNORE_DEVICES" in cenv else len(ctrls)
                    if s.get("config") and fix_player1(s["config"] / ("inis/PCSX2.ini" if s["emu"] == "pcsx2" else "settings.ini"),
                                                       "Pad1", visible):
                        cnote += ("; " if cnote else "") + f"{s['name']} Player 1 moved to your controller"
                if cnote:
                    log("controllers:", g["title"], "-", cnote)
            except Exception as e:  # noqa: BLE001
                log("controllers:", repr(e))
        mark("controllers")
        if cfg.get("backup_before_launch") and extra0.get("backup", True) and g["source"] != "rom" and L0.get("type") != "rom" \
                and ludusavi_cmd():
            try:
                log("save backup:", g["title"], "-", save_backup(g, db=self.db, wait=4))   # finished before the game can touch its saves
            except Exception as e:  # noqa: BLE001
                report("backup skipped:", e)
        mark("save backup (Ludusavi)")
        vault_before = None
        if L0.get("type") == "rom":
            try:                      # an emulated game's saves: a versioned backup in the save vault, then note what's there
                import gs_vault  # noqa: PLC0415
                sc = gs_vault.scope(g, cfg)               # once: where the saves are (may read the disc's ID)
                if sc["platform"] and cfg.get("backup_before_launch") and extra0.get("backup", True):
                    r = gs_vault.backup(g, "launch", cfg, sc=sc)
                    log("save vault:", g["title"], "-", "backed up" if r.get("made") else r.get("why"))
                    if r.get("made"):
                        cloud_after_backup()
                vault_before = gs_vault.signature(sc["paths"]) if sc["platform"] else None
            except Exception as e:  # noqa: BLE001
                report("save vault: backup skipped:", e)
        mark("save vault")
        log("launch:", g["title"], "→", " ".join(shlex.quote(c) for c in cmd),
            f"[GAMEID={env.get('GAMEID')} PROTON={env.get('GAMESHELF_PROTON_NAME')}]" if "PROTONPATH" in env else "")
        (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
        logpath = DATA_DIR / "logs" / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[-80:] + ".log")
        if not hasattr(self, "logpaths"):
            self.logpaths = {}
        self.logpaths[gid] = logpath          # (to tell when a game is still waiting for Proton to download)
        logf = open(logpath, "w")
        logf.write(f"# {g['title']} - {time.strftime('%Y-%m-%d %H:%M:%S')}\n# {' '.join(shlex.quote(c) for c in cmd)}\n")
        for k in ("GAMEID", "PROTONPATH", "WINEPREFIX", "MANGOHUD", "DXVK_HDR", "PROTON_ENABLE_WAYLAND", "ENABLE_HDR_WSI", "SDL_GAMECONTROLLER_IGNORE_DEVICES", "PROTON_PREFER_SDL",
                  "PROTON_SONY_HIDRAW_XINPUT", "PROTON_SONY_DUALSENSE_AS_DUALSHOCK4", *{e for v in FIXES.values() for e in v[2]}):
            if k in env:
                logf.write(f"# {k}={env[k]}\n")
        logf.flush()
        shutil.copy2(logpath, DATA_DIR / "last-launch.log") if logpath.exists() else None
        tag = secrets.token_hex(6)
        env["GAMESHELF_LAUNCH"] = tag       # every process the game starts inherits this, so Force quit can find them all
        try:
            p = subprocess.Popen(cmd, env=env, cwd=cwd, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        except FileNotFoundError as e:
            if cwd and not os.path.isdir(cwd):
                raise RuntimeError(f"Can't find the folder {cwd}") from e
            raise RuntimeError(f"Couldn't start {cmd[0]}: it isn't installed, or it was moved."
                               + (" Check Settings → Emulators." if L0.get("type") == "rom" else "")) from e
        finally:
            logf.close()                    # (the game has its own copy)
        mark("starting it")
        total, prev, parts = (time.monotonic() - t0) * 1000, t0, []
        for name, t in steps:
            if (t - prev) * 1000 >= 10:
                parts.append(f"{name} {(t - prev) * 1000:.0f} ms")
            prev = t
        log(f"launch timing: {g['title']} - {total:.0f} ms from Play to starting the game" + (f" ({', '.join(parts)})" if parts else ""))
        if not hasattr(self, "tags"):
            self.tags = {}
        self.tags[gid] = tag
        if not hasattr(self, "started"):
            self.started = {}
        self.started[gid] = time.time()
        self.last_proc = p
        self.last_launch, self.last_launch_id = time.time(), gid
        self.last_launch_store = L0.get("type") not in ("file", "rom", "command")       # Steam, Heroic... start it: that can take a while
        start, mono = int(time.time()), time.monotonic()      # (monotonic stops while the PC sleeps)
        if g.get("installed"):
            self.db.update(gid, last_played=start)
        L = json.loads(g.get("launch") or "{}")
        if L.get("type") in ("file", "rom", "command"):  # we own the process -> track playtime
            self.running[gid] = p

            proton = env.get("PROTONPATH")
            pname = env.get("GAMESHELF_PROTON_NAME")
            pinned = bool(json.loads(g.get("extra") or "{}").get("proton"))

            def wait():
                saved = 0        # minutes added so far

                def save_time(secs):
                    # every minute, not just at the end: a crash or power cut loses a minute at most, and a session
                    # past midnight counts for the days it was really played on
                    nonlocal saved
                    new = secs // 60 - saved
                    if new <= 0:
                        return
                    with self.db.lock:
                        now = self.db.get(gid)
                        if now:
                            self.db.update(gid, playtime=(now.get("playtime") or 0) + new, last_played=int(time.time()))
                    saved += new
                while True:
                    try:
                        rc = p.wait(timeout=self.SAVE_EVERY)
                        break
                    except subprocess.TimeoutExpired:
                        try:
                            save_time(int(time.monotonic() - mono))
                        except Exception as e:  # noqa: BLE001
                            log("saving play time:", repr(e))
                secs = int(time.monotonic() - mono)
                cur = self.db.get(gid)
                if cur:
                    ex = {"last_exit": {"code": rc, "seconds": secs, "time": int(time.time()), "log": str(logpath)}}
                    if secs < 30 and rc not in (0, None) and not getattr(p, "gs_force_quit", False):
                        try:              # it didn't really start: say why, in plain words
                            from gs_diagnose import diagnose  # noqa: PLC0415
                            d = diagnose(Path(logpath).read_text(errors="replace"), rc, secs, windows=bool(proton))
                            ex["last_exit"]["why"] = d
                            self.note(f"{cur['title']} didn't start: {d['why']}")
                        except Exception as e:  # noqa: BLE001
                            log("diagnose:", repr(e))
                    set_extra(self.db, gid, **ex)
                    add_history(self.db, gid, start, {"code": rc, "seconds": secs, "proton": pname, "why": (ex["last_exit"].get("why") or {}).get("why"),
                                                      "forced": bool(getattr(p, "gs_force_quit", False))}, logpath)
                    cur = self.db.get(gid)
                if cur:
                    save_time(secs)
                    cur = self.db.get(gid)
                if cur and L.get("type") == "rom" and L.get("platform") in ("ps1", "ps2"):
                    try:      # discs Gameshelf can't read itself (CHD): remember the ID the emulator reported
                        from gs_emu import learn_disc_id  # noqa: PLC0415
                        ex = json.loads(cur.get("extra") or "{}")
                        if not (ex.get("disc") or {}).get("serial"):
                            did = learn_disc_id(cur, start)
                            if did:
                                set_extra(self.db, gid, disc=did)
                                cur = self.db.get(gid)
                    except Exception as e:  # noqa: BLE001
                        log("couldn't read the disc ID from the emulator's log:", repr(e))
                if cur and vault_before is not None:
                    try:      # which saves did it change? those are this game's own (what a restore puts back)
                        import gs_vault  # noqa: PLC0415
                        after = gs_vault.signature(gs_vault.scope(cur)["paths"])
                        new = gs_vault.learn(cur, vault_before, after)
                        if new is not None:
                            set_extra(self.db, gid, vault_items=new)
                            cur = self.db.get(gid)
                    except Exception as e:  # noqa: BLE001
                        log("save vault: couldn't check which saves changed:", repr(e))
                if cur and proton and not pinned and not getattr(p, "gs_force_quit", False):     # you quit it: that's no crash
                    self.learn(cur, proton, pname, rc, secs)

            def finish():
                try:
                    wait()
                finally:
                    with self.db.lock:
                        if self.running.get(gid) is p:       # (you may have started it again meanwhile)
                            self.running.pop(gid, None)
            self.waiter = threading.Thread(target=finish, daemon=True)
            self.waiter.start()
        return "launched"


    # ------------------------------------------------------------------ #
    # Force quit
    # ------------------------------------------------------------------ #
    def game_pids(self, gid: str, p: subprocess.Popen | None = None, tag: str | None = None) -> set[int]:
        """Every process that belongs to a game Gameshelf launched: the command itself, everything it started
        (Proton/Wine helpers, emulator windows) and anything that detached but still carries the game's marker
        (wineserver, flatpak sandboxes)."""
        p = p or self.running.get(gid)
        tag = tag or (getattr(self, "tags", {}) or {}).get(gid)
        if not p:
            return set()
        me, parent, out = os.getpid(), {}, set()
        for d in os.listdir("/proc"):
            if not d.isdigit() or int(d) == me:
                continue
            pid = int(d)
            try:
                stat = Path(f"/proc/{pid}/stat").read_text()
                fields = stat[stat.rindex(")") + 2:].split()
                if fields[0] == "Z":            # already dead, just waiting to be collected
                    continue
                parent[pid], pgid = int(fields[1]), int(fields[2])
            except (OSError, ValueError, IndexError):
                continue
            if pid == p.pid or pgid == p.pid:
                out.add(pid)
            elif tag:
                try:
                    if f"GAMESHELF_LAUNCH={tag}".encode() in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                        out.add(pid)
                except OSError:
                    pass
        grew = True
        while grew:                             # children of anything already found
            new = {pid for pid, pp in parent.items() if pp in out and pid not in out}
            out |= new
            grew = bool(new)
        return out

    LAUNCHERS = {"steam", "steamwebhelper", "heroic", "lutris", "gameshelf", "python3", "bash", "sh", "kwin_wayland",
                 "plasmashell", "obs", "electron", "gameshelf-desktop"}
    WINE_HELPERS = {"wineserver", "wine64-preloader", "wine-preloader", "services.exe", "winedevice.exe", "plugplay.exe",
                    "explorer.exe", "rpcss.exe", "svchost.exe", "tabtip.exe", "conhost.exe", "start.exe", "rundll32.exe",
                    "steam.exe", "wineboot.exe", "winemenubuilder.exe"}

    def external_pids(self, g: dict) -> set[int]:
        """Processes of a game started by Steam, Heroic, Lutris or from its folder (not by Gameshelf): found by Steam's
        game ID, which Steam puts on every process it launches, or by the game's install folder; plus the Wine helpers
        left running in that game's prefix. Never Steam, Heroic, Gameshelf or anything outside the game."""
        appid = str(g.get("steam_appid") or "") if g.get("source") == "steam" else ""
        path = (g.get("path") or "").lower().rstrip("/")
        if len(path) < 12 or path in (str(HOME).lower(), str(HOME / "Games").lower()):
            path = ""
        for f in load_config().get("folders", []):        # a library folder itself says nothing about which game
            if path and os.path.expanduser(f.get("path", "")).lower().rstrip("/") == path:
                path = ""
        if not appid and not path:
            return set()
        real = g.get("path") or ""
        single = bool(path) and os.path.isfile(real)          # a ROM or program, not a folder
        win = ("c:/" + path.split("/drive_c/", 1)[1]) if single and "/drive_c/" in path else ""      # as Wine shows it
        prefix = os.path.realpath(real[:path.index("/drive_c/")]) if win else ""
        me, info, found = os.getpid(), {}, set()
        for d in os.listdir("/proc"):
            if not d.isdigit() or int(d) == me:
                continue
            pid = int(d)
            try:
                stat = Path(f"/proc/{pid}/stat").read_text()
                comm = stat[stat.index("(") + 1:stat.rindex(")")]
                fields = stat[stat.rindex(")") + 2:].split()
                if fields[0] == "Z":
                    continue
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            except (OSError, ValueError, IndexError):
                continue
            info[pid] = (comm, int(fields[1]))
            if comm.lower() in self.LAUNCHERS and not (appid and f"AppId={appid} " in cmd + " " and "reaper" in cmd):
                continue
            norm = cmd.lower().replace("\\", "/").replace("z:/", "/")
            hit = False
            if appid and ("reaper" in cmd and f"AppId={appid} " in cmd + " "):
                hit = True
            if not hit and path and (path + "/" in norm or norm.startswith(path)) and not (single and not names_file(path, norm)):
                hit = True
            if not hit and single and names_file(path, norm) and not re.search(r"gameshelf(\.py)? launch ", norm):
                hit = True              # an emulator with this ROM open
            if not hit and win and names_file(win, norm):
                try:                    # the same C:\\ path can exist in another prefix
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                    hit = any(kv.startswith(b"WINEPREFIX=") and os.path.realpath(os.fsdecode(kv[11:])) == prefix for kv in env)
                except OSError:
                    pass
            if not hit and appid:
                try:
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                    hit = f"SteamAppId={appid}".encode() in env or f"SteamGameId={appid}".encode() in env
                except OSError:
                    pass
            if hit:
                found.add(pid)
        grew = True
        while grew:                     # children of the game's processes
            new = {pid for pid, (comm, pp) in info.items() if pp in found and pid not in found and comm.lower() not in self.LAUNCHERS}
            found |= new
            grew = bool(new)
        prefixes = set()
        for pid in found:               # the Wine prefix(es) the game runs in
            try:
                for kv in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                    if kv.startswith(b"WINEPREFIX="):
                        prefixes.add(kv[11:].rstrip(b"/"))
                    elif kv.startswith(b"STEAM_COMPAT_DATA_PATH="):
                        prefixes.add(kv[23:].rstrip(b"/") + b"/pfx")
            except OSError:
                pass
        if prefixes:
            for pid, (comm, _pp) in info.items():
                if pid in found or comm.lower() not in self.WINE_HELPERS:
                    continue
                try:
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                except OSError:
                    continue
                if any(kv.startswith(b"WINEPREFIX=") and kv[11:].rstrip(b"/") in prefixes for kv in env):
                    found.add(pid)
        return found

    def stop(self, gid: str, grace: float = 5.0) -> str:
        """Force quit a game: ask nicely (SIGTERM), then insist (SIGKILL). Works for games Gameshelf started and for
        ones it sees running from Steam, Heroic, Lutris or their folder."""
        p = self.running.get(gid)
        if not p or p.poll() is not None:
            g = self.db.get(gid)
            if not g:
                return "not running"
            left = lambda: self.external_pids(g)      # noqa: E731
            if not left():
                return "not running"
            for sig in (signal.SIGTERM, signal.SIGKILL):
                for pid in left():
                    try:
                        os.kill(pid, sig)
                    except OSError:
                        pass
                end = time.time() + grace
                while time.time() < end and left():
                    time.sleep(0.2)
                if not left():
                    break
            w = getattr(self, "watcher", None)
            if w and not left():
                w.active.pop(gid, None)
            self.note(f"Force quit {g.get('title') or gid}.")
            return "stopped" if not left() else "still running"
        tag = (getattr(self, "tags", {}) or {}).get(gid)
        p.gs_force_quit = True
        left = lambda: self.game_pids(gid, p, tag)     # noqa: E731
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in left():
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            end = time.time() + grace
            while time.time() < end and (p.poll() is None or left()):
                time.sleep(0.2)
            if p.poll() is not None and not left():
                break
        g = self.db.get(gid) or {}
        self.note(f"Force quit {g.get('title') or gid}.")
        return "stopped" if p.poll() is not None else "still running"


# =========================================================================== #
# Self-updater: checks GitHub for a newer version and installs it
# =========================================================================== #
def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


PREVIOUS = HERE.parent / "app.previous"     # the version before the last update (kept by install_zip)
ROLLBACK_AWARE = (1, 24, 0)                 # versions from here on skip an update that was rolled back


def _version_in(app: Path) -> str | None:
    try:
        m = re.search(r'^VERSION = "([^"]+)"', (app / "gameshelf.py").read_text(), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def previous_version(prev: Path = PREVIOUS) -> str | None:
    """The version you can go back to (older than this one), or None."""
    v = _version_in(prev)
    return v if v and vtuple(v) < vtuple(VERSION) else None


def roll_back(reason: str, prev_dir: Path = PREVIOUS, app: Path = HERE) -> str:
    """Put the previous version back and don't install this one again by itself. Returns the version now installed.
    (Gameshelf has to restart to run it.)"""
    prev = previous_version(prev_dir)
    if not prev:
        raise RuntimeError("There's no earlier version to go back to")
    Updater.restore(prev_dir, app, "going back")
    paused = vtuple(prev) < ROLLBACK_AWARE      # it doesn't know to skip this version: stop automatic updates instead
    update_config(skip_version=VERSION, **({"auto_update": False} if paused else {}))
    (DATA_DIR / "update.json").write_text(json.dumps({"from": VERSION, "to": prev, "rolled_back": VERSION, "why": reason[:300],
                                                      "auto_paused": paused, "time": int(time.time()), "ok": True}))
    log(f"went back from {VERSION} to {prev}: {reason}")
    return prev


def selftest_new_version(app: Path, timeout: int = 120) -> str | None:
    """Run the new version's self-test on a copy of your library and settings (nothing real is touched).
    Returns None if it passed, or what went wrong."""
    import tempfile
    from gs_util import CONFIG_FILE, DB_FILE  # noqa: PLC0415
    with tempfile.TemporaryDirectory(prefix="gameshelf-selftest-") as tmp:
        t = Path(tmp)
        data, conf, cache = t / "data", t / "config", t / "cache"
        (data / "gameshelf").mkdir(parents=True)
        (conf / "gameshelf").mkdir(parents=True)
        if DB_FILE.exists():                   # a consistent copy, even while Gameshelf is writing to it
            import sqlite3  # noqa: PLC0415
            src = sqlite3.connect(f"file:{DB_FILE}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(data / "gameshelf" / DB_FILE.name)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        if CONFIG_FILE.exists():
            shutil.copy2(CONFIG_FILE, conf / "gameshelf" / CONFIG_FILE.name)
        env = {**os.environ, "XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(conf), "XDG_CACHE_HOME": str(cache),
               "GAMESHELF_SELFTEST": "1"}
        try:
            r = subprocess.run([sys.executable, str(app / "gameshelf.py"), "selftest"], env=env, capture_output=True,
                               text=True, timeout=timeout, cwd=str(t))
        except subprocess.TimeoutExpired:
            return "it didn't finish starting within two minutes"
        if r.returncode != 0:
            return (r.stderr or r.stdout).strip()[-400:] or f"exit code {r.returncode}"
    return None


class Updater(threading.Thread):
    FILES = ("gameshelf.py", "ui.html", "phone.html", "overlay.html", "couch.html", "padmap.js", "ui.css", "gameshelf.svg", "install.sh", "README.md")

    digests: dict[str, str] = {}               # {zip url: "sha256:..."} as GitHub lists them

    def __init__(self, launcher: "Launcher"):
        super().__init__(daemon=True)
        self.launcher = launcher
        self.state = {"checked": 0, "latest": None, "error": None, "busy": False}
        self.wake = threading.Event()
        self.install_lock = threading.Lock()     # two checks at once (window opened + timer) must not both install
        self.desktop_lock = threading.Lock()     # ...or both download the app window

    @staticmethod
    def newest_test(repo: str) -> dict | None:
        """The newest version including test versions (for copies that asked for them)."""
        rels = [r for r in github(f"repos/{repo}/releases?per_page=30")
                if not r.get("draft") and re.match(r"^v\d+\.\d+", r.get("tag_name") or "")]      # not the app window's own release
        return max(rels, key=lambda r: vtuple(r["tag_name"]), default=None)

    def latest(self, repo: str) -> tuple[str, str] | None:
        """(version, zip url) of the newest release or version tag."""
        rel = self.newest_test(repo) if load_config().get("test_updates") else None
        try:
            rel = rel or github(f"repos/{repo}/releases/latest")       # GitHub leaves test versions (pre-releases) out here
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        self.state["test"] = bool(rel and rel.get("prerelease"))
        best = None
        if not rel:      # no releases: fall back to version tags (one more request, only then)
            tags = [t["name"] for t in github(f"repos/{repo}/tags?per_page=100") if re.match(r"^v?\d+\.\d+", t["name"])]
            best = max(tags, key=vtuple) if tags else None
        if rel and (not best or vtuple(rel["tag_name"]) >= vtuple(best)):
            want = "gameshelf-steamdeck.zip" if edition() == "deck" else "gameshelf.zip"
            assets = rel.get("assets", [])
            asset = next((a["browser_download_url"] for a in assets if a["name"] == want), None) or \
                next((a["browser_download_url"] for a in assets if a["name"].endswith(".zip") and "steamdeck" not in a["name"]), None)
            # (kept per download: another check at the same time mustn't make this one forget its checksum)
            self.digests = {**self.digests, **{a["browser_download_url"]: a.get("digest") or "" for a in assets}}
            return rel["tag_name"], asset or rel["zipball_url"]
        if not best:
            return None
        return best, f"https://codeload.github.com/{repo}/zip/refs/tags/{best}"

    def check(self, install=True, force=False) -> dict:
        """force: install even a version that was rolled back before (you asked for it with "Check for updates now")."""
        cfg = load_config()
        repo = cfg.get("update_repo") or UPDATE_REPO
        self.state.update(busy=True, error=None)
        try:
            found = self.latest(repo)
            self.state["checked"] = int(time.time())
            if not found:
                self.state["latest"] = None
                return self.state
            tag, url = found
            self.state["latest"] = tag.lstrip("v")
            skip = cfg.get("skip_version")
            self.state["skipped"] = skip if skip and tag.lstrip("v") == skip else None
            if vtuple(tag) > vtuple(VERSION) and install and self.state["skipped"] and not force:
                log(f"update {tag} skipped - it was rolled back because it didn't work; waiting for the next version")
                self.desktop_update(repo)
            elif vtuple(tag) > vtuple(VERSION) and install:
                self.install(tag, url)
            elif install:
                self.desktop_update(repo)
        except Exception as e:  # noqa: BLE001
            self.state["error"] = str(e)
            report("update check failed:", e)
        finally:
            self.state["busy"] = False
        return self.state

    def desktop_update(self, repo: str):
        """Download or update Gameshelf's own app window (an AppImage on the 'desktop-app' release) when it changes."""
        lock = getattr(self, "desktop_lock", None)
        if lock is None:
            lock = self.desktop_lock = threading.Lock()
        if not lock.acquire(blocking=False):
            return          # already downloading
        try:
            self._desktop_update(repo)
        finally:
            lock.release()

    def _desktop_update(self, repo: str):
        cfg = load_config()
        if cfg.get("desktop_app") is False or edition() == "deck" or not sys.platform.startswith("linux"):
            return
        try:
            rel = github(f"repos/{repo}/releases/tags/desktop-app")
        except Exception:  # noqa: BLE001 - not published yet
            return
        asset = next((a for a in rel.get("assets", []) if a["name"].endswith(".AppImage")), None)
        if not asset:
            return
        d = DATA_DIR / "desktop"
        d.mkdir(parents=True, exist_ok=True)
        stamp = d / "installed.json"
        try:
            have = json.loads(stamp.read_text())
        except (OSError, ValueError):
            have = {}
        dest = d / "Gameshelf.AppImage"
        if have.get("updated_at") == asset.get("updated_at") and dest.exists():
            return
        log("downloading Gameshelf's app window")
        tmp = d / "Gameshelf.AppImage.part"
        req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "Gameshelf"})
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        if asset.get("size") and tmp.stat().st_size != asset["size"]:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("the app window download was incomplete")
        want = (asset.get("digest") or "").partition("sha256:")[2]
        if want:
            import hashlib
            h = hashlib.sha256()
            with open(tmp, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != want:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("the app window download didn't match GitHub's checksum")
        tmp.chmod(0o755)
        os.replace(tmp, dest)                   # a window that's open keeps running from the old copy
        (d / "failed").unlink(missing_ok=True)
        stamp.write_text(json.dumps({"updated_at": asset.get("updated_at"), "size": asset.get("size")}))
        log("Gameshelf's app window is ready - it opens next time you open Gameshelf")

    def install(self, tag: str, url: str):
        if not self.install_lock.acquire(blocking=False):
            return      # another check is already installing this update
        try:
            self._install(tag, url)
        finally:
            self.install_lock.release()

    def verify(self, url: str, data: bytes):
        """The download has to match the checksum GitHub lists for that file; if it doesn't, nothing is installed."""
        import hashlib
        want = self.digests.get(url, "").partition("sha256:")[2].strip().lower()
        if not want:
            log("update: GitHub lists no checksum for this download - only checking that it starts")
            return
        if hashlib.sha256(data).hexdigest() != want:
            raise RuntimeError("the update didn't match GitHub's checksum, so it wasn't installed. Gameshelf tries again later")
        log("update: the download matches GitHub's checksum")

    def _install(self, tag: str, url: str):
        import tempfile
        self.wait_for_games()        # not under a game that's running: this Gameshelf would mix with the new one's files
        log(f"updating {VERSION} -> {tag}")
        data = http_get(url, timeout=120, raw=True)
        self.verify(url, data)
        with tempfile.TemporaryDirectory(prefix="gameshelf-update-") as tmp:
            zpath = Path(tmp) / "update.zip"
            zpath.write_bytes(data)
            new_ver = self.install_zip(zpath)
        (DATA_DIR / "update.json").write_text(json.dumps({"from": VERSION, "to": new_ver, "time": int(time.time())}))
        log(f"updated to {new_ver} - restarting")
        self.restart()

    def install_zip(self, zpath: Path, app: Path | None = None) -> str:
        """Check an update zip, install it over the app folder and make sure it starts.
        If the new version doesn't start, the previous one is put back. Returns the new version."""
        import tempfile
        import zipfile
        app = app or HERE
        with tempfile.TemporaryDirectory(prefix="gameshelf-update-") as tmp:
            with zipfile.ZipFile(zpath) as z:
                for n in z.namelist():  # refuse anything that would escape the temp folder
                    if n.startswith("/") or ".." in Path(n).parts:
                        raise RuntimeError("unsafe file in update")
                z.extractall(Path(tmp) / "x")
            src = next((p.parent for p in (Path(tmp) / "x").rglob("gameshelf.py")), None)
            if not src or not (src / "ui.html").exists():
                raise RuntimeError("update is missing files")
            new_ver = re.search(r'^VERSION = "([^"]+)"', (src / "gameshelf.py").read_text(), re.M)
            if not new_ver or vtuple(new_ver.group(1)) <= vtuple(VERSION):
                raise RuntimeError("update isn't newer than this version")
            chk = subprocess.run([sys.executable, "-m", "py_compile", *(str(p) for p in sorted(src.glob("*.py")))],
                                 capture_output=True, text=True)
            if chk.returncode != 0:
                raise RuntimeError("update failed a safety check: " + chk.stderr[-300:])
            backup, making = app.parent / "app.previous", app.parent / "app.previous.new"
            shutil.rmtree(making, ignore_errors=True)
            try:
                shutil.copytree(app, making, ignore=shutil.ignore_patterns("__pycache__"))
            except (OSError, shutil.Error) as e:            # a full drive: the copy that's there stays
                shutil.rmtree(making, ignore_errors=True)
                raise RuntimeError(f"couldn't keep a copy of this version first, so nothing was changed: {e}") from e
            shutil.rmtree(backup, ignore_errors=True)
            os.replace(making, backup)
            try:
                for f in {*self.FILES, *(p.name for p in src.iterdir() if p.is_file() and p.suffix in (".py", ".html", ".js", ".css", ".svg", ".sh", ".md"))}:
                    if (src / f).exists():
                        self.put(src / f, app / f)
                if (src / "deck").is_dir():
                    shutil.copytree(src / "deck", app / "deck", dirs_exist_ok=True)
                for stale in app.glob("gs_*.py"):         # modules a newer version merged or renamed
                    if not (src / stale.name).exists():
                        stale.unlink()
                shutil.rmtree(app / "__pycache__", ignore_errors=True)
                # does the new version start? (loads every module)
                run = subprocess.run([sys.executable, str(app / "gameshelf.py"), "help"], capture_output=True, text=True, timeout=120)
                if run.returncode != 0:
                    raise RuntimeError("the new version didn't start: " + (run.stderr or run.stdout)[-400:])
                # does it work? its web server on a copy of your library, loading the main pages
                why = selftest_new_version(app)
                if why:
                    raise RuntimeError("the new version failed its check: " + why)
            except Exception:
                self.restore(backup, app)
                raise
            icon = HOME / ".local/share/icons/hicolor/scalable/apps/gameshelf.svg"
            if (src / "gameshelf.svg").exists() and icon.parent.exists():
                shutil.copy2(src / "gameshelf.svg", icon)
        return new_ver.group(1)

    @staticmethod
    def put(src: Path, dest: Path):
        """Copy one of the app's files so that it's always whole, even if the PC is switched off halfway."""
        part = dest.with_name(f".{dest.name}.part")
        try:
            shutil.copy2(src, part)
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def restore(backup: Path, app: Path, why: str = "update failed"):
        """Put the previous version back (after a failed update, or when you go back)."""
        if not (backup / "gameshelf.py").is_file():
            raise RuntimeError("the copy of the previous version isn't complete")
        log(f"{why} - putting the previous version back")
        for p in app.iterdir():
            if p.is_file() and not (backup / p.name).exists():
                p.unlink()
        for p in backup.iterdir():
            if p.is_file():
                Updater.put(p, app / p.name)
            elif p.is_dir():
                shutil.rmtree(app / p.name, ignore_errors=True)
                shutil.copytree(p, app / p.name)
        shutil.rmtree(app / "__pycache__", ignore_errors=True)

    WAIT_MAX = 12 * 3600       # a store's game that seems to run for longer than this doesn't hold updates back any more

    def wait_for_games(self):
        """Wait until no game is running, starting or being recorded. Games Gameshelf started itself: however long it takes.
        For the others it goes by what it sees running, and that can be wrong (a game that left something behind)."""
        import gs_obs  # noqa: PLC0415
        from gs_view import running_games, starting_game  # noqa: PLC0415
        t0 = time.monotonic()
        while True:
            if any(p.poll() is None for p in list(self.launcher.running.values())):
                t0 = time.monotonic()
            else:
                rec = gs_obs.CURRENT
                if not (running_games(self.launcher) or starting_game(self.launcher) or (rec and rec.busy())):
                    return
                if time.monotonic() - t0 > self.WAIT_MAX:
                    log("update: waited 12 hours for a game that isn't Gameshelf's own - going on")
                    return
            time.sleep(30)

    def restart(self):
        self.wait_for_games()
        time.sleep(1)
        os.execv(sys.executable, [sys.executable, str(HERE / "gameshelf.py"), "serve"])

    def run(self):
        time.sleep(20)
        while True:
            if load_config().get("auto_update", True) and os.access(HERE, os.W_OK):
                self.check()
            self.wake.wait(6 * 3600)
            self.wake.clear()
