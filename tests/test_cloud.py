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
import filecmp, os, shutil, sys
a = sys.argv[1:]
at = lambda p: p.replace("gameshelf-cloud:", {str(CLOUD)!r} + "/")
if a[0] == "listremotes": print("gameshelf-cloud:")
elif a[0] == "lsf":
    if not os.path.isdir(at(a[1])): sys.exit(3)
    print("\\n".join(os.listdir(at(a[1]))))
elif a[0] == "copy":
    if os.path.exists({str(CLOUD)!r} + "/BROKEN"): sys.exit("no network")
    src, dst = at(a[1]), at(a[2]); cmp = a[a.index("--compare-dest") + 1] if "--compare-dest" in a else None
    for d, _, fs in os.walk(src):
        if ".from-cloud" in d: continue
        for f in fs:
            p = os.path.join(d, f); r = os.path.relpath(p, src)
            if cmp and os.path.exists(os.path.join(cmp, r)) and filecmp.cmp(p, os.path.join(cmp, r), False): continue
            os.makedirs(os.path.dirname(os.path.join(dst, r)), exist_ok=True); shutil.copy2(p, os.path.join(dst, r))
"""


def mapping(name, *backups, home="/home/old"):
    return f"---\nname: {name}\ndrives:\n  drive-0: \"\"\nbackups:\n" + "".join(
        f"  - name: {b}\n    when: \"{w}\"\n    os: linux\n    files:\n      {home}/.local/share/{name}/save:\n        hash: x\n        size: 3\n"
        for b, w in backups)


class Cloud(unittest.TestCase):
    def clear(self):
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

    def test_both_have_a_game_on_a_new_pc_the_clouds_is_used_and_this_pcs_kept_aside(self):
        self.game(self.up, "Celeste", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Celeste", ("backup-5", "2026-12-20"))
        self.set(provider="drive", pending=True)
        S.cloud_download(wait=True)
        self.assertEqual(S.mapping_backups(S.BACKUP_DIR / "Celeste/mapping.yaml"), {"backup-1": "2026-12-01"})
        aside, = S.REPLACED_DIR.glob("*/Celeste")
        self.assertEqual(S.mapping_backups(aside / "mapping.yaml"), {"backup-5": "2026-12-20"})
        self.assertTrue((aside / "backup-5/save").exists())
        self.assertIn(str(S.REPLACED_DIR), S.CLOUD_STATE["msg"])

    def test_later_only_newer_backups_from_another_pc_take_over(self):
        self.game(self.up, "Old", ("backup-1", "2026-12-01"))
        self.game(S.BACKUP_DIR, "Old", ("backup-2", "2026-12-05"))
        self.game(self.up, "New", ("backup-1", "2026-12-01"), ("backup-3", "2026-12-09"))
        self.game(S.BACKUP_DIR, "New", ("backup-1", "2026-12-01"))
        S.cloud_download(wait=True)
        self.assertEqual(list(S.mapping_backups(S.BACKUP_DIR / "Old/mapping.yaml")), ["backup-2"])
        self.assertEqual(list(S.mapping_backups(S.BACKUP_DIR / "New/mapping.yaml")), ["backup-1", "backup-3"])
        self.assertTrue(all((S.BACKUP_DIR / "New" / b / "save").exists() for b in ("backup-1", "backup-3")))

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
