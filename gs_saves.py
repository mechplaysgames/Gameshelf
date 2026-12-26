"""Gameshelf: Save backups (Ludusavi) and cloud copies (rclone)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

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


# =========================================================================== #
# What Ludusavi calls a game
# =========================================================================== #
LOOK_AGAIN = 7 * 86400     # a game Ludusavi doesn't know is looked up again after this long: its list keeps growing
LOOK_LOCK = threading.Lock()
LOOKING: dict[str, dict] = {}              # look-ups going on right now: the game's page and Play share one
# recomps and ports go by the project's name there, not the original game's (Majora's Mask has two): what the folder,
# repo or program is called, in small letters without spaces and dashes -> Ludusavi's name
PORT_SAVES = (
    (r"zelda64recomp", "The Legend of Zelda: Majora's Mask (Zelda 64: Recompiled)"),
    (r"2ship2harkinian|^2ship", "The Legend of Zelda: Majora's Mask (2 Ship 2 Harkinian)"),
    (r"shipofharkinian|harbourmastersshipwright|^shipwright$|^soh(?:elf|appimage|linux)?$", "The Legend of Zelda: Ocarina of Time (Ship of Harkinian)"),
    (r"harbourmastersstarship|^starship$", "Star Fox 64 (Starship)"),
    (r"harbourmastersghostship|^ghostship$", "Super Mario 64 (Ghostship)"),
    (r"sm64coopdx|sm64excoop", "Super Mario 64 (Coop Deluxe)"), (r"^sm64ex", "Super Mario 64 (sm64ex)"),
    (r"mariokart64recomp", "Mario Kart 64 (Recompiled)"), (r"banjorecomp", "Banjo-Kazooie (Banjo: Recompiled)"),
    (r"dk64recomp", "Donkey Kong 64 (DK64: Rekongpiled)"), (r"unleashedrecomp", "Unleashed Recompiled"),
    (r"marathonrecomp", "Marathon Recompiled"),
)


class UnknownGame(RuntimeError):
    """Ludusavi doesn't have this game in its list."""


def _extra(g: dict) -> dict:
    return json.loads(g.get("extra") or "{}")


def port_name(g: dict) -> str | None:
    """Ludusavi's name for a recomp or port, going by the project it comes from."""
    if g.get("source") not in ("folder", "manual"):
        return None
    ex, file = _extra(g), json.loads(g.get("launch") or "{}").get("file") or ""
    folder = Path(g.get("path") or file)
    folder = folder.parent if str(folder) == file else folder
    said = [ex.get("gh_repo"), (ex.get("folder_id") or {}).get("project"), folder.name, Path(file).stem]
    names = [re.sub(r"[^a-z0-9]", "", str(n).lower()) for n in said if n]
    if any(re.search(r"opengoal|jakproject", n) for n in names):        # one project, several games
        which = " ".join([*names, re.sub(r"[^a-z0-9]", "", (g.get("title") or "").lower())])
        if re.search(r"jak(?:2|ii(?!i))", which):
            return "Jak II (OpenGOAL)"
        return "Jak and Daxter: The Precursor Legacy (OpenGOAL)" if re.search(r"jak1|precursorlegacy", which) else None
    return next((name for pat, name in PORT_SAVES if any(re.search(pat, n) for n in names)), None)


def _plain(title: str) -> str:
    """A title without capitals, signs like \u2122 and punctuation. Numbers and every word stay: 'DOOM' isn't 'Doom (1993)'."""
    t = re.sub(r"[\u2122\u00ae\u00a9]", "", title).replace("&", " and ").replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", t).casefold()).split())


def _find(*args: str) -> list[str]:
    """Ask Ludusavi for a game's name. [] when it doesn't know it; raises when it can't tell (offline, broken...)."""
    r = subprocess.run([*(ludusavi_cmd() or ["ludusavi"]), "find", "--api", *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    try:
        d = json.loads(r.stdout)
        if d.get("games") or (d.get("errors") or {}).get("unknownGames"):
            return list(d.get("games") or {})
    except (ValueError, AttributeError):
        pass
    raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "Ludusavi couldn't look the game up")


def look_up(g: dict) -> str | None:
    """Ludusavi's name for this game, or None when it doesn't have it."""
    title, mine, port = g["title"], _extra(g).get("ludusavi_name"), port_name(g)
    if mine:
        return next(iter(_find("--", mine)), None)
    if port:
        hit = _find("--", port)
        if hit:
            return hit[0]
    from gs_util import is_port  # noqa: PLC0415
    appid = str(g.get("steam_appid") or "")
    by_id = ["--steam-id", appid] if appid.isdigit() and not is_port(g) else []        # (a port's is the original game's)
    hits = _find(*by_id, "--multiple", "--", title) if by_id else []      # (one Steam ID can have several names there)
    hit = [n for n in hits if n == title] or [n for n in hits if _plain(n) == _plain(title)] or _find(*by_id, "--", title)
    if hit:
        return hit[0]
    hits = _find("--normalized", "--multiple", "--", title)
    return hits[0] if len(hits) == 1 and _plain(title) and _plain(hits[0]) == _plain(title) else None


def _remembered(g: dict) -> dict | None:
    """What was found for this game before, if that still counts: {"name": Ludusavi's name or None, "was": earlier ones}."""
    m = _extra(g).get("save_lookup") or {}
    return m if m.get("for") == _asked(g) and (m.get("name") or time.time() - (m.get("t") or 0) < LOOK_AGAIN) else None


def _asked(g: dict) -> list:
    return [g["title"], str(g.get("steam_appid") or ""), port_name(g) or "", _extra(g).get("ludusavi_name") or ""]


def lookup(g: dict, db=None, wait: float = 130, again: bool = False) -> dict | None:
    """_remembered(), asking Ludusavi if needed. None: it can't be told right now, or it takes longer than `wait` seconds
    (the look-up goes on, so it's there the next time)."""
    m = _remembered(g)
    if m and not again:
        return m
    if not ludusavi_cmd():
        return None
    key = json.dumps([g.get("id"), _asked(g)])
    with LOOK_LOCK:
        job = LOOKING.get(key)
        if not job:
            job = LOOKING[key] = {"done": threading.Event(), "got": None}

            def run():
                try:
                    old = _extra(g).get("save_lookup") or {}
                    name = look_up(g)
                    was = [n for n in dict.fromkeys([*(old.get("was") or []), old.get("name")]) if n and n != name]
                    job["got"] = {"for": _asked(g), "name": name, "t": int(time.time()), "was": was}
                    _keep(g, db, save_lookup=job["got"])
                except Exception as e:  # noqa: BLE001
                    log("saves: couldn't ask Ludusavi about", g["title"], "-", repr(e))
                finally:
                    with LOOK_LOCK:
                        LOOKING.pop(key, None)
                    job["done"].set()
            threading.Thread(target=run, daemon=True).start()
    job["done"].wait(wait)
    if job["got"]:
        g["extra"] = json.dumps({**_extra(g), "save_lookup": job["got"]})
    return job["got"]


def _keep(g: dict, db, **kv):
    if db is not None and g.get("id"):
        from gs_db import set_extra  # noqa: PLC0415
        set_extra(db, g["id"], **kv)


def save_name(g: dict, db=None, wait: float = 130, again: bool = False) -> str | None:
    """What Ludusavi calls this game. None: it doesn't know it. A name you set yourself always counts."""
    mine = _extra(g).get("ludusavi_name")
    if mine:
        return mine
    m = lookup(g, db, wait, again)
    return m["name"] if m else g["title"]          # can't be told right now: its title is right for most games


# =========================================================================== #
# Backing up and restoring
# =========================================================================== #
def backed_up() -> dict[str, Path]:
    """{Ludusavi's name: its list of backups} for every game that has any."""
    out = {}
    for f in BACKUP_DIR.glob("*/mapping.yaml"):
        try:
            m = re.search(r"^name:[ \t]*(.+?)[ \t]*$", f.read_text(errors="replace"), re.M)
        except OSError:
            continue
        name = m.group(1) if m else ""
        try:
            name = json.loads(name) if name.startswith('"') else name[1:-1].replace("''", "'") if name.startswith("'") else name
        except ValueError:
            continue
        if name and not f.parent.name.startswith("."):
            out[name] = f
    return out


def _others(g: dict, db) -> set[str]:
    """Names that are another game in the library."""
    out = set()
    for o in db.all("id != ?", (g["id"],)) if db is not None else []:
        m = _remembered(o) or (lookup(o, db) if o["title"] == g["title"] else None)
        out.add(_extra(o).get("ludusavi_name") or (m or {}).get("name"))
    return out


def earlier_names(g: dict, name: str | None, db=None) -> list[str]:
    """Other names there are backups under that may be this game's: its title (always used before 1.35) and what Ludusavi
    called it before."""
    m = _extra(g).get("save_lookup") or {}
    here, others = backed_up(), _others(g, db)
    return [n for n in dict.fromkeys([g["title"], m.get("name"), *(m.get("was") or [])]) if n and n != name and n in here and n not in others]


def list_backups(g: dict, db=None) -> list[dict]:
    """The save backups Ludusavi has for this game, newest first: {"id", "time", "game": the name it's under, if that's
    another one than Ludusavi has for it now}."""
    cmd = ludusavi_cmd()
    if not cmd:
        return []
    name, out = save_name(g, db), []
    for n in [name, *earlier_names(g, name, db)]:
        if not n:
            continue
        r = subprocess.run([*cmd, "backups", "--api", "--path", str(BACKUP_DIR), "--", n], capture_output=True, text=True, timeout=60)
        try:
            games = json.loads(r.stdout).get("games") or {}
        except ValueError:
            continue
        for x in games.values():
            for b in x.get("backups") or []:
                m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", str(b.get("when") or ""))
                if b.get("name") and m:
                    out.append({"id": str(b["name"]), "time": int(datetime.fromisoformat(m.group(1) + "+00:00").timestamp()), "game": n if n != name else ""})
    return sorted(out, key=lambda b: -b["time"])


def save_status(g: dict, db=None) -> dict:
    """What a game's page says about its saves: {"last": time of the newest backup, "known": does Ludusavi have this game
    (None: can't be told), "empty": it has it, but found no saves}. Reads the backups themselves, so it's never a guess."""
    m = lookup(g, db)
    name = _extra(g).get("ludusavi_name") or (m["name"] if m else g["title"])
    here, last = backed_up(), 0
    # (its title only when Ludusavi has no other name for it: "Prey" there is another game than Steam's Prey)
    was = (m or {}).get("was") or []
    others = _others(g, db) if was else set()
    for n in dict.fromkeys([name or g["title"], *(x for x in was if x not in others)]):
        for when in mapping_backups(here[n]).values() if n in here else []:
            t = re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", when)
            if t:
                last = max(last, int(datetime.fromisoformat(t.group(0) + "+00:00").timestamp()))
    return {"last": last, "known": bool(m["name"]) if m else None, "empty": bool(name) and _extra(g).get("saves_empty") == name}


def restore_backup_from(g: dict, backup_id: str, game: str | None = None, db=None) -> str:
    """Put back one chosen backup. The saves you have now are backed up first, so this can be undone.
    `game`: the name it's under, when that isn't the game's name now."""
    now = save_name(g, db)
    name = game or now or g["title"]
    if (backup_id, name if name != now else "") not in {(b["id"], b["game"]) for b in list_backups(g, db)}:
        raise RuntimeError("That backup isn't there any more")
    kept, why = False, None
    for n in dict.fromkeys(n for n in (now, name) if n):
        try:
            save_backup(g, extra_room=1, game=n, db=db)       # one more than usual, so the one you picked can't be the one that makes way
            kept = True
        except UnknownGame as e:                       # (Ludusavi dropped the old name: it's backed up under the new one)
            why = e
        except RuntimeError as e:
            kept, why = False, e
            break
    if not kept:
        raise RuntimeError(f"Your current saves couldn't be backed up first, so nothing was changed ({why})") from why
    with other_pc_config(g, name) as conf:
        r = subprocess.run([*ludusavi_cmd(), *conf, "restore", "--force", "--path", str(BACKUP_DIR), "--backup", backup_id, "--", name],
                           capture_output=True, text=True, timeout=3600)       # (stopped halfway, half the saves would be old ones)
    if r.returncode != 0:
        raise RuntimeError((r.stdout + r.stderr).strip()[-300:] or "Ludusavi couldn't restore it")
    return "Saves put back. The ones you had just before are kept as a backup too."


def redirects(g: dict, name: str | None = None) -> list[tuple[str, str]]:
    """Backups made on another PC name that PC's folders. [(folder there, folder here)] for the ones that differ:
    the game's Wine prefix and the home folder."""
    f = backed_up().get(name or save_name(g) or g["title"])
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
def other_pc_config(g: dict, name: str | None = None):
    """Ludusavi options for restoring this game: its own settings, plus where another PC's folders are on this one."""
    moved = redirects(g, name)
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


NO_SAVES = "Ludusavi found no saves for this game yet, so there was nothing to back up"


def save_backup(g: dict, restore=False, extra_room: int = 0, game: str | None = None, db=None, wait: float = 130, again: bool = False) -> str:
    """`game`: Ludusavi's name for it, if it's known already. `wait`: how long finding that name may take.
    `again`: ask, even if Ludusavi didn't know the game the last time."""
    if not ludusavi_cmd():
        raise RuntimeError("Save backups need Ludusavi - install it from ⚙ Settings → Saves.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    m = _remembered(g)
    name = game or save_name(g, db, wait, again and not (m and m["name"]))
    if not name:
        raise UnknownGame(f"Ludusavi doesn't know where '{g['title']}' keeps its saves.")
    if restore:
        r = subprocess.run([*ludusavi_cmd(), "restore", "--force", "--path", str(BACKUP_DIR), "--", name], capture_output=True, text=True, timeout=3600)
        if r.returncode != 0:
            raise RuntimeError((r.stdout + r.stderr).strip()[-300:] or "Ludusavi failed")
        return "Saves restored"
    try:
        found = _back_up(g, name, extra_room)
    except UnknownGame:
        if game or not m or m["name"] != name:
            raise
        new = save_name(g, db, wait, again=True)           # Ludusavi's list changed since: it may go by another name now
        if not new or new == name:
            raise
        name, found = new, _back_up(g, new, extra_room)
    if _extra(g).get("saves_empty") != (None if found else name):
        _keep(g, db, saves_empty=None if found else name)
    if not found:
        return NO_SAVES
    cloud_after_backup()
    return "Saves backed up"


def _back_up(g: dict, name: str, extra_room: int) -> int:
    """Back up what Ludusavi calls `name`. Returns 0 if it found no saves."""
    args = ["backup", "--api", "--force", "--path", str(BACKUP_DIR)]
    if (json.loads(g.get("launch") or "{}").get("file") or "").lower().endswith(".exe"):
        from gs_tuning import game_prefix  # noqa: PLC0415
        args += ["--wine-prefix", game_prefix(g)]
    args += ["--full-limit", str(FULL + extra_room), "--differential-limit", str(DIFF), "--", name]
    r = subprocess.run([*ludusavi_cmd(), *args], capture_output=True, text=True, timeout=90)
    try:
        d = json.loads(r.stdout)
    except ValueError:
        d = {}
    unknown = (d.get("errors") or {}).get("unknownGames")
    if r.returncode != 0 and not d:            # it crashes on a name it only knows from older backups (seen in 0.31)
        try:
            unknown = not _find("--", name)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            pass
    if unknown:
        raise UnknownGame(f"Ludusavi doesn't know where '{name}' keeps its saves.")
    if r.returncode != 0:
        raise RuntimeError((r.stderr if d else r.stdout + r.stderr).strip()[-300:] or "Ludusavi couldn't back up all of its saves")
    return (d.get("overall") or {}).get("processedGames", 1)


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
OWN_FILE = DATA_DIR / "cloud-own-backups.json"      # {game folder: backups in the cloud that were made on this PC}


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


def _rclone(*args, timeout=3600, missing_ok=False):
    r = subprocess.run([rclone_bin(), *map(str, args), "--transfers", "4"], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 and not (missing_ok and r.returncode == 3):         # 3: that folder doesn't exist
        raise RuntimeError(r.stderr.strip()[-300:] or "rclone failed")


def _upload() -> list[str]:
    """Copy the backups, then the lists of them. Another PC may use this cloud too, so a game's list there is never
    just replaced: it gets this PC's backups added. Returns the games where that couldn't be done."""
    cloud = f"{CLOUD_REMOTE}:{CLOUD_FOLDER}"
    lists = "/*/mapping.yaml"
    apart, own = [], _own_backups()
    with tempfile.TemporaryDirectory(prefix="gameshelf-cloud-") as t:
        here, there, new = (Path(t) / n for n in ("here", "there", "new"))
        for d in (here, there, new):
            d.mkdir()
        for f in BACKUP_DIR.glob("*/mapping.yaml"):          # as they are now, so they name nothing that isn't copied next
            if not f.parent.name.startswith("."):
                (here / f.parent.name).mkdir()
                shutil.copyfile(f, here / f.parent.name / f.name)
        _rclone("copy", BACKUP_DIR, cloud, "--exclude", f"/{STAGING}*/**", "--exclude", lists)
        _rclone("copy", cloud, there, "--include", lists, missing_ok=True)
        for f in sorted(here.glob("*/mapping.yaml")):
            game = f.parent.name
            mine, theirs = f.read_bytes(), there / game / "mapping.yaml"
            text, names = mine, set(mapping_backups(f))
            # (what came from the cloud before stays another PC's)
            made_here = set(own.get(game, {}).get("own", [])) | (names - set(own.get(game, {}).get("got", [])))
            if theirs.exists() and theirs.read_bytes() != mine:
                merged, there_too = merge_lists(theirs.read_bytes(), mine, made_here), set(mapping_backups(theirs))
                if merged is None and (not there_too or there_too - names - made_here):
                    apart.append(game)
                    continue
                text = merged or mine
            if not theirs.exists() or theirs.read_bytes() != text:
                (new / game).mkdir()
                (new / game / "mapping.yaml").write_bytes(text)
            own[game] = {"own": sorted(b for b in made_here if b.encode() in text), "got": sorted(names - made_here)}
        if any(new.iterdir()):
            _rclone("copy", new, cloud, "--ignore-times")
    write_atomic(OWN_FILE, json.dumps(own))
    return apart


def cloud_upload(wait=False, delay=0):
    """Copy ~/Games/Save Backups to the cloud (only new/changed files move)."""
    if (load_config().get("cloud") or {}).get("pending") or not BACKUP_DIR.exists() or not cloud_info()["connected"]:
        return {"ok": False}

    def run():
        with CLOUD_LOCK:
            CLOUD_STATE.update(state="uploading", msg="Uploading save backups…", t=time.time())
            try:
                apart = _upload()
            except Exception as e:  # noqa: BLE001
                CLOUD_STATE.update(state="failed", msg=str(e)[-300:], t=time.time())
                log("cloud upload failed:", repr(e))
                return
            _cloud_set(last=int(time.time()))
            msg = "Save backups are in the cloud"
            if apart:
                msg += f". The cloud's list of backups for {', '.join(apart)} couldn't be combined with this PC's, so it was left as it is."
                log("cloud:", msg)
            CLOUD_STATE.update(state="done", msg=msg, t=time.time())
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


def parse_list(data: bytes) -> dict | None:
    """Ludusavi's mapping.yaml, split up just enough to put two of them together: its text is kept word for word.
    None when it isn't laid out the way Ludusavi writes it."""
    try:
        lines = data.decode().split("\n")
    except UnicodeDecodeError:
        return None

    def key(line):
        m = re.match(r"""( *)([\w-]+):(?: (.*))?$""", line)
        return (len(m[1]), m[2], (m[3] or "").strip().strip("\"'")) if m else None

    def items(lines, start):
        """The "- " entries from this line on: ([[line, …], …] moved to the left edge, the first line after them)."""
        m = re.match(r" *(?=- )", lines[start]) if start < len(lines) else None
        if not m:
            return None
        pad, out, i = len(m[0]), [], start
        while i < len(lines):
            line = lines[i]
            if line.startswith(" " * pad + "- "):
                out.append([" " * (pad + 2) + line[pad + 2:]])
            elif not line.strip() or line.startswith(" " * (pad + 2)):
                out[-1].append(line)
            else:
                break
            i += 1
        return [[x[pad + 2:] for x in it] for it in out], i

    def field(entry, name):
        return next((k[2] for k in map(key, entry) if k and k[0] == 0 and k[1] == name), "")
    at = next((i for i, x in enumerate(lines) if re.match(r"backups:\s*(\[\])?$", x)), None)
    if at is None:
        return None
    if lines[at].endswith("[]"):
        entries, end = [], at + 1
    else:
        got = items(lines, at + 1)
        if not got:
            return None
        entries, end = got
    if any(x.strip() for x in lines[end:]):              # something newer than this knows about
        return None
    head, drives = lines[:at], {}
    d = next((i for i, x in enumerate(head) if x.startswith("drives:")), None)
    if d is not None:
        for x in head[d + 1:]:
            m = re.match(r"""\s+(.+?): (.*)$""", x)
            if not m:
                break
            drives[m[1]] = m[2]
        head = head[:d] + head[d + 1 + len(drives):]
    fulls = []
    for e in entries:
        c = next((i for i, x in enumerate(e) if re.match(r"children:", x)), None)
        kids = []
        if c is not None:
            if not e[c].rstrip().endswith("[]"):
                got = items(e, c + 1)
                if not got or any(x.strip() for x in e[got[1]:]):
                    return None
                kids = got[0]
            e = e[:c]
        kids = [{"name": field(k, "name"), "when": field(k, "when"), "text": k} for k in kids]
        full = {"name": field(e, "name"), "when": field(e, "when"), "text": e, "children": kids}
        full["names"] = [full["name"], *(k["name"] for k in kids)]
        if not all(full["names"]):
            return None
        fulls.append(full)
    return {"head": head, "drives": drives, "backups": fulls}


def merge_lists(cloud: bytes, local: bytes, own: set[str] | None = None) -> bytes | None:
    """One list with the backups of both, oldest first, or None when they can't be put together. This PC's entry counts
    where both have the same one. `own` (for the cloud's list) are the backups made on this PC: of those it has deleted
    since, only enough stay to make up the usual number, so the list doesn't grow forever."""
    a, b = parse_list(cloud), parse_list(local)
    if not a or not b or a["head"] != b["head"]:
        return None
    drives = {**a["drives"], **b["drives"]}
    if any(a["drives"].get(k, v) != v for k, v in b["drives"].items()):          # the same folder, for two different drives
        return None
    here = {f["name"] for f in b["backups"]}
    fulls = {f["name"]: f for f in a["backups"]}
    for f in b["backups"]:
        old = fulls.get(f["name"])
        if own is None and old and old["when"] != f["when"]:          # one place that holds something else on each side
            return None
        kids = {k["name"]: k for k in (old["children"] if old and old["when"] == f["when"] else [])}
        kids.update((k["name"], k) for k in f["children"])
        fulls[f["name"]] = {**f, "children": sorted(kids.values(), key=lambda k: k["when"])}
    # Ludusavi goes on from the last one, so that has to be the one with the newest saves
    out = sorted(fulls.values(), key=lambda f: max([f["when"], *(k["when"] for k in f["children"])]))
    if own is not None:
        mine = [f for f in out if {f["name"], *(k["name"] for k in f["children"])} <= own]
        gone = {f["name"] for f in mine[:-FULL] if f["name"] not in here}
        out = [f for f in out if f["name"] not in gone]

    def entry(lines, pad):
        return [(" " * pad + ("- " if i == 0 else "  ") + x) if x.strip() else "" for i, x in enumerate(lines)]
    text = [*a["head"], *(["drives:", *(f"  {k}: {v}" for k, v in sorted(drives.items()))] if drives else ["drives: {}"]),
            "backups:" if out else "backups: []"]
    for f in out:
        text += entry([*f["text"], "children:" if f["children"] else "children: []"], 2)
        for k in f["children"]:
            text += entry(k["text"], 6)
    merged = ("\n".join(text) + "\n").encode()
    check = parse_list(merged)
    if not check or [f["names"] for f in check["backups"]] != [[f["name"], *(k["name"] for k in f["children"])] for f in out]:
        return None
    return merged


def _own_backups() -> dict:
    try:
        d = json.loads(OWN_FILE.read_text())
        return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def take_cloud(cloud: dict[str, str], local: dict[str, str], new_pc: bool) -> bool:
    """Both have different backups of a game: is it the cloud's that should be here? On a PC that has never uploaded,
    yes if it has any this PC doesn't; otherwise only if another PC made the newest one."""
    if new_pc:
        return bool(set(cloud) - set(local))
    return max(cloud.values(), default="") > max(local.values(), default="")


def merge_from_cloud(staging, new_pc: bool) -> dict:
    """Move what was downloaded in among this PC's backups. Nothing of this PC's is deleted: a game that has
    backups in both places gets one list of them all, and if that can't be done, backups that make way for the cloud's
    go to REPLACED_DIR."""
    got, replaced, own = set(), [], _own_backups()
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
        mine = own.setdefault(d.name, {"own": sorted(local), "got": []})
        mine["got"] = sorted({*mine["got"], *(set(cloud) - set(mine["own"]) - set(local))})
        for x in d.glob("backup-*"):                         # files of old backups that aren't in the list any more
            if (cloud or local) and x.name not in (cloud or local):
                shutil.rmtree(x) if x.is_dir() else x.unlink()
        if (d / "mapping.yaml").exists() and (here / "mapping.yaml").exists() \
                and (d / "mapping.yaml").read_bytes() != (here / "mapping.yaml").read_bytes():
            both = merge_lists((d / "mapping.yaml").read_bytes(), (here / "mapping.yaml").read_bytes())
            if both:
                if set(cloud) - set(local):
                    (d / "mapping.yaml").unlink()
                    move_new(d, here)
                    write_atomic(here / "mapping.yaml", both)
                    got.add(d.name)
                continue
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
    write_atomic(OWN_FILE, json.dumps(own))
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
