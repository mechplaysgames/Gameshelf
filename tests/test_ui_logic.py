"""Bits of the pages that decide things, run in Node: grouping by series, and couch mode's hold-A menu."""
import json
import re
import subprocess
import unittest

import _env
from page_calls import source
from test_padmap import NODE

UI = source(str(_env.REPO / "ui.html"))
COUCH = (_env.REPO / "couch.html").read_text()


def run(js: str):
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def func(page: str, name: str) -> str:
    m = re.search(rf"^(?:async )?function {name}\(.*?^}}", page, re.S | re.M)
    assert m, name
    return m.group(0)


@unittest.skipUnless(NODE, "needs Node.js")
class Series(unittest.TestCase):
    def test_grouping(self):
        titles = ["Jak and Daxter: The Precursor Legacy", "Jak II", "Jak 3", "TimeSplitters 2 (PC Port)", "TimeSplitters - Future Perfect",
                  "Spyro the Dragon", "Spyro Reignited Trilogy", "The Bouncer", "Van Helsing", "Half-Life 2", "Half-Life"]
        got = run(f"""const S={{group:"series"}}; const STATUSES=[]; const sorted=(l)=>l; {func(UI, "seriesKeys")} {func(UI, "groupsOf")}
            console.log(JSON.stringify(groupsOf({json.dumps([{"title": t} for t in titles])}).map(([k,l])=>[k,l.length])))""")
        self.assertEqual(got, [["Half-Life", 2], ["Jak", 3], ["Spyro", 2], ["TimeSplitters", 2], ["Everything else", 2]])


@unittest.skipUnless(NODE, "needs Node.js")
class HoldA(unittest.TestCase):
    def press(self, ms: int, card: bool = True) -> list:
        return run(f"""
            let now=1000; const performance={{now:()=>now}}; const out=[];
            const el=(on)=>({{classList:{{contains:()=>on}}}}); let foc=el({json.dumps(card)});
            const $=()=>el(false); const S={{running:[]}}; const window={{}}; const diag=()=>{{}}; let padKind, padBlocked=false, padBlockTold=false;
            const down={{}}; const pad={{id:"x",index:0,mapping:"standard",axes:[0,0],get buttons(){{return Array.from({{length:17}},(_,i)=>({{pressed:!!down[i],value:0}}))}}}};
            const navigator={{getGamepads:()=>[pad]}}; const firstPress={{}}; let prev={{}},rep={{}},centered={{}},aHeld={{}}; const HOLD_MS=450;
            const padAllowed=()=>true; const padInput=(k)=>out.push(k);
            {func(COUCH, "padTick")}
            const run=(t)=>{{for(const e=now+t;now<e;now+=16)padTick()}};
            run(50); down[0]=1; run({ms}); down[0]=0; run(50); console.log(JSON.stringify(out));""")

    def test_short_press_opens_and_holding_opens_the_menu(self):
        self.assertEqual(self.press(100), ["a"])
        self.assertEqual(self.press(900), ["hold"])

    def test_buttons_react_right_away(self):
        self.assertEqual(self.press(900, card=False), ["a"])


@unittest.skipUnless(NODE, "needs Node.js")
class SavesLine(unittest.TestCase):
    """What a PC game's page says about its save backups."""
    def says(self, last=0, known: "bool | None" = True, empty=False, auto=True) -> str:
        s = json.dumps({"last": last, "known": known, "empty": empty})
        return run(f"""const ago=()=>"Today"; {func(UI, "pcStatus")} console.log(JSON.stringify(pcStatus({s},{json.dumps(auto)})))""")

    def test_it_only_claims_a_backup_there_is(self):
        self.assertTrue(self.says(last=5).startswith("Last backup: today"))
        self.assertIn("Last backup: today. Ludusavi doesn't know this game", self.says(last=5, known=False))
        self.assertEqual(self.says(known=False), "Not backed up: Ludusavi doesn't know this game")
        self.assertIn("found no saves", self.says(empty=True))
        self.assertIn("No backup yet", self.says())
        self.assertIn("Couldn't ask Ludusavi", self.says(known=None))
        self.assertIn("backups off", self.says(auto=False))


if __name__ == "__main__":
    unittest.main()
