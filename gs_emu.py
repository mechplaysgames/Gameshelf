"""Emulators, up close: which emulator and settings folder each console uses, a health check of those settings
(the Emulator check in Settings), and the per-game settings shown on a PlayStation game's page.

Covers DuckStation (PS1), PCSX2 (PS2) and RPCS3 (PS3). Standard library only; the emulators' own files are
read and edited in place, keeping their layout, and a copy is kept before Gameshelf changes one for the first time."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import struct
from pathlib import Path

from gs_archive import actual
from gs_util import DATA_DIR, HOME, PLATFORMS, default_emulators, flatpaks, load_config

EMUS = {"ps1": "duckstation", "ps2": "pcsx2", "ps3": "rpcs3"}
NAMES = {"duckstation": "DuckStation", "pcsx2": "PCSX2", "rpcs3": "RPCS3"}
FLATPAK_IDS = {"org.duckstation.DuckStation": "duckstation", "net.pcsx2.PCSX2": "pcsx2", "net.rpcs3.RPCS3": "rpcs3"}


# =========================================================================== #
# Which emulator, and where its settings live
# =========================================================================== #
def emulator_command(platform: str, cfg: dict | None = None) -> str:
    cfg = cfg if cfg is not None else load_config()
    return (cfg.get("emulators") or {}).get(platform) or default_emulators().get(platform, "")


def _config_dir(emu: str, kind: str, exe: str | None) -> Path:
    var = HOME / ".var/app"
    if kind == "flatpak":
        duck = var / "org.duckstation.DuckStation"      # it uses $XDG_CONFIG_HOME, which a Flatpak always sets
        old = not (duck / "config/duckstation").exists() and (duck / "data/duckstation").exists()
        return {"duckstation": duck / ("data/duckstation" if old else "config/duckstation"),
                "pcsx2": var / "net.pcsx2.PCSX2/config/PCSX2",
                "rpcs3": var / "net.rpcs3.RPCS3/config/rpcs3"}[emu]
    if exe:   # portable installs keep their settings next to the program
        d = Path(exe).parent
        if (emu == "duckstation" and (d / "portable.txt").exists()) or (emu == "pcsx2" and (d / "portable.ini").exists()):
            return d
    return {"duckstation": HOME / ".local/share/duckstation", "pcsx2": HOME / ".config/PCSX2",
            "rpcs3": HOME / ".config/rpcs3"}[emu]


def setup(platform: str, cfg: dict | None = None) -> dict:
    """What Gameshelf runs for this console: {emu, name, kind, cmd, exe, found, config}."""
    cmd = emulator_command(platform, cfg)
    out = {"platform": platform, "cmd": cmd, "emu": None, "name": "", "kind": "", "exe": None, "found": False, "config": None}
    if not cmd:
        return out
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return out
    if toks and toks[0] == "flatpak":
        app = next((t for t in toks[2:] if not t.startswith("-")), "")
        out.update(kind="flatpak", exe=app, emu=FLATPAK_IDS.get(app), found=app in flatpaks())
    elif toks:
        exe = toks[0]
        path = exe if os.path.isabs(exe) else shutil.which(exe)
        low = Path(exe).name.lower()
        emu = next((e for e in ("duckstation", "pcsx2", "rpcs3") if e in low), None)
        out.update(kind="appimage" if low.endswith(".appimage") else "native", exe=path or exe, emu=emu,
                   found=bool(path and os.path.exists(path)))
    if out["emu"]:
        out["name"] = NAMES[out["emu"]]
        out["config"] = _config_dir(out["emu"], out["kind"], out["exe"] if out["kind"] != "flatpak" else None)
    return out


def other_configs(emu: str, used: Path | None) -> list[Path]:
    """Settings folders of the same emulator that Gameshelf doesn't use (another install with its own settings)."""
    cands = [_config_dir(emu, "flatpak", None), _config_dir(emu, "native", None)]
    return [c for c in cands if c.exists() and (not used or c.resolve() != used.resolve())]


# =========================================================================== #
# INI files (DuckStation, PCSX2): change values, keep everything else as it is
# =========================================================================== #
def ini_read(path: Path) -> dict[str, dict[str, str]]:
    out, sec = {}, ""
    if not path.exists():
        return out
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if not s or s[0] in "#;":
            continue
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            sec = m.group(1)
            out.setdefault(sec, {})
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            k, v = k.strip(), v.strip()
            if k == "Enable":     # DuckStation lists enabled patches as repeated "Enable = name"
                out.setdefault(sec, {}).setdefault("Enable", [])
                out[sec]["Enable"].append(v)
            else:
                out.setdefault(sec, {})[k] = v
    return out


def ini_set(text: str, changes: dict[tuple[str, str], str | None]) -> str:
    """Set (section, key) -> value; None removes the key. Missing sections/keys are added."""
    lines = text.split("\n") if text else []
    for (sec, key), val in changes.items():
        start = next((i for i, l in enumerate(lines) if l.strip() == f"[{sec}]"), None)
        if start is None:
            if val is None:
                continue
            while lines and not lines[-1].strip():
                lines.pop()
            lines += ([""] if lines else []) + [f"[{sec}]", f"{key} = {val}", ""]
            continue
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[.+\]\s*$", lines[i])), len(lines))
        hit = next((i for i in range(start + 1, end) if re.match(rf"^\s*{re.escape(key)}\s*=", lines[i])), None)
        if hit is not None:
            if val is None:
                del lines[hit]
            else:
                lines[hit] = f"{key} = {val}"
        elif val is not None:
            ins = end
            while ins > start + 1 and not lines[ins - 1].strip():
                ins -= 1
            lines.insert(ins, f"{key} = {val}")
    return "\n".join(lines).rstrip("\n") + "\n"


# =========================================================================== #
# RPCS3's YAML settings: just enough of YAML for them
# =========================================================================== #
def yml_flat(text: str) -> dict[str, str]:
    """'Video/Resolution Scale' -> '300' for every value in an RPCS3 config."""
    out, stack = {}, []
    for ln in text.splitlines():
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        ind = len(ln) - len(ln.lstrip(" "))
        k, _, v = ln.strip().partition(":")
        while stack and stack[-1][0] >= ind:
            stack.pop()
        v = v.strip()
        if v == "":
            stack.append((ind, k))
        else:
            out["/".join([s[1] for s in stack] + [k])] = v.strip('"')
    return out


def yml_set(text: str, changes: dict[str, str]) -> str:
    """Change existing 'Section/Sub/Key' values in an RPCS3 config, keeping its layout."""
    lines = text.split("\n")
    for path, val in changes.items():
        parts = path.split("/")
        start, end, depth = 0, len(lines), 0
        ok = True
        for name in parts[:-1]:
            hit = next((i for i in range(start, end) if lines[i] == "  " * depth + name + ":"), None)
            if hit is None:
                ok = False
                break
            depth += 1
            start = hit + 1
            end = next((j for j in range(start, len(lines))
                        if lines[j].strip() and len(lines[j]) - len(lines[j].lstrip(" ")) < 2 * depth), len(lines))
        if not ok:
            raise KeyError(path)
        hit = next((i for i in range(start, end) if re.match(r"^" + "  " * depth + re.escape(parts[-1]) + r":", lines[i])), None)
        if hit is None:
            raise KeyError(path)
        lines[hit] = "  " * depth + f"{parts[-1]}: {val}"
    return "\n".join(lines)


def patch_db(path: Path) -> dict[str, list[dict]]:
    """RPCS3's patch.yml -> {serial: [{hash, name, title, versions, notes}]} (resolves its &anchors / *aliases)."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.split("\n")
    anchors: dict[str, list[str]] = {}
    for i, ln in enumerate(lines):                       # "name: &name" blocks of games
        m = re.match(r"^(\s*)[^#\s][^:]*:\s*&(\S+)\s*$", ln)
        if m:
            ind = len(m.group(1))
            body = []
            for l2 in lines[i + 1:]:
                if l2.strip() and len(l2) - len(l2.lstrip(" ")) <= ind:
                    break
                body.append(l2)
            anchors[m.group(2)] = body
    out: dict[str, list[dict]] = {}
    h = name = None
    games: list[str] | None = None
    notes = ""

    def flush():
        if h and name and games:
            title = ""
            for g in games:
                s = g.strip()
                mm = re.match(r'^"?(.+?)"?:\s*$', s)
                if mm and not re.match(r"^[A-Z]{4}\d{5}$", mm.group(1)):
                    title = mm.group(1)
                    continue
                mm = re.match(r"^([A-Z]{4}\d{5}):\s*\[(.*)\]", s)
                if mm:
                    vers = [v.strip().strip('"') for v in mm.group(2).split(",") if v.strip()]
                    out.setdefault(mm.group(1), []).append({"hash": h, "name": name, "title": title, "versions": vers,
                                                            "notes": notes})
    for ln in lines:
        m = re.match(r"^((?:PPU|SPU)-[0-9a-f]+):\s*(#.*)?$", ln)
        if m:
            flush()
            h, name, games, notes = m.group(1), None, None, ""
            continue
        if re.match(r"^\S", ln):          # some other top-level section (Anchors, Version, ...)
            flush()
            h, name, games = None, None, None
            continue
        if not h:
            continue
        m = re.match(r"^  (\S.*?):\s*$", ln)
        if m:
            flush()
            name, games, notes = m.group(1).strip('"'), None, ""
            continue
        m = re.match(r"^    Games:\s*(\*(\S+))?\s*$", ln)
        if m and name:
            games = list(anchors.get(m.group(2), [])) if m.group(2) else []
            continue
        m = re.match(r"^    Notes:\s*(.*)$", ln)
        if m:
            n = m.group(1).strip()
            notes = " ".join(anchors.get(n[1:], [])).strip() if n.startswith("*") else n.strip('"')
            continue
        if re.match(r"^    \S", ln):
            if games is not None and name:
                pass
            continue
        if games is not None and ln.startswith("      "):
            games.append(ln)
    flush()
    return out


def patch_config_read(path: Path) -> dict:
    """RPCS3 patch_config.yml (nested mapping, no lists) -> nested dict."""
    root: dict = {}
    stack = [(-1, root)]
    if not path.exists():
        return root
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.strip():
            continue
        ind = len(ln) - len(ln.lstrip(" "))
        s = ln.strip()
        m = re.match(r"""^(["'])(.*?)\1:(.*)$""", s)
        if m:
            k, v = m.group(2), m.group(3)
        else:
            k, _, v = s.partition(":")
            k = k.strip()
        while stack[-1][0] >= ind:
            stack.pop()
        if v.strip() == "":
            d: dict = {}
            stack[-1][1][k] = d
            stack.append((ind, d))
        else:
            stack[-1][1][k] = v.strip().strip('"')
    return root


def patch_config_write(path: Path, data: dict):
    def q(s):
        return f'"{s}"' if re.search(r'[:#\'"&*!|>%@`{}\[\],]', s) or s != s.strip() else s

    out = []

    def walk(d, depth):
        for k, v in d.items():
            if isinstance(v, dict):
                out.append("  " * depth + f"{q(k)}:")
                walk(v, depth + 1)
            else:
                out.append("  " * depth + f"{q(k)}: {v}")
    walk(data, 0)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


# =========================================================================== #
# Reading a disc's ID (serial, and the CRC PCSX2 names its per-game files with)
# =========================================================================== #
_SYNC = b"\x00" + b"\xff" * 10 + b"\x00"


class _Disc:
    def __init__(self, path: str):
        self.f = open(path, "rb")
        self.raw, self.off = False, 0
        self.f.seek(16 * 2352)
        h = self.f.read(16)
        if h[:12] == _SYNC:                 # raw 2352-byte sectors (.bin)
            self.raw, self.off = True, (16 if h[15] == 1 else 24)

    def close(self):
        self.f.close()

    def sectors(self, n: int, count: int = 1) -> bytes:
        if not self.raw:
            self.f.seek(n * 2048)
            return self.f.read(2048 * count)
        out = bytearray()
        for i in range(count):
            self.f.seek((n + i) * 2352 + self.off)
            out += self.f.read(2048)
        return bytes(out)

    def read(self, path: str) -> bytes | None:
        pvd = self.sectors(16)
        if pvd[1:6] != b"CD001":
            return None
        loc, size = struct.unpack_from("<I", pvd, 158)[0], struct.unpack_from("<I", pvd, 166)[0]
        for part in path.strip("/").split("/"):
            data = self.sectors(loc, (size + 2047) // 2048)[:size]
            i, hit = 0, None
            while i < len(data):
                ln = data[i]
                if ln == 0:
                    i = (i // 2048 + 1) * 2048
                    continue
                n = data[i + 32]
                name = data[i + 33:i + 33 + n].decode("latin1").split(";")[0]
                if name.upper() == part.upper():
                    hit = (struct.unpack_from("<I", data, i + 2)[0], struct.unpack_from("<I", data, i + 10)[0])
                    break
                i += ln
            if not hit:
                return None
            loc, size = hit
        return self.sectors(loc, (size + 2047) // 2048)[:size]


def _sfo(b: bytes) -> dict:
    _, _, kt, dt, n = struct.unpack_from("<IIIII", b, 0)
    out = {}
    for i in range(n):
        ko, fmt, ln, _mx, do = struct.unpack_from("<HHIII", b, 20 + i * 16)
        k = b[kt + ko:b.index(b"\0", kt + ko)].decode()
        v = b[dt + do:dt + do + ln]
        out[k] = struct.unpack("<I", v[:4])[0] if fmt == 0x0404 else v.rstrip(b"\0").decode(errors="ignore")
    return out


def ps3_info(folder: Path) -> dict:
    """{serial, ver, title} of a PS3 game kept as a folder."""
    for sfo in (folder / "PS3_GAME/PARAM.SFO", folder / "PARAM.SFO"):
        if sfo.exists():
            s = _sfo(sfo.read_bytes())
            return {"serial": s.get("TITLE_ID"), "ver": s.get("APP_VER") or s.get("VERSION"), "title": s.get("TITLE")}
    return {}


def _first_image(path: str) -> str:
    """.cue -> its first .bin, .m3u -> its first disc."""
    p = Path(path)
    try:
        if p.suffix.lower() == ".m3u":
            first = next(l.strip() for l in p.read_text(errors="replace").splitlines() if l.strip() and not l.startswith("#"))
            return _first_image(str((p.parent / first)))
        if p.suffix.lower() == ".cue":
            m = re.search(r'FILE\s+"([^"]+)"', p.read_text(errors="replace"), re.I) or \
                re.search(r"FILE\s+(\S+)", p.read_text(errors="replace"), re.I)
            if m:
                return str(p.parent / m.group(1))
    except (OSError, StopIteration):
        pass
    return path


def read_disc_id(platform: str, path: str) -> dict | None:
    """{'serial': 'SLUS-20743', 'crc': '7F6EB3D0'} from the disc image itself, or None (CHD and other compressed
    formats can't be read; Gameshelf learns those from the emulator's log after the first play)."""
    if platform == "ps3":
        p = Path(path)
        for sfo in ([p / "PS3_GAME/PARAM.SFO", p / "PARAM.SFO"] if p.is_dir() else []):
            if sfo.exists():
                i = ps3_info(p)
                return {"serial": i.get("serial"), "ver": i.get("ver")}
    img = _first_image(actual(path))
    if Path(img).suffix.lower() not in (".iso", ".bin", ".img"):
        return None
    try:
        d = _Disc(img)
    except OSError:
        return None
    try:
        if platform == "ps3":
            b = d.read("PS3_GAME/PARAM.SFO")
            if not b:
                return None
            s = _sfo(b)
            return {"serial": s.get("TITLE_ID"), "ver": s.get("APP_VER") or s.get("VERSION")}
        cnf = d.read("SYSTEM.CNF")
        if not cnf:
            return None
        t = cnf.decode("latin1")
        m = re.search(r"BOOT2?\s*=\s*cdrom0?:\\?([^;\s]+)", t, re.I)
        if not m:
            return None
        exe = m.group(1).replace("\\", "/")
        mm = re.match(r"([A-Z]{4})[_-](\d{3})\.(\d{2})", exe.split("/")[-1], re.I)
        if not mm:
            return None
        out = {"serial": f"{mm.group(1).upper()}-{mm.group(2)}{mm.group(3)}"}
        if platform == "ps2":
            elf = d.read(exe)
            if elf:
                c = 0
                for (w,) in struct.iter_unpack("<I", elf[:len(elf) // 4 * 4]):
                    c ^= w
                out["crc"] = f"{c:08X}"
        return out
    except (OSError, struct.error, ValueError, IndexError):
        return None
    finally:
        d.close()


def launch_log(gid: str) -> Path:
    return DATA_DIR / "logs" / (re.sub(r"[^A-Za-z0-9]+", "_", gid)[-80:] + ".log")


def learn_disc_id(g: dict, started: float = 0) -> dict | None:
    """After a play: the ID the emulator reported (for discs Gameshelf can't read itself)."""
    L = json.loads(g.get("launch") or "{}")
    plat = L.get("platform") or g.get("platform")
    if plat == "ps1":
        try:
            t = launch_log(g["id"]).read_text(errors="replace")
        except OSError:
            return None
        m = re.search(r"game patches in ([A-Z]{4}-\d{5})", t) or re.search(r"Serial[:\s]+([A-Z]{4}-\d{5})", t)
        return {"serial": m.group(1)} if m else None
    if plat == "ps2":
        s = setup("ps2")
        log = (s["config"] or Path("/nonexistent")) / "logs/emulog.txt"
        try:
            if started and log.stat().st_mtime < started:
                return None
            t = log.read_text(errors="replace")
        except OSError:
            return None
        return ps2_id_from_log(t, actual(L.get("file") or ""))
    return None


def ps2_id_from_log(text: str, game_file: str) -> dict | None:
    """The disc ID PCSX2 reported for THIS game's disc. PCSX2's log says "Disc changed to <file name>." each time a
    disc opens; only the Serial/CRC after a line naming this game's own file count (the log can be from another game)."""
    name = Path(_first_image(game_file) or game_file).name
    names = {Path(game_file).name, name} - {""}
    mine, serial, crc = False, None, None
    for ln in text.splitlines():
        m = re.search(r"Disc changed to (.+?)\.\s*$", ln)
        if m:
            mine = m.group(1).strip() in names
            if mine:
                serial = crc = None              # the newest boot of this disc wins
            continue
        if not mine:
            continue
        ms = re.search(r"Serial:\s*([A-Z]{4}-\d{5})", ln)
        mc = re.search(r"CRC:\s*([0-9A-F]{8})", ln)
        if ms and not serial:
            serial = ms.group(1)
        if mc and not crc:
            crc = mc.group(1)
    return {"serial": serial, "crc": crc} if serial else None


def disc_id(g: dict, db=None) -> dict | None:
    """The game's disc ID: remembered, read from the image, or learned from a past play's log."""
    ex = json.loads(g.get("extra") or "{}")
    if ex.get("disc", {}).get("serial"):
        return ex["disc"]
    L = json.loads(g.get("launch") or "{}")
    plat, f = L.get("platform"), L.get("file")
    did = read_disc_id(plat, f) if plat in EMUS and f else None
    if not did or not did.get("serial"):
        did = learn_disc_id(g)
    if did and did.get("serial") and db is not None:
        ex["disc"] = did
        db.update(g["id"], extra=json.dumps(ex))
    return did


# =========================================================================== #
# Per-game settings (the game page)
# =========================================================================== #
# key, label, options [(value, label)], where it lives
SETTINGS = {
    "duckstation": [
        ("res", "Resolution", [(str(i), f"{i}× ({240 * i}p)") for i in (1, 2, 3, 4, 5, 6, 8, 9, 10, 12)], ("GPU", "ResolutionScale")),
        ("aspect", "Picture shape", [("Auto (Game Native)", "As the game made it"), ("4:3", "4:3"), ("16:9", "16:9 (stretches 4:3 games)")],
         ("Display", "AspectRatio")),
        ("wshack", "Widescreen rendering (no patch needed, may show edges popping in)", [("false", "Off"), ("true", "On")],
         ("GPU", "WidescreenHack")),
        ("pgxp", "PGXP (stops wobbly 3D)", [("true", "On"), ("false", "Off")], ("GPU", "PGXPEnable")),
    ],
    "pcsx2": [
        ("res", "Resolution", [(str(i), f"{i}× ({ {1:'480p',2:'720p',3:'1080p',4:'1440p',5:'1800p',6:'4K',8:'5K'}[i] })")
                               for i in (1, 2, 3, 4, 5, 6, 8)], ("EmuCore/GS", "upscale_multiplier")),
        ("aspect", "Picture shape", [("Auto 4:3/3:2", "As the game made it"), ("4:3", "4:3"), ("16:9", "16:9 (stretches 4:3 games)"),
                                     ("Stretch", "Stretch to the window")], ("EmuCore/GS", "AspectRatio")),
        ("ws", "Widescreen patch (if one exists for this game)", [("true", "On"), ("false", "Off")], ("EmuCore", "EnableWideScreenPatches")),
        ("noint", "No-interlacing patch (removes flicker)", [("true", "On"), ("false", "Off")], ("EmuCore", "EnableNoInterlacingPatches")),
        ("blend", "Blending accuracy", [("1", "Basic (fastest)"), ("2", "Medium"), ("3", "High"), ("4", "Full"), ("5", "Maximum (slowest)")],
         ("EmuCore/GS", "accurate_blending_unit")),
    ],
    "rpcs3": [
        ("res", "Resolution", [("100", "1× (720p)"), ("150", "1.5× (1080p)"), ("200", "2× (1440p)"), ("300", "3× (4K)")],
         "Video/Resolution Scale"),
        ("fps", "Frame limit", [("Auto", "Auto"), ("30", "30"), ("60", "60"), ("Off", "Off")], "Video/Frame limit"),
        ("aniso", "Texture filtering", [("0", "Auto (safest)"), ("2", "2×"), ("4", "4×"), ("8", "8×"), ("16", "16×")],
         "Video/Anisotropic Filter Override"),
        ("scale", "Upscaling filter", [("Bilinear", "Bilinear"), ("Nearest", "Nearest"), ("FidelityFX Super Resolution", "FSR (sharper)")],
         "Video/Output Scaling Mode"),
        ("xfloat", "Sound and physics accuracy (SPU XFloat)", [("Approximate", "Approximate (RPCS3's default)"),
                                                               ("Accurate", "Accurate (slower; can bring back missing sounds)"),
                                                               ("Relaxed", "Relaxed (faster)"), ("Inaccurate", "Inaccurate (fastest)")],
         "Core/SPU XFloat Accuracy"),
    ],
}


def _backup(p: Path):
    b = p.with_name(p.name + ".before-gameshelf")
    if p.exists() and not b.exists():
        shutil.copy2(p, b)


def _game_file(emu: str, conf: Path, did: dict) -> Path | None:
    serial = did.get("serial")
    if not serial:
        return None
    if emu == "duckstation":
        return conf / "gamesettings" / f"{serial}.ini"
    if emu == "pcsx2":
        if did.get("crc"):
            return conf / "gamesettings" / f"{serial}_{did['crc']}.ini"
        hits = sorted((conf / "gamesettings").glob(f"{serial}_*.ini"))
        return hits[0] if len(hits) == 1 else None
    return conf / "custom_configs" / f"config_{serial.replace('-', '')}.yml"


def game_settings(g: dict, db=None) -> dict:
    """What the game page shows: the emulator, the game's ID, each setting (this game's value or the default it
    follows), and RPCS3 patches. {"ok": False, "why": ...} when they can't be shown."""
    L = json.loads(g.get("launch") or "{}")
    plat = L.get("platform")
    if plat not in EMUS:
        return {"ok": False, "why": "Per-game settings are available for PlayStation 1, 2 and 3 games."}
    s = setup(plat)
    if not s["emu"]:
        return {"ok": False, "why": f"Gameshelf doesn't know the settings of the emulator set for {PLATFORMS[plat][0]}."}
    conf = s["config"]
    did = disc_id(g, db)
    if not did or not did.get("serial"):
        return {"ok": False, "emu": s["name"], "why": "Gameshelf couldn't read this disc's ID (compressed images like CHD "
                "can't be read). Play it once from Gameshelf and its settings will show up here."}
    f = _game_file(s["emu"], conf, did)
    if f is None:
        return {"ok": False, "emu": s["name"], "why": "Play this game once from Gameshelf so PCSX2 names its settings file."}
    out = {"ok": True, "emu": s["name"], "kind": s["kind"], "serial": did["serial"], "crc": did.get("crc"), "file": str(f),
           "custom": f.exists(), "settings": [], "patches": [], "enabled_patches": []}
    if s["emu"] == "rpcs3":
        glob_ = yml_flat((conf / "config.yml").read_text(errors="replace")) if (conf / "config.yml").exists() else {}
        mine = yml_flat(f.read_text(errors="replace")) if f.exists() else {}
        for key, label, opts, path in SETTINGS["rpcs3"]:
            out["settings"].append({"key": key, "label": label, "options": opts, "default": glob_.get(path, ""),
                                    "value": mine.get(path) if f.exists() and mine.get(path) != glob_.get(path) else None})
        ver = did.get("ver") or "01.00"
        pc = patch_config_read(conf / "patch_config.yml")
        serial = did["serial"].replace("-", "")
        for p in patch_db(conf / "patches/patch.yml").get(serial, []):
            if ver not in p["versions"] and "All" not in p["versions"]:
                continue
            v = ver if ver in p["versions"] else "All"
            on = (pc.get(p["hash"], {}).get(p["name"], {}).get(p["title"], {}).get(serial, {}).get(v, {}) or {}).get("Enabled") == "true"
            out["patches"].append({"id": f'{p["hash"]}|{p["name"]}|{p["title"]}|{v}', "name": p["name"], "notes": p["notes"][:200],
                                   "on": on})
        return out
    glob_ = ini_read(conf / ("settings.ini" if s["emu"] == "duckstation" else "inis/PCSX2.ini"))
    mine = ini_read(f)
    for key, label, opts, (sec, k) in SETTINGS[s["emu"]]:
        out["settings"].append({"key": key, "label": label, "options": opts, "default": glob_.get(sec, {}).get(k, ""),
                                "value": mine.get(sec, {}).get(k)})
    if s["emu"] == "duckstation":
        out["enabled_patches"] = mine.get("Patches", {}).get("Enable", [])
    return out


def save_game_settings(g: dict, changes: dict, patches: dict | None = None, db=None) -> dict:
    """changes: {key: value or None (None = follow the emulator's default)}; patches (RPCS3): {patch id: bool}."""
    info = game_settings(g, db)
    if not info.get("ok"):
        return info
    plat = json.loads(g.get("launch") or "{}").get("platform")
    s = setup(plat)
    conf, f = s["config"], Path(info["file"])
    f.parent.mkdir(parents=True, exist_ok=True)
    if s["emu"] == "rpcs3":
        if changes:
            text = f.read_text(errors="replace") if f.exists() else (conf / "config.yml").read_text(errors="replace")
            _backup(f)
            glob_ = yml_flat((conf / "config.yml").read_text(errors="replace"))
            set_ = {}
            for key, _l, _o, path in SETTINGS["rpcs3"]:
                if key in changes:
                    set_[path] = changes[key] if changes[key] is not None else glob_.get(path, "")
            f.write_text(yml_set(text, set_))
        if patches:
            pcf = conf / "patch_config.yml"
            pc = patch_config_read(pcf)
            _backup(pcf)
            serial = info["serial"].replace("-", "")
            for pid, on in patches.items():
                h, name, title, v = pid.split("|", 3)
                node = pc.setdefault(h, {}).setdefault(name, {}).setdefault(title, {}).setdefault(serial, {}).setdefault(v, {})
                node["Enabled"] = "true" if on else "false"
            patch_config_write(pcf, pc)
    else:
        text = f.read_text(errors="replace") if f.exists() else f"# {g.get('title', '')} - settings set from Gameshelf\n"
        _backup(f)
        set_ = {}
        for key, _l, _o, (sec, k) in SETTINGS[s["emu"]]:
            if key in changes:
                set_[(sec, k)] = changes[key]
        f.write_text(ini_set(text, set_))
    return game_settings(g, db)


# =========================================================================== #
# Emulator check
# =========================================================================== #
def _issue(level, text, fix=""):
    return {"level": level, "text": text, "fix": fix}


def _check_duckstation(conf: Path, games: list[dict], add):
    _player1_issue("DuckStation", conf / "settings.ini", add)
    st = ini_read(conf / "settings.ini")
    bios_dir = st.get("BIOS", {}).get("SearchDirectory") or str(conf / "bios")
    bd = Path(bios_dir) if os.path.isabs(bios_dir) else (conf / bios_dir)
    if not bd.is_dir() or not any(p.suffix.lower() == ".bin" and re.search(r"scph|ps1|psx", p.name, re.I) for p in bd.iterdir()):
        add(_issue("bad", f"No PS1 BIOS found in {bd}.", "Put a BIOS like scph1001.bin there."))
    asp = st.get("Display", {}).get("AspectRatio", "")
    if asp == "Stretch To Fill":
        add(_issue("bad", "The picture is set to Stretch To Fill: every game is stretched.", "Set Aspect Ratio to Auto (Game Native)."))
    for g in games:
        did = (json.loads(g.get("extra") or "{}").get("disc") or {})
        serial = did.get("serial")
        if not serial:
            continue
        gs = ini_read(conf / "gamesettings" / f"{serial}.ini")
        a = gs.get("Display", {}).get("AspectRatio", asp)
        if a != "16:9" or gs.get("GPU", {}).get("WidescreenHack", st.get("GPU", {}).get("WidescreenHack")) == "true":
            continue
        try:
            t = launch_log(g["id"]).read_text(errors="replace")
        except OSError:
            continue
        if "game patch" in t and not re.search(r"Enabled code from Patches: .*Widescreen", t, re.I):
            add(_issue("bad", f"{g['title']}: set to 16:9, but no widescreen patch loaded the last time it ran, so the picture was stretched.",
                       "Open the game's page → Emulator settings and set Picture shape to “As the game made it”."))


def _player1_issue(name: str, ini: Path, add):
    try:
        from gs_controllers import controllers  # noqa: PLC0415
        ctrls = controllers()
    except Exception:  # noqa: BLE001
        return
    visible = len([c for c in ctrls if not c["virtual"]]) or len(ctrls)
    if not visible or not ini.exists():
        return
    text = ini.read_text(errors="replace")
    m = re.search(r"^\[Pad1\]\n((?:(?!\[).*\n?)*)", text, re.M)
    idx = {int(x) for x in re.findall(r"SDL-(\d+)/", m.group(1))} if m else set()
    if idx and min(idx) >= visible:
        add(_issue("warn", f"{name}'s Player 1 is set to controller #{min(idx) + 1}, but games see {visible} controller"
                           f"{'s' if visible > 1 else ''} (Steam's copy of your controller is hidden from them).",
                   "Gameshelf moves Player 1 to your controller the next time you start a game from it."))


def _check_pcsx2(conf: Path, games: list[dict], add):
    _player1_issue("PCSX2", conf / "inis/PCSX2.ini", add)
    st = ini_read(conf / "inis/PCSX2.ini")
    gs = st.get("EmuCore/GS", {})
    if gs.get("AspectRatio") == "Stretch":
        add(_issue("bad", "The picture is set to Stretch: games without a widescreen patch are stretched.",
                   "Set Aspect Ratio to Auto 4:3/3:2 (games with widescreen patches still switch to 16:9)."))
    elif gs.get("AspectRatio") == "16:9" and st.get("EmuCore", {}).get("EnableWideScreenPatches") != "false":
        add(_issue("warn", "The picture is forced to 16:9: games that have no widescreen patch get stretched.",
                   "Set Aspect Ratio to Auto 4:3/3:2; games with a widescreen patch switch to 16:9 on their own."))
    if gs.get("FMVAspectRatioSwitch") in ("16:9",):
        add(_issue("warn", "Videos (FMVs) are forced to 16:9, so most of them are stretched.", "Set FMV Aspect Ratio to Auto 4:3/3:2."))
    if st.get("EmuCore", {}).get("EnableWideScreenPatches") == "false":
        add(_issue("warn", "Widescreen patches are off.", "Turn on Widescreen Patches in Settings → Emulation."))
    bios_dir = st.get("Folders", {}).get("Bios", "bios")
    bd = Path(bios_dir) if os.path.isabs(bios_dir) else (conf / bios_dir)
    bios = st.get("Filenames", {}).get("BIOS", "")
    if "/run/user/" in str(bd):
        add(_issue("warn", "The BIOS folder is a temporary sandbox link (/run/user/…/doc), which can stop working after a restart.",
                   "Point PCSX2's BIOS folder at the real folder."))
    if not bios:
        add(_issue("bad", "No BIOS is selected.", "Pick one in PCSX2 → Settings → BIOS."))
    else:
        m = re.match(r"ps2-\d{4}([a-z])", bios, re.I)
        region = {"a": "USA", "e": "Europe", "j": "Japan", "h": "Asia", "c": "China", "r": "Russia"}.get(m.group(1).lower(), "") if m else ""
        if region and region != "USA":
            us = sorted(p.name for p in bd.glob("ps2-*a-*.bin")) if bd.is_dir() else []
            add(_issue("warn", f"The BIOS is the one for {region} ({bios}); US games expect a USA BIOS.",
                       f"Pick {us[-1]} in PCSX2 → Settings → BIOS." if us else "Use a USA BIOS (file names like ps2-0230a-….bin)."))
        if bd.is_dir() and not (bd / bios).exists():
            add(_issue("bad", f"The selected BIOS {bios} isn't in {bd}.", "Pick a BIOS again in PCSX2 → Settings → BIOS."))


def _check_rpcs3(conf: Path, games: list[dict], add):
    if not (conf / "dev_flash/vsh/etc/version.txt").exists():
        add(_issue("bad", "The PS3 firmware isn't installed.", "In RPCS3: File → Install Firmware (PS3UPDAT.PUP from Sony)."))
    c = yml_flat((conf / "config.yml").read_text(errors="replace")) if (conf / "config.yml").exists() else {}
    if c.get("Miscellaneous/Exit RPCS3 when process finishes") == "false":
        add(_issue("warn", "RPCS3 stays open after you quit a game, so Gameshelf keeps counting play time until you close RPCS3.",
                   "Turn on Exit RPCS3 when process finishes (Configuration → Advanced)."))
    if c.get("Miscellaneous/Start games in fullscreen mode") == "false":
        add(_issue("info", "Games start in a window.", "Turn on Start games in fullscreen mode if you want fullscreen."))
    if c.get("Video/Renderer") and c.get("Video/Renderer") != "Vulkan":
        add(_issue("warn", f"The renderer is {c.get('Video/Renderer')}; Vulkan is faster and better supported.", "Set Renderer to Vulkan."))


def bios_ok(platform: str, cfg: dict | None = None) -> bool:
    """Whether the emulator Gameshelf uses has a BIOS where its own settings say to look."""
    s = setup(platform, cfg)
    conf = s.get("config")
    if not conf or not conf.exists():
        return False
    if s["emu"] == "duckstation":
        d = ini_read(conf / "settings.ini").get("BIOS", {}).get("SearchDirectory") or "bios"
        d = Path(d) if os.path.isabs(d) else conf / d
        return d.is_dir() and any(re.search(r"scph|ps1|psx|openbios", p.name, re.I) and p.suffix.lower() == ".bin" for p in d.iterdir())
    if s["emu"] == "pcsx2":
        st = ini_read(conf / "inis/PCSX2.ini")
        d = st.get("Folders", {}).get("Bios") or "bios"
        d = Path(d) if os.path.isabs(d) else conf / d
        b = st.get("Filenames", {}).get("BIOS", "")
        return bool(b) and (d / b).exists()
    return False


def settings_issues(platform: str, games: list[dict], cfg: dict | None = None, db=None) -> tuple[dict, list[dict]]:
    """For the Emulator check in Settings: (setup, problems with the emulator's own settings) for PS1/PS2/PS3."""
    s = setup(platform, cfg)
    if platform not in EMUS or not s["emu"] or not s["config"] or not s["config"].exists():
        return s, []
    if db is not None:
        fresh = []
        for g in games:
            try:
                disc_id(g, db)
            except Exception:  # noqa: BLE001 - a disc that can't be read just isn't checked
                pass
            fresh.append(db.get(g["id"]) or g)
        games = fresh
    issues: list[dict] = []
    for other in other_configs(s["emu"], s["config"]):
        issues.append(_issue("info", f"You also have {s['name']} settings in {other}, but Gameshelf's {s['name']} uses {s['config']}. "
                                     "Changes made in the other one don't apply to games started from Gameshelf."))
    {"duckstation": _check_duckstation, "pcsx2": _check_pcsx2, "rpcs3": _check_rpcs3}[s["emu"]](s["config"], games, issues.append)
    # the basic check already covers a missing BIOS / PS3 firmware
    issues = [i for i in issues if not i["text"].startswith(("No PS1 BIOS", "The PS3 firmware"))]
    return s, issues
