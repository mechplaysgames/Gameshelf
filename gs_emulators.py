"""Gameshelf: Emulators: health check and fixes, widescreen/HD settings."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import threading
from pathlib import Path

from gs_emu import EMUS, bios_ok, settings_issues
from typing import TYPE_CHECKING

from gs_util import (
    DATA_DIR,
    default_emulators,
    flatpaks,
    HOME,
    http_get,
    load_config,
    log,
    notify,
    PLATFORMS,
    reset_flatpaks,
    retroarch_core,
    update_config,
    warn,
)
from gs_db import (set_extra)
from gs_identify import (iso_read_file)
from gs_steam import (running_cmdlines)
from gs_online import (DB_REF)

if TYPE_CHECKING:
    from gs_db import DB


# =========================================================================== #
# Emulator health check
# =========================================================================== #
EMU_FLATPAK = {"ps1": "org.duckstation.DuckStation", "ps2": "net.pcsx2.PCSX2", "gc": "org.DolphinEmu.dolphin-emu",
               "wii": "org.DolphinEmu.dolphin-emu", "gba": "io.mgba.mGBA", "gb": "io.mgba.mGBA", "gbc": "io.mgba.mGBA",
               "psp": "org.ppsspp.PPSSPP", "xbox": "app.xemu.xemu", "nds": "net.kuribo64.melonDS",
               "dreamcast": "org.flycast.Flycast", "ps3": "net.rpcs3.RPCS3", "switch": "io.github.ryubing.Ryujinx",
               "snes": "org.libretro.RetroArch", "n64": "org.libretro.RetroArch", "nes": "org.libretro.RetroArch",
               "genesis": "org.libretro.RetroArch"}
BIOS_NEEDED = {
    "ps1": ([HOME / ".var/app/org.duckstation.DuckStation/config/duckstation/bios", HOME / ".local/share/duckstation/bios"],
            "a PlayStation BIOS (e.g. scph5501.bin)"),
    "ps2": ([HOME / ".var/app/net.pcsx2.PCSX2/config/PCSX2/bios", HOME / ".config/PCSX2/bios"], "a PS2 BIOS"),
    "xbox": ([HOME / ".var/app/app.xemu.xemu/data/xemu/xemu"], "the Xbox BIOS, MCPX boot ROM and HDD image"),
    "switch": ([HOME / ".config/Ryujinx/system", HOME / ".var/app/io.github.ryubing.Ryujinx/config/Ryujinx/system"], "prod.keys"),
}
CORE_URL = "https://buildbot.libretro.com/nightly/linux/x86_64/latest/{core}_libretro.so.zip"


def emulator_health(db: "DB") -> list[dict]:
    cfg = load_config()
    used = {}
    for g in db.all("source='rom' AND installed=1 AND hidden=0"):
        pid = json.loads(g.get("extra") or "{}").get("pid")
        if pid:
            used[pid] = used.get(pid, 0) + 1
    fp = flatpaks()
    out = []
    for pid, n in sorted(used.items(), key=lambda x: -x[1]):
        name = PLATFORMS[pid][0]
        tmpl = cfg["emulators"].get(pid, "")
        item = {"platform": pid, "name": name, "games": n, "problems": [], "fixes": []}
        if not tmpl and pid in NO_LINUX_EMULATOR:
            item["problems"].append(NO_LINUX_EMULATOR[pid])
            item["info_only"] = True
        elif not tmpl:
            item["problems"].append("No emulator set")
            if EMU_FLATPAK.get(pid) and EMU_FLATPAK[pid] not in fp:
                item["fixes"].append({"kind": "flatpak", "id": EMU_FLATPAK[pid], "label": f"Install {EMU_FLATPAK[pid].split('.')[-1]}"})
        else:
            try:
                parts = shlex.split(tmpl)
            except ValueError:
                parts = []
                item["problems"].append("The emulator command has a quote (\" or ') that isn't closed")
            app = next((x for x in parts[2:] if not x.startswith("-")), None) if parts[:2] == ["flatpak", "run"] else None
            if app:
                if app not in fp:
                    item["problems"].append(f"{app} isn't installed")
                    item["fixes"].append({"kind": "flatpak", "id": app, "label": f"Install {app.split('.')[-1]}"})
            elif parts and not shutil.which(parts[0]):
                item["problems"].append(f"'{parts[0]}' wasn't found")
            for core in re.findall(r"\{core:([^}]+)\}", tmpl):
                if not Path(retroarch_core(core)).is_absolute():
                    item["problems"].append(f"RetroArch core '{core}' is missing")
                    item["fixes"].append({"kind": "core", "id": core, "label": f"Download {core} core"})
        if pid in BIOS_NEEDED:
            dirs, what = BIOS_NEEDED[pid]
            have = any(d.is_dir() and any(f.is_file() and f.stat().st_size > 1000 for f in d.rglob("*")) for d in dirs)
            # EmuDeck / RetroDECK / ES-DE keep BIOS files in one shared folder
            shared = [HOME / "Emulation/bios", HOME / "retrodeck/bios", HOME / ".var/app/net.retrodeck.retrodeck/data/bios"]
            pat = {"ps1": r"^(scph|psxonpsp|ps1_rom|openbios)", "ps2": r"(scph|ps2|bios).*\.(bin|rom0)$|^ps2",
                   "xbox": r"^(mcpx|complex|cromwell|xbox)", "switch": r"^prod\.keys$"}[pid]
            have = have or any(d.is_dir() and any(re.search(pat, f.name, re.I) for f in d.rglob("*") if f.is_file()) for d in shared)
            if pid == "switch":
                have = any((d / "prod.keys").exists() for d in dirs) or have
            if not have and pid in ("ps1", "ps2"):
                try:
                    have = bios_ok(pid, cfg)       # where the emulator's own settings point
                except Exception:  # noqa: BLE001
                    pass
            if not have and (tmpl or pid in ("ps1", "ps2")):
                existing = next((d for d in dirs if d.parent.is_dir()), dirs[0])
                item["problems"].append(f"Couldn't find {what}. If its games already run, you can ignore this.")
                item["fixes"].append({"kind": "bios_scan", "id": pid, "label": "Find it on this PC"})
                item["fixes"].append({"kind": "bios_add", "id": pid, "label": "Add BIOS file…"})
                item["fixes"].append({"kind": "folder", "id": str(existing), "label": "Open BIOS folder"})
        if pid == "ps3" and tmpl and not ps3_firmware_installed():
            item["problems"].append("RPCS3 needs the PS3 system software (PS3UPDAT.PUP, free from PlayStation's website).")
            item["fixes"].append({"kind": "link", "id": PS3_FIRMWARE_PAGE, "label": "Get it from PlayStation"})
            item["fixes"].append({"kind": "bios_add", "id": "ps3", "label": "Add PS3UPDAT.PUP…"})
        if pid in EMUS:          # the emulator's own settings: stretched picture, wrong BIOS region, a second install…
            games = [g for g in db.all("source='rom' AND installed=1 AND hidden=0") if json.loads(g.get("extra") or "{}").get("pid") == pid]
            try:
                s, issues = settings_issues(pid, games, cfg, db)
            except Exception as e:  # noqa: BLE001
                s, issues = {}, []
                warn("emu-check", f"couldn't check {pid} settings:", repr(e))
            if s.get("emu"):
                item["details"] = f"{s['name']} ({'Flatpak' if s['kind'] == 'flatpak' else 'AppImage' if s['kind'] == 'appimage' else 'installed'})" \
                                  f" · settings in {s['config']}"
            for i in issues:
                if i["level"] in ("bad", "warn"):
                    item["problems"].append(i["text"] + (f" Fix: {i['fix']}" if i.get("fix") else ""))
                else:
                    item.setdefault("notes", []).append(i["text"] + (f" {i['fix']}" if i.get("fix") else ""))
        item["ok"] = not item["problems"]
        out.append(item)
    return out


def fix_emulator(kind: str, ident: str) -> str:
    if kind == "flatpak":
        configured = set(re.findall(r"flatpak run (?:--\S+ )*([A-Za-z0-9._-]+)", " ".join(load_config()["emulators"].values())))
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+", ident) or ident not in set(EMU_FLATPAK.values()) | configured:
            raise RuntimeError("Unknown emulator")
        install_flatpaks([ident])
        return f"Installing {ident.split('.')[-1]} - this takes a minute or two; it's set up for you when it's done"
    if kind == "bios_scan":
        found = find_bios()
        ok = [f for f in found if f.get("message")]
        if not ok:
            raise RuntimeError("No BIOS files found in Downloads, Desktop, Documents, Games or EmuDeck/RetroDECK folders")
        return "Found and added: " + "; ".join(f"{Path(f['file']).name} ({f['message']})" for f in ok)
    if kind == "core":
        import io
        import zipfile
        if not re.fullmatch(r"[a-z0-9_]+", ident):
            raise RuntimeError("Bad core name")
        dest = (HOME / ".var/app/org.libretro.RetroArch/config/retroarch/cores") if "org.libretro.RetroArch" in flatpaks() \
            else (HOME / ".config/retroarch/cores")
        dest.mkdir(parents=True, exist_ok=True)
        data = http_get(CORE_URL.format(core=ident), timeout=120, raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            name = f"{ident}_libretro.so"
            if name not in z.namelist():
                raise RuntimeError("Core download looked wrong")
            (dest / name).write_bytes(z.read(name))
        return f"Installed the {ident} core"
    if kind == "folder":
        p = Path(ident)
        if not str(p.resolve()).startswith(str(HOME)):
            raise RuntimeError("Bad folder")
        p.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(p)])
        return "Opened the folder - put your BIOS files there"
    raise RuntimeError("Unknown fix")


# ---------- one-click setup ----------
NO_LINUX_EMULATOR = {
    "switch2": "There's no Switch 2 emulator yet.",
    "x360": "Xbox 360 games need Xenia Canary, which only has a Windows version: add it as a Windows app in Gameshelf "
            "and it runs through Proton (xenia-canary on GitHub).",
}
PS3_FIRMWARE_PAGE = "https://www.playstation.com/en-us/support/hardware/ps3/system-software/"


def fill_missing_emulators() -> list[str]:
    """Set an emulator for every console that has none, from what's installed now. Returns the consoles set."""
    reset_flatpaks()
    cur = dict(load_config()["emulators"])
    done = []
    for pid, cmd in default_emulators().items():
        if cmd and not cur.get(pid):
            cur[pid] = cmd
            done.append(pid)
    if done:
        update_config(emulators=cur)
        log("emulators set up for:", ", ".join(PLATFORMS[p][0] for p in done))
    return done


def install_flatpaks(ids: list[str]) -> subprocess.Popen:
    """Install emulators from Flathub in the background; when that's done, set them up for their consoles."""
    p = subprocess.Popen(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", *ids],
                         stdout=open(DATA_DIR / "emulator-install.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)

    def finish():
        rc = p.wait()
        if rc == 0:
            done = fill_missing_emulators()
            notify("Emulators installed", ", ".join(PLATFORMS[x][0] for x in done) if done else ", ".join(ids))
        else:
            warn(f"flatpak-install-{rc}", "emulator install failed (see emulator-install.log)", every=60)
            notify("Emulator install failed", "See Settings → Updates → Copy debug info")
    threading.Thread(target=finish, daemon=True).start()
    return p


def setup_all_emulators(db: "DB") -> str:
    """Install every missing emulator for the consoles you have games for."""
    fp = flatpaks()
    want = sorted({EMU_FLATPAK[x["platform"]] for x in emulator_health(db)
                   if x["platform"] in EMU_FLATPAK and EMU_FLATPAK[x["platform"]] not in fp
                   and (not load_config()["emulators"].get(x["platform"]) or any("isn't installed" in pr for pr in x["problems"]))})
    if not want:
        set_now = fill_missing_emulators()
        return "Everything's installed" + (f" - set up {len(set_now)} console(s)" if set_now else "")
    install_flatpaks(want)
    return f"Installing {', '.join(w.split('.')[-1] for w in want)} - this takes a few minutes"


# ---------- BIOS files ----------
BIOS_SEARCH = ["Downloads", "Desktop", "Documents", "Games", "BIOS", "bios", "Emulation/bios", "retrodeck/bios",
               ".var/app/net.retrodeck.retrodeck/data/bios", "ROMs", "roms"]
BIOS_SIZES = {"ps1": {524288}, "ps2": {4194304}, "xbox_boot": {512}, "xbox_flash": {262144, 1048576}}


def identify_bios(p: Path) -> str | None:
    """Which console's BIOS/keys/firmware this file is, from its name and size: ps1, ps2, xbox_boot, xbox_flash,
    xbox_hdd, switch_keys, ps3_fw - or None."""
    n = p.name.lower()
    try:
        size = p.stat().st_size
    except OSError:
        return None
    if n in ("prod.keys", "title.keys"):
        return "switch_keys"
    if n == "ps3updat.pup" and size > 50_000_000:
        return "ps3_fw"
    if n.startswith("mcpx") and size in BIOS_SIZES["xbox_boot"]:
        return "xbox_boot"
    if re.search(r"complex|cromwell|evox|xbox.*bios|bios.*xbox", n) and size in BIOS_SIZES["xbox_flash"]:
        return "xbox_flash"
    if n.endswith(".qcow2") and "xbox" in n:
        return "xbox_hdd"
    if p.suffix.lower() in (".bin", ".rom0", ".bios"):
        if size in BIOS_SIZES["ps1"] and re.search(r"scph|psx|ps1|ps-?one|openbios", n):
            return "ps1"
        if size in BIOS_SIZES["ps2"] and re.search(r"scph|ps2|bios|\d{5}", n):
            return "ps2"
    return None


def bios_target(kind: str) -> Path | None:
    """Where a BIOS file goes: the folder of the installed emulator (flatpak or not)."""
    pid = {"ps1": "ps1", "ps2": "ps2", "switch_keys": "switch"}.get(kind) or ("xbox" if kind.startswith("xbox") else None)
    if not pid or pid not in BIOS_NEEDED:
        return None
    dirs = BIOS_NEEDED[pid][0]
    fp = flatpaks()
    flat = [d for d in dirs if ".var/app/" in str(d) and str(d).split(".var/app/")[1].split("/")[0] in fp]
    return (flat or [d for d in dirs if d.parent.exists()] or dirs[:1])[0]


def xemu_config(files: dict[str, Path]):
    """Point xemu at its boot ROM / BIOS / hard disk (it won't look for them by itself)."""
    toml = HOME / ".var/app/app.xemu.xemu/data/xemu/xemu/xemu.toml"
    keys = {"xbox_boot": "bootrom_path", "xbox_flash": "flashrom_path", "xbox_hdd": "hdd_path"}
    text = toml.read_text() if toml.exists() else ""
    if "[sys.files]" not in text:
        text = text.rstrip() + ("\n\n" if text.strip() else "") + "[sys.files]\n"
    lines = text.splitlines()
    start = lines.index("[sys.files]")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    for kind, path in files.items():
        key = keys[kind]
        new = f"{key} = '{path}'"
        hit = next((i for i in range(start + 1, end) if re.match(rf"\s*{key}\s*=", lines[i])), None)
        if hit is None:
            lines.insert(end, new)
            end += 1
        else:
            lines[hit] = new
    toml.parent.mkdir(parents=True, exist_ok=True)
    toml.write_text("\n".join(lines) + "\n")


def install_ps3_firmware(pup: Path) -> str:
    fp = flatpaks()
    cmd = ["flatpak", "run", "net.rpcs3.RPCS3"] if "net.rpcs3.RPCS3" in fp else (["rpcs3"] if shutil.which("rpcs3") else None)
    if not cmd:
        raise RuntimeError("Install RPCS3 first, then add the firmware")
    # copy it somewhere the RPCS3 flatpak can always read
    dest = HOME / ".var/app/net.rpcs3.RPCS3/data/PS3UPDAT.PUP" if cmd[0] == "flatpak" else DATA_DIR / "PS3UPDAT.PUP"
    if pup.resolve() != dest.resolve():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pup, dest)
    subprocess.Popen([*cmd, "--installfw", str(dest)], stdout=open(DATA_DIR / "emulator-install.log", "w"),
                     stderr=subprocess.STDOUT, start_new_session=True)
    return "Installing the PS3 firmware in RPCS3 (a window may open; it takes a minute)"


def place_bios(src: Path, kind: str) -> str:
    """Copy one identified BIOS file to where its emulator looks. Returns a message."""
    if kind == "ps3_fw":
        return install_ps3_firmware(src)
    dest_dir = bios_target(kind)
    if not dest_dir:
        raise RuntimeError("Don't know where that goes")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if not (dest.exists() and dest.stat().st_size == src.stat().st_size):
        shutil.copy2(src, dest)
    if kind.startswith("xbox"):
        xemu_config({kind: dest})
    label = {"ps1": "PlayStation BIOS", "ps2": "PS2 BIOS", "switch_keys": "Switch keys", "xbox_boot": "Xbox boot ROM",
             "xbox_flash": "Xbox BIOS", "xbox_hdd": "Xbox hard disk image"}[kind]
    return f"{label} → {dest_dir}"


def find_bios(limit_files: int = 50_000) -> list[dict]:
    """Look for BIOS files, keys and firmware already on this PC and put each where its emulator looks."""
    out, seen, count = [], set(), 0
    for rel in BIOS_SEARCH:
        root = HOME / rel
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            depth = len(Path(dirpath).relative_to(root).parts)
            dirnames[:] = [] if depth >= 3 else [d for d in dirnames if not d.startswith(".")]
            for f in filenames:
                count += 1
                if count > limit_files:
                    return out
                p = Path(dirpath) / f
                kind = identify_bios(p)
                if not kind or (kind, f.lower()) in seen:
                    continue
                seen.add((kind, f.lower()))
                try:
                    out.append({"file": str(p), "kind": kind, "message": place_bios(p, kind)})
                except (OSError, RuntimeError) as e:
                    out.append({"file": str(p), "kind": kind, "error": str(e)})
    return out


def add_bios_file(name: str, data: bytes) -> dict:
    """A file you dropped on the page: work out what it is and put it in place."""
    name = Path(name).name
    if not name or name.startswith("."):
        raise ValueError("Bad file name")
    tmp = DATA_DIR / "incoming" / name
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    try:
        kind = identify_bios(tmp)
        if not kind:
            raise ValueError(f"{name} doesn't look like a BIOS, keys or PS3 firmware file Gameshelf knows")
        return {"kind": kind, "message": place_bios(tmp, kind)}
    finally:
        tmp.unlink(missing_ok=True)


def ps3_firmware_installed() -> bool:
    return any((d / "dev_flash/vsh/module/vsh.self").exists()
               for d in (HOME / ".var/app/net.rpcs3.RPCS3/config/rpcs3", HOME / ".config/rpcs3"))


# ---------- widescreen & HD in emulators ----------
EMU_DISPLAY = {   # emulator: (name, config files to try, flatpak id, consoles)
    "pcsx2": ("PCSX2", [".var/app/net.pcsx2.PCSX2/config/PCSX2/inis/PCSX2.ini", ".config/PCSX2/inis/PCSX2.ini"], "net.pcsx2.PCSX2", ["ps2"]),
    "duckstation": ("DuckStation", [".var/app/org.duckstation.DuckStation/config/duckstation/settings.ini",
                                    ".local/share/duckstation/settings.ini"], "org.duckstation.DuckStation", ["ps1"]),
    "dolphin": ("Dolphin", [".var/app/org.DolphinEmu.dolphin-emu/config/dolphin-emu/GFX.ini", ".config/dolphin-emu/GFX.ini"],
                "org.DolphinEmu.dolphin-emu", ["gc", "wii"]),
}


def ini_get(text: str, section: str, key: str) -> str | None:
    sec = None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
        elif sec == section and "=" in s and s.split("=", 1)[0].strip().lower() == key.lower():
            return s.split("=", 1)[1].strip()
    return None


def ini_set(text: str, section: str, key: str, value: str) -> str:
    lines, sec, done, last_in_sec = text.splitlines(), None, False, None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1]
            if sec == section:
                last_in_sec = i
        elif sec == section:
            if s:
                last_in_sec = i
            if "=" in s and s.split("=", 1)[0].strip().lower() == key.lower():
                lines[i] = f"{key} = {value}"
                done = True
                break
    if not done:
        if last_in_sec is None:
            lines += ["", f"[{section}]", f"{key} = {value}"]
        else:
            lines.insert(last_in_sec + 1, f"{key} = {value}")
    return "\n".join(lines) + "\n"


def emu_display_state() -> list[dict]:
    out = []
    emus = " ".join(load_config().get("emulators", {}).values()).lower()
    for k, (name, files, fpid, consoles) in EMU_DISPLAY.items():
        f = next((HOME / x for x in files if (HOME / x).exists()), None)
        used = fpid.lower() in emus or k in emus
        if not f and not used:
            continue
        t = f.read_text(errors="ignore") if f else ""
        if k == "pcsx2":
            ws, sc = ini_get(t, "EmuCore", "EnableWideScreenPatches"), ini_get(t, "EmuCore/GS", "upscale_multiplier")
        elif k == "duckstation":
            ws, sc = ini_get(t, "GPU", "WidescreenHack"), ini_get(t, "GPU", "ResolutionScale")
        else:
            ws, sc = ini_get(t, "Settings", "wideScreenHack"), ini_get(t, "Settings", "InternalResolution")
        try:
            scale = int(float(sc)) if sc else 1
        except ValueError:
            scale = 1
        out.append({"emu": k, "name": name, "consoles": [PLATFORMS[c][0] for c in consoles], "found": bool(f),
                    "widescreen": (ws or "").lower() == "true", "scale": scale})
    return out


def set_emu_display(emu: str, widescreen: bool, scale: int):
    if emu not in EMU_DISPLAY:
        raise RuntimeError("Unknown emulator")
    name, files, fpid, _ = EMU_DISPLAY[emu]
    if any(fpid.lower() in c.lower() or f"/{emu}" in c.lower() for c in running_cmdlines()):
        raise RuntimeError(f"Close {name} first, then try again.")
    f = next((HOME / x for x in files if (HOME / x).exists()), None)
    if not f:
        raise RuntimeError(f"Start {name} once so it creates its settings, then try again.")
    scale = max(1, min(8, int(scale)))
    t = f.read_text(errors="ignore")
    bak = f.with_name(f.name + ".gameshelf-bak")
    if not bak.exists():
        bak.write_text(t)
    if emu == "pcsx2":
        t = ini_set(t, "EmuCore", "EnableWideScreenPatches", "true" if widescreen else "false")
        t = ini_set(t, "EmuCore", "EnableNoInterlacingPatches", "true" if widescreen else "false")
        t = ini_set(t, "EmuCore/GS", "upscale_multiplier", str(scale))
    elif emu == "duckstation":
        t = ini_set(t, "GPU", "WidescreenHack", "true" if widescreen else "false")
        t = ini_set(t, "Display", "AspectRatio", "16:9" if widescreen else "Auto (Game Native)")
        t = ini_set(t, "GPU", "ResolutionScale", str(scale))
        t = ini_set(t, "GPU", "PGXPEnable", "true" if scale > 1 else ini_get(t, "GPU", "PGXPEnable") or "false")
    else:
        t = ini_set(t, "Settings", "wideScreenHack", "True" if widescreen else "False")
        t = ini_set(t, "Settings", "AspectRatio", "1" if widescreen else "0")
        t = ini_set(t, "Settings", "InternalResolution", str(scale))
    f.write_text(t)
    return emu_display_state()


def ps2_game_settings_file(g: dict) -> Path | None:
    """PCSX2 per-game settings file: gamesettings/<SERIAL>_<CRC>.ini (CRC = XOR of the boot ELF's 32-bit words)."""
    L = json.loads(g.get("launch") or "{}")
    rom = Path(L.get("file") or "")
    if rom.suffix.lower() not in (".iso", ".bin", ".img") or not rom.exists():
        return None
    cnf = iso_read_file(rom, "SYSTEM.CNF", 4096) or b""
    m = re.search(rb"BOOT2\s*=\s*cdrom0?:\\?\\?([A-Z0-9_.]+)", cnf, re.I)
    if not m:
        return None
    elf_name = m.group(1).decode()
    elf = iso_read_file(rom, elf_name, 64 * 1024 * 1024)
    if not elf:
        return None
    n = len(elf) // 4
    crc = 0
    for w in struct.unpack_from(f"<{n}I", elf):
        crc ^= w
    serial = re.sub(r"^([A-Z]{4})_(\d{3})\.(\d{2}).*", r"\1-\2\3", elf_name.upper())
    for base in (".var/app/net.pcsx2.PCSX2/config/PCSX2", ".config/PCSX2"):
        if (HOME / base).is_dir():
            return HOME / base / "gamesettings" / f"{serial}_{crc:08X}.ini"
    return None


def set_ps2_game_widescreen(g: dict, mode: str) -> str:
    f = ps2_game_settings_file(g)
    if not f:
        raise RuntimeError("This works for PS2 games stored as .iso files, with PCSX2 set up.")
    t = f.read_text(errors="ignore") if f.exists() else ""
    if mode == "default":
        lines = [ln for ln in t.splitlines() if not re.match(r"\s*(EnableWideScreenPatches|EnableNoInterlacingPatches)\s*=", ln)]
        t = "\n".join(lines) + "\n"
    else:
        on = "true" if mode == "on" else "false"
        t = ini_set(t, "EmuCore", "EnableWideScreenPatches", on)
        t = ini_set(t, "EmuCore", "EnableNoInterlacingPatches", on)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(t)
    set_extra(DB_REF[0], g["id"], ps2_widescreen=mode)
    return mode
