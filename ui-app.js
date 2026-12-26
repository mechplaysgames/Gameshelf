/* Gameshelf: keeping up to date, the command bar, shortcuts, welcome, keyboard and controller, and starting it all (loaded last). */
/* ---------- status ---------- */
async function poll() {
  try {
    const s = await api("/api/status");
    S.running = s.running || [];
    const rb = $("#runbar");
    if (rb) {
      rb.style.display = S.running.length && S.padOverride !== runKey() ? "flex" : "none";
      const wait = S.running.find((r) => r.waiting_for);
      rb.querySelector("span").textContent = wait
        ? `${wait.title} is waiting for ${wait.waiting_for.replace(/-x86_64$/, "")} to download (a new Proton, first time only, a few minutes). It starts by itself when that's done — quitting now cancels the download.`
        : S.running.length
          ? `Playing ${S.running.map((r) => r.title).join(", ")} — controller paused in Gameshelf until you quit`
          : "";
      const q = $("#runquit"), mine = S.running.filter((r) => r.can_quit);
      if (q && !q.dataset.armed) {
        q.style.display = mine.length === 1 ? "" : "none";
        q.dataset.id = mine.length === 1 ? mine[0].id : "";
      }
    }
    const dq = $("#detailquit");
    if (dq && !dq.dataset.armed) dq.style.display = S.cur && S.running.some((r) => r.id === S.cur.id && r.can_quit) ? "" : "none";
    if (S.version && s.version !== S.version) return await renew();
    S.version = s.version;
    S.upd = s.update || {};
    const ju = s.update && s.update.just_updated;
    if (ju && !S._toldUpdate) {
      S._toldUpdate = 1;
      if (!ju.rolled_back) toast(`Gameshelf updated to ${ju.to} ✨`);
      else if ((ju.why || "").startsWith("you asked")) toast(`Back on Gameshelf ${ju.to}. ${ju.rolled_back} won't be installed again by itself.`);
      else toast(`Gameshelf ${ju.rolled_back} didn't start properly, so it went back to ${ju.to}.${ju.auto_paused ? " Automatic updates are paused until you turn them back on." : ""}`, 1);
      api("/api/update/seen", {});
    }
    const busy = s.scanning || s.meta_pending > 0;
    $("#status").innerHTML =
      `<span class="dot ${busy ? "busy" : ""}"></span><span>${s.scanning ? "Scanning…" : s.meta_pending ? `Fetching artwork · ${s.meta_pending} left` : "Up to date"}</span>`;
    const changed = S._rev !== undefined && s.rev !== S._rev;
    if (
      (busy || S._wasBusy || changed) &&
      Date.now() - (S._lastLoad || 0) > (busy ? 8000 : 2500) &&
      !$("#modal").classList.contains("show")
    ) {
      S._lastLoad = Date.now();
      S._rev = s.rev;
      const keep = $("#main").scrollTop;
      await load();
      $("#main").scrollTop = keep;
    }
    if (S._rev === undefined) S._rev = s.rev;
    for (const ev of s.events || []) {
      if (ev.t > (S._evT || 0)) {
        if (S._evT) toast(ev.msg);
        S._evT = ev.t;
      }
    }
    if (!S._evT) S._evT = Date.now() / 1000;
    S._wasBusy = busy;
  } catch (e) {
    $("#status").innerHTML = '<span class="dot busy"></span><span>Reconnecting…</span>';
    if (e.status === 403) await renew().catch(() => {});
  }
}
/* Gameshelf was restarted, usually by an update, so this page's key is out of date. Get the new one, save your notes with it, and
   load the new version of the page: straight away, or once you've closed the window you were typing in. */
async function renew() {
  const key = /TOKEN = "([^"]+)"/.exec(await (await fetch("/")).text());
  if (key) TOKEN = key[1];
  await saveNotes(true);
  if (S._guard && S._guard()) return;
  location.reload();
}

/* ---------- command bar (Ctrl + K) ---------- */
const PAGES = [["home", "🏠", "Home"], ["stats", "📊", "Play stats"], ["year", "🎁", "Year in review"], ["storage", "💾", "Storage"], ["wish", "🛒", "Wishlist"], ["recomps", "🧩", "Recomp finder"], ["dups", "🧬", "Duplicates"], ["plan", "📋", "Backlog planner"], ["health", "🩺", "Health check"], ["discs", "💿", "Disc check"], ["shots", "📷", "Screenshots"]];
const SETS = [["Theme", "Look"], ["Interface size", "Look"], ["Reduce motion", "Look"], ["Game folders", "Game folders"], ["Drop-in folder", "Game folders"], ["Emulators", "Emulators"], ["Proton version", "Windows games"], ["SteamGridDB", "Artwork"],
  ["Keep Steam updated", "Game Mode"], ["Open couch mode when I turn on a controller", "Game Mode"], ["FPS limit", "Saves"], ["Display profiles for your monitor and TV", "Displays"], ["Back up a game's saves", "Saves"], ["Cloud copy", "Saves"], ["Phone", "Phone"], ["Backup and restore", "Backup"], ["Check for updates", "Updates"], ["Discord", "Sources"], ["RetroAchievements", "Sources"], ["Sources", "Sources"]];
function commands() {
  const kids = S.profile && S.profile.kids;
  return [
    { i: "🎮", t: "Couch mode", go: () => toggleCouch() },
    { i: "🎲", t: "Pick a random game", go: () => randomPick() },
    { i: "⌨", t: "Keyboard and controller shortcuts", go: showKeys },
    { i: S.layout === "list" ? "▦" : "☰", t: S.layout === "list" ? "Show covers" : "Show as a list", go: () => { if (S.view.kind === "page") setView({ kind: "all" }); setLayout(S.layout === "list" ? "grid" : "list"); } },
    ...PAGES.map(([v, i, t]) => ({ i, t, k: "Page", go: () => setView({ kind: "page", val: v, label: t }) })),
    { i: "▦", t: "All games", k: "Page", go: () => setView({ kind: "all" }) },
    ...smarts().map((c) => ({ i: "☆", t: c.name, k: "Smart collection", go: () => setView({ kind: "smart", val: c.id, label: c.name }) })),
    ...(kids ? [] : [{ i: "＋", t: "Add a game", go: openAdd }, { i: "↻", t: "Rescan games", go: rescan }, { i: "⚙", t: "Settings", go: openSettings }, { i: "👋", t: "Welcome screen", go: showWelcome },
      ...SETS.map(([t, tab]) => ({ i: "⚙", t, k: "Setting", go: () => openSetting(t, tab) }))]),
  ];
}
function openCommands() {
  if ($("dialog.cmd")) return;
  const d = document.createElement("dialog");
  d.className = "cmd";
  d.setAttribute("aria-label", "Command bar");
  d.innerHTML = `<input role="combobox" aria-expanded="true" aria-controls="cmdlist" placeholder="Play a game, open a page, find a setting…" aria-label="Search games, pages and settings" autocomplete="off"><div class="cmdlist" id="cmdlist" role="listbox"></div><div class="cmdfoot"><span><kbd>Enter</kbd> play or open</span><span><kbd>Ctrl</kbd> <kbd>Enter</kbd> open a game's page</span><span><kbd>Esc</kbd> close</span></div>`;
  const q = d.querySelector("input"), box = d.querySelector(".cmdlist"), cmds = commands();
  let hits = [], at = 0;
  const score = (t, w) => {
    t = t.toLowerCase();
    if (!w.every((x) => t.includes(x))) return 0;
    return t.startsWith(w[0]) ? 3 : new RegExp("(^|[^a-z0-9])" + w[0].replace(/[^a-z0-9]/g, "\\$&")).test(t) ? 2 : 1;
  };
  const draw = () => {
    const w = q.value.toLowerCase().split(/\s+/).filter(Boolean);
    const games = S.games.filter((g) => g.primary && !g.hidden).map((g) => ({ g, t: g.title, s: w.length ? score(g.title, w) + (g.installed ? 0.5 : 0) : g.last_played && g.installed ? 1 : 0 })).filter((x) => x.s >= 1)
      .sort((a, b) => b.s - a.s || (b.g.last_played || 0) - (a.g.last_played || 0)).slice(0, w.length ? 8 : 5);
    const other = cmds.map((c) => ({ ...c, s: w.length ? score(c.t + " " + (c.k || ""), w) : c.k ? 0 : 1 })).filter((x) => x.s).sort((a, b) => b.s - a.s).slice(0, 8);
    hits = [...games, ...other].sort((a, b) => (w.length ? Math.floor(b.s) - Math.floor(a.s) : 0));
    at = 0;
    box.innerHTML = hits.map((x, i) => `<div role="option" id="cmd${i}" data-i="${i}" aria-selected="${!i}" class="${i ? "" : "on"}">${x.g ? `<span class="lthumb">${x.g.cover ? `<img src="${esc(coverUrl(x.g.cover, 40))}" alt="" onerror="this.remove()">` : ""}</span>` : `<i>${x.i}</i>`}<span>${esc(x.t)}</span><small>${x.g ? (x.g.installed ? "▶ Play · " : "") + esc(x.g.platform || "") : x.k || ""}</small></div>`).join("") || '<p class="hint" style="margin:14px">Nothing matches that.</p>';
    q.setAttribute("aria-activedescendant", hits.length ? "cmd0" : "");
  };
  const mark = (i) => {
    at = (i + hits.length) % hits.length;
    [...box.children].forEach((c, j) => (c.classList.toggle("on", j === at), c.setAttribute("aria-selected", j === at)));
    box.children[at].scrollIntoView({ block: "nearest" });
    q.setAttribute("aria-activedescendant", "cmd" + at);
  };
  const run = (x, page) => {
    if (!x) return;
    d.close();
    if (!x.g) return x.go();
    page || !x.g.installed ? openGame(x.g.id) : play(x.g.id);
  };
  q.oninput = draw;
  d.onkeydown = (e) => {
    e.stopPropagation();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") hits.length && mark(at + (e.key === "ArrowDown" ? 1 : -1)), e.preventDefault();
    else if (e.key === "Enter") e.preventDefault(), run(hits[at], e.ctrlKey || e.metaKey);
    else if (e.key.toLowerCase() === "k" && (e.ctrlKey || e.metaKey)) e.preventDefault(), d.close();
  };
  box.onclick = (e) => e.target.closest("[data-i]") && run(hits[+e.target.closest("[data-i]").dataset.i], e.ctrlKey || e.metaKey);
  d.onmousedown = (e) => e.target === d && d.close();
  d.onclose = () => d.remove();
  document.body.append(d);
  d.showModal();
  draw();
  q.focus();
}
/* ---------- shortcuts (?) ---------- */
function showKeys() {
  const K = [["Ctrl|K", "Command bar: play a game, open a page, find a setting"], ["/", "Search your library"], ["?", "This list"], ["Ctrl|Z", "Undo the last change"], ["↑|↓|←|→", "Move between games"], ["Enter", "Open the game; on its page, play it"], ["Right-click", "Quick menu for a game (or the Menu key)"], ["Ctrl|click", "Select several games; Shift-click picks a range"], ["Esc", "Close or go back"], ["F11", "Full screen (app window)"], ["Ctrl|+|−", "Zoom (app window)"]];
  const P = [["D-pad", "Move"], ["A", "Open or press"], ["B", "Back"], ["X", "Pick a random game"], ["Y", "Search; on a game's page, favorite"], ["LB|RB", "Switch lists; on a game's page, switch tabs"], ["Start", "Couch mode"], ["Select", "Settings"], ["Select|Start", "In a game: overlay (hold)"], ["Select|RB", "While recording: mark a highlight (hold)"]];
  const t = (l) => `<div class="keys">${l.map(([k, d]) => `<span>${k.split("|").map((x) => `<kbd>${esc(x)}</kbd>`).join(" ")}</span><span>${d}</span>`).join("")}</div>`;
  modal(`<header><h3>Shortcuts</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body"><h5 style="margin:0 0 12px">Keyboard and mouse</h5>${t(K)}<h5 style="margin:24px 0 12px">Controller</h5>${t(P)}</div>`);
}
/* ---------- welcome: once, on a new install ---------- */
async function showWelcome() {
  const draw = async () => {
    const st = await api("/api/status").catch(() => ({})), em = await api("/api/emulators/health").catch(() => []);
    const box = $("#welc");
    if (!box) return;
    const L = S.games.filter((g) => !g.hidden && g.installed), n = {};
    L.forEach((g) => (n[g.store] = (n[g.store] || 0) + 1));
    const e = Object.entries(n).sort((a, b) => b[1] - a[1]), need = em.filter((x) => !x.ok && !x.info_only);
    box.innerHTML = `<p style="margin:0 0 12px">${st.scanning ? "Looking for your games…" : L.length ? `Found <b>${L.length} games</b> so far. Covers and info fill in by themselves.` : "No games found yet. Add the folder where you keep them, and they show up within seconds."}</p>
     ${e.length ? `<div class="welc">${e.slice(0, 8).map(([k, c]) => `<div><b>${c}</b><span>${esc(k)}</span></div>`).join("")}</div>` : ""}
     ${need.length ? `<div class="sec"><h5>Emulators to set up</h5><p style="margin:0 0 8px">${need.map((x) => `<b>${esc(x.name)}</b> <span style="color:var(--mute)">${esc((x.problems || []).join(", "))}</span>`).join("<br>")}</p><button class="btn sm primary" onclick="setupAllEmus(this)">Set up all emulators</button></div>` : ""}`;
    if (st.scanning || !L.length) setTimeout(async () => { if ($("#welc")) { await load(); draw(); } }, 3000);
  };
  modal(`<header><h3>Welcome to Gameshelf</h3><button class="btn ghost" onclick="endWelcome()" aria-label="Close">✕</button></header><div class="body"><div id="welc"><p class="hint">Looking for your games…</p></div>
   <h5 style="margin:6px 0 10px">Pick a look</h5>${themePicker()}
   <p class="hint" style="margin:14px 0 0"><kbd>Ctrl</kbd> <kbd>K</kbd> finds anything, <kbd>?</kbd> lists the shortcuts, and 🎮 opens couch mode for the TV.</p></div>
   <footer><button class="btn" onclick="endWelcome();openSetting('Add folder','Game folders')">＋ Add a game folder</button><button class="btn primary" onclick="endWelcome()">Start</button></footer>`);
  draw();
}
function endWelcome() {
  closeModal();
  S.settings.welcomed = true;
  api("/api/settings", { welcomed: true }).catch(() => {});
}

/* ---------- keyboard & controller ---------- */
function cols() {
  const g = $("#grid");
  return Math.max(1, getComputedStyle(g).gridTemplateColumns.split(" ").length);
}
function focusCard(i) {
  const c = document.querySelectorAll(".card");
  if (!c.length) return;
  i = Math.max(0, Math.min(c.length - 1, i));
  c[i].focus();
  c[i].scrollIntoView({ block: "nearest" });
}
function cardKey(e, el) {
  const i = +el.dataset.i;
  const m = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: cols(), ArrowUp: -cols() };
  if (m[e.key] !== undefined) {
    e.preventDefault();
    if (S.view.kind === "page" || (S.group && !isCouch())) return padMove(e.key.slice(5).toLowerCase());     // rows of different lengths
    if (i + m[e.key] < 0) return void ($("#main").scrollTop = 0);      // the first row: stay on this game
    focusCard(i + m[e.key]);
  } else if (e.key === "Enter" || (e.key === " " && S.sel)) {
    if (e.target !== el) return;      // Play has the focus, not the card
    e.preventDefault();
    cardClick(e, el);
  }
}
document.addEventListener("keydown", (e) => {
  const t = e.target;
  if ((e.key === "Enter" || e.key === " ") && t.matches && t.matches('[role="button"],[role="tab"]') && !t.matches("button")) {
    e.preventDefault();       // things that act like buttons work from the keyboard too
    return t.click();
  }
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    return openCommands();
  }
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z" && !typing) {
    e.preventDefault();
    return doUndo();
  }
  if (e.key === "?" && !typing) {
    e.preventDefault();
    return $("#modal").classList.contains("show") ? undefined : showKeys();
  }
  if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "TEXTAREA") {
    e.preventDefault();
    $("#q").focus();
  }
  if (e.key === "Escape") {
    if ($(".moremenu.show")) closeMore();
    else if ($("#modal").classList.contains("show")) tryClose();
    else if ($("#side").classList.contains("open")) toggleDrawer(false);
    else if (S.sel) stopSelect();
    else if ($("#detail").classList.contains("show")) closeDetail();
    else if (S.q || $("#q").value) {
      $("#q").value = S.q = "";
      renderGrid();
    }
  }
  if (
    e.key === "Enter" &&
    $("#detail").classList.contains("show") &&
    !$("#modal").classList.contains("show") &&
    S.cur &&
    document.activeElement === document.body
  )
    play(S.cur.id);
});
let padPrev = {},
  padWasActive = false;
const runKey = () =>
  (S.running || [])
    .map((r) => r.id)
    .sort()
    .join("|");
function padActive() {
  return document.hasFocus() && !document.hidden && (!(S.running && S.running.length) || S.padOverride === runKey());
}
/* ---------- controller: D-pad / stick navigation on every page, dialog and setting ---------- */
const padMenu = () => $(".ctx");
const padDialog = () => [...document.querySelectorAll("dialog[open]")].pop();      // a question, or the command bar
const PADSEL =
  "button:not([disabled]),a[href],input:not([type=hidden]):not([disabled]),select:not([disabled]),textarea,.card,.nav,.tab,[onclick]";
function padRoot() {
  if (padMenu()) return padMenu();
  if (padDialog()) return padDialog();
  return $("#modal").classList.contains("show")
    ? $("#modal")
    : $("#detail").classList.contains("show")
      ? $("#detail")
      : document.body;
}
function padTargets() {
  const root = padRoot();
  return [...root.querySelectorAll(PADSEL)].filter((el) => {
    // the Play button on a card isn't a stop of its own. Asking where it is would also lay out every card that's off
    // screen, one by one: seconds for each press in a big library
    if (el.parentElement.closest(".card")) return false;
    if (root === document.body && el.closest("#detail,#modal")) return false;
    if (el.matches("[onclick]") && el.querySelector(PADSEL) && !el.matches(".card,.nav,.tab,.chip,button"))
      return false; // a clickable row with buttons inside: use the buttons
    const r = el.getBoundingClientRect();
    return r.width > 3 && r.height > 3 && el.offsetParent !== null && getComputedStyle(el).visibility !== "hidden";
  });
}
function padFocus(el) {
  if (!el) return;
  document.querySelectorAll(".padfocus").forEach((x) => x.classList.remove("padfocus"));
  el.classList.add("padfocus");
  if (!el.matches("button,a,input,select,textarea") && !el.hasAttribute("tabindex")) el.tabIndex = -1;
  el.focus({ preventScroll: true });
  el.scrollIntoView({ block: "nearest", inline: "nearest", behavior: lessMotion() ? "auto" : "smooth" });
}
function padMove(dir) {
  const all = padTargets();
  let cur = document.activeElement;
  if (!cur || !all.includes(cur)) {
    const first =
      padRoot() === document.body
        ? document.querySelector(".card") || all.find((e) => e.closest("#grid")) || all[0]
        : all.find((e) => e.matches(".btn.primary")) || all[0];
    return padFocus(first);
  }
  const c = cur.getBoundingClientRect(),
    cx = c.left + c.width / 2,
    cy = c.top + c.height / 2;
  let best = null,
    bs = 1e9;
  for (const el of all) {
    if (el === cur || el.contains(cur) || cur.contains(el)) continue;
    const r = el.getBoundingClientRect(),
      x = r.left + r.width / 2,
      y = r.top + r.height / 2,
      dx = x - cx,
      dy = y - cy;
    let main, cross;
    if (dir === "right") {
      if (r.left < c.right - 6) continue;
      main = r.left - c.right;
      cross = Math.abs(dy);
    } else if (dir === "left") {
      if (r.right > c.left + 6) continue;
      main = c.left - r.right;
      cross = Math.abs(dy);
    } else if (dir === "down") {
      if (r.top < c.bottom - 6) continue;
      main = r.top - c.bottom;
      cross = Math.abs(dx);
    } else {
      if (r.bottom > c.top + 6) continue;
      main = c.top - r.bottom;
      cross = Math.abs(dx);
    }
    const s = Math.max(0, main) + cross * 2.5;
    if (s < bs) {
      bs = s;
      best = el;
    }
  }
  if (best) padFocus(best);
  else if (dir === "up" && padRoot() === document.body) {
    $("#main").scrollTop = 0;
  }
}
function padPress() {
  const el = document.activeElement;
  if (!el || el === document.body || !padRoot().contains(el)) return padMove("down");      // nothing highlighted here yet: highlight something first
  if (el.classList.contains("card")) return S.sel ? pickCard(el) : openGame(el.dataset.id);
  if (el.tagName === "SELECT") {
    el.selectedIndex = (el.selectedIndex + 1) % el.options.length;
    el.dispatchEvent(new Event("change", { bubbles: true }));
    toast(el.options[el.selectedIndex].text);
    return;
  }
  if (el.tagName === "INPUT" && /checkbox|radio/.test(el.type)) return el.click();
  if (el.tagName === "INPUT" && el.type === "range") {
    const v = +el.value + (+el.step || 1) * 5;
    el.value = v > +el.max ? el.min : v;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    return;
  }
  if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
    el.focus();
    if (S.deck) toast("Press STEAM + X for the keyboard");
    return;
  }
  el.click();
}
function padBack() {
  if (padMenu()) return closeCtx(true);
  if (padDialog()) return padDialog().close("");
  if ($("#modal").classList.contains("show")) return tryClose();
  if ($("#detail").classList.contains("show")) return closeDetail();
  if (document.activeElement && /^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName))
    return document.activeElement.blur();
  if (viewKey(S.view) !== viewKey(startView())) return goHome();
}
function padScroll(dy) {
  const box = $("#modal").classList.contains("show")
    ? $("#modal .body") || $("#modal")
    : $("#detail").classList.contains("show")
      ? $("#detail")
      : $("#main");
  if (box) box.scrollTop += dy;
}
let padRep = {};
const padCentered = {};
let padOn = false;
function pad() {
  requestAnimationFrame(pad);          // first, so one bad press can never stop the controller for good
  try {
    padTick();
  } catch (e) {
    console.error(e);
  }
}
function padTick() {
  // with several controllers, the one used last (a receiver can report one that's switched off)
  const p = [...(navigator.getGamepads ? navigator.getGamepads() : [])].filter((x) => x && (!window.GSPad || GSPad.read(x)))
    .reduce((a, b) => (a && a.timestamp >= b.timestamp ? a : b), null);
  const active = padActive();
  if (p && !active) {
    padWasActive = false;
  }
  const read = () => {
    // the controller in the standard layout (also ones the browser doesn't recognise, via padmap.js)
    const q = (window.GSPad && GSPad.read(p)) || { buttons: [], axes: [] };
    const b = (i) => !!q.buttons[i];
    // a stick only counts once it has rested in the middle: some pads (8BitDo) report 1.0 until first moved
    const c = (padCentered[p.index] = padCentered[p.index] || []);
    (q.axes || []).forEach((v, i) => { if (Math.abs(v) < 0.3) c[i] = true; });
    const ax = (q.axes || []).map((v, i) => (c[i] ? v : 0));
    return {
      a: b(0),
      b: b(1),
      x: b(2),
      y: b(3),
      lb: b(4),
      rb: b(5),
      select: b(8),
      start: b(9),
      up: b(12) || ax[1] < -0.6,
      down: b(13) || ax[1] > 0.6,
      left: b(14) || ax[0] < -0.6,
      right: b(15) || ax[0] > 0.6,
      ry: Math.abs(ax[3] || 0) > 0.25 ? ax[3] : 0,
    };
  };
  if (p && active && !padWasActive) {
    padPrev = read();
    padWasActive = true;
    return;
  }
  if (p && active) {
    const st = read(),
      was = padPrev,
      now = performance.now();
    padPrev = st;
    const hit = (k) => st[k] && !was[k];
    const rep = (k) => {
      if (!st[k]) {
        padRep[k] = 0;
        return false;
      }
      if (!was[k]) {
        padRep[k] = now + 380;
        return true;
      }
      if (now >= padRep[k]) {
        padRep[k] = now + 110;
        return true;
      }
      return false;
    };
    const couch = document.body.classList.contains("couch"),
      det = $("#detail").classList.contains("show"),
      mod = $("#modal").classList.contains("show") || !!padDialog();
    for (const d of ["up", "down", "left", "right"])
      if (rep(d)) {
        if (couch && !det && !mod) {
          const cur =
            document.activeElement && document.activeElement.classList.contains("card")
              ? +document.activeElement.dataset.i
              : -1;
          ({
            right: () => focusCard(cur + 1),
            left: () => focusCard(cur - 1),
            down: () => focusCard(cur < 0 ? 0 : cur + cols()),
            up: () => (cur < 0 ? focusCard(0) : cur >= cols() && focusCard(cur - cols())),
          })[d]();
        } else padMove(d);
      }
    if (Object.keys(st).some((k) => k !== "ry" && hit(k))) S.byPad = true;
    if (hit("a")) padPress();
    if (hit("b")) padBack();
    if (hit("y")) {
      if (det && S.cur && !mod) flag("favorite", S.cur.favorite ? 0 : 1);
      else if (!mod) {
        $("#q").focus();
        toast(S.deck ? "Search — STEAM + X opens the keyboard" : "Search");
      }
    }
    if (hit("x") && !det && !mod) randomPick();
    if (hit("lb") && !mod) det ? stepGameTab(-1) : couchStep(-1);
    if (hit("rb") && !mod) det ? stepGameTab(1) : couchStep(1);
    if (hit("start") && !mod) toggleCouch();
    if (hit("select") && !mod) openSettings();
    if (st.ry) padScroll(st.ry * 22);
  }
}
window.addEventListener("gamepadconnected", () => {
  toast("Controller connected");
  if (!padOn) pad();          // once: each time it reconnects would scroll faster
  padOn = true;
});
document.addEventListener("keydown", (e) => {
  // arrow keys / Enter / Esc work the same way (Steam's keyboard templates, or a keyboard)
  const t = e.target;
  if ((/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) && e.key !== "Escape") || t.classList.contains("card")) return;
  const k = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" }[e.key];
  if (
    k &&
    !document.body.classList.contains("couch") &&
    (document.querySelector(".padfocus") || e.target === document.body)
  ) {
    e.preventDefault();
    padMove(k);
  } else if (e.key === "Enter" && document.querySelector(".padfocus") === t && !t.matches("button,a,input")) {
    e.preventDefault();
    padPress();
  }
});
for (const k of ["mousedown", "keydown"]) document.addEventListener(k, () => (S.byPad = false), true);
document.addEventListener("mousedown", () =>
  document.querySelectorAll(".padfocus").forEach((x) => x.classList.remove("padfocus")),
);

/* ---------- boot ---------- */
$("#q").addEventListener("input", (e) => {
  S.q = e.target.value;
  if (S.view.kind === "page") {
    if (!S.q.trim()) return;
    setView({ kind: "all" });
  } else renderGrid();
});
$("#sort").value = S.sort;
$("#sort").onchange = (e) => {
  if (S.view.kind === "page") setView({ kind: "all" });
  setSort(e.target.value, false);
};
$("#group").onchange = (e) => setGroup(e.target.value);
const sz = localStorage.getItem("gs_size");
if (sz) {
  $("#size").value = sz;
  document.documentElement.style.setProperty("--card", sz + "px");
}
$("#size").oninput = (e) => {
  document.documentElement.style.setProperty("--card", e.target.value + "px");
  localStorage.setItem("gs_size", e.target.value);
};
$("#size").onchange = () => {
  _cardPx = 0;          // bigger or smaller cards: covers in the matching size once you let go of the slider
  renderGrid();
};
/* This PC has no picture tool (Pillow, ImageMagick or ffmpeg): the window makes the small cover copies itself,
   a few at a time while nothing else is happening, and Gameshelf keeps them for the library and couch mode. */
async function makeThumbs() {
  try {
    const need = cardPx() * (window.devicePixelRatio || 1);
    const w = need <= 240 ? 240 : need <= 360 ? 360 : need <= 480 ? 480 : 640;
    const { todo } = await api("/api/thumbs/todo?w=" + w);
    for (const t of todo) {
      await new Promise((r) => (window.requestIdleCallback ? requestIdleCallback(r, { timeout: 3000 }) : setTimeout(r, 200)));
      const r = await fetch("/img?id=" + encodeURIComponent(t.id) + "&k=cover");
      if (!r.ok) continue;
      const full = await createImageBitmap(await r.blob());
      const ww = Math.min(t.w, full.width), hh = Math.round((full.height * ww) / full.width);
      const c = document.createElement("canvas");
      c.width = ww;
      c.height = hh;
      const ctx = c.getContext("2d");
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(full, 0, 0, ww, hh);
      full.close();
      const jpg = await new Promise((res) => c.toBlob(res, "image/jpeg", 0.82));
      const data = await new Promise((res) => {
        const fr = new FileReader();
        fr.onload = () => res(String(fr.result).split(",")[1]);
        fr.readAsDataURL(jpg);
      });
      await api("/api/thumb", { id: t.id, w: t.w, data });
    }
    if (todo.length) setTimeout(makeThumbs, 4000);
  } catch (e) {
    setTimeout(makeThumbs, 60000);
  }
}
setTimeout(makeThumbs, 8000);
{
  const qs = new URLSearchParams(location.search);
  // couch mode is its own living-room page now (the Steam Deck keeps the compact one)
  if (qs.get("couch") && !qs.get("deck") && !qs.get("oldcouch") && !/Valve|SteamOS|Steam Deck/i.test(navigator.userAgent)) location.replace("/couch");
  else if (qs.get("couch")) document.body.classList.add("couch");
}
S.deck = !!new URLSearchParams(location.search).get("deck") || /Valve|SteamOS|Steam Deck/i.test(navigator.userAgent);
if (S.deck) document.body.classList.add("deck");
S._place = 0;
api("/api/settings").then((x) => {
  S.settings = x;
  const v = startView();
  if (S.view.kind === "all") (S.view = v), ($("#vtitle").textContent = v.label);
}).catch(() => {}).then(load).then(() => {
  // a new install (its first scan was under an hour ago): say hello once
  if (S.settings && !S.settings.welcomed && !isCouch() && Date.now() / 1000 - (S.settings.library_created || Date.now() / 1000) < 3600 && !new URLSearchParams(location.search).get("game")) showWelcome();
  api("/api/update/auto", {}).catch(() => {});
  poll();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) api("/api/update/auto", {}).catch(() => {});
  });
  api("/api/wishlist")
    .then((w) => {
      S.wishN = w.length;
      renderSide();
    })
    .catch(() => {});
  loadProfiles();
  if (document.body.classList.contains("couch")) setTimeout(() => focusCard(0), 300);
  const want = new URLSearchParams(location.search).get("game");      // "Open in full Gameshelf" from couch mode
  if (want) openGame(want).then((ok) => ok && focusPlay());
});
setInterval(poll, 3000);
