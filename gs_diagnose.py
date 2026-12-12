"""Why didn't that game start? Reads the end of a launch's log and explains the usual causes in plain words."""
from __future__ import annotations

import re

NOISE = re.compile(r"obs-vkcapture|^\s*$|ProtonFixes\[\d+\] INFO|^INFO: |fsync: up and running|ntsync: up and running|"
                   r"esync: up and running|^\[\s*\d+\.\d+\] [IDV]/|wine: RLIMIT_NICE|Steam ERROR|GameAction|pressure-vessel-wrap\[\d+\]: I:",
                   re.I)

# (pattern, what happened, what to do, can another Proton help)
RULES: list[tuple[re.Pattern, str, str, bool]] = [
    (re.compile(r"(bios).*(not found|missing|couldn'?t|could not|failed|no bios)|no (ps1|ps2|playstation )?bios|"
                r"Failed to (find|load) (a )?BIOS", re.I),
     "The emulator couldn't find a BIOS.", "Add one in ⚙ Settings → Emulators (the Emulator check shows where it looks).", False),
    (re.compile(r"firmware (is )?(not installed|missing)|Failed to load .*dev_flash|PS3UPDAT", re.I),
     "The PS3 firmware isn't installed in RPCS3.", "In RPCS3: File → Install Firmware.", False),
    (re.compile(r"EasyAntiCheat|EAC (launcher|error)|BattlEye|BEService|vgk\.sys|anti-?cheat", re.I),
     "The game's anti-cheat stopped it.", "Many anti-cheat games don't run on Linux at all; check areweanticheatyet.com for this game.", False),
    (re.compile(r"vkCreateInstance failed|VK_ERROR_(INCOMPATIBLE_DRIVER|INITIALIZATION_FAILED)|No Vulkan device|"
                r"Failed to create Vulkan|vulkan.*(not (supported|available)|unavailable)", re.I),
     "The graphics driver (Vulkan) didn't start.", "Restart the PC after a driver update; if it keeps happening, try OpenGL in the game/emulator settings.", False),
    (re.compile(r"(wineserver|wine client error|wine)\b.*version mismatch|Prefix (was )?created with a newer|"
                r"prefix.*(newer|downgrade)|could not load kernel32\.dll", re.I),
     "The Wine prefix was set up by a different, newer Proton.", "Give the game its own Wine setup (game page → Wine setup) or pick the newer Proton.", True),
    (re.compile(r"err:module:import_dll (Library|Loading library) (\S+)", re.I),
     "A Windows library the game needs is missing ({dll}).", "Try another Proton version, or turn on the game's known fixes (✎ Edit → Launch).", True),
    (re.compile(r"(failed to download|Could not (resolve|connect)|ConnectionError|urlopen error|Temporary failure in name resolution)", re.I),
     "umu couldn't download Proton or the Steam runtime (no internet?).", "Check the internet connection and launch again.", False),
    (re.compile(r"Permission denied", re.I),
     "Linux refused access to a file the game needs.", "Make sure the game's files are yours and executable (right-click → Properties → Permissions), or that the emulator may read that folder.", False),
    (re.compile(r"No such file or directory|cannot find the file|Can't find|does not exist", re.I),
     "A file the game needs wasn't there.", "If the game is on a second drive, check it's mounted; if you moved the game, rescan (☰ → Rescan).", False),
    (re.compile(r"Unhandled (exception|page fault)|page fault on (read|write) access|Segmentation fault|SIGSEGV|core dumped|"
                r"unhandled exception", re.I),
     "The game crashed while starting.", "Try another Proton version (game page → Proton), or check ProtonDB for this game.", True),
]


def relevant_tail(text: str, n: int = 12) -> list[str]:
    lines = [ln.rstrip() for ln in text.splitlines() if not NOISE.search(ln)]
    return [ln[-220:] for ln in lines[-n:]]


def diagnose(text: str, code: int | None, seconds: int, windows: bool = False) -> dict:
    """{'why', 'fix', 'retry_proton', 'lines'} for a launch that ended early."""
    body = "\n".join(l for l in text.splitlines()[-400:] if not l.startswith("#"))
    for rx, why, fix, retry in RULES:
        m = rx.search(body)
        if not m:
            continue
        if "{dll}" in why:
            dll = m.group(2).strip("'\"(),")
            why = why.format(dll=dll)
        line = next((l.strip()[-220:] for l in body.splitlines() if rx.search(l)), "")
        return {"why": why, "fix": fix, "retry_proton": retry and windows, "line": line, "lines": relevant_tail(body)}
    why = f"It closed after {seconds} s" + (f" with error code {code}." if code else ".")
    return {"why": why, "fix": "Try another Proton version (game page → Proton)." if windows else "Show the log to see what it printed last.",
            "retry_proton": windows, "line": "", "lines": relevant_tail(body)}
