"""Emulator setup: installing emulators, finding and placing BIOS files, keys and PS3 firmware."""
import unittest
from unittest import mock

import _env
import gs_emulators as E
from gs_util import load_config, update_config

H = _env.HOME


def make(path, size):
    return _env.write(path, b"\0" * size)


class IdentifyBios(unittest.TestCase):
    def test_known_files(self):
        cases = {"SCPH-70012.bin": (4194304, "ps2"), "scph5501.bin": (524288, "ps1"), "prod.keys": (100, "switch_keys"),
                 "mcpx_1.0.bin": (512, "xbox_boot"), "Complex_4627v1.03.bin": (1048576, "xbox_flash"),
                 "xbox_hdd.qcow2": (1000, "xbox_hdd"), "PS3UPDAT.PUP": (200_000_000, "ps3_fw")}
        for name, (size, kind) in cases.items():
            p = H / "ident" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "wb") as f:
                f.truncate(size)
            self.assertEqual(E.identify_bios(p), kind, name)

    def test_not_a_bios(self):
        self.assertIsNone(E.identify_bios(make(H / "ident/scph1001.bin", 1000)))           # wrong size
        self.assertIsNone(E.identify_bios(make(H / "ident/Crash Bandicoot.bin", 524288)))  # a game, not a BIOS
        self.assertIsNone(E.identify_bios(make(H / "ident/notes.txt", 10)))


class PlaceBios(unittest.TestCase):
    def test_goes_to_the_installed_emulators_folder(self):
        with mock.patch("gs_emulators.flatpaks", return_value={"net.pcsx2.PCSX2"}):
            msg = E.place_bios(make(H / "Downloads/SCPH-70012.bin", 4194304), "ps2")
        self.assertTrue((H / ".var/app/net.pcsx2.PCSX2/config/PCSX2/bios/SCPH-70012.bin").exists())
        self.assertIn("PS2 BIOS", msg)

    def test_xemu_is_pointed_at_its_files(self):
        with mock.patch("gs_emulators.flatpaks", return_value={"app.xemu.xemu"}):
            E.place_bios(make(H / "Downloads/mcpx_1.0.bin", 512), "xbox_boot")
            E.place_bios(make(H / "Downloads/Complex_4627.bin", 1048576), "xbox_flash")
        toml = (H / ".var/app/app.xemu.xemu/data/xemu/xemu/xemu.toml").read_text()
        self.assertIn("[sys.files]", toml)
        self.assertIn("bootrom_path = '", toml)
        self.assertIn("Complex_4627.bin'", toml)
        self.assertEqual(toml.count("bootrom_path"), 1)

    def test_finds_bios_files_already_on_the_pc(self):
        make(H / "Downloads/bios pack/scph5501.bin", 524288)
        make(H / "Documents/switch/prod.keys", 2000)
        with mock.patch("gs_emulators.flatpaks", return_value={"org.duckstation.DuckStation", "io.github.ryubing.Ryujinx"}):
            found = E.find_bios()
        kinds = {f["kind"] for f in found if f.get("message")}
        self.assertTrue({"ps1", "switch_keys"} <= kinds)
        self.assertTrue((H / ".var/app/org.duckstation.DuckStation/config/duckstation/bios/scph5501.bin").exists())
        self.assertTrue((H / ".var/app/io.github.ryubing.Ryujinx/config/Ryujinx/system/prod.keys").exists())

    def test_dropped_file(self):
        with mock.patch("gs_emulators.flatpaks", return_value={"net.pcsx2.PCSX2"}):
            r = E.add_bios_file("scph39001.bin", b"\0" * 4194304)
        self.assertEqual(r["kind"], "ps2")
        self.assertFalse(any((H / ".local/share/gameshelf/incoming").glob("*")))      # temp copy cleaned up
        with self.assertRaises(ValueError):
            E.add_bios_file("holiday.jpg", b"\xff\xd8 not a bios")
        with self.assertRaises(ValueError):
            E.add_bios_file("../../.bashrc", b"x")


class Emulators(unittest.TestCase):
    def test_installed_emulators_are_set_up_for_their_consoles(self):
        update_config(emulators={**load_config()["emulators"], "ps3": "", "ps2": "my-own-pcsx2 {rom}"})
        with mock.patch("gs_util.flatpaks", return_value={"net.rpcs3.RPCS3", "net.pcsx2.PCSX2"}), \
             mock.patch("gs_emulators.reset_flatpaks"):
            done = E.fill_missing_emulators()
        emus = load_config()["emulators"]
        self.assertIn("ps3", done)
        self.assertIn("net.rpcs3.RPCS3", emus["ps3"])
        self.assertEqual(emus["ps2"], "my-own-pcsx2 {rom}")       # your own choice is kept

    def test_install_then_set_up(self):
        proc = mock.Mock()
        proc.wait.return_value = 0
        E.DATA_DIR.mkdir(parents=True, exist_ok=True)       # the install log goes here; the app makes it at start-up
        with mock.patch("gs_emulators.subprocess.Popen", return_value=proc) as popen, \
             mock.patch("gs_emulators.fill_missing_emulators", return_value=["ps3"]) as fill, \
             mock.patch("gs_emulators.notify"), mock.patch("gs_emulators.threading.Thread") as T:
            E.install_flatpaks(["net.rpcs3.RPCS3"])
            T.call_args.kwargs["target"]()          # run the "when it's done" step now
        self.assertIn("net.rpcs3.RPCS3", popen.call_args.args[0])
        fill.assert_called_once()

    def test_consoles_without_a_linux_emulator_are_explained(self):
        from gs_db import DB
        db = DB(H / "emu-health.db")
        db.insert({"id": "rom:switch2:/x.nup", "source": "rom", "store": "", "title": "X", "platform": "Switch 2",
                   "installed": 1, "launch": "{}", "extra": '{"pid": "switch2"}'})
        update_config(emulators={**load_config()["emulators"], "switch2": ""})
        h = {x["platform"]: x for x in E.emulator_health(db)}
        self.assertTrue(h["switch2"]["info_only"])
        self.assertIn("no Switch 2 emulator", h["switch2"]["problems"][0])


if __name__ == "__main__":
    unittest.main()
