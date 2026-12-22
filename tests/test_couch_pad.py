"""Couch mode leaves the controller alone while you're playing a game (it used to move the menus behind the game)."""
import json
import re
import subprocess
import unittest

import _env
from test_padmap import NODE

PAGE = (_env.REPO / "couch.html").read_text()


def block() -> str:
    """The real controller-ownership code from couch.html."""
    m = re.search(r"/\* While a game is running.*?(?=function padLoop\(\))", PAGE, re.S)
    assert m, "couch.html no longer has the controller-ownership block"
    return m.group(0)


@unittest.skipUnless(NODE, "needs Node.js")
class GameHasTheController(unittest.TestCase):
    def run_steps(self, steps: str) -> list:
        js = f"""
        let now = 100000; Date.now = () => now;
        let focused = true, hidden = false;
        const document = {{ hasFocus: () => focused, get hidden() {{ return hidden; }} }};
        const handlers = {{}};
        const window = {{ addEventListener: (k, f) => (handlers[k] = f) }};
        const S = {{ running: [] }};
        const diag = () => {{}}, active = () => {{}};
        {block()}
        const out = [];
        const ok = () => out.push(padAllowed());
        {steps}
        console.log(JSON.stringify(out));
        """
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_whole_session(self):
        out = self.run_steps("""
            ok();                                             // browsing couch mode: yes
            padBlocked = true; padLaunchAt = now; ok();       // pressed Play, game not listed yet: no
            now += 3000; S.running = [{id: "g"}]; ok();       // game running, window still in front: no
            focused = false; ok();                            // game took the focus: no
            focused = true; handlers.focus(); ok();           // you switched back yourself: yes
            S.running = []; padBlocked = false; ok();         // game closed: yes
            focused = false; ok();                            // another window in front, no game: no
            focused = true; hidden = true; ok();              // window minimised: no
        """)
        self.assertEqual(out, [True, False, False, False, True, True, False, False])

    def test_launch_that_never_shows_up_gives_the_controller_back(self):
        out = self.run_steps("""
            padBlocked = true; padLaunchAt = now; ok();
            now += 21000; ok();                               // nothing ever ran: after 20 s it's yours again
        """)
        self.assertEqual(out, [False, True])

    def test_page_uses_it(self):
        tick = PAGE[PAGE.index("function padTick()"):]
        tick = tick[:tick.index("\n}\n")]
        self.assertIn("if (!padAllowed())", tick)
        self.assertLess(tick.index("if (!padAllowed())"), tick.index("padInput("))     # checked before any press acts
        play = PAGE[PAGE.index('  showLaunch(g ||'):]
        self.assertLess(play.index("padBlocked = true"), play.index('api("/api/launch"'))
        st = PAGE[PAGE.index("async function status()"):]
        self.assertIn("if (S._statusSeen && !hadGame && S.running.length) padBlocked = true", st)
        self.assertLess(st.index("padBlocked = true"), st.index("S._statusSeen = true"))   # first check only notes the state


if __name__ == "__main__":
    unittest.main()
