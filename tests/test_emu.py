"""Emulator settings: reading disc IDs, finding each emulator's settings, the Emulator check, and per-game settings."""
import json
import struct
import unittest

import _env
from gs_db import DB
from gs_util import update_config
import gs_emu as E

H = _env.HOME


# --- tiny disc images ---------------------------------------------------------------------------
def _rec(name: bytes, loc: int, size: int, is_dir=False) -> bytes:
    body = bytes([0]) + struct.pack("<I", loc) + struct.pack(">I", loc) + struct.pack("<I", size) + \
        struct.pack(">I", size) + bytes(7) + bytes([2 if is_dir else 0, 0, 0]) + struct.pack("<H", 1) + struct.pack(">H", 1) + \
        bytes([len(name)]) + name
    if len(name) % 2 == 0:
        body += b"\0"
    return bytes([len(body) + 1]) + body


def iso(files: dict[str, bytes], raw=False) -> bytes:
    """A minimal ISO 9660 image: a root folder, optional one level of subfolders."""
    secs: dict[int, bytes] = {}
    nxt = 20

    def put(data: bytes) -> int:
        nonlocal nxt
        loc = nxt
        n = max(1, (len(data) + 2047) // 2048)
        for i in range(n):
            secs[loc + i] = data[i * 2048:(i + 1) * 2048].ljust(2048, b"\0")
        nxt += n
        return loc

    def folder(entries: dict) -> tuple[int, int]:
        recs = []
        for name, v in entries.items():
            if isinstance(v, dict):
                loc, size = folder(v)
                recs.append(_rec(name.encode(), loc, size, True))
            else:
                recs.append(_rec(name.encode() + b";1", put(v), len(v)))
        data = _rec(b"\0", 0, 2048, True) + _rec(b"\1", 0, 2048, True) + b"".join(recs)
        return put(data), 2048

    tree: dict = {}
    for path, data in files.items():
        parts = path.split("/")
        d = tree
        for p in parts[:-1]:
            d = d.setdefault(p, {})
        d[parts[-1]] = data
    rloc, rsize = folder(tree)
    pvd = bytearray(2048)
    pvd[0:6] = b"\x01CD001"
    pvd[156:156 + 34] = _rec(b"\0", rloc, rsize, True)[:34]
    secs[16] = bytes(pvd)
    secs[17] = b"\xffCD001".ljust(2048, b"\0")
    out = bytearray()
    for i in range(max(secs) + 1):
        s = secs.get(i, bytes(2048))
        out += (b"\x00" + b"\xff" * 10 + b"\x00" + bytes([0, 2, 0, 2]) + bytes(8) + s + bytes(280)) if raw else s
    return bytes(out)


def sfo(pairs: dict[str, str]) -> bytes:
    keys = b"".join(k.encode() + b"\0" for k in pairs)
    data = b"".join(v.encode().ljust(16, b"\0") for v in pairs.values())
    kt, dt = 20 + 16 * len(pairs), 20 + 16 * len(pairs) + len(keys)
    hdr = struct.pack("<IIIII", 0x46535000, 0x101, kt, dt, len(pairs))
    idx, ko, do = b"", 0, 0
    for k, v in pairs.items():
        idx += struct.pack("<HHIII", ko, 0x0204, len(v) + 1, 16, do)
        ko += len(k) + 1
        do += 16
    return hdr + idx + keys + data


ELF = b"\x7fELF" + bytes(range(256)) * 8


def elf_crc(b):
    c = 0
    for (w,) in struct.iter_unpack("<I", b[:len(b) // 4 * 4]):
        c ^= w
    return f"{c:08X}"


def rom(db, gid, plat, path, **extra):
    db.insert({"id": gid, "source": "rom", "store": "", "title": gid.split("/")[-1], "platform": plat, "installed": 1,
               "launch": json.dumps({"type": "rom", "platform": plat, "file": str(path)}), "extra": json.dumps({"pid": plat, **extra})})
    return db.get(gid)


class DiscIds(unittest.TestCase):
    def test_ps2_iso_gives_serial_and_the_crc_pcsx2_uses(self):
        p = _env.write(H / "roms/ps2/Prince.iso", iso({"SYSTEM.CNF": b"BOOT2 = cdrom0:\\SLUS_207.43;1\r\nVER = 1.00\r\n",
                                                        "SLUS_207.43": ELF}))
        self.assertEqual(E.read_disc_id("ps2", str(p)), {"serial": "SLUS-20743", "crc": elf_crc(ELF)})

    def test_ps1_bin_with_raw_sectors_and_its_cue(self):
        b = _env.write(H / "roms/ps1/Kings Field/Kings Field.bin", iso({"SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_001.58;1\r\n"}, raw=True))
        cue = _env.write(b.with_suffix(".cue"), 'FILE "Kings Field.bin" BINARY\n  TRACK 01 MODE2/2352\n')
        self.assertEqual(E.read_disc_id("ps1", str(cue)), {"serial": "SLUS-00158"})

    def test_ps3_iso_reads_param_sfo(self):
        p = _env.write(H / "roms/ps3/Demons.iso", iso({"PS3_GAME/PARAM.SFO": sfo({"TITLE_ID": "BLUS30443", "APP_VER": "01.00"})}))
        self.assertEqual(E.read_disc_id("ps3", str(p)), {"serial": "BLUS30443", "ver": "01.00"})

    def test_compressed_images_are_learned_from_the_emulator_log(self):
        db = DB(H / "emu-learn.db")
        g = rom(db, "rom:ps1:/r/Spyro2.chd", "ps1", _env.write(H / "roms/ps1/Spyro2.chd", b"MComprHD"))
        self.assertIsNone(E.disc_id(g, db))
        _env.write(E.launch_log(g["id"]), "I/Cheats: Found 4 game patches in SCUS-94228.cht.\n")
        self.assertEqual(E.disc_id(g, db), {"serial": "SCUS-94228"})
        self.assertEqual(json.loads(db.get(g["id"])["extra"])["disc"]["serial"], "SCUS-94228")   # remembered


class Setups(unittest.TestCase):
    def test_flatpak_and_appimage_settings_folders(self):
        update_config(emulators={"ps2": "flatpak run net.pcsx2.PCSX2 -fullscreen -- {rom}",
                                 "ps1": f'"{H}/Apps/DuckStation-x64.AppImage" -batch {{rom}}',
                                 "ps3": f'"{H}/Apps/rpcs3.AppImage" --no-gui {{rom}}'})
        self.assertEqual(E.setup("ps2")["config"], H / ".var/app/net.pcsx2.PCSX2/config/PCSX2")
        self.assertEqual(E.setup("ps1")["config"], H / ".local/share/duckstation")
        s = E.setup("ps3")
        self.assertEqual((s["emu"], s["kind"], s["config"]), ("rpcs3", "appimage", H / ".config/rpcs3"))


class Check(unittest.TestCase):
    def setUp(self):
        update_config(emulators={"ps2": "flatpak run net.pcsx2.PCSX2 -fullscreen -- {rom}",
                                 "ps1": f'"{H}/Apps/DuckStation-x64.AppImage" -batch {{rom}}'})

    def test_pcsx2_stretched_picture_wrong_region_bios_and_a_second_install(self):
        conf = H / ".var/app/net.pcsx2.PCSX2/config/PCSX2"
        _env.write(conf / "inis/PCSX2.ini", f"[EmuCore]\nEnableWideScreenPatches = true\n\n[EmuCore/GS]\nAspectRatio = Stretch\n"
                                             f"FMVAspectRatioSwitch = 16:9\n\n[Folders]\nBios = {H}/bios\n\n[Filenames]\nBIOS = ps2-0100j-20000117.bin\n")
        _env.write(H / "bios/ps2-0100j-20000117.bin")
        _env.write(H / "bios/ps2-0230a-20080220.bin")
        _env.write(H / ".config/PCSX2/inis/PCSX2.ini", "[EmuCore]\n")
        _s, issues = E.settings_issues("ps2", [])
        text = " | ".join(i["text"] + " " + i["fix"] for i in issues)
        self.assertIn("Stretch", text)
        self.assertIn("Videos (FMVs)", text)
        self.assertIn("for Japan", text)
        self.assertIn("ps2-0230a-20080220.bin", text)
        self.assertIn(".config/PCSX2", text)

    def test_duckstation_16_9_without_a_widescreen_patch_is_flagged_as_stretched(self):
        db = DB(H / "emu-check.db")
        conf = H / ".local/share/duckstation"
        _env.write(conf / "settings.ini", "[Display]\nAspectRatio = 4:3\n")
        _env.write(conf / "gamesettings/SCUS-94228.ini", "[Display]\nAspectRatio = 16:9\n[Patches]\nEnable = Widescreen 16:9\n")
        g = rom(db, "rom:ps1:/r/Spyro.chd", "ps1", "/r/Spyro.chd", disc={"serial": "SCUS-94228"})
        _env.write(E.launch_log(g["id"]), "Found 4 game patches in SCUS-94228.cht.\nEnabled code from Patches: Fix PGXP Stretched Polygons\n"
                                         "1 game patch is active.\n")
        _s, issues = E.settings_issues("ps1", [g])
        self.assertTrue(any("stretched" in i["text"] and i["level"] == "bad" for i in issues))
        _env.write(E.launch_log(g["id"]), "Found 4 game patches in SCUS-94228.cht.\nEnabled code from Patches: Widescreen 16:9\n")
        _s, issues = E.settings_issues("ps1", [g])
        self.assertFalse(any("stretched" in i["text"] for i in issues))


class PerGame(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"emu-{self._testMethodName}.db")
        update_config(emulators={"ps1": f'"{H}/Apps/DuckStation-x64.AppImage" -batch {{rom}}',
                                 "ps3": f'"{H}/Apps/rpcs3.AppImage" --no-gui {{rom}}'})

    def test_duckstation_game_settings_are_written_and_can_go_back_to_default(self):
        conf = H / ".local/share/duckstation"
        _env.write(conf / "settings.ini", "[GPU]\nResolutionScale = 3\n")
        g = rom(self.db, "rom:ps1:/r/KF.chd", "ps1", "/r/KF.chd", disc={"serial": "SLUS-00158"})
        info = E.game_settings(g, self.db)
        res = next(s for s in info["settings"] if s["key"] == "res")
        self.assertEqual((res["default"], res["value"], info["custom"]), ("3", None, False))
        E.save_game_settings(g, {"res": "9", "aspect": "4:3"}, db=self.db)
        f = conf / "gamesettings/SLUS-00158.ini"
        self.assertEqual(E.ini_read(f)["GPU"]["ResolutionScale"], "9")
        E.save_game_settings(g, {"res": None}, db=self.db)
        self.assertNotIn("ResolutionScale", E.ini_read(f).get("GPU", {}))
        self.assertEqual(E.ini_read(f)["Display"]["AspectRatio"], "4:3")

    def test_rpcs3_patches_with_anchors_and_versions_kept_as_written(self):
        conf = H / ".config/rpcs3"
        _env.write(conf / "config.yml", "Video:\n  Resolution Scale: 300\n  Frame limit: Auto\n  Anisotropic Filter Override: 16\n"
                                        "  Output Scaling Mode: Bilinear\nMiscellaneous:\n  Start games in fullscreen mode: true\n")
        _env.write(conf / "patches/patch.yml", 'Version: 1.2\n\nAnchors:\n  des_US: &des_US\n    "Demon\'s Souls":\n'
                                               "      BLUS30443: [ 01.00 ]\n\nPPU-83681f:\n  Unlock FPS:\n    Games: *des_US\n"
                                               '    Author: "Gibbed"\n    Notes: "60 fps"\n    Patch Version: 2.1\n'
                                               "SPU-7b5e: # SPUNAME: 'mlaa'\n  Disable SPU MLAA:\n    Games:\n      \"Demon's Souls\":\n"
                                               "        BLUS30443: [ All ]\n")
        _env.write(conf / "patch_config.yml", "PPU-aaa:\n  True widescreen:\n    'God of War: II HD':\n      BCUS98229:\n        01.00:\n"
                                              "          Enabled: true\n")
        g = rom(self.db, "rom:ps3:/r/DeS.iso", "ps3", "/r/DeS.iso", disc={"serial": "BLUS30443", "ver": "01.00"})
        info = E.game_settings(g, self.db)
        self.assertEqual([p["name"] for p in info["patches"]], ["Unlock FPS", "Disable SPU MLAA"])
        ids = {p["name"]: p["id"] for p in info["patches"]}
        E.save_game_settings(g, {"res": "200"}, {ids["Unlock FPS"]: True}, db=self.db)
        pc = (conf / "patch_config.yml").read_text()
        self.assertIn("        01.00:\n", pc)                     # never 1.0
        self.assertIn("God of War: II HD", pc)
        info = E.game_settings(g, self.db)
        self.assertTrue(next(p for p in info["patches"] if p["name"] == "Unlock FPS")["on"])
        self.assertEqual(E.yml_flat((conf / "custom_configs/config_BLUS30443.yml").read_text())["Video/Resolution Scale"], "200")


if __name__ == "__main__":
    unittest.main()
