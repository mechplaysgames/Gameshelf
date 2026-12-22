from __future__ import annotations
"""Shared test setup: a throwaway home folder with a few games of each kind.

Imported first by every test module, before any gs_* module, because the app reads HOME at import time.
Nothing here touches your real home folder, Steam or game library.
"""
import os
import socket
import sys
import tempfile
import warnings
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="gameshelf-test-home-"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write(p: Path, data: str | bytes = "x", mode: int | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    (p.write_bytes if isinstance(data, bytes) else p.write_text)(data)
    if mode:
        p.chmod(mode)
    return p


def build_home(h: Path = HOME) -> Path:
    """Steam (a game + a redistributable), two folder games, EmuDeck ROMs (+ a BIOS) and a PCSX2 AppImage."""
    steam = h / ".local/share/Steam"
    write(steam / "steamapps/appmanifest_504230.acf",
          '"AppState"\n{\n\t"appid"\t\t"504230"\n\t"name"\t\t"Celeste"\n\t"installdir"\t\t"Celeste"\n'
          '\t"SizeOnDisk"\t\t"1200000"\n\t"LastPlayed"\t\t"1700000000"\n}\n')
    write(steam / "steamapps/appmanifest_228980.acf",
          '"AppState"\n{\n\t"appid"\t\t"228980"\n\t"name"\t\t"Steamworks Common Redistributables"\n'
          '\t"installdir"\t\t"Steamworks Shared"\n}\n')
    (steam / "steamapps/common/Celeste").mkdir(parents=True, exist_ok=True)
    (steam / "userdata/123/config").mkdir(parents=True, exist_ok=True)
    write(h / "Games/Hollow Knight/hollow_knight.x86_64", b"\x7fELF", 0o755)
    write(h / "Games/Sonic Unleashed Recomp/UnleashedRecomp", b"\x7fELF", 0o755)
    write(h / "Games/Sonic Unleashed Recomp/unins000.exe", b"MZ")
    write(h / "Emulation/roms/ps2/Jak and Daxter - The Precursor Legacy (USA).iso")
    write(h / "Emulation/roms/snes/Super Metroid (Japan, USA) (En,Ja).sfc")
    write(h / "Emulation/roms/snes/scph1001.bin")
    write(h / "Applications/pcsx2-Qt.AppImage", b"", 0o755)
    return h


def env_for(h: Path = HOME, **extra) -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "STEAM", "GAMESCOPE", "SteamDeck", "SteamGamepadUI"))}
    e.update(HOME=str(h), XDG_CONFIG_HOME=str(h / ".config"), XDG_DATA_HOME=str(h / ".local/share"),
             XDG_CACHE_HOME=str(h / ".cache"), GAMESHELF_PORT=str(free_port()), PYTHONDONTWRITEBYTECODE="1", **extra)
    return e


warnings.simplefilter("ignore", ResourceWarning)   # test databases/log files are closed when the run ends
build_home()
REAL_ENV = dict(os.environ)        # what the tests were started with (the browser checks need it to find their browser)
os.environ.clear()
os.environ.update(env_for())
sys.path.insert(0, str(REPO))
