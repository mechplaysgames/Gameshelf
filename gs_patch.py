"""Gameshelf: ROM patcher: applies IPS, BPS, UPS, PPF and xdelta patches (translations, fixes) to a copy of a game."""

from __future__ import annotations

import mmap
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

KINDS = {".ips", ".bps", ".ups", ".ppf", ".xdelta", ".xdelta3", ".vcdiff"}
PACKED = {".chd", ".rvz", ".cso", ".ciso", ".zip", ".7z", ".gcz", ".wbfs", ".pbp", ".nsz", ".xcz", ".zso"}


class PatchError(RuntimeError):
    pass


def crc32(f) -> int:
    f.seek(0)
    c = 0
    while b := f.read(4 << 20):
        c = zlib.crc32(b, c)
    return c


def kind_of(data: bytes) -> str | None:
    """The patch's kind, from its first bytes (names lie)."""
    for magic, k in ((b"PATCH", "ips"), (b"BPS1", "bps"), (b"UPS1", "ups"), (b"PPF10", "ppf"), (b"PPF20", "ppf"), (b"PPF30", "ppf"), (b"\xd6\xc3\xc4", "xdelta")):
        if data.startswith(magic):
            return k
    return None


def copy(src: Path, dst: Path):
    if subprocess.run(["cp", "--reflink=auto", str(src), str(dst)], capture_output=True).returncode != 0:
        shutil.copyfile(src, dst)
    os.chmod(dst, 0o644)


def apply_ips(p: bytes, src: Path, dst: Path):
    copy(src, dst)
    with open(dst, "r+b") as f:
        i = 5
        while True:
            if p[i:i + 3] == b"EOF":
                if len(p) - i - 3 == 3:
                    f.truncate(int.from_bytes(p[i + 3:i + 6], "big"))
                return
            if i + 5 > len(p):
                raise PatchError("The patch file is cut short.")
            off, n = int.from_bytes(p[i:i + 3], "big"), int.from_bytes(p[i + 3:i + 5], "big")
            i += 5
            if n:
                data, i = p[i:i + n], i + n
            else:
                data, i = p[i + 2:i + 3] * int.from_bytes(p[i:i + 2], "big"), i + 3
            f.seek(off)
            f.write(data)


def _num(p, i: int) -> tuple[int, int]:
    out, shift = 0, 1
    while True:
        b = p[i]
        i += 1
        out += (b & 0x7F) * shift
        if b & 0x80:
            return out, i
        shift <<= 7
        out += shift


WRONG = "This patch is for a different version of the game (another region or revision, or a copy that's already been patched)."


def _check(p: bytes, src: Path, size: int, at: int):
    if zlib.crc32(p[:-4]) != struct.unpack("<I", p[-4:])[0]:
        raise PatchError("The patch file is damaged. Download it again.")
    with open(src, "rb") as f:
        if src.stat().st_size != size or crc32(f) != struct.unpack("<I", p[at:at + 4])[0]:
            raise PatchError(WRONG)


def apply_bps(p: bytes, src: Path, dst: Path):
    size, i = _num(p, 4)
    out_size, i = _num(p, i)
    meta, i = _num(p, i)
    i += meta
    _check(p, src, size, len(p) - 12)
    with open(src, "rb") as sf, open(dst, "w+b") as df:
        df.truncate(out_size)
        if not out_size:
            return
        s = mmap.mmap(sf.fileno(), 0, access=mmap.ACCESS_READ) if size else b""
        d = mmap.mmap(df.fileno(), 0)
        o = sr = tr = 0
        end = len(p) - 12
        while i < end:
            v, i = _num(p, i)
            what, n = v & 3, (v >> 2) + 1
            if o + n > out_size:
                raise PatchError("The patch file is damaged. Download it again.")
            if what == 0:
                d[o:o + n] = s[o:o + n]
            elif what == 1:
                d[o:o + n] = p[i:i + n]
                i += n
            else:
                x, i = _num(p, i)
                x = -(x >> 1) if x & 1 else x >> 1
                if what == 2:
                    sr += x
                    d[o:o + n] = s[sr:sr + n]
                    sr += n
                else:                         # from what's already written; it can overlap itself (a repeating pattern)
                    tr += x
                    gap = o - tr
                    if gap <= 0 or tr < 0:
                        raise PatchError("The patch file is damaged. Download it again.")
                    if gap >= n:
                        d[o:o + n] = d[tr:tr + n]
                    else:
                        d[o:o + n] = (d[tr:o] * (n // gap + 1))[:n]
                    tr += n
            o += n
        d.flush()
        d.close()
        if crc32(df) != struct.unpack("<I", p[-8:-4])[0]:
            raise PatchError("The patched copy didn't come out right, so it was thrown away.")


def apply_ups(p: bytes, src: Path, dst: Path):
    size, i = _num(p, 4)
    out_size, i = _num(p, i)
    _check(p, src, size, len(p) - 12)
    copy(src, dst)
    with open(dst, "r+b") as f:
        f.truncate(out_size)
        at, end = 0, len(p) - 12
        while i < end:
            skip, i = _num(p, i)
            at += skip
            z = p.index(b"\0", i)
            x = p[i:z]
            f.seek(at)
            old = f.read(len(x)).ljust(len(x), b"\0")
            f.seek(at)
            f.write(bytes(a ^ b for a, b in zip(old, x)))
            at += len(x) + 1
            i = z + 1
        f.truncate(out_size)
        if crc32(f) != struct.unpack("<I", p[-8:-4])[0]:
            raise PatchError("The patched copy didn't come out right, so it was thrown away.")


def apply_ppf(p: bytes, src: Path, dst: Path):
    v = p[5] + 1                  # 0, 1, 2 = PPF 1, 2, 3
    i, undo, big, check = 56, False, False, None
    if v == 2:
        want, check, i = struct.unpack("<I", p[56:60])[0], (0x9320, p[60:1084]), 1084
        if src.stat().st_size != want:
            raise PatchError(WRONG)
    elif v == 3:
        big, undo, i = True, bool(p[58]), 60
        if p[57]:
            check, i = (0x80A0 if p[56] else 0x9320, p[60:1084]), 1084
    if check:
        with open(src, "rb") as f:
            f.seek(check[0])
            if f.read(1024) != check[1]:
                raise PatchError(WRONG)
    end = len(p)
    tail = p.rfind(b"@BEGIN_FILE_ID.DIZ")
    if tail > 0:
        end = tail
    copy(src, dst)
    total = src.stat().st_size
    with open(dst, "r+b") as f:
        while i < end:
            off = int.from_bytes(p[i:i + (8 if big else 4)], "little")
            i += 8 if big else 4
            n = p[i]
            data = p[i + 1:i + 1 + n]
            i += 1 + n * (2 if undo else 1)
            if len(data) != n or off + n > total:
                raise PatchError("The patch file is damaged, or it's for a different version of the game.")
            f.seek(off)
            f.write(data)


def apply_xdelta(patch: Path, src: Path, dst: Path):
    tool = shutil.which("xdelta3")
    if not tool:
        raise PatchError("xdelta patches need the program xdelta3, which isn't installed. (On Bazzite: brew install xdelta)")
    r = subprocess.run([tool, "-d", "-f", "-s", str(src), str(patch), str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        if re.search(r"checksum mismatch|source file|XD3_INVALID_INPUT", r.stderr):
            raise PatchError(WRONG)
        raise PatchError("xdelta3 couldn't apply it: " + (r.stderr.strip()[-200:] or "unknown error"))


def target_name(rom: Path, patch_name: str) -> Path:
    """'Game (Japan).iso' + 'English v1.1.ppf' -> 'Game (Japan) [English v1.1].iso', next to the original."""
    label = re.sub(r"[^\w .,'+()-]+", " ", Path(patch_name).stem).strip()[:60] or "patched"
    out, n = rom.with_name(f"{rom.stem} [{label}]{rom.suffix}"), 2
    while out.exists():
        out, n = rom.with_name(f"{rom.stem} [{label} {n}]{rom.suffix}"), n + 1
    return out


def patch_rom(rom: str, patch_name: str, data: bytes) -> Path:
    """Make a patched copy next to the game; the original is never changed. Returns the new game file."""
    p = Path(rom)
    if p.suffix.lower() in PACKED:
        raise PatchError(f"{p.suffix.upper()[1:]} files are compressed, so they can't be patched. Turn the game back into its original "
                         "format (like .iso or .bin) first.")
    if p.suffix.lower() == ".m3u" or p.is_dir():
        raise PatchError("Patch one disc image at a time: this game is a folder or a list of discs.")
    kind = kind_of(data)
    if not kind:
        raise PatchError("That isn't a patch Gameshelf knows. It can use IPS, BPS, UPS, PPF and xdelta files (unzip a .zip first).")
    cue = None
    if p.suffix.lower() == ".cue":
        cue, text = p, p.read_text(errors="replace")
        m = re.search(r'FILE\s+"([^"]+)"', text, re.I) or re.search(r"FILE\s+(\S+)", text, re.I)
        if not m or not (p.parent / m.group(1)).is_file():
            raise PatchError("The disc's .bin file is missing.")
        p = p.parent / m.group(1)
    need = p.stat().st_size + 50_000_000
    if shutil.disk_usage(p.parent).free < need:
        raise PatchError(f"There isn't enough room for a copy: it needs {need / 1e9:.1f} GB on that drive.")
    out = target_name(p, patch_name)
    fd, tmp = tempfile.mkstemp(prefix=".patching-", dir=p.parent)
    os.close(fd)
    t = Path(tmp)
    try:
        if kind == "xdelta":
            with tempfile.NamedTemporaryFile(suffix=".xdelta") as f:
                f.write(data)
                f.flush()
                apply_xdelta(Path(f.name), p, t)
        else:
            {"ips": apply_ips, "bps": apply_bps, "ups": apply_ups, "ppf": apply_ppf}[kind](data, p, t)
        os.chmod(t, 0o644)
        t.replace(out)
    except (IndexError, ValueError, struct.error):
        raise PatchError("The patch file is damaged or cut short.") from None
    finally:
        t.unlink(missing_ok=True)
    if cue:
        new = target_name(cue, patch_name)
        new.write_text(text.replace(m.group(1), out.name, 1))
        return new
    return out
