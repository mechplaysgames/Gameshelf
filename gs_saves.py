"""Gameshelf: Save backups (Ludusavi) and cloud copies (rclone)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

from gs_util import (DATA_DIR, flatpaks, HOME, http_get, load_config, log, update_config)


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
    r = subprocess.run([*ludusavi_cmd(), "restore", "--force", "--path", str(BACKUP_DIR), "--backup", backup_id, save_name(g)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stdout + r.stderr).strip()[-300:] or "Ludusavi couldn't restore it")
    return "Saves put back. The ones you had just before are kept as a backup too."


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
    r = subprocess.run(args + [name], capture_output=True, text=True, timeout=90)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        if re.search(r"no info|unknown game|not found|no games", out, re.I):
            raise RuntimeError(f"Ludusavi doesn't know where '{name}' keeps its saves.")
        raise RuntimeError(out[-300:] or "Ludusavi failed")
    if not restore and (load_config().get("cloud") or {}).get("auto", True):
        cloud_upload(delay=90)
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
        (DATA_DIR / "bin" / "rclone").write_bytes(z.read(name))
    os.chmod(DATA_DIR / "bin" / "rclone", 0o755)
    return str(DATA_DIR / "bin" / "rclone")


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
            "job": CLOUD_STATE if time.time() - CLOUD_STATE["t"] < 900 else None, "rclone": bool(rc)}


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
                update_config(cloud={**(load_config().get("cloud") or {}), "provider": provider, "auto": True})
                CLOUD_STATE.update(state="done", msg="Connected", t=time.time())
                cloud_upload(wait=True)
            else:
                CLOUD_STATE.update(state="failed", msg=(r.stderr or r.stdout)[-300:] or "Sign-in didn't finish", t=time.time())
        except Exception as e:  # noqa: BLE001
            CLOUD_STATE.update(state="failed", msg=str(e), t=time.time())
    threading.Thread(target=run, daemon=True).start()
    return cloud_info()


_CLOUD_TIMER: list = [None]


def cloud_upload(wait=False, delay=0):
    """Copy ~/Games/Save Backups to the cloud (only new/changed files move)."""
    if not cloud_info()["connected"] or not BACKUP_DIR.exists():
        return {"ok": False}

    def run():
        CLOUD_STATE.update(state="uploading", msg="Uploading save backups…", t=time.time())
        r = subprocess.run([rclone_bin(), "copy", str(BACKUP_DIR), f"{CLOUD_REMOTE}:Gameshelf Save Backups", "--transfers", "4"],
                           capture_output=True, text=True, timeout=3600)
        if r.returncode == 0:
            update_config(cloud={**(load_config().get("cloud") or {}), "last": int(time.time())})
            CLOUD_STATE.update(state="done", msg="Save backups are in the cloud", t=time.time())
        else:
            CLOUD_STATE.update(state="failed", msg=r.stderr[-300:], t=time.time())
            log("cloud upload failed:", r.stderr[-300:])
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
