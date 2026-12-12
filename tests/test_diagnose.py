"""Why a game didn't start: plain-words explanations from the end of its log."""
import unittest

import _env  # noqa: F401
from gs_diagnose import diagnose, relevant_tail


class Diagnose(unittest.TestCase):
    def test_missing_windows_library(self):
        d = diagnose("0024:err:module:import_dll Library MSVCP140.dll (which is needed by L\"Z:\\\\games\\\\x.exe\") not found\n", 53, 3, True)
        self.assertIn("MSVCP140.dll", d["why"])
        self.assertTrue(d["retry_proton"])

    def test_prefix_from_newer_proton(self):
        d = diagnose("wine client error:0: version mismatch 793/806.\nYour wineserver binary was probably not updated\n", 1, 2, True)
        self.assertIn("newer Proton", d["why"])
        self.assertIn("own Wine setup", d["fix"])

    def test_emulator_without_bios(self):
        d = diagnose("[ 0.0221] E/System: Failed to load BIOS image\n", 1, 1, False)
        self.assertIn("BIOS", d["why"])
        self.assertFalse(d["retry_proton"])

    def test_anti_cheat(self):
        self.assertIn("anti-cheat", diagnose("Launching EasyAntiCheat_EOS_Setup\nerror 30005\n", 1, 8, True)["why"])

    def test_missing_files(self):
        d = diagnose("/usr/bin/umu-run: '/var/mnt/Hard_Drive_1/Games/X.exe': No such file or directory\n", 2, 0, True)
        self.assertIn("wasn't there", d["why"])
        self.assertIn("mounted", d["fix"])

    def test_crash(self):
        self.assertIn("crashed", diagnose("wine: Unhandled page fault on read access to 00000000 at address 0x14000\n", 5, 4, True)["why"])

    def test_unknown_gives_the_exit_code_and_the_useful_lines(self):
        log = "# Gex - 2026\n" + "[obs-vkcapture] CreateDevice\n" * 30 + "INFO: steamrt4 is up to date\nsomething odd happened\n"
        d = diagnose(log, 3, 2, False)
        self.assertIn("error code 3", d["why"])
        self.assertEqual(d["lines"], ["something odd happened"])           # the noise is filtered out

    def test_tail_skips_noise(self):
        self.assertEqual(relevant_tail("[obs-vkcapture] x\nreal line\n\nINFO: umu\n"), ["real line"])


if __name__ == "__main__":
    unittest.main()
