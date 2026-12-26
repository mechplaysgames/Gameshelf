"""Controller, keyboard and long-running behaviour of the pages, in a real browser (see test_browser for what it needs)."""
import json
import time

import test_browser as tb
from gs_view import running_games as really_running
from test_browser import PAD
from unittest import mock
import gs_server


class Input(tb.Browser):
    def tap(self, i, ms=80):
        """Press a button on the pretend controller and let it go, slowly enough for a busy machine to see both."""
        self.pg.evaluate("""async ([i, ms]) => { const frames = async (n) => { while (n--) await new Promise(requestAnimationFrame); };
            __b[i] = 1; await Promise.all([frames(3), new Promise((r) => setTimeout(r, ms))]);
            __b[i] = 0; await Promise.all([frames(3), new Promise((r) => setTimeout(r, 120))]); }""", [i, ms])

    def desk(self, view="all"):
        self.pg.add_init_script(PAD)
        self.open(view)

    def connect(self, n=1):
        self.js(f"for (let i = 0; i < {n}; i++) window.dispatchEvent(Object.assign(new Event('gamepadconnected'), {{ gamepad: navigator.getGamepads()[0] }}))")
        self.pg.wait_for_timeout(200)

    def playing(self, gid):
        """The server says this game is running (None: nothing is)."""
        self._playing = gid
        if not getattr(self, "_patched", None):
            self._patched = mock.patch.object(gs_server, "running_games", lambda la: [self._playing] if self._playing else really_running(la))
            self._patched.start()
            self.addCleanup(self._patched.stop)

    # ---- the main window
    def test_reconnecting_a_controller_doesnt_speed_it_up(self):
        self.desk()
        self.js("window.__n = 0; const real = GSPad.read; GSPad.read = (p) => (window.__n++, real(p))")
        frames = "new Promise((r) => { const n = __n; let k = 0; const f = () => (++k < 20 ? requestAnimationFrame(f) : r((__n - n) / k)); requestAnimationFrame(f); })"
        self.connect()
        once = self.js(frames)
        self.connect(4)
        self.assertLess(self.js(frames), once * 1.5)

    def test_one_bad_press_doesnt_stop_the_controller(self):
        self.desk()
        self.connect()
        self.js("window.__real = padMove; padMove = () => { padMove = __real; throw new Error('on purpose'); }; void 0")
        self.tap(13)
        self.tap(13)
        self.until(lambda: self.js("!!document.activeElement.closest('.card')"), "still moves")

    def test_controller_in_a_question_box(self):
        self.desk()
        self.connect()
        self.js("void askText('Add to a collection', 'x').then((v) => (window.__got = [v]))")
        self.pg.wait_for_selector("dialog.ask")
        self.tap(13)
        self.assertTrue(self.js("!!document.activeElement.closest('dialog.ask')"))
        self.tap(1)
        self.until(lambda: self.js("window.__got") == [None], "B closes it")
        self.assertEqual(self.pg.locator("dialog.ask").count(), 0)

    def test_start_doesnt_leave_a_window_you_are_typing_in(self):
        self.desk()
        self.connect()
        self.js("openAdd()")
        self.pg.fill("#a_title", "My game")
        self.tap(9)
        self.pg.wait_for_timeout(400)
        self.assertNotIn("/couch", self.pg.url)
        self.assertEqual(self.pg.input_value("#a_title"), "My game")

    def test_the_first_row_stays_put_on_up(self):
        self.open()
        self.pg.locator("#grid .card").nth(3).focus()
        self.pg.keyboard.press("ArrowUp")
        self.assertNotEqual(self.js("document.activeElement.dataset.i"), "0")

    def test_windows_go_back_to_their_size_after_a_screenshot(self):
        self.open()
        self.js("showKeys()")
        w = self.js("$('#sheet').offsetWidth")
        self.js("closeModal(); S._shots = [{ url: '/nope', id: 'manual:1', title: 'x', t: 1 }]; lightbox(0); closeModal(); showKeys()")
        self.assertEqual(self.js("$('#sheet').offsetWidth"), w)

    def test_the_last_game_you_opened_wins(self):
        self.open()
        self.pg.route("**/api/game?id=manual%3A5", lambda r: (time.sleep(0.6), r.continue_()))
        self.js("void openGame('manual:5'); void openGame('manual:6')")
        self.pg.wait_for_timeout(1300)
        self.assertEqual(self.js("S.cur.id"), "manual:6")

    def test_a_game_you_left_doesnt_come_back(self):
        self.open()
        self.game(5)
        self.pg.route("**/api/game/meta", lambda r: (time.sleep(0.4), r.continue_()))
        self.js("void setMeta({ rating: 3 }); closeDetail()")
        self.pg.wait_for_timeout(1000)
        self.assertFalse(self.js("$('#detail').classList.contains('show')"))
        self.assertNotIn("null", self.js("$('#toast').textContent"))

    def test_failures_are_said_out_loud(self):
        self.open()
        self.pg.route("**/api/rescan", lambda r: r.fulfill(status=400, content_type="application/json", body='{"error": "The drive is gone"}'))
        self.js("void rescan()")
        self.until(lambda: "The drive is gone" in self.js("$('#toast').textContent"), "the reason")
        self.errors.clear()

    def test_an_update_waits_for_what_you_are_typing(self):
        self.open()
        self.js("openAdd()")
        self.pg.fill("#a_title", "My game")
        self.js("S.version = '0.0.1'; window.__same = 1; void poll()")
        self.pg.wait_for_timeout(800)
        self.assertEqual(self.js("window.__same || 0"), 1)
        self.js("closeModal(); void poll()")
        self.until(lambda: self.js("window.__same || 0") == 0, "then it reloads")

    def test_saving_still_works_after_a_restart(self):
        self.open()
        self.game(5)
        self.js("void openEdit()")
        self.pg.fill("#e_title", "Typed before the update")
        self.pg.evaluate("window.__same = 1")
        with mock.patch.object(gs_server, "TOKEN", "a-new-one"):
            self.until(lambda: self.js("TOKEN") == "a-new-one", "the page gets the new key")
            self.assertEqual(self.js("window.__same"), 1)
            self.pg.click("#sheet footer .primary")
            self.until(lambda: self.db.get("manual:5")["title"] == "Typed before the update", "saved")

    def test_a_big_library_moves_quickly(self):
        self.db.c.execute("BEGIN")
        for i in range(2000):
            g = tb.G("manual", f"big{i}", f"Big Game {i}", store="Emulated", platform="PC", launch={"type": "command", "command": "true"}, path=f"/b/{i}", added_at=i)
            self.db.insert(g)
        self.db.c.execute("UPDATE games SET installed=1, meta='ok'")
        self.db.c.commit()
        self.open()
        self.js("focusCard(3)")
        ms = self.js("(() => { const t = performance.now(); for (let i = 0; i < 4; i++) padMove('down'); return (performance.now() - t) / 4; })()")
        self.assertLess(ms, 250)                  # it took about a second for each press
        self.assertTrue(self.js("!!document.activeElement.closest('.card')"))

    # ---- couch mode
    def test_couch_comes_back_after_gameshelf_restarts(self):
        self.couch(1920, 1080)
        self.js("window.__same = 1")
        with mock.patch.object(gs_server, "TOKEN", "a-new-one"):
            # it loads itself again (one wait that carries on through the reload: asking the page during it fails)
            self.pg.wait_for_function("!window.__same && typeof S !== 'undefined' && S.games.length > 5")

    def test_couch_game_page_follows_the_game(self):
        self.couch(1920, 1080)
        self.playing(None)
        self.js("void openGame('manual:3')")
        self.pg.wait_for_selector('[data-act="play"]')
        self.playing("manual:3")
        self.pg.wait_for_selector('[data-act="quit"]')
        self.playing(None)
        self.pg.wait_for_selector('[data-act="play"]')
        self.assertTrue(self.js("!!foc && document.body.contains(foc)"))

    def test_couch_home_is_up_to_date_after_a_game(self):
        self.couch(1920, 1080)
        self.playing("manual:3")
        self.until(lambda: "Playing now" in self.js("$('.hero').innerText.replace(/PLAYING NOW/, 'Playing now')"), "playing")
        self.db.update("manual:3", last_played=self.now + 50)
        self.playing(None)
        self.until(lambda: self.js("$('.hero .btn').dataset.act === 'play' && $('.hero .btn').dataset.id") == "manual:3", "the last game is the one you played")

    def test_couch_typing_on_a_real_keyboard(self):
        self.seed()
        c = self.couch(1920, 1080)
        self.js("setTab('search')")
        c.keyboard.type("jak ii")
        self.assertEqual(self.js("S.q"), "jak ii")
        c.keyboard.press("Enter")
        self.until(lambda: self.js("S.view === 'game' && S.cur.id") == "manual:1", "Enter opens the first result")

    def test_couch_letters_wait_while_a_menu_is_open(self):
        self.seed()
        c = self.couch(1920, 1080)
        self.js("S.q = 'jak'; setTab('search'); setFocus($('.results .card'), true)")
        c.keyboard.press("ContextMenu")
        c.wait_for_selector("#sheet.show")
        c.keyboard.type("x")
        c.keyboard.press("Backspace")
        self.assertEqual(self.js("S.q"), "jak")
        self.assertFalse(self.js("$('#sheet').classList.contains('show')"))

    def test_couch_logo_that_wont_load_with_an_apostrophe(self):
        self.db.update("manual:3", title="Assassin's \"Creed\" <b>", logo="http://127.0.0.1:9/x.png", last_played=self.now + 99)
        self.couch(1920, 1080)
        self.until(lambda: self.js("$('.hero h1') && $('.hero h1').textContent") == "Assassin's \"Creed\" <b>", "its name instead (home)")
        self.js("void openGame('manual:3')")
        self.until(lambda: self.js("$('.gp h1') && $('.gp h1').textContent") == "Assassin's \"Creed\" <b>", "its name instead (its page)")

    def test_couch_with_no_games(self):
        for i in range(60):
            self.db.update(f"manual:{i}", hidden=1)
        c = self.pg = self.page(self.cx)
        c.goto(self.url + "/couch")
        c.wait_for_function("typeof S !== 'undefined' && document.querySelector('.hero')")
        c.wait_for_timeout(300)
        c.keyboard.press("ArrowRight")
        c.keyboard.press("ArrowRight")
        self.assertTrue(self.js("!!foc && document.body.contains(foc)"))

    def test_couch_power_button_label_resets(self):
        self.couch(1920, 1080)
        self.js("powerMenu(); void menuAction('restart', $('[data-menu=restart]'))")
        self.assertIn("again", self.js("$('[data-menu=restart]').textContent"))
        self.pg.wait_for_timeout(3300)
        self.assertNotIn("again", self.js("$('[data-menu=restart]').textContent"))

    def test_couch_home_repeats_fewer_games(self):
        self.db.update("manual:3", last_played=self.now, favorite=1)
        self.couch(1920, 1080)
        row = lambda n: self.js(f"$$('.row').filter((r) => r.dataset.row === '{n}').flatMap((r) => [...r.querySelectorAll('.card')].map((c) => c.dataset.id))")     # noqa: E731
        self.assertEqual(self.js("$('.hero .btn').dataset.id"), "manual:3")
        self.assertTrue(self.js("!!$('.hero .tile img')"))                    # the last game has the big tile...
        self.assertEqual(row("Continue playing"), [f"manual:{i}" for i in (59, 58, 57, 56, 55, 54)])     # ...and isn't repeated below it
        self.assertIn("manual:3", row("Favorites"))
        ports = row("Recomps & ports")
        self.assertEqual(ports[0], "manual:3")
        self.assertEqual(len(ports), 30)                                      # the recomps have their own shelf, not also the PC one
        self.assertEqual(row("PC"), [])
        self.assertEqual(len(row("PlayStation 2")), 30)
        self.assertTrue(self.js("$$('.card.wide').every((c) => c.querySelector('.name').textContent && !/PC Port/.test(c.textContent))"))
        self.playing("manual:59")                                             # start a game from its row
        self.js("setFocus($('.row[data-row=\"Continue playing\"] .card'), true)")
        self.until(lambda: self.js("$('.hero .btn').dataset.act === 'quit' && foc === $('.hero .btn')"), "you follow it to the big tile")

    def test_couch_record_is_under_more(self):
        self.couch(1280, 800)
        self.js("void openGame('manual:3')")
        self.until(lambda: self.js("!!$('.gp') && foc.dataset.act === 'play'"), "its page")
        self.assertEqual(self.js("$$('.gp .btn').map((b) => b.dataset.act)"), ["play", "fav", "more"])
        for on in (True, False):
            self.js("setFocus($('[data-act=more]'), true); void press()")
            self.js("void menuAction('record:manual:3')")
            self.until(lambda: bool((self.extra(3).get("record") or {}).get("on")) == on, f"recording {on}")
            self.until(lambda: self.js("$('.gp').innerText.toUpperCase().includes('OBS RECORDING')") == on, "its page says so")
            self.until(lambda: self.js("!!foc && foc.dataset.act === 'more'"), "back on More")

    # ---- the overlay
    def test_overlay_quit_is_last_and_always_fits(self):
        for w, h, text in ((1920, 1080, "auto"), (1280, 720, "xl")):
            o = self.pg = self.page(self.cx)
            o.set_viewport_size({"width": w, "height": h})
            o.add_init_script(PAD.replace("045e", "054c") + f"localStorage.setItem('couch_text', '{text}');")
            o.route("**/api/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps(
                {"running": [{"id": "manual:3", "title": "X", "can_quit": True, "since": 1}], "recording": {"recording": "manual:3"}})))
            o.route("**/api/live**", lambda r: r.fulfill(content_type="application/json", body=json.dumps(
                {"fps": 60, "fps_steps": [30, 60, 0], "hud": False, "volume": 50, "game_volume": 100})))
            o.goto(self.url + "/overlay")
            o.wait_for_selector("[data-set=volume]")
            self.assertIn("System volume", o.inner_text("[data-set=volume]"))
            o.keyboard.press("ArrowUp")                                       # up from the first line: the last one
            self.assertIn("Quit game", o.inner_text("#panel .sel"))
            self.js("say('Something to say')")
            self.assertLessEqual(self.js("$('#panel').scrollHeight - $('#panel').clientHeight"), 0)
            self.until(lambda: "✕" in o.inner_text("#keys"), "PlayStation symbols for a PlayStation controller")

    def test_overlay_says_why_a_game_wont_quit(self):
        o = self.pg = self.page(self.cx)
        o.route("**/api/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"running": [{"id": "manual:3", "title": "X", "can_quit": True, "since": 1}]})))
        o.route("**/api/game/stop", lambda r: r.fulfill(content_type="application/json", body='{"result": "still running"}'))
        o.goto(self.url + "/overlay")
        o.wait_for_selector("button.danger")
        o.evaluate("quit(); void quit()")
        o.wait_for_timeout(500)
        self.assertIn("not closing", o.inner_text("#msg"))

    def test_overlay_changes_settings_while_playing(self):
        o = self.pg = self.page(self.cx)
        sent = []

        def live(r):
            if r.request.method == "POST":
                sent.append(r.request.post_data_json)
                return r.fulfill(content_type="application/json", body="{}")
            r.fulfill(content_type="application/json", body=json.dumps({"fps": 60, "fps_steps": [30, 60, 120, 0], "hud": False, "volume": 50, "game_volume": 100}))
        o.route("**/api/status", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"running": [{"id": "manual:3", "title": "X", "can_quit": True, "since": 1}]})))
        o.route("**/api/live**", live)
        o.goto(self.url + "/overlay")
        o.wait_for_selector("[data-set=fps]")
        self.assertIn("Resume", o.inner_text("#panel .sel"))         # A straight away still resumes
        o.keyboard.press("ArrowDown")
        for _ in range(3):                    # 120, no limit, and no further
            o.keyboard.press("ArrowRight")
        self.assertEqual(o.inner_text("[data-set=fps] b"), "Off")
        o.keyboard.press("ArrowDown")
        o.keyboard.press("Enter")
        self.assertEqual(o.inner_text("[data-set=hud] b"), "On")
        o.click("[data-set=volume] button >> nth=0")
        self.assertEqual(o.inner_text("[data-set=volume] b"), "45%")
        o.wait_for_timeout(300)
        now = {k: v for b in sent for k, v in b.items()}
        self.assertEqual(now, {"id": "manual:3", "fps": 0, "hud": True, "volume": 45})


for _n in [n for n in dir(tb.Browser) if n.startswith("test_")]:      # only the checks above, not test_browser's again
    setattr(Input, _n, None)
del _n
