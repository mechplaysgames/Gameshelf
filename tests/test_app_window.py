"""Gameshelf's app window (desktop/main.js), run in Node with a stand-in for Electron."""
import json
import shutil
import subprocess
import unittest

import _env

# the tests run with an empty PATH (so real tools on this machine are never used): look for Node where it's installed
NODE = shutil.which("node", path="/usr/local/bin:/usr/bin:/bin:/opt/node22/bin:/opt/hostedtoolcache/node")
BASE = "http://127.0.0.1:8766"

ELECTRON = """
const Module = require("module"), on = {}, wins = [], outside = [];
let menu = [];
class Win {
  constructor(o) {
    Object.assign(this, { on_: {}, page: {}, url: "", loads: [], full: !!o.fullscreen, vis: false });
    wins.push(this);
    this.webContents = { on: (k, f) => (this.page[k] = f), once: () => {}, getURL: () => this.url,
                         setWindowOpenHandler: (f) => (this.opener = f), executeJavaScript: async () => {} };
  }
  loadURL(u) { this.loads.push(u); this.go(u); return Promise.resolve(); }
  go(u) { this.url = u; if (this.page["did-navigate"]) this.page["did-navigate"]({}, u); }
  setFullScreen(v) { this.full = v; }
  isFullScreen() { return this.full; }
  isVisible() { return this.vis; }
  show() { this.vis = true; }
  hide() { this.vis = false; }
  isMinimized() { return false; }
  isDestroyed() { return false; }
  on(k, f) { this.on_[k] = f; }
}
for (const k of ["setMenu", "once", "focus", "maximize", "setAlwaysOnTop", "setBounds"]) Win.prototype[k] = () => {};
const electron = {
  app: { setName() {}, commandLine: { appendSwitch() {} }, requestSingleInstanceLock: () => true, on: (k, f) => (on[k] = f),
         whenReady: () => ({ then: (f) => f() }), getPath: () => process.env.HOME, getVersion: () => "1", quit() {} },
  BrowserWindow: Win, Tray: class { setToolTip() {} setContextMenu() {} on() {} },
  Menu: { buildFromTemplate: (m) => (menu = m) }, shell: { openExternal: (u) => outside.push(u) },
  nativeImage: { createFromPath: () => ({}) },
  screen: { getCursorScreenPoint: () => ({}), getDisplayNearestPoint: () => ({ bounds: {} }) },
};
const real = Module._load;
Module._load = (n, ...a) => n === "electron" ? electron
  : n === "child_process" ? { spawn: () => ({ unref() {} }), execFile() {} } : real(n, ...a);
const BASE = "http://127.0.0.1:8766";
const again = (...argv) => on["second-instance"]({}, argv);
const couchItem = () => menu.find((m) => /Couch/.test(m.label)).click();
process.argv.push("--url=" + BASE + "/");
require(MAIN);
const win = wins[0];
"""


@unittest.skipUnless(NODE, "needs Node.js to run main.js")
class AppWindow(unittest.TestCase):
    def run_js(self, js):
        script = (ELECTRON.replace("MAIN", json.dumps(str(_env.REPO / "desktop/main.js")))
                  + js + "\nprocess.exit(0);")
        r = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_couch_mode_opens_again_after_exit_to_desktop(self):
        out = self.run_js("""
          again("--url=" + BASE + "/couch", "--couch");
          const first = [win.url, win.full];
          win.go(BASE + "/?desktop=1");
          const left = win.full;
          again("--url=" + BASE + "/couch", "--couch");
          console.log(JSON.stringify([first, left, [win.url, win.full]]));""")
        self.assertEqual(out, [[BASE + "/couch", True], False, [BASE + "/couch", True]])

    def test_couch_mode_keeps_your_place_when_its_already_open(self):
        out = self.run_js("""
          win.go(BASE + "/couch");
          const n = win.loads.length;
          again("--url=" + BASE + "/couch", "--couch");
          console.log(JSON.stringify([win.loads.length - n, win.full, win.vis]));""")
        self.assertEqual(out, [0, True, True])

    def test_tray_opens_and_leaves_couch_mode(self):
        out = self.run_js("""
          couchItem();
          const a = [win.url, win.full];
          couchItem();
          console.log(JSON.stringify([a, [win.url, win.full]]));""")
        self.assertEqual(out, [[BASE + "/couch", True], [BASE + "/?desktop=1", False]])

    def test_overlay_leaves_the_page_behind_alone(self):
        out = self.run_js("""
          again("--url=" + BASE + "/couch", "--couch");
          again("--url=" + BASE + "/", "--overlay");
          console.log(JSON.stringify([win.url, win.full, wins[1].url]));""")
        self.assertEqual(out, [BASE + "/couch", True, BASE + "/overlay"])

    def test_only_gameshelfs_own_address_opens_in_the_window(self):
        out = self.run_js("""
          win.opener({ url: BASE + "0/x" });
          win.opener({ url: BASE + "/ok" });
          let stopped = 0;
          win.page["will-navigate"]({ preventDefault: () => stopped++ }, "http://127.0.0.1:87665/");
          console.log(JSON.stringify([outside, win.url, stopped]));""")
        self.assertEqual(out, [[BASE + "0/x", "http://127.0.0.1:87665/"], BASE + "/ok", 1])

    def test_closing_the_window_while_it_waits_to_try_again(self):
        out = self.run_js("""
          const wait = [], st = global.setTimeout;
          global.setTimeout = (f) => wait.push(f);
          win.page["did-fail-load"]({}, -102, "", BASE + "/");
          global.setTimeout = st;
          win.on_.closed();
          wait.forEach((f) => f());
          console.log(JSON.stringify(wait.length));""")
        self.assertEqual(out, 1)


if __name__ == "__main__":
    unittest.main()
