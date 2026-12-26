"""Force quit for games Gameshelf didn't start (Steam, Heroic, Lutris, folders), and per-game Wine prefixes."""
import json
import os
import shutil
import subprocess
import time
import unittest

import _env
from gs_db import DB
from gs_launch import Launcher
import gs_tuning as T

H = _env.HOME


def fake(name: str) -> str:
    """A shell renamed, so the process shows up under that name (like wineserver or game.exe)."""
    d = H / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    if not p.exists():
        shutil.copy(shutil.which("sh"), p)
    return str(p)


def cmd(name, *extra):
    return [fake(name), "-c", "sleep 300; :", *extra]


def alive(p):
    return p.poll() is None


class ExternalQuit(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"ext-{self._testMethodName}.db")
        self.l = Launcher(self.db)
        self.procs = []

    def tearDown(self):
        import signal
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)      # the fake game and its 'sleep' child
            except OSError:
                pass
            p.wait()

    def run_(self, args, **env):
        p = subprocess.Popen(args, env={**os.environ, **env}, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def test_a_heroic_style_game_found_by_its_folder_and_its_wine_helpers(self):
        game_dir = H / "Games/Heroic/Some Game"
        game_dir.mkdir(parents=True, exist_ok=True)
        self.db.insert({"id": "heroic:abc", "source": "heroic", "store": "Epic", "title": "Some Game", "platform": "pc",
                        "installed": 1, "path": str(game_dir), "launch": "{}", "extra": "{}"})
        pfx = str(H / "Games/Heroic/Prefixes/Some Game")
        game = self.run_(cmd("Game.exe", f"Z:{game_dir}/Game.exe".replace("/", "\\")), WINEPREFIX=pfx)
        helper = self.run_(cmd("wineserver"), WINEPREFIX=pfx)
        other = self.run_(cmd("wineserver"), WINEPREFIX=str(H / "other-prefix"))     # another game's
        time.sleep(0.3)
        pids = self.l.external_pids(self.db.get("heroic:abc"))
        self.assertIn(game.pid, pids)
        self.assertIn(helper.pid, pids)
        self.assertNotIn(other.pid, pids)
        self.assertEqual(self.l.stop("heroic:abc", grace=1), "stopped")
        time.sleep(0.2)
        self.assertFalse(alive(game))
        self.assertFalse(alive(helper))
        self.assertTrue(alive(other))

    def test_a_steam_game_found_by_its_app_id(self):
        self.db.insert({"id": "steam:620", "source": "steam", "store": "Steam", "title": "Portal 2", "platform": "pc",
                        "installed": 1, "steam_appid": "620", "path": "/nonexistent/steamapps/common/Portal 2",
                        "launch": "{}", "extra": "{}"})
        game = self.run_(cmd("portal2_linux"), SteamAppId="620", SteamGameId="620")
        unrelated = self.run_(cmd("portal2_linux"), SteamAppId="400")
        time.sleep(0.3)
        pids = self.l.external_pids(self.db.get("steam:620"))
        self.assertIn(game.pid, pids)
        self.assertNotIn(unrelated.pid, pids)
        self.assertNotIn(os.getpid(), pids)

    def test_a_lutris_game_is_seen_by_the_program_it_starts(self):
        import gs_playtime
        from gs_steam import running_cmdlines
        d = H / "Games/Lutris Game"
        pfx = H / "Games/lutris-pfx"
        native, exe = _env.write(d / "game", b"x"), _env.write(pfx / "drive_c/Games/Hades/Hades.exe", b"MZ")
        for gid, p in (("lutris:n:1", native), ("lutris:n:2", exe)):
            self.db.insert({"id": gid, "source": "lutris", "store": "Lutris", "title": gid, "platform": "PC", "installed": 1,
                            "path": str(p), "launch": "{}", "extra": "{}"})
        w = gs_playtime.PlaytimeWatcher(self.db, self.l)

        def seen(gid):
            g = self.db.get(gid)
            procs = " \n ".join(c + " " for c in running_cmdlines())
            return any(m in procs for m in w.markers(g)) or w.runs_file(g, procs), bool(self.l.external_pids(g))

        def look(args, gid, **env):
            p = self.run_(args, **env)
            time.sleep(0.3)
            out = seen(gid)
            os.killpg(p.pid, 9)
            p.wait()
            return out
        yes, no = (True, True), (False, False)
        self.assertEqual(look(cmd("run", str(native)), "lutris:n:1"), yes)
        self.assertEqual(look(cmd("run", f"{native}-server"), "lutris:n:1"), no)          # other programs next to it
        self.assertEqual(look(cmd("run", f"{native}2"), "lutris:n:1"), no)
        z, c = "Z:" + str(exe).replace("/", "\\"), "C:\\Games\\Hades\\Hades.exe"
        self.assertEqual(look(cmd("Hades.exe", z), "lutris:n:2"), yes)
        self.assertEqual(look(cmd("Hades.exe", c), "lutris:n:2", WINEPREFIX=str(pfx)), yes)
        self.assertEqual(look(cmd("Hades.exe", c), "lutris:n:2", WINEPREFIX=str(H / "other-pfx")), no)     # another prefix
        self.assertEqual(seen("lutris:n:1"), no)

    def test_nothing_running(self):
        self.db.insert({"id": "steam:1", "source": "steam", "store": "Steam", "title": "X", "platform": "pc", "installed": 1,
                        "steam_appid": "999999", "launch": "{}", "extra": "{}"})
        self.assertEqual(self.l.stop("steam:1"), "not running")


class Prefixes(unittest.TestCase):
    def setUp(self):
        self.db = DB(H / f"pfx-{self._testMethodName}.db")

    def add(self, gid, **extra):
        self.db.insert({"id": gid, "source": "folder", "store": "", "title": gid.split("/")[-1], "platform": "pc",
                        "installed": 1, "launch": json.dumps({"type": "file", "file": f"/g/{gid}/game.exe"}),
                        "extra": json.dumps(extra), **({"playtime": 30} if extra.pop("_played", False) else {})})
        return self.db.get(gid)

    def test_new_games_get_their_own_and_played_ones_keep_the_shared_one(self):
        from gs_util import update_config
        update_config(prefix_per_game_since=None)
        self.add("folder:/g/Played")
        self.db.update("folder:/g/Played", playtime=30)
        self.add("folder:/g/New")
        self.add("folder:/g/Custom", prefix="/my/prefix")
        self.assertEqual(T.keep_existing_games_in_shared_prefix(self.db), 1)
        self.assertEqual(T.keep_existing_games_in_shared_prefix(self.db), 0)          # only once
        self.assertEqual(T.game_prefix(self.db.get("folder:/g/Played")), T.shared_prefix())
        self.assertTrue(T.game_prefix(self.db.get("folder:/g/New")).startswith(str(H / "Games/umu/New-")))
        self.assertEqual(T.game_prefix(self.db.get("folder:/g/Custom")), "/my/prefix")

    def test_moving_to_its_own_prefix_copies_the_shared_one(self):
        shared = T.shared_prefix()
        from pathlib import Path
        _env.write(Path(shared) / "drive_c/users/steamuser/Saves/slot1.sav", "progress")
        g = self.add("folder:/g/Moving", prefix_shared=True)
        dest = T.move_to_own_prefix(self.db, g)
        self.assertEqual((os.path.join(dest, "drive_c/users/steamuser/Saves/slot1.sav") and
                          open(os.path.join(dest, "drive_c/users/steamuser/Saves/slot1.sav")).read()), "progress")
        self.assertEqual(T.game_prefix(self.db.get("folder:/g/Moving")), dest)


if __name__ == "__main__":
    unittest.main()
