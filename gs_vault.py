"""Gameshelf: Save vault - versioned backups of emulated games' saves, taken before every launch.

PC games' saves are backed up by Ludusavi (gs_saves.py). Emulator saves live in the emulator's own folders instead:
- DuckStation: memory card files (one per game title or disc ID) in the memory card folder from settings.ini
- PCSX2: the memory cards switched on in PCSX2.ini; a folder card keeps one sub-folder per save, named after the disc ID
- RPCS3: dev_hdd0/home/<user>/savedata/<disc ID>... folders
- Dolphin, PPSSPP, Ryujinx, RetroArch, mGBA and melonDS: see gs_saveplaces.py

Each backup is one zip holding a manifest and the save files as they were. A backup that would be identical to the
newest one isn't kept twice. Restoring only puts back this game's own saves (found by name, or learned from which
files changed while it ran); before anything is replaced, the current state is backed up too, so a restore can be undone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import time
import zipfile
from pathlib import Path

import gs_saveplaces
from gs_util import HOME, load_config, log, norm, PLATFORMS as CONSOLES

VAULT_DIR = HOME / "Games" / "Save Backups" / "Gameshelf"
KEEP = 10                       # backups kept per game (the newest)
PLATFORMS = ("ps1", "ps2", "ps3")   # looked after here; the others are in gs_saveplaces
WHOLE_MAX = 200 << 20           # a game whose own saves aren't known yet: everything is backed up, up to this much
KINDS = {"launch": "Before playing", "manual": "Backed up by you", "restore": "Before a restore"}
MAX_ITEMS_LEARNED = 40


# =========================================================================== #
# Where a game's saves are
# =========================================================================== #
def _launch(g: dict) -> dict:
    try:
        return json.loads(g.get("launch") or "{}")
    except ValueError:
        return {}


def _extra(g: dict) -> dict:
    try:
        return json.loads(g.get("extra") or "{}")
    except ValueError:
        return {}


def platform_of(g: dict) -> str | None:
    """The console, if this is an emulated game."""
    L = _launch(g)
    p = L.get("platform") or g.get("platform")
    return p if L.get("type") == "rom" and p in CONSOLES else None


def system_of(g: dict, cfg: dict | None = None) -> str | None:
    """How this game's emulator keeps its saves: ps1, ps2, ps3, or a system from gs_saveplaces. None: not known."""
    p = platform_of(g)
    if not p:
        return None
    other = gs_saveplaces.system_of(p, cfg if cfg is not None else load_config())      # (PS1 games can run in RetroArch too)
    return other or (p if p in PLATFORMS else None)


def _resolve(base: Path, value: str, default: str) -> Path:
    """A folder setting as the emulator reads it: absolute, or relative to its settings folder."""
    v = (value or "").strip() or default
    return Path(os.path.normpath(v if os.path.isabs(v) else str(base / v)))


def roots(platform: str, cfg: dict | None = None) -> dict[str, Path]:
    """{key: folder} where this console's saves are. Keys go into backups, so restores find the right folder."""
    from gs_emu import ini_read, setup  # noqa: PLC0415
    s = setup(platform, cfg)
    conf = s.get("config")
    if not conf:
        return {}
    conf = Path(conf)
    if platform == "ps1":
        ini = ini_read(conf / "settings.ini")
        return {"ps1-cards": _resolve(conf, ini.get("MemoryCards", {}).get("Directory", ""), "memcards")}
    if platform == "ps2":
        ini = ini_read(conf / "inis" / "PCSX2.ini")
        return {"ps2-cards": _resolve(conf, ini.get("Folders", {}).get("MemoryCards", ""), "memcards")}
    if platform == "ps3":
        home = conf / "dev_hdd0" / "home"
        users = sorted(p.name for p in home.iterdir() if p.is_dir() and re.fullmatch(r"\d{8}", p.name)) if home.is_dir() else []
        return {f"ps3-{u}": home / u / "savedata" for u in (users or ["00000001"])}
    return {}


def _ps2_cards(cfg: dict | None = None) -> set[str]:
    """Memory cards PCSX2 has switched on (file or folder names in its memory card folder)."""
    from gs_emu import ini_read, setup  # noqa: PLC0415
    conf = setup("ps2", cfg).get("config")
    if not conf:
        return set()
    mc = ini_read(Path(conf) / "inis" / "PCSX2.ini").get("MemoryCards", {})
    out = set()
    for k, v in mc.items():
        if k.endswith("_Filename") and v.strip():
            if mc.get(k[: -len("_Filename")] + "_Enable", "false").strip().lower() == "true":
                out.add(v.strip())
    return out


def _serial(g: dict) -> str:
    did = _extra(g).get("disc") or {}
    if not did.get("serial"):
        try:
            from gs_emu import disc_id  # noqa: PLC0415
            did = disc_id(g) or {}
        except Exception:  # noqa: BLE001
            did = {}
    return (did.get("serial") or "").upper()


def _names(g: dict) -> set[str]:
    """Normalised names the game goes by (its title, and its file or folder name)."""
    out = {norm(g.get("title") or "")}
    f = _launch(g).get("file") or g.get("path") or ""
    if f:
        p = Path(f)
        out.add(norm(p.stem if p.suffix else p.name))
    return {n for n in out if n}


def owns(platform: str, item: str, g: dict, serial: str = "") -> bool:
    """Is this save (a file or folder name in a save folder) this game's own, going by its name?"""
    if platform == "ps1":
        m = re.fullmatch(r"(.+)_\d+\.mcd", item, re.I)
        if not m or m.group(1).lower().startswith("shared_card"):
            return False
        stem = m.group(1)
        if serial and stem.upper() == serial:                      # "Per game (disc ID)" cards
            return True
        return norm(stem) in _names(g)                             # "Per game (title)" / "(file name)" cards
    if platform == "ps2":                                          # folder cards: BASLUS-20624Save3
        return bool(serial) and len(item) > 2 and item[2:].upper().startswith(serial)
    if platform == "ps3":                                          # BLUS30443DEMONSS005
        return bool(serial) and item.upper().replace("-", "").startswith(serial.replace("-", ""))
    return gs_saveplaces.owns(platform, item, _launch(g), serial)


def _items(platform: str, rts: dict[str, Path], cfg: dict | None = None) -> list[tuple[str, Path]]:
    """Every save item (top-level file or folder) in the save folders, as (key/name, path)."""
    out = []
    cards = _ps2_cards(cfg) if platform == "ps2" else set()
    for key, root in rts.items():
        if not root.is_dir():
            continue
        for p in sorted(root.iterdir()):
            if p.name.startswith("."):          # hidden: our own restore leftovers, RPCS3's half-written ".working_" saves
                continue
            if platform == "ps2":
                if p.name in cards and p.is_file():
                    out.append((f"{key}/{p.name}", p))
                elif p.name in cards and p.is_dir():                 # a folder card: one entry per save inside
                    out += [(f"{key}/{p.name}/{s.name}", s) for s in sorted(p.iterdir()) if not s.name.startswith(".")]
            elif platform == "ps1":
                if p.is_file() and p.suffix.lower() == ".mcd":
                    out.append((f"{key}/{p.name}", p))
            else:
                if p.is_dir():
                    out.append((f"{key}/{p.name}", p))
    return out


def scope(g: dict, cfg: dict | None = None) -> dict:
    """What gets backed up for this game, and which of it is the game's own (what a restore puts back)."""
    plat = system_of(g, cfg)
    if not plat:
        return {"platform": None, "roots": {}, "backup": [], "own": [], "paths": {}}
    if plat not in PLATFORMS:
        return _scope_elsewhere(g, plat, cfg)
    rts = roots(plat, cfg)
    serial = _serial(g)
    learned = set(_extra(g).get("vault_items") or [])
    allitems = _items(plat, rts, cfg)
    own = [k for k, p in allitems if k in learned or owns(plat, k.rsplit("/", 1)[-1], g, serial)]
    if plat == "ps3":
        backup = own                     # PS3 saves can be big: only this game's own
    else:
        backup = [k for k, _ in allitems]    # memory cards are small: keep the whole picture
    return {"platform": plat, "roots": {k: str(v) for k, v in rts.items()}, "backup": backup, "own": own,
            "serial": serial, "paths": dict(allitems)}


def _scope_elsewhere(g: dict, system: str, cfg: dict | None) -> dict:
    """scope() for the emulators in gs_saveplaces."""
    L = _launch(g)
    rts, allitems = gs_saveplaces.places(system, platform_of(g), L, cfg)
    gid = gs_saveplaces.game_id(system, g, L)
    learned = set(_extra(g).get("vault_items") or [])
    own = [k for k, p in allitems if k in learned or owns(system, k.rsplit("/", 1)[-1], g, gid)
           or (system == "switch" and gid and gs_saveplaces.switch_game(p) == gid)]
    backup = own + [k for k, _ in allitems if k not in own and shared(system, k)]
    if not backup and not gid and system not in ("retroarch", "beside"):
        # which saves are this game's isn't known until it has been played once: until then, keep them all
        size = sum(f.stat().st_size for _, p in allitems for f in _files_of(p))
        backup = [k for k, _ in allitems] if size <= WHOLE_MAX else []
    return {"platform": system, "roots": {k: str(v) for k, v in rts.items()}, "backup": backup, "own": own, "serial": gid,
            "paths": dict(allitems)}


# =========================================================================== #
# Backing up
# =========================================================================== #
def _files_of(p: Path):
    if p.is_file():
        yield p
    elif p.is_dir():
        for f in sorted(p.rglob("*")):
            if f.is_file():
                yield f


def signature(items: dict[str, Path]) -> dict[str, list]:
    """{item: [newest change time, total size]} - to see which saves a play session changed."""
    out = {}
    for k, p in items.items():
        mt, size = 0.0, 0
        for f in _files_of(p):
            try:
                st = f.stat()
            except OSError:
                continue
            mt, size = max(mt, st.st_mtime), size + st.st_size
        if p.is_dir():
            try:
                mt = max(mt, p.stat().st_mtime)
            except OSError:
                pass
        out[k] = [mt, size]
    return out


def changed(before: dict, after: dict) -> list[str]:
    return sorted(k for k, v in after.items() if before.get(k) != v)


def _tag(g: dict) -> str:
    return hashlib.sha1(g["id"].encode()).hexdigest()[:6]


def game_dir(g: dict) -> Path:
    plat = platform_of(g) or "other"
    title = re.sub(r"[^\w .,'()&!+-]+", "", g.get("title") or "Game").strip()[:80] or "Game"
    d = VAULT_DIR / plat / f"{title} [{_tag(g)}]"
    if not d.is_dir() and d.parent.is_dir():          # its backups are from when it had another name
        d = next((x for x in sorted(d.parent.glob(f"*[[]{_tag(g)}]")) if x.is_dir()), d)
    return d


def _hash(entries: list[tuple[str, Path]]) -> str:
    h = hashlib.sha256()
    for k, p in entries:
        for f in _files_of(p):
            rel = k + ("/" + f.relative_to(p).as_posix() if p.is_dir() else "")
            h.update(rel.encode() + b"\0")
            try:
                with open(f, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
            except OSError:
                h.update(b"<unreadable>")
            h.update(b"\0")
        if p.is_dir() and not any(True for _ in _files_of(p)):
            h.update(k.encode() + b"/<empty>\0")
    return h.hexdigest()


def snapshots(g: dict) -> list[dict]:
    """This game's backups, newest first."""
    d = game_dir(g)
    out = []
    for z in d.glob("*.zip") if d.is_dir() else []:
        try:
            with zipfile.ZipFile(z) as zf:
                m = json.loads(zf.read("manifest.json"))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            continue
        m.update(id=z.name, size=z.stat().st_size, label=KINDS.get(m.get("kind"), m.get("kind", "")))
        out.append(m)
    out.sort(key=lambda m: m.get("t_ns") or m.get("time", 0) * 1_000_000_000, reverse=True)
    return out


def backup(g: dict, kind: str = "launch", cfg: dict | None = None, keep: int | None = KEEP, sc: dict | None = None) -> dict:
    """Back up this game's saves. Returns {"made": bool, "id"?, "why"?}. `sc`: scope() if it's already known."""
    sc = sc or scope(g, cfg)
    if not sc["platform"]:
        return {"made": False, "why": "Gameshelf doesn't know where this emulator keeps its saves" if platform_of(g) else "not an emulator game"}
    if not sc["roots"]:
        return {"made": False, "why": f"no emulator is set up for {sc['platform'].upper()} games"}
    entries = [(k, sc["paths"][k]) for k in sc["backup"] if k in sc["paths"]]
    if not entries:
        return {"made": False, "why": "no saves yet" if sc["platform"] != "ps3" or sc["serial"] else "the disc ID isn't known yet"}
    old = snapshots(g)
    sig = signature(dict(entries))
    if old and old[0].get("sig") == sig and kind != "restore":     # same sizes and change times: nothing to read
        return {"made": False, "why": "unchanged since the last backup", "id": old[0]["id"]}
    digest = _hash(entries)
    if old and old[0].get("hash") == digest and kind != "restore":
        return {"made": False, "why": "unchanged since the last backup", "id": old[0]["id"]}
    d = game_dir(g)
    d.mkdir(parents=True, exist_ok=True)
    t_ns = max(time.time_ns(), max((m.get("t_ns") or 0 for m in old), default=0) + 1)    # always after the newest
    now = t_ns / 1e9
    name = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now))
    dest = d / f"{name}.zip"
    n = 1
    while dest.exists():
        n += 1
        dest = d / f"{name}-{n}.zip"
    tmp = d / f".{dest.name}.{secrets.token_hex(3)}.part"
    manifest = {"format": 1, "game": g["id"], "title": g.get("title"), "platform": sc["platform"], "time": int(now), "t_ns": t_ns,
                "kind": kind, "roots": sc["roots"], "items": [k for k, _ in entries], "own": sc["own"], "hash": digest, "sig": sig}
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, indent=1))
            for k, p in entries:
                if p.is_dir():
                    zf.writestr(f"saves/{k}/", "")
                for f in _files_of(p):
                    arc = f"saves/{k}" + ("/" + f.relative_to(p).as_posix() if p.is_dir() else "")
                    zf.write(f, arc)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    if keep:
        prune(g, keep)
    return {"made": True, "id": dest.name}


def prune(g: dict, keep: int = KEEP):
    for m in snapshots(g)[keep:]:
        (game_dir(g) / m["id"]).unlink(missing_ok=True)


# =========================================================================== #
# Restoring
# =========================================================================== #
def _safe(name: str) -> bool:
    parts = Path(name).parts
    return bool(parts) and not name.startswith("/") and ".." not in parts and "\\" not in name


def plan(g: dict, snap_id: str, everything: bool = False, cfg: dict | None = None) -> dict:
    """What restoring this backup would do: {put_back: [...], remove: [...]} (item keys)."""
    sc = scope(g, cfg)
    m = next((s for s in snapshots(g) if s["id"] == snap_id), None)
    if not m:
        raise RuntimeError("That backup isn't there any more")
    in_snap = set(m.get("items") or [])
    want = set(in_snap) if everything else (set(sc["own"]) | set(m.get("own") or []))
    if not everything:          # names in the backup that are this game's own (e.g. a save that's gone now)
        serial = sc.get("serial") or ""
        want |= {k for k in in_snap if owns(sc["platform"], k.rsplit("/", 1)[-1], g, serial)}
    serial = sc.get("serial") or ""
    if sc["platform"] == "ps2":         # a folder card this PC doesn't have yet needs its own bookkeeping files too
        for card in {k.rsplit("/", 1)[0] for k in want if k.count("/") == 2}:
            if not any(k.startswith(card + "/") for k in sc["paths"]):
                want |= {k for k in in_snap if k.startswith(card + "/_pcsx2")}
    put_back = sorted(k for k in want if k in in_snap)
    # a save of this game's that didn't exist yet then is taken away - only ones named after the game, never a shared card
    remove = sorted(k for k in want if k not in in_snap and k in sc["paths"]
                    and owns(sc["platform"], k.rsplit("/", 1)[-1], g, serial))
    return {"put_back": put_back, "remove": remove, "shared": sorted(k for k in put_back if shared(sc["platform"], k)),
            "snapshot": m}


def shared(platform: str, key: str) -> bool:
    """A whole memory card that other games can save on too (restoring it puts their saves back as well)."""
    name = key.rsplit("/", 1)[-1]
    if platform == "ps2":
        return key.count("/") == 1          # a card file, not one save inside a folder card
    if platform == "ps1":
        return name.lower().startswith("shared_card")
    return gs_saveplaces.shared(platform, key)


def _attribute(extra: bytes) -> bytes:
    """What makes a Switch save the same save on another PC: the game, the kind of save and its number."""
    return extra[:8] + extra[0x20:0x21] + extra[0x22:0x24] if len(extra) >= 0x24 else b""


def _switch_target(zf: zipfile.ZipFile, key: str, sc: dict) -> tuple[Path, Path | None]:
    """Ryujinx numbers its save folders as they're made, so another PC's number can be a different game's here.
    (the folder to put this save in, the folder whose own ExtraData stays)"""
    want = b""
    for n in ("ExtraData0", "ExtraData1"):
        try:
            want = want or _attribute(zf.read(f"saves/{key}/{n}"))
        except KeyError:
            pass

    def here(p: Path) -> bytes:
        for n in ("ExtraData0", "ExtraData1"):
            try:
                a = _attribute((p / n).read_bytes())
            except OSError:
                continue
            if a:
                return a
        return b""
    same = sc["paths"].get(key)
    if same and (not want or here(same) in (want, b"")):
        return same, None
    if want:
        for p in sc["paths"].values():
            if here(p) == want:
                return p, p
    raise RuntimeError("Ryujinx hasn't made a save folder for this game here yet. Start the game, save once, close it, then put the backup back.")


def _target(key: str, roots_now: dict[str, str], roots_then: dict[str, str]) -> Path | None:
    rk, _, rest = key.partition("/")
    base = roots_now.get(rk)
    if not base and Path(roots_then.get(rk) or "/nonexistent").is_dir():       # (another PC's folder doesn't count)
        base = roots_then[rk]
    if not base or not rest or not _safe(rest):
        return None
    return Path(base) / rest


def restore(g: dict, snap_id: str, everything: bool = False, cfg: dict | None = None) -> dict:
    """Put this game's saves back as they were in a backup. The current saves are backed up first."""
    pl = plan(g, snap_id, everything, cfg)
    if not pl["put_back"] and not pl["remove"]:
        raise RuntimeError("There's nothing of this game's in that backup")
    sc = scope(g, cfg)
    m = pl["snapshot"]
    targets: dict[str, tuple[Path | None, Path | None]] = {}
    with zipfile.ZipFile(game_dir(g) / snap_id) as zf:
        for key in pl["put_back"]:
            targets[key] = _switch_target(zf, key, sc) if sc["platform"] == "switch" and "switch" in sc["roots"] \
                else (_target(key, sc["roots"], m.get("roots") or {}), None)
    if pl["put_back"] and not any(t for t, _ in targets.values()):
        raise RuntimeError("The folder these saves belong in isn't there. Start the game once so its emulator makes it, then try again.")
    # so this restore can be undone (old ones are tidied after): the usual backup, plus anything else that's replaced
    keys, paths, at = list(sc["backup"]), dict(sc["paths"]), {p: k for k, p in sc["paths"].items()}
    for key, (dest, _) in targets.items():
        if dest and dest.exists():
            k = at.get(dest, key)
            paths[k] = dest
            keys.append(k)
    keys = list(dict.fromkeys(k for k in [*keys, *pl["remove"]] if k in paths))
    first = backup(g, "restore", cfg, keep=None, sc={**sc, "backup": keys, "paths": paths})
    if not first.get("made") and keys:
        raise RuntimeError(f"Couldn't back up the current saves first ({first.get('why')}) - nothing was changed")
    done = []
    with zipfile.ZipFile(game_dir(g) / snap_id) as zf:
        names = [n for n in zf.namelist() if n.startswith("saves/")]
        for n in names:
            if not _safe(n):
                raise RuntimeError("That backup has an unsafe file name in it - nothing was changed")
        for key in pl["put_back"]:
            dest, keep_extra = targets[key]
            if not dest:
                continue
            prefix = f"saves/{key}"
            members = [n for n in names if n == prefix or n.startswith(prefix + "/")]
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage = dest.parent / f".gameshelf-restore-{secrets.token_hex(4)}"
            stage.mkdir()
            try:
                is_dir = any(n.startswith(prefix + "/") for n in members)
                new = stage / dest.name
                if is_dir:
                    new.mkdir()
                    for n in members:
                        rel = n[len(prefix) + 1:]
                        if not rel or n.endswith("/"):
                            if rel:
                                (new / rel).mkdir(parents=True, exist_ok=True)
                            continue
                        (new / rel).parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(n) as src, open(new / rel, "wb") as out:
                            shutil.copyfileobj(src, out)
                else:
                    with zf.open(prefix) as src, open(new, "wb") as out:
                        shutil.copyfileobj(src, out)
                if keep_extra:                   # another PC's save: this PC's own bookkeeping stays
                    for f in keep_extra.glob("ExtraData*"):
                        shutil.copy2(f, new / f.name)
                old = None
                if dest.exists():
                    old = dest.parent / f".gameshelf-old-{secrets.token_hex(4)}-{dest.name}"
                    os.replace(dest, old)
                try:
                    os.replace(new, dest)
                except OSError:
                    if old:
                        os.replace(old, dest)
                    raise
                if old:
                    shutil.rmtree(old) if old.is_dir() else old.unlink()
                done.append(key)
            finally:
                shutil.rmtree(stage, ignore_errors=True)
    for key in pl["remove"]:
        p = sc["paths"].get(key)
        if p and p.exists():
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            done.append(key)
    prune(g)
    log(f"save vault: restored {g.get('title')} from {snap_id} ({len(done)} item(s))")
    off = []
    if sc["platform"] == "ps2":
        off = sorted({k.split("/")[1] for k in pl["put_back"]} - _ps2_cards(cfg))
    return {"restored": [k for k in pl["put_back"] if k in done], "removed": pl["remove"], "undo": first.get("id"),
            "hint": f"Switch on the memory card “{off[0]}” in PCSX2 (Settings → Memory Cards) to use them." if off else ""}


# =========================================================================== #
# Backups from another PC (they came from the cloud)
# =========================================================================== #
def adopt(db, only: dict | None = None) -> int:
    """Backups are kept per game file, and the same game sits in another place on another PC. Give the backups that
    belong to no game here to the game they're of (the same file name, or the only one with that title)."""
    if not VAULT_DIR.is_dir():
        return 0
    games = [g for g in db.all("source IN ('rom', 'manual')") if platform_of(g)]
    tags = {(platform_of(g), _tag(g)): g for g in games}
    count = 0
    for d in VAULT_DIR.glob("*/*"):
        if not d.is_dir():
            continue
        own = tags.get((d.parent.name, d.name[-7:-1]))
        if own and (d == game_dir(own) or (only and own["id"] != only["id"])):
            continue
        here = [g for g in games if platform_of(g) == d.parent.name]
        if only and not own and norm(re.sub(r" \[[0-9a-f]{6}\]$", "", d.name)) not in _names(only):
            continue
        zips = sorted(d.glob("*.zip"), reverse=True)
        m = None
        for z in zips:
            try:
                with zipfile.ZipFile(z) as zf:
                    m = json.loads(zf.read("manifest.json"))
                break
            except (OSError, KeyError, ValueError, zipfile.BadZipFile):
                continue
        if not m:
            continue
        name = Path(str(m.get("game") or "")).name
        hits = [own] if own else [g for g in here if name and Path(_launch(g).get("file") or "").name == name] \
            or [g for g in here if norm(g.get("title") or "") == norm(m.get("title") or "")]
        if len(hits) != 1:
            continue
        to = game_dir(hits[0])
        to.mkdir(parents=True, exist_ok=True)
        new = 0
        for z in zips:
            if not (to / z.name).exists():
                try:
                    os.link(z, to / z.name)            # no extra space
                except OSError:
                    shutil.copy2(z, to / z.name)
                new += 1
        count += bool(new)
        if new:
            log(f"save vault: {new} backup(s) of {hits[0].get('title')} from another PC")
    return count


def learn(g: dict, before: dict, after: dict) -> list[str] | None:
    """After a play: remember which save items it changed (they're this game's own). Returns the new list or None."""
    ch = [k for k in changed(before, after) if not k.rsplit("/", 1)[-1].startswith("_pcsx2")]   # the card's own bookkeeping
    if not ch:
        return None
    have = list(_extra(g).get("vault_items") or [])
    new = have + [k for k in ch if k not in have]
    return new[-MAX_ITEMS_LEARNED:] if new != have else None


def describe(key: str) -> str:
    """A save item for people: 'Spyro the Dragon (USA)_1.mcd', 'PS2 Saves Folder.ps2 › BASLUS-20624Save3'."""
    parts = key.split("/")
    if parts[0] == "wii":                   # the folder is the game's code, written in hex
        try:
            return "Wii save " + bytes.fromhex(parts[1]).decode("ascii")
        except (ValueError, IndexError):
            pass
    return " › ".join(parts[1:])


def info(g: dict, cfg: dict | None = None) -> dict:
    sc = scope(g, cfg)
    snaps = snapshots(g)
    return {"platform": sc["platform"], "own": [describe(k) for k in sc["own"]], "count": len(sc["backup"]),
            "serial": sc.get("serial"), "folder": str(game_dir(g)),
            "snapshots": [{"id": s["id"], "time": s.get("time"), "kind": s.get("kind"), "label": s["label"], "size": s["size"],
                           "items": len(s.get("items") or [])} for s in snaps]}


