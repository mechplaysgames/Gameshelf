"""Getting save backups back from the cloud, without losing any on either side. A stand-in rclone uses a plain folder."""
import os
import shutil
import sys
import unittest
from unittest import mock

import _env
import gs_saves as S
from gs_util import load_config, update_config

CLOUD = _env.HOME / "fake-cloud"
BIN = _env.HOME / "fake-bin"
RCLONE = f"""#!{sys.executable}
import filecmp, fnmatch, os, shutil, sys
a = sys.argv[1:]
at = lambda p: p.replace("gameshelf-cloud:", {str(CLOUD)!r} + "/")
if a[0] == "listremotes": print("gameshelf-cloud:")
elif a[0] == "lsf":
    if not os.path.isdir(at(a[1])): sys.exit(3)
    print("\\n".join(os.listdir(at(a[1]))))
elif a[0] == "copy":
    if os.path.exists({str(CLOUD)!r} + "/BROKEN"): sys.exit("no network")
    if not os.path.isdir(at(a[1])): sys.exit(3)
    rules = lambda n: [a[i + 1] for i, x in enumerate(a) if x == n]
    hit = lambda r, pats: any(len(p.split("/")) == len(r.split("/")) and fnmatch.fnmatch(r, p) for p in (x.lstrip("/") for x in pats))
    src, dst = at(a[1]), at(a[2]); cmp = a[a.index("--compare-dest") + 1] if "--compare-dest" in a else None
    for d, _, fs in os.walk(src):
        if ".from-cloud" in d: continue
        for f in fs:
            p = os.path.join(d, f); r = os.path.relpath(p, src)
            if hit(r, rules("--exclude")) or rules("--include") and not hit(r, rules("--include")): continue
            if cmp and os.path.exists(os.path.join(cmp, r)) and filecmp.cmp(p, os.path.join(cmp, r), False): continue
            os.makedirs(os.path.dirname(os.path.join(dst, r)), exist_ok=True); shutil.copy2(p, os.path.join(dst, r))
"""


def mapping(name, *backups, home="/home/old", drive=""):
    """As Ludusavi writes it. A backup whose name ends in -diff belongs to the one before it."""
    out = f"---\nname: {name}\ndrives:\n  drive-0: \"{drive}\"\nbackups:\n"
    for i, (b, w) in enumerate(backups):
        diff = b.endswith("-diff")
        p = "      " if diff else "  "
        out += (f"{p}- name: {b}\n{p}  when: \"{w}\"\n{p}  os: linux\n{p}  files:\n{p}    {home}/.local/share/{name}/save:\n"
                f"{p}      hash: x\n{p}      size: 3\n")
        kids = i + 1 < len(backups) and backups[i + 1][0].endswith("-diff")
        out += f"{p}  registry: ~\n" if diff else f"{p}  registry:\n{p}    hash: ~\n{p}  children:{'' if kids else ' []'}\n"
    return out


class Cloud(unittest.TestCase):
    def clear(self):
        S.OWN_FILE.unlink(missing_ok=True)
        for d in (CLOUD, S.BACKUP_DIR, S.REPLACED_DIR, _env.HOME / ".config/ludusavi"):
            shutil.rmtree(d, ignore_errors=True)

    def setUp(self):
        self.clear()
        self.addCleanup(self.clear)
        _env.write(BIN / "rclone", RCLONE, 0o755)
        p = mock.patch.dict(os.environ, {"PATH": f"{BIN}:{os.environ.get('PATH', '')}"})
        p.start()
        self.addCleanup(p.stop)
        self.set(provider="drive", auto=True)
        self.addCleanup(update_config, cloud={})
        self.up = CLOUD / S.CLOUD_FOLDER

    def set(self, **kw):
        update_config(cloud=kw)

    def game(self, where, name, *backups):
        _env.write(where / name / "mapping.yaml", mapping(name, *backups))
        for b, w in backups:
            _env.write(where / name / b / "save", w)

    def test_a_new_pc_gets_everything_and_uploads_nothing_until_asked(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        _env.write(self.up / "Gameshelf/ps1/Crash [aaaaaa]/2026.zip", b"zip")
        self.game(S.BACKUP_DIR, "Hades", ("backup-9", "2026-12-20"))
        self.set(provider="drive", auto=True, pending=True)
        S.cloud_connected()
        self.assertTrue(load_config()["cloud"]["pending"])
        self.assertEqual(S.cloud_upload(wait=True), {"ok": False})
        self.assertFalse((self.up / "Hades").exists())
        S.cloud_download(wait=True)
        self.assertEqual(S.CLOUD_STATE["state"], "done", S.CLOUD_STATE)
        self.assertIn("2 games", S.CLOUD_STATE["msg"])
        self.assertTrue((S.BACKUP_DIR / "Celeste/backup-1/save").exists())
        self.assertTrue((S.BACKUP_DIR / "Gameshelf/ps1/Crash [aaaaaa]/2026.zip").exists())
        self.assertTrue((S.BACKUP_DIR / "Hades/backup-9/save").exists())
        self.assertFalse(load_config()["cloud"]["pending"])
        self.assertEqual([p.name for p in S.BACKUP_DIR.iterdir() if p.name.startswith(".")], [])
        S.cloud_upload(wait=True)
        self.assertTrue((self.up / "Hades").exists())

    def test_an_empty_cloud_starts_uploading_right_away(self):
        self.game(S.BACKUP_DIR, "Hades", ("backup-9", "2026-12-20"))
        self.set(provider="drive", auto=True, pending=True)
        S.cloud_connected()
        self.assertTrue((self.up / "Hades/mapping.yaml").exists())

    def names(self, where, name="Celeste"):
        return list(S.mapping_backups(where / name / "mapping.yaml"))

    def other_pc(self):
        """Continue as another PC with the same cloud. Returns a function that goes back to this one."""
        kept = _env.HOME / "first-pc"
        self.addCleanup(shutil.rmtree, kept, True)

        def swap(a, b):
            for p, n in ((S.BACKUP_DIR, "backups"), (S.OWN_FILE, "own")):
                for x, y in ((p, kept / a / n), (kept / b / n, p)):
                    if x.exists():
                        y.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(x), str(y))
        swap("first", "second")
        return lambda: swap("second", "first")

    def upload(self):
        S.cloud_upload(wait=True)
        self.assertEqual(S.CLOUD_STATE["state"], "done", S.CLOUD_STATE)

    def test_both_have_a_game_on_a_new_pc_and_it_gets_the_backups_of_both(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Celeste", ("backup-5", "2026-12-20"))
        self.set(provider="drive", pending=True)
        S.cloud_download(wait=True)
        self.assertEqual(self.names(S.BACKUP_DIR), ["backup-1", "backup-5"])
        self.assertTrue(all((S.BACKUP_DIR / "Celeste" / b / "save").exists() for b in ("backup-1", "backup-5")))
        self.assertFalse(S.REPLACED_DIR.exists())

    def test_lists_that_cant_be_combined_the_clouds_is_used_and_this_pcs_kept_aside(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Celeste", ("backup-5", "2026-12-20"))
        _env.write(S.BACKUP_DIR / "Celeste/mapping.yaml", mapping("Celeste", ("backup-5", "2026-12-20"), drive="C:"))
        self.set(provider="drive", pending=True)
        S.cloud_download(wait=True)
        self.assertEqual(self.names(S.BACKUP_DIR), ["backup-1"])
        aside, = S.REPLACED_DIR.glob("*/Celeste")
        self.assertEqual(self.names(aside.parent), ["backup-5"])
        self.assertTrue((aside / "backup-5/save").exists())
        self.assertIn(str(S.REPLACED_DIR), S.CLOUD_STATE["msg"])

    def test_getting_backups_later_adds_the_ones_this_pc_doesnt_have(self):
        self.game(self.up, "Old", ("backup-1", "2026-12-01"))
        _env.write(self.up / "Old/backup-0/save", "in no list any more")
        self.game(S.BACKUP_DIR, "Old", ("backup-2", "2026-12-05"))
        self.game(self.up, "New", ("backup-1", "2026-12-01"), ("backup-3", "2026-12-09"))
        self.game(S.BACKUP_DIR, "New", ("backup-1", "2026-12-01"))
        S.cloud_download(wait=True)
        self.assertEqual(self.names(S.BACKUP_DIR, "Old"), ["backup-1", "backup-2"])
        self.assertFalse((S.BACKUP_DIR / "Old/backup-0").exists())
        self.assertEqual(self.names(S.BACKUP_DIR, "New"), ["backup-1", "backup-3"])
        self.assertTrue(all((S.BACKUP_DIR / "New" / b / "save").exists() for b in ("backup-1", "backup-3")))
        S.cloud_download(wait=True)
        self.assertIn("already has every backup", S.CLOUD_STATE["msg"])

    def test_two_pcs_uploading_the_same_game_keep_each_others_backups(self):
        a, b = [("backup-a1", "2026-12-01"), ("backup-a2-diff", "2026-12-04")], [("backup-b1", "2026-12-02")]
        self.game(S.BACKUP_DIR, "Celeste", *a)
        self.upload()
        back = self.other_pc()
        self.game(S.BACKUP_DIR, "Celeste", *b)
        self.upload()
        # the one with the newest saves comes last, because Ludusavi goes on from there
        self.assertEqual(self.names(self.up), ["backup-b1", "backup-a1", "backup-a2-diff"])
        self.assertEqual(self.names(S.BACKUP_DIR), ["backup-b1"])          # uploading changes nothing on the PC itself
        S.cloud_download(wait=True)
        self.assertTrue(all((S.BACKUP_DIR / "Celeste" / n / "save").exists() for n in self.names(self.up)))
        # this PC goes on from the other one's backup, while that one makes one of its own
        self.game(S.BACKUP_DIR, "Celeste", *b, *a, ("backup-b3-diff", "2026-12-06"))
        self.upload()
        back()
        self.game(S.BACKUP_DIR, "Celeste", *a, ("backup-a3-diff", "2026-12-05"))
        self.upload()
        self.assertEqual(self.names(self.up), ["backup-b1", "backup-a1", "backup-a2-diff", "backup-a3-diff", "backup-b3-diff"])

    def test_the_clouds_list_keeps_the_usual_number_per_pc(self):
        self.game(self.up, "Celeste", ("backup-b0", "2026-11-01"))
        self.game(S.BACKUP_DIR, "Celeste", ("backup-a1", "2026-12-01"))
        S.cloud_download(wait=True)
        for n in range(2, 9):                              # Ludusavi keeps the newest three here
            self.game(S.BACKUP_DIR, "Celeste", *((f"backup-a{i}", f"2026-12-0{i}") for i in range(max(1, n - 2), n + 1)))
            self.upload()
        self.assertEqual(self.names(self.up), ["backup-b0", "backup-a6", "backup-a7", "backup-a8"])

    def test_a_list_in_the_cloud_that_cant_be_read_is_left_alone(self):
        _env.write(self.up / "Celeste/mapping.yaml", "something new")
        self.game(S.BACKUP_DIR, "Celeste", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Hades", ("backup-1", "2026-12-01"))
        self.upload()
        self.assertEqual((self.up / "Celeste/mapping.yaml").read_text(), "something new")
        self.assertTrue((self.up / "Celeste/backup-1/save").exists())
        self.assertTrue((self.up / "Hades/mapping.yaml").exists())
        self.assertIn("Celeste", S.CLOUD_STATE["msg"])

    def test_an_upload_that_cant_read_the_cloud_changes_no_list(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Celeste", ("backup-2", "2026-12-02"))
        real = S._rclone

        def broken(*a, **kw):
            if "--include" in a:
                raise RuntimeError("no network")
            real(*a, **kw)
        with mock.patch.object(S, "_rclone", broken):
            S.cloud_upload(wait=True)
        self.assertEqual(S.CLOUD_STATE["state"], "failed")
        self.assertEqual(self.names(self.up), ["backup-1"])

    def test_a_list_put_together_keeps_ludusavis_text(self):
        t = mapping("Celeste", ("backup-1", "2026-12-01"), ("backup-2-diff", "2026-12-02"), ("backup-3", "2026-12-03")).encode()
        self.assertEqual(S.merge_lists(t, t), t)

    def test_a_failed_download_changes_nothing_and_can_be_repeated(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        _env.write(CLOUD / "BROKEN")
        self.set(provider="drive", pending=True)
        S.cloud_download(wait=True)
        self.assertEqual(S.CLOUD_STATE["state"], "failed")
        self.assertTrue(load_config()["cloud"]["pending"])
        self.assertFalse((S.BACKUP_DIR / "Celeste").exists())
        (CLOUD / "BROKEN").unlink()
        S.cloud_download(wait=True)
        self.assertTrue((S.BACKUP_DIR / "Celeste/backup-1/save").exists())

    def test_saves_from_another_pc_are_put_in_this_pcs_folders(self):
        self.game(S.BACKUP_DIR, "Celeste", ("backup-1", "2026-12-01"))
        g = {"id": "folder:x", "title": "Celeste", "source": "folder", "launch": '{"type": "file", "file": "/x/celeste"}', "extra": "{}"}
        self.assertEqual(S.redirects(g), [("/home/old", str(_env.HOME))])
        _env.write(_env.HOME / ".config/ludusavi/config.yaml", "---\nredirects:\n  - kind: restore\n    source: /a\n    target: /b\nbackup:\n  path: x\n")
        with mock.patch.object(S, "ludusavi_cmd", return_value=["ludusavi"]), S.other_pc_config(g) as opts:
            text = open(os.path.join(opts[1], "config.yaml")).read()
        self.assertIn('source: "/home/old"', text)
        self.assertIn("source: /a", text)
        self.assertEqual(text.count("redirects:"), 1)
        self.assertFalse(os.path.exists(opts[1]))


if __name__ == "__main__":
    unittest.main()
