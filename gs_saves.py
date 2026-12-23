"""Gameshelf: Save backups (Ludusavi) and cloud copies (rclone)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from gs_util import (CONFIG_LOCK, DATA_DIR, flatpaks, HOME, http_get, load_config, log, update_config, write_atomic)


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


FULL, DIFF = 3, 4          # full copies kept per game, and smaller "what changed" copies after each


def save_name(g: dict) -> str:
    return json.loads(g.get("extra") or "{}").get("ludusavi_name") or g["title"]


def list_backups(g: dict) -> list[dict]:
    """The save backups Ludusavi has for this game, newest first: {"id", "time"}."""
    cmd = ludusavi_cmd()
    if not cmd:
        return []
    r = subprocess.run([*cmd, "backups", "--api", "--path", str(BACKUP_DIR), save_name(g)], capture_output=True, text=True, timeout=60)
    try:
        games = json.loads(r.stdout).get("games") or {}
    except ValueError:
        return []
    out = []
    for x in games.values():
        for b in x.get("backups") or []:
            m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", str(b.get("when") or ""))
            if b.get("name") and m:
                out.append({"id": str(b["name"]), "time": int(datetime.fromisoformat(m.group(1) + "+00:00").timestamp())})
    return sorted(out, key=lambda b: -b["time"])


def restore_backup_from(g: dict, backup_id: str) -> str:
    """Put back one chosen backup. The saves you have now are backed up first, so this can be undone."""
    if backup_id not in {b["id"] for b in list_backups(g)}:
        raise RuntimeError("That backup isn't there any more")
    try:
        save_backup(g, extra_room=1)           # one more than usual, so the one you picked can't be the one that makes way
    except RuntimeError as e:
        raise RuntimeError(f"Your current saves couldn't be backed up first, so nothing was changed ({e})") from e
    with other_pc_config(g) as conf:
        r = subprocess.run([*ludusavi_cmd(), *conf, "restore", "--force", "--path", str(BACKUP_DIR), "--backup", backup_id, save_name(g)],
                           capture_output=True, text=True, timeout=3600)       # (stopped halfway, half the saves would be old ones)
    if r.returncode != 0:
        raise RuntimeError((r.stdout + r.stderr).strip()[-300:] or "Ludusavi couldn't restore it")
    return "Saves put back. The ones you had just before are kept as a backup too."


def redirects(g: dict) -> list[tuple[str, str]]:
    """Backups made on another PC name that PC's folders. [(folder there, folder here)] for the ones that differ:
    the game's Wine prefix and the home folder."""
    name = save_name(g)
    f = next((m for m in BACKUP_DIR.glob("*/mapping.yaml") if re.search(rf"""^name:\s*["']?{re.escape(name)}["']?\s*$""",
                                                                     m.read_text(errors="replace"), re.M)), None)
    if not f:
        return []
    paths = re.findall(r"""^\s+["']?(/[^\n]+?)["']?:\s*$""", f.read_text(errors="replace"), re.M)
    out = []
    file = json.loads(g.get("launch") or "{}").get("file") or ""
    if file.lower().endswith((".exe", ".msi", ".bat")):
        from gs_tuning import game_prefix  # noqa: PLC0415
        here = game_prefix(g)
        out += [(p, here) for p in dict.fromkeys(x.split("/drive_c/")[0] for x in paths if "/drive_c/" in x)
                if p != here and not os.path.isdir(p)]
    homes = dict.fromkeys(m.group(0) for x in paths if (m := re.match(r"(?:/var)?/home/[^/]+", x)))
    out += [(h, str(HOME)) for h in homes if h != str(HOME) and os.path.realpath(h) != os.path.realpath(HOME) and not os.path.isdir(h)]
    return out


@contextmanager
def other_pc_config(g: dict):
    """Ludusavi options for restoring this game: its own settings, plus where another PC's folders are on this one."""
    moved = redirects(g)
    if not moved:
        yield []
        return
    flat = ludusavi_cmd()[0] == "flatpak"
    conf = (HOME / ".var/app/com.github.mtkennerly.ludusavi/config" if flat else HOME / ".config") / "ludusavi"
    tmp = DATA_DIR / f"ludusavi-restore-{os.getpid()}-{threading.get_ident()}"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        for n in ("config.yaml", "manifest.yaml", "cache.yaml"):
            if (conf / n).is_file():
                shutil.copy2(conf / n, tmp / n)
        c = tmp / "config.yaml"
        text = c.read_text(errors="replace") if c.exists() else "---\n"
        mine = "redirects:\n" + "".join(f"  - kind: restore\n    source: {json.dumps(a)}\n    target: {json.dumps(b)}\n" for a, b in moved)
        old = re.search(r"^redirects:[^\n]*\n((?:[ -][^\n]*\n)*)", text, re.M)
        text = text.replace(old.group(0), mine + old.group(1), 1) if old else text.rstrip("\n") + "\n" + mine
        c.write_text(text)
        log("restoring saves from another PC:", ", ".join(f"{a} -> {b}" for a, b in moved))
        yield ["--config", str(tmp)]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def save_backup(g: dict, restore=False, extra_room: int = 0) -> str:
    cmd = ludusavi_cmd()
    if not cmd:
        raise RuntimeError("Save backups need Ludusavi - install it from ⚙ Settings → Saves.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    name = save_name(g)
    args = cmd + (["restore"] if restore else ["backup"]) + ["--force", "--path", str(BACKUP_DIR)]
    L = json.loads(g.get("launch") or "{}")
    if not restore and (L.get("file", "").lower().endswith(".exe")):
        from gs_tuning import game_prefix  # noqa: PLC0415
        args += ["--wine-prefix", game_prefix(g)]
    if not restore:
        args += ["--full-limit", str(FULL + extra_room), "--differential-limit", str(DIFF)]
    r = subprocess.run(args + [name], capture_output=True, text=True, timeout=3600 if restore else 90)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        if re.search(r"no info|unknown game|not found|no games", out, re.I):
            raise RuntimeError(f"Ludusavi doesn't know where '{name}' keeps its saves.")
        raise RuntimeError(out[-300:] or "Ludusavi failed")
    if not restore:
        cloud_after_backup()
    return "Saves restored" if restore else "Saves backed up"


# ---------- cloud copies of save backups (rclone) ----------
CLOUD_REMOTE = "gameshelf-cloud"
CLOUD_STATE = {"state": "", "msg": "", "t": 0.0}


def rclone_bin() -> str | None:
    p = shutil.which("rclone")
    if p:
        return p
    local = DATA_DIR / "bin" / "rclone"
    return str(local) if local.exists() else None


def ensure_rclone() -> str:
    p = rclone_bin()
    if p:
        return p
    import io
    import zipfile
    data = http_get("https://downloads.rclone.org/rclone-current-linux-amd64.zip", timeout=300, raw=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.endswith("/rclone"))
        (DATA_DIR / "bin").mkdir(parents=True, exist_ok=True)
        write_atomic(DATA_DIR / "bin" / "rclone", z.read(name), 0o755)
    return str(DATA_DIR / "bin" / "rclone")


CLOUD_FOLDER = "Gameshelf Save Backups"
CLOUD_LOCK = threading.Lock()              # one upload or download at a time
REPLACED_DIR = DATA_DIR / "replaced-backups"       # this PC's backups of a game, when the cloud's took their place
STAGING = ".from-cloud"


def cloud_info() -> dict:
    c = load_config().get("cloud") or {}
    rc = rclone_bin()
    connected = False
    if rc:
        try:
            connected = f"{CLOUD_REMOTE}:" in subprocess.run([rc, "listremotes"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"provider": c.get("provider"), "connected": connected, "last": c.get("last"), "auto": c.get("auto", True),
            "pending": bool(c.get("pending")),
            "job": CLOUD_STATE if time.time() - CLOUD_STATE["t"] < 900 or CLOUD_LOCK.locked() else None, "rclone": bool(rc)}


def _cloud_set(**kw):
    with CONFIG_LOCK:
        update_config(cloud={**(load_config().get("cloud") or {}), **kw})


def cloud_has_backups() -> bool:
    """Are there save backups in the cloud already? (raises when it can't be told)"""
    r = subprocess.run([rclone_bin(), "lsf", f"{CLOUD_REMOTE}:{CLOUD_FOLDER}", "--max-depth", "1"], capture_output=True, text=True, timeout=120)
    if r.returncode == 3:         # rclone: that folder doesn't exist
        return False
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-300:] or "rclone couldn't read the cloud folder")
    return bool(r.stdout.strip())


def cloud_connect(provider: str):
    if provider not in ("drive", "dropbox", "onedrive"):
        raise RuntimeError("Pick Google Drive, Dropbox or OneDrive")
    CLOUD_STATE.update(state="connecting", msg="Opening your browser to sign in…", t=time.time())

    def run():
        try:
            rc = ensure_rclone()
            subprocess.call([rc, "config", "delete", CLOUD_REMOTE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            r = subprocess.run([rc, "config", "create", CLOUD_REMOTE, provider], capture_output=True, text=True, timeout=600,
                               stdin=subprocess.DEVNULL)
            if r.returncode == 0 and cloud_info()["connected"]:
                # nothing is uploaded over backups that are there already (a new PC!) until you've said what to do
                _cloud_set(provider=provider, auto=True, pending=True, last=None)
                cloud_connected()
            else:
                CLOUD_STATE.update(state="failed", msg=(r.stderr or r.stdout)[-300:] or "Sign-in didn't finish", t=time.time())
        except Exception as e:  # noqa: BLE001
            CLOUD_STATE.update(state="failed", msg=str(e), t=time.time())
    threading.Thread(target=run, daemon=True).start()
    return cloud_info()


def cloud_connected():
    """Just signed in: start uploading if the cloud is empty, otherwise ask first."""
    if cloud_has_backups():
        CLOUD_STATE.update(state="done", msg="Connected. There are save backups in this cloud already.", t=time.time())
        return
    _cloud_set(pending=False)
    CLOUD_STATE.update(state="done", msg="Connected", t=time.time())
    cloud_upload(wait=True)


def cloud_start_uploading() -> dict:
    """You don't want the backups that are in the cloud: just upload this PC's."""
    _cloud_set(pending=False)
    return cloud_upload()


_CLOUD_TIMER: list = [None]


def cloud_after_backup():
    """A save backup was just made: copy it to the cloud in a moment, if that's on."""
    c = load_config().get("cloud") or {}
    if c.get("provider") and c.get("auto", True) and not c.get("pending"):
        cloud_upload(delay=90)


def cloud_upload(wait=False, delay=0):
    """Copy ~/Games/Save Backups to the cloud (only new/changed files move)."""
    if (load_config().get("cloud") or {}).get("pending") or not BACKUP_DIR.exists() or not cloud_info()["connected"]:
        return {"ok": False}

    def run():
        with CLOUD_LOCK:
            CLOUD_STATE.update(state="uploading", msg="Uploading save backups…", t=time.time())
            try:
                r = subprocess.run([rclone_bin(), "copy", str(BACKUP_DIR), f"{CLOUD_REMOTE}:{CLOUD_FOLDER}", "--transfers", "4",
                                    "--exclude", f"/{STAGING}*/**"], capture_output=True, text=True, timeout=3600)
                code, err = r.returncode, r.stderr[-300:]
            except (OSError, subprocess.TimeoutExpired) as e:
                code, err = 1, str(e)
            if code == 0:
                _cloud_set(last=int(time.time()))
                CLOUD_STATE.update(state="done", msg="Save backups are in the cloud", t=time.time())
            else:
                CLOUD_STATE.update(state="failed", msg=err, t=time.time())
                log("cloud upload failed:", err)
    if delay:
        if _CLOUD_TIMER[0]:
            _CLOUD_TIMER[0].cancel()
        _CLOUD_TIMER[0] = threading.Timer(delay, run)
        _CLOUD_TIMER[0].daemon = True
        _CLOUD_TIMER[0].start()
    elif wait:
        run()
    else:
        threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


# ---------- getting the backups back from the cloud ----------
def mapping_backups(f) -> dict[str, str]:
    """{backup: when it was made} from one of Ludusavi's mapping.yaml files."""
    try:
        t = f.read_text(errors="replace")
    except OSError:
        return {}
    return dict(re.findall(r"""^\s*-\s*name:\s*["']?(.+?)["']?\s*\n\s*when:\s*["']?([^"'\n]+)""", t, re.M))


def take_cloud(cloud: dict[str, str], local: dict[str, str], new_pc: bool) -> bool:
    """Both have different backups of a game: is it the cloud's that should be here? On a PC that has never uploaded,
    yes if it has any this PC doesn't; otherwise only if another PC made the newest one."""
    if new_pc:
        return bool(set(cloud) - set(local))
    return max(cloud.values(), default="") > max(local.values(), default="")


def merge_from_cloud(staging, new_pc: bool) -> dict:
    """Move what was downloaded in among this PC's backups. Nothing of this PC's is deleted: backups that make way
    for the cloud's go to REPLACED_DIR."""
    got, replaced = set(), []
    stamp = time.strftime("%Y-%m-%d_%H%M%S")

    def move_new(src, dst) -> bool:
        new = False
        for f in sorted(src.rglob("*")):
            to = dst / f.relative_to(src)
            if f.is_file() and not to.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                part = to.with_name(f".{to.name}.part")
                shutil.move(str(f), part)
                os.replace(part, to)
                new = True
        return new
    for d in sorted(p for p in staging.iterdir() if p.is_dir()):
        here = BACKUP_DIR / d.name
        if d.name == "Gameshelf":                        # the save vault: every backup is its own file
            for g in sorted(d.glob("*/*")):
                if g.is_dir() and move_new(g, here / g.relative_to(d)):
                    got.add(f"{g.parent.name}/{g.name}")
            continue
        cloud, local = mapping_backups(d / "mapping.yaml"), mapping_backups(here / "mapping.yaml")
        if (d / "mapping.yaml").exists() and (here / "mapping.yaml").exists() \
                and (d / "mapping.yaml").read_bytes() != (here / "mapping.yaml").read_bytes():
            if not take_cloud(cloud, local, new_pc):
                continue
            aside = REPLACED_DIR / stamp / d.name
            aside.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(here, aside)
            shutil.move(str(d / "mapping.yaml"), here / "mapping.yaml")      # its older backups that are the same stay in place
            move_new(d, here)
            replaced.append(d.name)
            got.add(d.name)
        elif move_new(d, here):
            got.add(d.name)
    return {"games": len(got), "replaced": replaced}


def cloud_download(db=None, wait=False) -> dict:
    """Bring the save backups in the cloud to this PC (a new PC, or a Steam Deck). They only join the backups here:
    a game's saves change when you press Restore on its page."""
    if not cloud_info()["connected"]:
        raise RuntimeError("Connect to your cloud first")
    if CLOUD_LOCK.locked():
        raise RuntimeError("Gameshelf is busy with the cloud right now - try again in a moment")

    def run():
        with CLOUD_LOCK:
            CLOUD_STATE.update(state="downloading", msg="Getting your save backups from the cloud…", t=time.time())
            staging = BACKUP_DIR / f"{STAGING}-{int(time.time())}"
            try:
                if not cloud_has_backups():
                    _cloud_set(pending=False)
                    CLOUD_STATE.update(state="done", msg="There are no save backups in this cloud yet", t=time.time())
                    return
                staging.mkdir(parents=True)
                r = subprocess.run([rclone_bin(), "copy", f"{CLOUD_REMOTE}:{CLOUD_FOLDER}", str(staging), "--transfers", "4",
                                    "--compare-dest", str(BACKUP_DIR)], capture_output=True, text=True, timeout=6 * 3600)
                if r.returncode != 0:
                    raise RuntimeError(r.stderr.strip()[-300:] or "The download didn't finish")
                res = merge_from_cloud(staging, bool((load_config().get("cloud") or {}).get("pending")))
                if db is not None:
                    import gs_vault  # noqa: PLC0415
                    gs_vault.adopt(db)
                _cloud_set(pending=False)
                n = res["games"]
                msg = (f"Got save backups of {n} game{'s' if n != 1 else ''}. To use them, open a game → Saves & recordings → Restore…"
                       if n else "This PC already has every backup that's in the cloud")
                if res["replaced"]:
                    msg += f" This PC's own backups of {len(res['replaced'])} of them were moved to {REPLACED_DIR}."
                CLOUD_STATE.update(state="done", msg=msg, t=time.time())
                log("cloud:", msg)
            except Exception as e:  # noqa: BLE001
                CLOUD_STATE.update(state="failed", msg=f"Couldn't get your backups: {e}", t=time.time())
                log("cloud download failed:", repr(e))
            finally:
                shutil.rmtree(staging, ignore_errors=True)
    if wait:
        run()
    else:
        CLOUD_STATE.update(state="downloading", msg="Getting your save backups from the cloud…", t=time.time())
        threading.Thread(target=run, daemon=True).start()
    return {"ok": True}
