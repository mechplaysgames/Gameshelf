"""Things that keep updates working: file layout, versions, installer, release zip."""
import ast
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _env

REPO = _env.REPO
MODULES = sorted(p.name for p in REPO.glob("gs_*.py"))


class Layout(unittest.TestCase):
    def test_app_files_are_top_level(self):
        # Gameshelf 1.10 and older only copy top-level files when updating, so the app can't live in a subfolder.
        imported = set()
        for f in [REPO / "gameshelf.py", *(REPO / m for m in MODULES)]:
            for n in ast.walk(ast.parse(f.read_text())):
                if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("gs_"):
                    imported.add(n.module)
        for m in imported:
            self.assertTrue((REPO / f"{m}.py").exists(), m)
            self.assertNotIn(".", m)

    def test_every_module_imports(self):
        r = subprocess.run(["python3", "-c", "import " + ", ".join(m[:-3] for m in MODULES)], cwd=REPO,
                           env=_env.env_for(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_version_line_where_the_release_workflow_reads_it(self):
        m = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"$', (REPO / "gameshelf.py").read_text(), re.M)
        self.assertTrue(m)
        from gs_util import VERSION
        self.assertEqual(VERSION, m.group(1))


class Updating(unittest.TestCase):
    def test_old_updater_copies_everything_needed(self):
        """Simulate 1.10's updater: it copies top-level .py/.html/.svg/.sh/.md files. The result must run."""
        dest = Path(tempfile.mkdtemp())
        try:
            for p in REPO.iterdir():
                if p.is_file() and p.suffix in (".py", ".html", ".svg", ".sh", ".md"):
                    shutil.copy2(p, dest / p.name)
            r = subprocess.run(["python3", str(dest / "gameshelf.py"), "help"], env=_env.env_for(), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("gameshelf serve", r.stdout)
        finally:
            shutil.rmtree(dest)

    def test_ui_files_ship(self):
        from gs_server import UI_PARTS
        for f in (*UI_PARTS, "ui.html", "phone.html", "overlay.html", "couch.html", "gameshelf.svg"):
            self.assertTrue((REPO / f).exists(), f)


class Docs(unittest.TestCase):
    def test_every_file_is_in_the_code_map(self):
        text = (REPO / "RELEASING.md").read_text()
        files = [*MODULES, *(p.name for p in REPO.glob("*.js")), *(p.name for p in REPO.glob("*.html"))]
        missing = [f for f in files if f"`{f}`" not in text]
        self.assertEqual(missing, [], "add these to the table in RELEASING.md")


class RetiredModules(unittest.TestCase):
    def test_retired_names_arent_used_anymore(self):
        # gs_app deletes these at start-up (older updaters left them behind); nothing may still need them
        for name in ("gs_tools", "gs_insights", "gs_features", "gs_extras"):
            self.assertFalse((REPO / f"{name}.py").exists(), name)
            for f in REPO.glob("gs_*.py"):
                self.assertNotIn(f"from {name} import", f.read_text(), f.name)


class Installer(unittest.TestCase):
    def test_install_script_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(REPO / "install.sh")]).returncode, 0)

    def test_installs_all_modules(self):
        home = Path(tempfile.mkdtemp())
        try:
            src = home / "src"
            shutil.copytree(REPO, src, ignore=shutil.ignore_patterns(".git", "tests", "__pycache__", "screenshots"))
            # only the basics on PATH (no browsers), so the "open Gameshelf" at the end can't pop up a window
            bindir = home / "bin"
            bindir.mkdir()
            for tool in ("python3", "bash", "sh", "install", "cat", "mkdir", "chmod", "rm", "cp", "basename", "dirname",
                         "pkill", "pgrep", "sleep", "seq", "readlink", "realpath", "env", "grep", "sed", "ln", "uname"):
                if shutil.which(tool):
                    (bindir / tool).symlink_to(shutil.which(tool))
            env = _env.env_for(home, PATH=str(bindir))
            r = subprocess.run(["bash", str(src / "install.sh")], env=env, input="n\nn\n", capture_output=True, text=True, timeout=120)
            app = next(home.glob("**/gameshelf/app"), None)
            self.assertIsNotNone(app, r.stdout + r.stderr)
            for m in MODULES + ["gameshelf.py", "ui.html", "ui.css", "ui-core.js", "ui-app.js"]:
                self.assertTrue((app / m).exists(), m)
        finally:
            subprocess.run(["pkill", "-f", f"{home}"], check=False)
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
