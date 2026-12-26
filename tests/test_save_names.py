"""Finding what Ludusavi calls a game, and saying truthfully whether its saves are backed up. A stand-in Ludusavi answers
the way 0.31 does."""
import json
import os
import shutil
import sys
import time
import unittest
from unittest import mock

import _env
import gs_saves as S
from gs_db import DB

BIN, SAVES, CALLS = _env.HOME / "lud-bin", _env.HOME / "lud-saves", _env.HOME / "lud-calls"
# {name: its Steam ID}, other names it goes by, and what --normalized answers
KNOWN = {"Elden Ring": "1245620", "Prey": "3970", "Prey (2017)": "480490", "Celeste": "504230", "Doom (1993)": "", "Hitman 2": "", "Dark Souls III": "",
         "Unleashed Recompiled": "", "Super Mario 64": "", "Super Mario 64 (Coop Deluxe)": "", "Jak II (OpenGOAL)": "",
         "The Legend of Zelda: Majora's Mask (Zelda 64: Recompiled)": "", "The Legend of Zelda: Majora's Mask (2 Ship 2 Harkinian)": ""}
FAKE = f"""#!{sys.executable}
import json, os, re, sys, time
known = json.load(open({str(BIN / "known.json")!r}))
a = sys.argv[1:]; names = a[a.index("--") + 1:]; opt = a[:a.index("--")]
open({str(CALLS)!r}, "a").write(json.dumps(a) + "\\n")
if os.path.exists({str(BIN / "slow")!r}): time.sleep(1.5)
if os.path.exists({str(BIN / "offline")!r}): sys.exit("Error: Unable to check for an update to the manifest file.")
path = opt[opt.index("--path") + 1] if "--path" in opt else ""
d = lambda n: os.path.join(path, re.sub(r"[:/]", "_", n))
def unknown():
    print(json.dumps({{"errors": {{"unknownGames": names}}, "games": {{}}}})); sys.exit(1)
if a[0] == "find":
    i = opt[opt.index("--steam-id") + 1] if "--steam-id" in opt else None
    hits = [n for n in known if i and known[n] == i][:None if "--multiple" in opt else 1] or [n for n in names if n in known]
    if not hits and "--normalized" in opt:
        easy = lambda t: re.sub(r"[^a-z0-9]", "", re.sub(r"[(].*?[)]", "", t.lower().replace("\\u2122", "")))
        hits = [n for n in known if easy(n) == easy(names[0])]
    if not hits: unknown()
    print(json.dumps({{"games": {{n: {{"score": 1.0}} for n in hits}}}}))
elif a[0] == "backup":
    n = names[0]
    if n not in known and os.path.exists(d(n)): sys.exit("thread 'main' panicked: no entry found for key")      # (0.31 does)
    if n not in known: unknown()
    has = os.path.exists(os.path.join({str(SAVES)!r}, re.sub(r"[:/]", "_", n)))
    if has:
        os.makedirs(d(n), exist_ok=True)
        open(d(n) + "/mapping.yaml", "w").write('---\\nname: ' + json.dumps(n) + '\\nbackups:\\n  - name: "backup-1"\\n    when: "2026-12-01T10:00:00.5Z"\\n')
    print(json.dumps({{"overall": {{"totalGames": int(has), "processedGames": int(has)}}, "games": {{}}}}))
elif a[0] == "backups":
    if not os.path.exists(d(names[0])): unknown()
    print(json.dumps({{"games": {{names[0]: {{"backups": [{{"name": "backup-1", "when": "2026-12-01T10:00:00.5Z"}}]}}}}}}))
"""


class Names(unittest.TestCase):
    def setUp(self):
        for d in (BIN, SAVES, S.BACKUP_DIR):
            shutil.rmtree(d, ignore_errors=True)
            self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        CALLS.unlink(missing_ok=True)
        _env.write(BIN / "ludusavi", FAKE, 0o755)
        self.known(KNOWN)
        p = mock.patch.dict(os.environ, {"PATH": f"{BIN}:/usr/bin:/bin"})
        p.start()
        self.addCleanup(p.stop)
        self.db = DB(_env.HOME / f"names-{self._testMethodName}.db")

    def known(self, k):
        _env.write(BIN / "known.json", json.dumps(k))

    def add(self, title, source="steam", appid=None, path="", file="", **extra):
        gid = f"{source}:{title}{path}"
        self.db.insert({"id": gid, "source": source, "title": title, "steam_appid": appid, "path": path, "installed": 1,
                        "launch": json.dumps({"file": file}), "extra": json.dumps(extra)})
        return gid

    def saves(self, *names):
        for n in names:
            _env.write(SAVES / n.replace(":", "_"))

    def name(self, gid, **k):
        return S.save_name(self.db.get(gid), self.db, **k)

    def calls(self, what=None):
        got = [json.loads(x) for x in CALLS.read_text().splitlines()] if CALLS.exists() else []
        return [c for c in got if not what or c[0] == what]

    def test_steam_id_first_then_title_then_a_careful_match(self):
        self.assertEqual(self.name(self.add("ELDEN RING", appid="1245620")), "Elden Ring")
        self.assertEqual(self.name(self.add("Prey", appid="480490")), "Prey (2017)")             # not the 2006 game
        self.assertEqual(self.name(self.add("Celeste", "heroic")), "Celeste")
        self.assertEqual(self.name(self.add("DARK SOULS\u2122 III", "heroic")), "Dark Souls III")
        for wrong in ("DOOM", "HITMAN\u2122", "HITMAN 3", "PREY", "\u2122"):                     # another year, number, or two that fit
            self.assertIsNone(self.name(self.add(wrong, "heroic")), wrong)

    def test_one_steam_id_with_several_names(self):
        self.known({"Hatoful Kareshi": "310080", "Hatoful Boyfriend": "310080"})
        self.assertEqual(S.look_up(self.db.get(self.add("Hatoful Boyfriend", appid="310080"))), "Hatoful Boyfriend")

    def test_another_games_backups_arent_offered(self):
        a = self.add("Prey", appid="3970", path="/a", save_lookup={"title": "Prey", "name": "Prey", "time": time.time()})
        b = self.db.get(self.add("Prey", appid="480490", path="/b"))
        (S.BACKUP_DIR / "Prey").mkdir(parents=True)
        _env.write(S.BACKUP_DIR / "Prey/mapping.yaml", '---\nname: "Prey"\nbackups:\n  - name: "backup-1"\n    when: "2026-12-01T10:00:00.5Z"\n')
        self.assertEqual(S.earlier_names(b, "Prey (2017)"), ["Prey"])
        self.assertEqual(S.earlier_names(b, "Prey (2017)", self.db), [])
        self.db.delete(a)
        self.assertEqual(S.earlier_names(b, "Prey (2017)", self.db), ["Prey"])       # nobody else's: maybe this one's

    def test_recomps_go_by_their_project(self):
        mm = "The Legend of Zelda: Majora's Mask"
        a = self.add(f"{mm} (PC Port)", "folder", path="/g/gh-Zelda64Recomp-Zelda64Recomp")
        b = self.add(f"{mm} (PC Port)", "folder", path="/g/2ship", gh_repo="HarbourMasters/2ship2harkinian")
        self.assertEqual((self.name(a), self.name(b)), (f"{mm} (Zelda 64: Recompiled)", f"{mm} (2 Ship 2 Harkinian)"))
        self.assertEqual(self.name(self.add("Sonic Unleashed (PC Port)", "folder", path="/g/Sonic Unleashed Recomp")), "Unleashed Recompiled")
        self.assertEqual(self.name(self.add("Super Mario 64 (PC Port)", "manual", path="/g/x/sm64coopdx.AppImage", file="/g/x/sm64coopdx.AppImage")),
                         "Super Mario 64 (Coop Deluxe)")
        for folder, name in (("jak-project-jak2", "Jak II (OpenGOAL)"), ("opengoal jak3", None), ("OpenGOAL", None), ("SpaghettiKart", None),
                             ("Starship Troopers", None), ("Sohei", None), ("CDF Ghostship", None)):
            self.assertEqual(S.port_name({"source": "folder", "title": "x", "path": f"/g/{folder}"}), name, folder)
        self.assertIsNone(S.port_name({"source": "steam", "title": "Starship", "path": "/s/Starship"}))

    def test_a_found_name_is_remembered_and_your_own_wins(self):
        g = self.add("ELDEN RING", appid="1245620")
        self.name(g)
        n = len(self.calls())
        self.assertEqual((self.name(g), len(self.calls())), ("Elden Ring", n))
        self.db.update(g, steam_appid="480490")                                                # you picked another game: asked again
        self.assertEqual(self.name(g), "Prey (2017)")
        mine = self.add("ELDEN RING", "heroic", ludusavi_name="My Name")
        self.assertEqual(self.name(mine), "My Name")

    def test_not_found_isnt_remembered_for_ever(self):
        g = self.add("New Game")
        self.assertIsNone(self.name(g))
        with self.assertRaises(S.UnknownGame):
            S.save_backup(self.db.get(g), db=self.db, wait=4)
        self.assertEqual((len(self.calls("find")), self.calls("backup")), (2, []))              # Play doesn't wait for it again
        self.known({**KNOWN, "New Game": ""})
        self.assertIsNone(self.name(g))
        self.assertEqual(self.name(g, again=True), "New Game")                                  # "Back up now"
        self.known(KNOWN)
        g = self.add("Newer Game")
        self.name(g)
        self.known({**KNOWN, "Newer Game": ""})
        with mock.patch.object(S.time, "time", return_value=time.time() + S.LOOK_AGAIN + 5):
            self.assertEqual(self.name(g), "Newer Game")

    def test_no_saves_isnt_a_backup(self):
        g = self.add("ELDEN RING", appid="1245620")
        with mock.patch.object(S, "cloud_after_backup") as up:
            self.assertEqual(S.save_backup(self.db.get(g), db=self.db), S.NO_SAVES)
            up.assert_not_called()
            self.assertEqual(S.save_status(self.db.get(g), self.db), {"last": 0, "known": True, "empty": True})
            self.saves("Elden Ring")
            self.assertEqual(S.save_backup(self.db.get(g), db=self.db), "Saves backed up")
            up.assert_called_once()
        self.assertEqual(S.save_status(self.db.get(g), self.db), {"last": 1796119200, "known": True, "empty": False})
        self.assertEqual(S.save_status(self.db.get(self.add("Nobody")), self.db), {"last": 0, "known": False, "empty": False})

    def test_backups_under_the_old_name_can_still_be_put_back(self):
        old = {"id": "backup-1", "time": 1796119200, "game": "Prey"}
        self.saves("Prey", "Prey (2017)")
        g = self.add("Prey", appid="480490")
        S._back_up(self.db.get(g), "Prey", 0)                                                   # as 1.34 did
        self.assertEqual(S.list_backups(self.db.get(g), self.db), [old])
        self.assertEqual(S.save_status(self.db.get(g), self.db)["last"], 0)                     # (it may be the other Prey's)
        S.save_backup(self.db.get(g), db=self.db)
        self.assertEqual(sorted(b["game"] for b in S.list_backups(self.db.get(g), self.db)), ["", "Prey"])
        CALLS.unlink()
        self.assertIn("put back", S.restore_backup_from(self.db.get(g), "backup-1", "Prey", self.db))
        self.assertEqual([(c[0], c[-1]) for c in self.calls() if c[0] != "backups"], [("backup", "Prey (2017)"), ("backup", "Prey"), ("restore", "Prey")])
        with self.assertRaisesRegex(RuntimeError, "isn't there"):
            S.restore_backup_from(self.db.get(g), "backup-1", "Celeste", self.db)

    def test_a_game_renamed_in_ludusavis_list_is_found_again(self):
        g = self.add("ELDEN RING", appid="1245620")
        self.saves("Elden Ring", "Elden Ring (2022)")
        S.save_backup(self.db.get(g), db=self.db)
        self.known({"Elden Ring (2022)": "1245620"})
        self.assertEqual([b["id"] for b in S.list_backups(self.db.get(g), self.db)], ["backup-1"])
        self.assertEqual(S.save_backup(self.db.get(g), db=self.db), "Saves backed up")
        self.assertEqual([b["game"] for b in S.list_backups(self.db.get(g), self.db)], ["", "Elden Ring"])
        self.assertIn("put back", S.restore_backup_from(self.db.get(g), "backup-1", "Elden Ring", self.db))

    def test_a_slow_or_broken_ludusavi_doesnt_hold_up_a_launch(self):
        g = self.add("Celeste", appid="504230")
        self.saves("Celeste")
        _env.write(BIN / "slow")
        t = time.monotonic()
        self.assertEqual(self.name(g, wait=0.2), "Celeste")                                     # its title, for now
        self.assertLess(time.monotonic() - t, 1)
        end = time.time() + 20
        while not S._remembered(self.db.get(g)) and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(S._remembered(self.db.get(g))["name"], "Celeste")                      # the look-up went on
        (BIN / "slow").unlink()
        _env.write(BIN / "offline")
        g = self.add("ELDEN RING", appid="1245620")
        self.assertEqual(self.name(g), "ELDEN RING")
        self.assertIsNone(S._remembered(self.db.get(g)))                                        # "offline" isn't "not found"
        self.assertIsNone(S.save_status(self.db.get(g), self.db)["known"])
        with mock.patch.object(S, "ludusavi_cmd", return_value=None):
            self.assertIsNone(S.lookup(self.db.get(g), self.db))
            self.assertRaises(RuntimeError, S.save_backup, self.db.get(g), db=self.db)


if __name__ == "__main__":
    unittest.main()
