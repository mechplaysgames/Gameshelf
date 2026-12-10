"""Force quit: stopping a game Gameshelf launched, including the helpers it leaves behind."""
import json
import os
import subprocess
import time
import unittest

import _env
from gs_db import DB
from gs_launch import Launcher


def alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class ForceQuit(unittest.TestCase):
    def setUp(self):
        self.db = DB(_env.HOME / f"quit-{self._testMethodName}.db")
        self.l = Launcher(self.db)
        self.pidfile = _env.HOME / f"pids-{self._testMethodName}.txt"
        self.pidfile.unlink(missing_ok=True)

    def add(self, script, gid="folder:/games/Stuck"):
        self.db.insert({"id": gid, "source": "folder", "store": "", "title": "Stuck Game", "platform": "pc",
                        "installed": 1, "extra": "{}",
                        "launch": json.dumps({"type": "command", "command": f"sh -c {json.dumps(script)}"})})
        return gid

    def pids(self):
        for _ in range(50):
            if self.pidfile.exists() and len(self.pidfile.read_text().split()) >= 2:
                break
            time.sleep(0.1)
        return [int(x) for x in self.pidfile.read_text().split()]

    def test_a_hung_game_and_its_detached_helper_are_stopped(self):
        # the "game" ignores a polite stop, and starts a helper in its own session (like wineserver does)
        gid = self.add(f"setsid sh -c 'echo $$ >> {self.pidfile}; while :; do sleep 1; done' & "
                       f"echo $$ >> {self.pidfile}; trap '' TERM; while :; do sleep 1; done")
        self.l.launch(gid)
        game, helper = self.pids()
        self.assertTrue(alive(game) and alive(helper))
        self.assertIn(helper, self.l.game_pids(gid))
        self.assertEqual(self.l.stop(gid, grace=1.5), "stopped")
        time.sleep(0.3)
        self.assertFalse(alive(game))
        self.assertFalse(alive(helper))
        for _ in range(30):
            if gid not in self.l.running:
                break
            time.sleep(0.1)
        self.assertNotIn(gid, self.l.running)         # Gameshelf no longer shows it as playing

    def test_other_programs_are_left_alone(self):
        bystander = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            gid = self.add(f"echo $$ >> {self.pidfile}; echo $$ >> {self.pidfile}; sleep 30")
            self.l.launch(gid)
            self.pids()
            self.assertNotIn(bystander.pid, self.l.game_pids(gid))
            self.assertNotIn(os.getpid(), self.l.game_pids(gid))
            self.l.stop(gid, grace=1)
            self.assertIsNone(bystander.poll())
        finally:
            bystander.kill()

    def test_quitting_a_game_that_isnt_running(self):
        self.assertEqual(self.l.stop("folder:/games/Nothing"), "not running")


if __name__ == "__main__":
    unittest.main()
