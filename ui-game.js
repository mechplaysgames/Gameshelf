/* Gameshelf: a game's page: its tabs, settings, saves, patches, launch history, disc check, achievements and screenshots. */
/* ---------- detail ---------- */
/* Drawing a game's page again keeps the button or field you were on, and what you were typing in it. */
const ZONES = ".actions,.stars,.gtabs,.facts,.sec";
const zoneKey = (z) => (z.matches(".sec") ? (z.closest(".gpanel")?.dataset.p || "") + ":" + (z.id || (z.querySelector("h5") || {}).textContent) : z.className);
const does = (el) => (el.getAttribute("onclick") || "").split("(")[0];      // a button in the same place may do something else now
function focusSpot(el) {
  const d = $("#detail");
  if (!el || el === d || !d.contains(el)) return null;
  const z = el.closest(ZONES), text = /^(INPUT|TEXTAREA)$/.test(el.tagName) && !/checkbox|radio|range/.test(el.type);
  return { id: el.id, does: does(el), zone: z && zoneKey(z), tag: el.tagName, i: [...(z || d).querySelectorAll(el.tagName)].indexOf(el), pad: el.classList.contains("padfocus"),
    text: text && el.value !== el.defaultValue ? el.value : null, sel: text ? [el.selectionStart, el.selectionEnd] : null };
}
function findSpot(s) {
  const d = $("#detail"), z = s.zone ? [...d.querySelectorAll(ZONES)].find((x) => zoneKey(x) === s.zone) : d;
  const l = z ? [...z.querySelectorAll(s.tag)] : [];
  const el = (s.id && document.getElementById(s.id)) || l[Math.min(s.i, l.length - 1)];
  // it's gone (or in the ⋯ More menu, which has closed): somewhere close by that doesn't start anything
  return el && does(el) === s.does && el.offsetParent !== null && !el.disabled ? el : s.zone === "actions" ? $("#morebtn") : d.querySelector('.gtabs [aria-selected="true"]');
}
function keepFocus(draw) {
  const at = focusSpot(document.activeElement), from = focusSpot(S._modalFrom);
  draw();
  if (from && (S._modalFrom = findSpot(from)) && from.pad) S._modalFrom.classList.add("padfocus");          // where closing the window on top goes back to
  const el = at && findSpot(at);
  if (!el) return;
  if (el.tagName === at.tag && at.text !== null && el.value !== at.text) {
    el.value = at.text;
    if (el.id === "notes") typeNotes();
  }
  if (at.pad) el.classList.add("padfocus");
  if (at.pad && !el.matches("button,a,input,select,textarea")) el.tabIndex = -1;
  el.focus({ preventScroll: true });
  if (at.sel && el.setSelectionRange && el.tagName === at.tag) el.setSelectionRange(...at.sel);
}
/* opened with a controller: Play is highlighted, so A plays */
function focusPlay() {
  if (!$("#modal").classList.contains("show") && !padDialog()) padFocus($("#detail .actions .play") || $("#detail .actions button"));
}
async function openGame(id) {
  const turn = (S._turn = (S._turn || 0) + 1);
  await saveNotes(true);          // before the page (and what you typed on it) is drawn again
  const [g] = await Promise.all([api("/api/game?id=" + encodeURIComponent(id)),
    S.obsProfiles ? null : api("/api/obs").then((o) => (S.obsProfiles = o.profiles)).catch(() => (S.obsProfiles = [])),
    S.protons ? null : api("/api/protons").then((p) => (S.protons = p)).catch(() => (S.protons = [])),
    S.ctl && Date.now() - S.ctl.t < 30000 ? null : api("/api/controllers").then((c) => (S.ctl = { ...c, t: Date.now() })).catch(() => {})]);
  if (turn !== S._turn) return false;          // you opened another game, or went back, while this one loaded
  const d = $("#detail"),
    same = d.classList.contains("show") && S.cur && S.cur.id === id,       // refreshed after a change: stay where you are
    was = d.scrollTop;
  if (!same) S.gtab = "overview";
  S.cur = g;
  const hero = g.hero || g.header || g.cover || "";
  colorPage(g, d);
  const from = document.activeElement;
  if (!d.classList.contains("show")) S._cardFrom = from && from.closest(".card") ? { id: from.closest(".card").dataset.id, k: from.closest(".strip")?.dataset.k } : null;
  const draw = () => {
  d.innerHTML = `<div class="hero" style="background-image:url(&quot;${esc(hero)}&quot;)">
   <button class="btn back" onclick="closeDetail()">← Back</button>
   <div class="hcontent"><div class="hcover">${poster(g, "", 300)}</div><div style="flex:1;min-width:0">
    ${g.logo ? `<img class="hlogo" src="${esc(g.logo)}" data-t="${esc(g.title)}" onerror="logoFail(this)">` : `<h1 class="htitle">${esc(g.title)}</h1>`}
    <div class="hmeta"><span class="pill">${esc(g.store)}</span><span class="pill">${esc(g.platform)}</span>${g.discs ? `<span class="pill">${g.discs} discs</span>` : ""}${g.serial ? `<span class="pill">${esc(g.serial)}</span>` : ""}${(
      g.features || []
    )
      .filter((f) => FEAT[f])
      .map((f) => `<span class="pill">${FEAT[f]}</span>`)
      .join(
        "",
      )}${g.removed ? `<span class="pill" title="Not in your library any more. Its play time and status still count in your stats">Removed ${new Date(g.removed * 1000).toLocaleDateString()} · stats kept</span>` : ""}${g.auto_hidden && g.hidden && !g.removed ? '<span class="pill" title="Gameshelf hid this because it looks like a launcher or tool">Hidden automatically · not a game</span>' : ""}${g.project && g.project !== g.title ? `<span class="pill">Project: ${esc(g.project)}</span>` : ""}${g.original && g.original.title ? `<span class="pill">Plays: ${esc(g.original.title)}${g.original.multi ? " + more" : ""}${g.original.system ? " (" + esc(g.original.system.replace(/^[^-]+- /, "")) + ")" : ""}</span>` : ""}${
      g.genres
        ? g.genres
            .split(",")
            .slice(0, 3)
            .map((x) => `<span class="pill">${esc(x.trim())}</span>`)
            .join("")
        : ""
    }${g.release ? `<span class="pill">${esc(g.release)}</span>` : ""}</div>
    <div class="row" style="margin:-6px 0 14px">${stars(g)}</div>
    <div class="actions">${g.installed ? `<button class="btn primary play" onclick="play(${jsq(g.id)})">▶ Play</button><button class="btn" id="detailquit" style="display:${(S.running || []).some((r) => r.id === g.id && r.can_quit) ? "" : "none"}" title="Close the game if it froze or won't quit" onclick="forceQuit(${jsq(g.id)},this)">⏹ Force quit</button>` : g.source === "rom" || g.source === "folder" ? '<span class="pill">Not on this PC</span>' : g.source === "heroic" ? `<button class="btn primary play" onclick="heroicInstall(${jsq(g.id)})">⬇ Install with Heroic</button>` : `<button class="btn primary play" onclick="play(${jsq(g.id)})">Install in ${esc(g.store === "Steam" ? "Steam" : "Heroic")}</button>`}
     <button class="btn" onclick="flag('favorite',${g.favorite ? 0 : 1})">${g.favorite ? "★ Favorited" : "☆ Favorite"}</button>
     <button class="btn" onclick="openEdit()">✎ Edit</button>
     <span class="more"><button class="btn" id="morebtn" aria-haspopup="menu" aria-expanded="false" aria-label="More actions" onclick="toggleMore(event)">⋯ More</button>
     <div class="moremenu" role="menu" onclick="closeMore()">
     <button role="menuitem" onclick="openCovers()">🖼 Change cover</button>
     <button role="menuitem" onclick="planAdd(${jsq(g.id)})">📋 Add to plan</button>
     <button role="menuitem" class="kidshide" onclick="fixPlaytime({ id: ${jsq(g.id)} })">⏱ Correct play time</button>
     <button role="menuitem" onclick="refreshMeta()">↻ Refresh info</button>
     ${g.installed ? `<button role="menuitem" onclick="troubleshoot()">🩺 Troubleshoot</button>` : ""}
     <button role="menuitem" class="kidshide" onclick="${g.removed ? "removeGame(0)" : `flag('hidden',${g.hidden ? 0 : 1})`}">${g.removed ? "↩ Put back in library" : g.hidden ? "👁 Unhide" : "🚫 Hide"}</button>
     ${g.removed ? "" : `<button role="menuitem" class="kidshide" onclick="removeGame(1)">${REMOVE_LABEL}</button>`}
     ${g.can_erase ? `<button role="menuitem" class="kidshide" onclick="eraseGame()">🗑 Erase its stats too…</button>` : ""}
     ${g.installed && !["manual", "wine"].includes(g.source) ? `<button role="menuitem" class="kidshide" onclick="uninstallGame(${jsq(g.id)})">🗑 Uninstall…</button>` : ""}</div></span></div>
   </div></div></div>
   <div class="dbody"><div>${detailTabs(g)}</div>
   <div class="facts">${[
     ["Played", (g.versions || []).length > 1 && g.group_playtime > (g.playtime || 0) ? `${fmtTime(g.group_playtime)} (all versions)` : fmtTime(g.playtime)],
     ["Last played", ago(g.last_played)],
     ["Developer", g.developer],
     ["Publisher", g.publisher],
     ["Released", g.release],
     ["Source", g.store],
     [
       "Proton",
       g.launch && g.launch.type === "file" && /\.exe$/i.test(g.launch.file || "")
         ? g.proton
           ? "Pinned by you"
           : g.proton_auto && g.proton_auto.good
             ? "Auto · found a working version"
             : "Auto"
         : null,
     ],
     ["Size", g.size ? fmtBytes(g.size) : null],
     ["Location", g.path],
   ]
     .filter((x) => x[1])
     .map(([a, b]) => `<div class="fact"><span>${a}</span><span>${esc(b)}${a === "Played" ? ` <button class="mini kidshide" onclick="fixPlaytime({ id: ${jsq(g.id)} })" title="Correct play time" aria-label="Correct play time">✎</button>` : ""}</span></div>`)
     .join("")}<div id="xinfo"></div></div></div>`;
  d.classList.add("show");
  gameTab(S.gtab);
  d.scrollTop = same ? was : 0;
  };
  same ? keepFocus(draw) : draw();
  if (!same && S.byPad) focusPlay();
  if (!same) history.pushState({ g: id }, "");
  loadShots(id);
  loadAch(id);
  loadExtras(id);
  pcStat(id);
  if (g.steam_appid) loadNews(id);
  return true;
}
/* after a change: draw the page again, unless you've left it meanwhile */
const reopenGame = () => S.cur && openGame(S.cur.id);
function toggleMore(e) {
  e.stopPropagation();
  const m = $(".moremenu"),
    on = m.classList.toggle("show");
  $("#morebtn").setAttribute("aria-expanded", on);
  if (on) m.querySelector("button").focus();
}
function closeMore() {
  const m = $(".moremenu.show");
  if (!m) return;
  const at = document.activeElement, b = $("#morebtn");
  if (m.contains(S._modalFrom)) S._modalFrom = b;         // it opened a window: closing that comes back here
  if (m.contains(at)) at.classList.contains("padfocus") ? padFocus(b) : b.focus({ preventScroll: true });
  m.classList.remove("show");
  $("#morebtn").setAttribute("aria-expanded", "false");
}
document.addEventListener("click", (e) => e.target.closest(".more") || closeMore());
function closeDetail() {
  S._turn = (S._turn || 0) + 1;
  saveNotes();
  const d = $("#detail"), c = S._cardFrom, back = S.byPad && c && d.contains(document.activeElement);
  d.classList.remove("show");
  S.cur = null;
  if (back) padFocus([...document.querySelectorAll("#grid .card")].find((x) => x.dataset.id === c.id && x.closest(".strip")?.dataset.k === c.k));      // the controller goes on from the game it opened
}
window.onpopstate = () => {
  if ($("#modal").classList.contains("show")) closeModal();
  else closeDetail();
};
async function play(id) {
  try {
    S.running = [{ id, title: "" }];
    const r = await api("/api/launch", { id });
    toast(r.result === "already running" ? "Already running" : "Launching…");
    setTimeout(load, 1500);
  } catch (e) {
    S.running = [];
    toast(e.message + (/emulator/i.test(e.message) ? " (see ⚙ Settings → Emulators)" : ""), 1);
  }
}
async function setCtl(k, v) {
  try {
    await api("/api/game/update", { id: S.cur.id, [k]: v });
    toast(k === "controller_mode" ? "Controller mode saved: it applies the next time you start the game" : "Saved");
    await load();
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function setProton(v) {
  try {
    await api("/api/game/update", { id: S.cur.id, proton: v });
    toast(v ? "Proton set for this game" : "Back to automatic");
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function ownPrefix(btn) {
  btn.disabled = true;
  btn.textContent = "Copying…";
  try {
    const r = await api("/api/game/own_prefix", { id: S.cur.id });
    toast("This game now has its own Wine prefix");
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
    btn.textContent = "Give it its own";
  }
}
async function saveRecord() {
  if (!S.cur) return;
  const on = $("#rec_on").checked;
  try {
    if (on && !S.obsProfiles) {
      const o = await api("/api/obs");
      S.obsProfiles = o.profiles;
      if (!o.installed) return toast("OBS isn't installed", 1);
    }
    await api("/api/game/record", { id: S.cur.id, on, profile: $("#rec_profile") ? $("#rec_profile").value : "", series: $("#rec_series") ? $("#rec_series").value : "" });
    toast(on ? "Recording switched on for this game" : "Recording switched off");
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function emuSettings() {
  const box = $("#emuset");
  if (!box || !S.cur) return;
  box.innerHTML = '<h5>Emulator settings</h5><p class="hint">Reading…</p>';
  let r;
  try {
    r = await api("/api/game/emu?id=" + encodeURIComponent(S.cur.id));
  } catch (e) {
    box.innerHTML = `<h5>Emulator settings</h5><p class="hint">${esc(e.message)}</p>`;
    return;
  }
  if (!r.ok) {
    box.innerHTML = `<h5>Emulator settings${r.emu ? " · " + esc(r.emu) : ""}</h5><p class="hint">${esc(r.why)}</p>`;
    return;
  }
  const label = (opts, v) => (opts.find((o) => o[0] === v) || [v, v])[1];
  const rows = r.settings
    .map((s) => `<label class="f"><span>${esc(s.label)}</span><select class="in" data-k="${s.key}" data-was="${esc(s.value ?? "")}">
      <option value="">Default${s.default ? " (" + esc(label(s.options, s.default)) + ")" : ""}</option>
      ${s.options.map(([v, l]) => `<option value="${esc(v)}" ${s.value === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`)
    .join("");
  const patches = r.patches.length
    ? `<h5 style="margin-top:10px">Patches</h5>${r.patches.map((p) => `<label class="row" style="gap:8px;align-items:flex-start;margin:4px 0" title="${esc(p.notes)}"><input type="checkbox" data-p="${esc(p.id)}" data-was="${p.on ? 1 : 0}" ${p.on ? "checked" : ""}><span>${esc(p.name)}${p.notes ? `<br><small style="color:var(--mute)">${esc(p.notes.slice(0, 140))}</small>` : ""}</span></label>`).join("")}`
    : r.emu === "RPCS3" ? '<p class="hint">RPCS3 has no patches for this version of the game.</p>' : "";
  const ds = r.enabled_patches.length ? `<p class="hint">Patches turned on in DuckStation: ${r.enabled_patches.map(esc).join(", ")}</p>` : "";
  box.innerHTML = `<h5>Emulator settings · ${esc(r.emu)}</h5><p class="hint" style="margin:0 0 6px">${esc(r.serial)}${r.crc ? " · " + esc(r.crc) : ""} · ${r.custom ? "this game has its own settings" : "uses your " + esc(r.emu) + " defaults"}</p>
    ${rows}${ds}${patches}<div class="row" style="margin-top:8px"><button class="btn sm primary" onclick="saveEmuSettings(this)">Save</button><small style="color:var(--mute)">“Default” follows what's set in ${esc(r.emu)} itself.</small></div>`;
}
async function saveEmuSettings(btn) {
  const changes = {}, patches = {};
  document.querySelectorAll("#emuset select[data-k]").forEach((s) => {
    if (s.value !== s.dataset.was) changes[s.dataset.k] = s.value === "" ? null : s.value;
  });
  document.querySelectorAll("#emuset input[data-p]").forEach((c) => {
    if (c.checked !== (c.dataset.was === "1")) patches[c.dataset.p] = c.checked;
  });
  if (!Object.keys(changes).length && !Object.keys(patches).length) return toast("Nothing changed");
  btn.disabled = true;
  try {
    await api("/api/game/emu", { id: S.cur.id, changes, patches });
    toast("Saved: it applies the next time you start the game");
    emuSettings();
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}
async function forceQuit(id, btn) {
  if (!id) return;
  if (btn && !btn.dataset.armed) {          // first press: ask; second press within 4 s: do it
    btn.dataset.armed = "1";
    const was = btn.textContent;
    btn.textContent = "Press again to force quit";
    btn.classList.add("danger");
    setTimeout(() => { if (btn.dataset.armed === "1") { delete btn.dataset.armed; btn.textContent = was; btn.classList.remove("danger"); } }, 4000);
    return;
  }
  if (btn) { btn.dataset.armed = "2"; btn.disabled = true; btn.textContent = "Closing…"; }
  try {
    const r = await api("/api/game/stop", { id });
    toast(r.result === "stopped" ? "Game closed" : r.result === "not running" ? "It already closed" : "Couldn't close it completely", r.result === "still running");
  } catch (e) {
    toast(e.message, 1);
  }
  if (btn) { delete btn.dataset.armed; btn.disabled = false; btn.textContent = "⏹ Force quit"; btn.classList.remove("danger"); }
  poll();
}
async function flag(k, v) {
  const undo = undoable([S.cur.id]);
  await api("/api/game/flag", { id: S.cur.id, [k]: v });
  await load();
  reopenGame();
  toast(k === "hidden" ? (v ? "Hidden from your library" : "Back in your library") : v ? "Added to favorites" : "Removed from favorites", 0, undo);
}
async function refreshMeta() {
  await api("/api/game/refresh", { id: S.cur.id });
  toast("Searching for info and artwork…");
  pollCur();
}
async function uninstallGame(id) {
  const g = S.games.find((x) => x.id === id) || S.cur;
  try {
    const p = await api("/api/game/uninstall", { id, ask: true });
    if (p.how === "no") return toast(p.why, 1);
    if (p.how === "store") {
      if (!confirm(`Uninstall ${g.title}?\n\nThis opens ${p.store}, which does the uninstalling. Your play time, notes and favorites stay in Gameshelf.`)) return;
      return toast((await api("/api/game/uninstall", { id })).message);
    }
    const what = p.shortcuts.length
      ? p.shortcuts.map((s) => `${s.path}\nThis is only a shortcut. The game itself stays in ${s.to}`).join("\n")
      : p.paths.slice(0, 6).join("\n") + (p.paths.length > 6 ? `\n…and ${p.paths.length - 6} more` : "");
    const saves = p.folder_game && !p.shortcuts.length ? "\n\nSome games keep their saves in their own folder. Those go with it." : "";
    let permanent = !p.trash;
    if (!confirm(`${permanent ? "Delete" : "Uninstall"} ${g.title}?\n\n${permanent ? "This PC has no Trash, so this is deleted for good" : "Moved to the Trash"}${p.bytes ? `, ${fmtBytes(p.bytes)}` : ""}:\n${what}${saves}\n\nYour play time, notes and favorites stay in Gameshelf.`)) return;
    toast("Uninstalling…");
    let r = await api("/api/game/uninstall", { id, paths: p.paths, permanent });
    if (r.no_trash) {
      if (!confirm(`That drive has no Trash. Delete ${g.title} for good?\n\n${what}\n\nThis can't be undone.`)) return toast("Nothing was removed");
      r = await api("/api/game/uninstall", { id, paths: p.paths, permanent: true });
    }
    toast(r.message);
    closeDetail();
    load();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function removeGame(on) {
  await quick([S.cur.id], { removed: on }, on ? REMOVED_MSG : "Back in your library");
  on ? closeDetail() : reopenGame();
}
async function eraseGame() {
  if (!confirm(`Erase ${S.cur.title} from Gameshelf for good?\n\nIts play time, status, notes and history go too, for every profile, and no longer count in your stats. Your files aren't touched.\n\nThis can't be undone.`)) return;
  try {
    await api("/api/game/delete", { id: S.cur.id });
    closeDetail();
    await load();
    toast("Erased");
  } catch (e) {
    toast(e.message, 1);
  }
}
function pollCur(n = 0) {
  const id = S.cur && S.cur.id;
  if (!id || n > 20) return;
  setTimeout(async () => {
    const g = await api("/api/game?id=" + encodeURIComponent(id));
    if (g.meta === "pending") return pollCur(n + 1);
    await load();
    if (S.cur && S.cur.id === id) openGame(id);
  }, 2500);
}

/* every other game, filled in when you go to the box: with thousands of games it's most of the page */
function verChoices() {
  const l = $("#verlist"), mine = new Set([S.cur.id, ...(S.cur.versions || []).map((v) => v.id)]);
  if (!l.children.length) l.innerHTML = S.games.filter((x) => !x.hidden && !mine.has(x.id)).map((x) => `<option value="${esc(verOption(x))}">`).join("");
}
const verOption = (x) => `${x.title} — ${x.platform && x.platform !== "PC" ? x.platform : x.store}`;
async function linkVersion(label) {
  const x = S.games.find((y) => verOption(y) === label), g = S.cur;
  if (!x || !g) return;
  $("#verpick").value = "";
  try {
    await api("/api/game/link", { id: g.id, other: x.id });
    toast(`Linked: ${x.title} is now a version of ${g.title}`);
    await load();
    reopenGame();
  } catch (e) {
    toast(e.message, true);
  }
}
async function unlinkVersion(id) {
  try {
    await api("/api/game/unlink", { id });
    toast("Shown as a separate game now");
    await load();
    reopenGame();
  } catch (e) {
    toast(e.message, true);
  }
}
function detailExtras(g) {
  const vs = g.versions || [];
  const vers = `<div class="sec"><h5>Versions</h5>${
    vs.length > 1
      ? vs.map((v) => `<div class="ver"><span>${esc(v.label)}${v.id === g.id ? ' <small style="color:var(--mute)">· showing</small>' : ""}${v.playtime ? ` <small style="color:var(--mute)">· ${fmtTime(v.playtime)}</small>` : ""}</span><span class="row">${v.id !== g.id ? `<button class="btn sm" onclick="openGame(${jsq(v.id)})">Details</button><button class="btn sm ghost" title="Show it as a separate game" onclick="unlinkVersion(${jsq(v.id)})">Not the same game</button>` : ""}${v.installed ? `<button class="btn sm primary" onclick="play(${jsq(v.id)})">▶ Play</button>` : ""}</span></div>`).join("") +
        `<p class="hint" style="margin:6px 0">Played across all versions: <b>${fmtTime(g.group_playtime || 0)}</b></p>`
      : '<p class="hint" style="margin:0 0 6px">Only this copy. Own it somewhere else too (another store, a ROM, a PC port)? Link it here.</p>'
  }<div class="row"><input class="in" style="flex:1;padding:5px 9px" list="verlist" id="verpick" placeholder="+ Link another version of this game…" onfocus="verChoices()" onchange="linkVersion(this.value)">
    <datalist id="verlist"></datalist></div></div>`;
  const st = `<div class="sec"><h5>Status & collections</h5><div class="row" style="flex-wrap:wrap"><select class="btn sm" onchange="setMeta({status:this.value})"><option value="">No status</option>${STATUSES.map(([k, l]) => `<option value="${k}" ${g.status === k ? "selected" : ""}>${l}</option>`).join("")}</select>
    <div class="chips">${(g.collections || []).map((c, i) => `<span class="chipx">${esc(c)}<button aria-label="Remove from ${esc(c)}" onclick="dropColl(${i})">✕</button></span>`).join("")}
    <input class="in" style="width:170px;padding:5px 9px" list="colls" placeholder="+ Add to collection" onkeydown="if(event.key==='Enter'&&this.value.trim())addColl(this)"></div></div>
    <datalist id="colls">${[...new Set(S.games.flatMap((x) => x.collections || []))].map((c) => `<option value="${esc(c)}">`).join("")}</datalist></div>`;
  const upd = g.gh_repo
    ? `<div class="sec"><h5>Updates · ${esc(g.gh_repo)}</h5><div class="row"><span style="flex:1">${g.gh_latest ? (g.gh_latest !== g.gh_tag ? `<b style="color:var(--ok)">${esc(g.gh_latest)} is available</b>${g.gh_tag ? ` (you have ${esc(g.gh_tag)})` : ""}` : `Up to date (${esc(g.gh_tag)})`) : "Not checked yet"}</span>
    <button class="btn sm" onclick="projCheck()">Check</button>${g.gh_latest && g.gh_latest !== g.gh_tag ? '<button class="btn sm primary" onclick="projInstall()">Update now</button>' : ""}</div></div>`
    : "";
  const autoBk = (!S.settings || S.settings.backup_before_launch !== false) && g.backup !== false;
  const saves =
    g.save_vault
      ? `<div class="sec" id="vaultsec"><h5>Saves</h5><div class="row"><span style="flex:1;color:var(--mute)">${autoBk ? "Backed up before each launch · the last 10 versions are kept" : "Automatic backups off for this game"}</span>
    <button class="btn sm" onclick="vaultBackup(this)">Back up now</button><button class="btn sm" onclick="vaultShow()">Restore…</button></div><div id="vaultlist"></div></div>`
      : g.source !== "rom"
      ? `<div class="sec"><h5>Saves</h5><div class="row"><span id="pcstat" style="flex:1;color:var(--mute)">${S.tools && S.tools.ludusavi ? (S.pcstat && S.pcstat.id === g.id ? pcStatus(S.pcstat, autoBk) : "Checking…") : "Not backed up yet: save backups for PC games use Ludusavi, which isn't installed"}</span>
    ${S.tools && S.tools.ludusavi ? `<button class="btn sm" onclick="backup(false)">Back up now</button><button class="btn sm" onclick="pcSaves()">Restore…</button>` : `<button class="btn sm primary" onclick="installLudusavi(this)">Install Ludusavi (~10 MB)</button>`}</div><div id="pcsaves"></div></div>`
      : "";
  const emu = g.emu_settings
    ? `<div class="sec" id="emuset"><h5>Emulator settings</h5><p class="hint" style="margin:0 0 6px">This game's own settings in its emulator: resolution, picture shape${g.emu_settings === "ps3" ? ", patches, sound accuracy" : ""} and more.</p><button class="btn sm" onclick="emuSettings()">⚙ Show settings</button></div>`
    : "";
  const rc = g.record || {};
  const recs = (g.recordings || []).map((r, i) => `<br><small style="color:var(--mute)">${esc(r.file.split("/").pop())} · ${new Date(r.time * 1000).toLocaleDateString()}${r.minutes ? " · " + fmtTime(r.minutes) : ""}</small>${r.chapters ? ` <button class="btn sm ghost" onclick="copyText(S.cur.recordings[${i}].chapters,'Chapters copied: paste them into the video description')">Copy ${r.chapters.split("\n").length - 1} highlights</button>` : ""}`).join("");
  const rec = `<div class="sec" id="recsec"><h5>Recording</h5>
    <label class="row" style="gap:8px"><input type="checkbox" id="rec_on" ${rc.on ? "checked" : ""} onchange="saveRecord()"><span>🔴 Record with OBS whenever I play this</span></label>
    <div class="row" style="flex-wrap:wrap;margin-top:6px;${rc.on ? "" : "display:none"}" id="rec_more">
      <select class="btn sm" id="rec_profile" onchange="saveRecord()"><option value="">OBS's current profile</option>${(S.obsProfiles || []).map((p) => `<option ${rc.profile === p ? "selected" : ""}>${esc(p)}</option>`).join("")}</select>
      <input class="in" style="flex:1;min-width:220px;padding:5px 9px" id="rec_series" value="${esc(rc.series || "")}" placeholder="Series name: ${esc(g.title)}" onchange="saveRecord()">
    </div>
    ${rc.on ? `<p class="hint" style="margin:6px 0 0">Saved to Videos/${esc(g.title)}/ as “${esc(rc.series || g.title)} - Part N”. OBS starts by itself if it isn't open. While recording, hold <b>Select + RB</b> for a moment to mark a highlight: you get them as YouTube chapters afterwards.</p>` : ""}${recs ? `<p style="margin:6px 0 0"><small>Recorded:</small>${recs}</p>` : ""}</div>`;
  const wp = g.wine_prefix;
  const autoName = g.proton_auto && g.proton_auto.good ? ((S.protons || []).find((p) => p.value === g.proton_auto.good) || { name: g.proton_auto.good }).name : "";
  const wine = wp
    ? `<div class="sec" id="winesec"><h5>Windows compatibility</h5>
      <label class="f"><span>Proton</span><select class="in" onchange="setProton(this.value)"><option value="">Automatic${autoName ? " — using " + esc(autoName) : " — picks the best one"}</option>${(S.protons || []).map((p) => `<option value="${esc(p.value)}" ${g.proton === p.value ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
      <p class="hint" style="margin:-4px 0 10px">“GE-Proton (latest)” keeps itself up to date. Automatic tries the next version by itself if the game crashes at startup.</p>
      <div class="row"><span style="flex:1">Wine setup: ${wp.custom ? "the prefix you picked" : wp.shared ? "shared with your other Windows games" : "its own, separate from other games"}<br><small style="color:var(--mute)">${esc(wp.path)}</small></span>${wp.shared ? `<button class="btn sm" title="Copies the shared prefix, so saves and settings come along. Fixes and installs for this game then stop affecting the others." onclick="ownPrefix(this)">Give it its own</button>` : ""}</div></div>`
    : "";
  const CS = { full: ["🎮", "Full controller support", ""], partial: ["◐", "Partial controller support", "Some menus or features may need a mouse or keyboard."],
    none: ["⌨", "Keyboard and mouse only", "Play it with a keyboard and mouse, or map your controller to keys with Steam Input."] };
  const cs = CS[g.controller] || ["?", "Controller support unknown", "Gameshelf couldn't find out yet."];
  const pads = (S.ctl && S.ctl.controllers) || [];
  const real = pads.filter((c) => !c.virtual), copy = pads.some((c) => c.virtual);
  const isWin = !!g.wine_prefix;
  const ctl = `<div class="sec" id="ctlsec"><h5>Controller</h5>
    <div class="row"><span style="font-size:22px">${cs[0]}</span><span style="flex:1"><b>${cs[1]}</b>${cs[2] ? `<br><small style="color:var(--mute)">${cs[2]}</small>` : ""}</span>
      <select class="in" style="max-width:190px" title="Correct it if Gameshelf got it wrong" onchange="setCtl('controller_support', this.value)">
        <option value="">As detected</option><option value="full" ${g.features_manual && g.features_manual.controller === true ? "selected" : ""}>Works with a controller</option>
        <option value="none" ${g.features_manual && g.features_manual.controller === false ? "selected" : ""}>Keyboard & mouse only</option></select></div>
    ${isWin ? `<label class="f" style="margin-top:10px"><span>Controller mode</span><select class="in" onchange="setCtl('controller_mode', this.value)">${Object.entries((S.ctl && S.ctl.modes) || { auto: "Automatic" }).map(([k, v]) => `<option value="${k}" ${(g.controller_mode || "auto") === k ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>
      <p class="hint" style="margin:-4px 0 6px">Automatic works for most games. Xbox: for games that only understand Xbox controllers. PlayStation: PlayStation button prompts, light bar and haptics. DualShock 4 mode: for games that know the PS4 pad but not the DualSense. Steam's layout: uses Steam's copy of your controller and its key mappings.</p>` : ""}
    <small style="color:var(--mute)">${real.length ? "Connected: " + real.map((c) => esc(c.name)).join(", ") + (copy ? " · Steam's copy of your controller is hidden from games Gameshelf starts, so presses don't count twice" : "") : "No controller connected right now."}</small></div>`;
  return { vers, upd, st, ctl, rec, emu, wine, saves };
}
const GTABS = [["overview", "Overview"], ["settings", "Settings"], ["saves", "Saves & recordings"], ["history", "History"]];
function detailTabs(g) {
  const x = detailExtras(g);
  const newer = g.gh_latest && g.gh_latest !== g.gh_tag;
  const failed = g.last_exit && (g.last_exit.why || (g.last_exit.code && g.last_exit.seconds < 60));
  const panel = (k, h) => `<div class="gpanel" role="tabpanel" data-p="${k}">${h}</div>`;
  const text = g.description ? `<p>${esc(g.description)}</p>` : `<p style="color:var(--mute)">${g.meta === "pending" ? "Looking up info for this game…" : "No description yet. Use ✎ Edit to add one, or ⋯ More → Refresh info to search again."}</p>`;
  const notes = `<div class="sec"><h5>Notes</h5><textarea class="in" id="notes" style="min-height:70px" placeholder="Where you left off, codes, tips…" data-id="${esc(g.id)}" oninput="typeNotes()" onblur="saveNotes()">${esc(g.notes || "")}</textarea></div>`;
  return `<div class="gtabs" role="tablist">${GTABS.map(([k, l]) => `<button role="tab" data-t="${k}" onclick="gameTab('${k}')">${l}${k === "history" && failed ? '<span class="dotn" style="background:#ff5d5d" title="The last launch failed"></span>' : ""}</button>`).join("")}</div>
   ${panel("overview", (failed ? lastExitLine(g) : "") + (newer ? x.upd : "") + text + x.st + notes + x.vers + '<div id="ach"></div><div id="shots"></div><div id="news"></div>')}
   ${panel("settings", x.ctl + x.emu + x.wine + patchSec(g) + discSec(g) + (newer ? "" : x.upd))}
   ${panel("saves", x.rec + (x.saves || '<p class="hint">This game keeps its saves inside its emulator, which Gameshelf doesn\'t back up yet.</p>'))}
   ${panel("history", (failed ? "" : lastExitLine(g)) + launchHistory(g))}`;
}
/* ---------- ROM patches ---------- */
const patchSec = (g) => g.source === "rom" ? `<div class="sec" id="patchsec"><h5>Patches</h5><div class="row"><span style="flex:1;color:var(--mute)">Add a translation or fix (IPS, BPS, UPS, PPF or xdelta). It's applied to a copy; this game stays as it is.</span><button class="btn sm" onclick="pickPatch(this)">Apply a patch…</button></div></div>` : "";
function pickPatch(btn) {
  const inp = document.createElement("input"), id = S.cur.id;
  inp.type = "file";
  inp.accept = ".ips,.bps,.ups,.ppf,.xdelta,.xdelta3,.vcdiff";
  inp.onchange = async () => {
    const f = inp.files[0];
    if (!f) return;
    btn.disabled = true;
    btn.textContent = "Patching…";
    try {
      const r = await fetch("/api/game/patch", { method: "POST", headers: { "X-Token": TOKEN, "X-Game": encodeURIComponent(id), "X-Filename": encodeURIComponent(f.name) }, body: f });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || "Error " + r.status);
      toast(`Made ${j.file}. It shows up in your library in a moment`);
      setTimeout(load, 3000);
    } catch (e) {
      toast(e.message, 1);
    }
    btn.disabled = false;
    btn.textContent = "Apply a patch…";
  };
  inp.click();
}
function gameTab(k) {
  S.gtab = k;
  document.querySelectorAll(".gtabs button").forEach((b) => b.setAttribute("aria-selected", b.dataset.t === k));
  document.querySelectorAll(".gpanel").forEach((p) => p.classList.toggle("show", p.dataset.p === k));
}
function stepGameTab(d) {
  const i = GTABS.findIndex((x) => x[0] === S.gtab);
  gameTab(GTABS[(i + d + GTABS.length) % GTABS.length][0]);
}
/* ---------- a game's page takes its accent colour from its own artwork ---------- */
const PAGE_COLORS = new Map();
function setPageColor(d, c) {
  for (const [k, v] of [["--accent", c && c[0]], ["--accent2", c && c[1]]]) v ? d.style.setProperty(k, v) : d.style.removeProperty(k);
}
async function colorPage(g, d) {
  const ui = (S.settings && S.settings.ui) || {};
  const url = [g.cover, g.hero].find((u) => /^\/img\?/.test(u || ""));      // pictures kept on this PC (others can't be read)
  if (!url || ui.colors === false || document.documentElement.dataset.theme === "contrast") return setPageColor(d, null);
  if (!PAGE_COLORS.has(url)) PAGE_COLORS.set(url, mainColor(coverUrl(url, 120)).catch(() => null));
  const c = await PAGE_COLORS.get(url);
  if (S.cur && S.cur.id === g.id) setPageColor(d, c);
}
async function mainColor(url) {
  const im = new Image();
  im.src = url;
  await im.decode();
  const c = document.createElement("canvas");
  c.width = 40;
  c.height = 60;
  const x = c.getContext("2d", { willReadFrequently: true });
  x.drawImage(im, 0, 0, 40, 60);
  const px = x.getImageData(0, 0, 40, 60).data, hues = new Array(24).fill(0), sat = new Array(24).fill(0);
  for (let i = 0; i < px.length; i += 4) {
    const r = px[i] / 255, gr = px[i + 1] / 255, b = px[i + 2] / 255, mx = Math.max(r, gr, b), mn = Math.min(r, gr, b), dl = mx - mn;
    if (dl < 0.18 || mx < 0.25) continue;                        // greys and near-blacks say nothing
    const h = (mx === r ? ((gr - b) / dl + 6) % 6 : mx === gr ? (b - r) / dl + 2 : (r - gr) / dl + 4) * 4;
    hues[Math.floor(h) % 24] += dl * mx;
    sat[Math.floor(h) % 24] += 1;
  }
  const top = hues.indexOf(Math.max(...hues));
  if (sat[top] < 70) return null;                                // hardly any colour: keep the theme's
  const h = top * 15 + 7;
  return [`hsl(${h} 82% ${h > 215 && h < 295 ? 74 : 66}%)`, `hsl(${h} 90% 82%)`];              // bright enough for the dark text on buttons
}
/* one after the other: you can type the next name while the last one is being saved */
function addColl(box) {
  const id = S.cur.id, name = box.value.trim();
  box.value = "";
  S._adding = (S._adding || Promise.resolve()).then(async () => {
    await quick([id], { collection: name }, `Added to ${name}`);
    if (S.cur && S.cur.id === id) await reopenGame();
  }).catch((e) => toast(e.message, 1));
}
function dropColl(i) {
  const c = [...(S.cur.collections || [])];
  c.splice(i, 1);
  setMeta({ collections: c });
}
async function setMeta(b) {
  const undo = "status" in b || "collections" in b ? undoable([S.cur.id]) : null;
  try {
    await api("/api/game/meta", { id: S.cur.id, ...b });
    await load();
    reopenGame();
    if (undo) toast("status" in b ? (b.status ? `Marked as ${b.status}` : "Status removed") : "Collections changed", 0, undo);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function projCheck() {
  toast("Checking for updates…");
  try {
    const r = await api("/api/game/project", { id: S.cur.id });
    toast(
      r.repo
        ? r.update
          ? `${r.latest} is available`
          : `Up to date (${r.latest || "no releases"})`
        : "No GitHub project set — add one in ✎ Edit → Launch",
    );
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function projInstall() {
  if (!confirm("Download and install the update? The current version is backed up first.")) return;
  toast("Updating… this can take a minute");
  try {
    const r = await api("/api/game/project", { id: S.cur.id, install: true });
    toast(r.message);
    await load();
    reopenGame();
  } catch (e) {
    toast(e.message, 1);
  }
}
async function vaultShow() {
  const box = $("#vaultlist");
  if (!box) return;
  box.innerHTML = '<p class="hint" style="margin:8px 0 0">Loading backups…</p>';
  try {
    const v = await api("/api/game/vault?id=" + encodeURIComponent(S.cur.id));
    vaultRender(v);
  } catch (e) {
    box.innerHTML = `<p class="hint" style="margin:8px 0 0">${esc(e.message)}</p>`;
  }
}
function vaultRender(v) {
  const box = $("#vaultlist");
  if (!box) return;
  const own = v.own && v.own.length
    ? `This game's saves: ${v.own.map(esc).join(", ")}`
    : "Gameshelf hasn't seen this game's saves yet. After you've saved in it once, they're recognised.";
  const rows = (v.snapshots || [])
    .map((s) => `<div class="row" style="margin-top:6px"><span style="flex:1">${new Date(s.time * 1000).toLocaleString()} <small style="color:var(--mute)">· ${esc(s.label)} · ${fmtBytes(s.size)}</small></span><button class="btn sm" onclick="vaultRestore('${esc(s.id)}')">Put back</button></div>`)
    .join("");
  box.innerHTML = `<p class="hint" style="margin:8px 0 0">${own}</p>${rows || '<p class="hint" style="margin:6px 0 0">No backups yet — one is made the next time you play.</p>'}<p class="hint" style="margin:6px 0 0">Kept in ${esc(v.folder || "")}</p>`;
}
async function vaultBackup(btn) {
  btn.disabled = true;
  try {
    const r = await api("/api/game/vault", { id: S.cur.id, action: "backup" });
    toast(r.message);
    if ($("#vaultlist") && $("#vaultlist").innerHTML) vaultRender(r);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
async function vaultRestore(snap) {
  try {
    let everything = false;
    let p = await api("/api/game/vault", { id: S.cur.id, action: "plan", snap });
    if (!p.put_back.length && !p.remove.length) {
      if (!confirm("Gameshelf doesn't know which of these saves are this game's yet.\n\nPut back EVERYTHING in this backup? That includes other games' saves on the same memory cards, which go back to how they were then too.")) return;
      everything = true;
      p = await api("/api/game/vault", { id: S.cur.id, action: "plan", snap, everything });
    }
    const lines = [
      ...p.put_back.map((x) => "• put back: " + x),
      ...p.remove.map((x) => "• take away (it didn't exist yet then): " + x),
    ];
    const warn = p.shared.length ? `\n\n⚠ ${p.shared.join(", ")} ${p.shared.length > 1 ? "are shared memory cards" : "is a shared memory card"}: other games' saves on it go back to how they were then too.` : "";
    if (!confirm(`Put these saves back?\n\n${lines.join("\n")}${warn}\n\nYour current saves are backed up first, so you can undo this.`)) return;
    toast("Putting saves back…");
    const r = await api("/api/game/vault", { id: S.cur.id, action: "restore", snap, everything });
    toast(r.message);
    vaultRender(r);
  } catch (e) {
    toast(e.message, 1);
  }
}
/* what's true about a PC game's backups: S.pcstat = {id, last, known, empty} from /api/game/saves */
function pcStatus(s, auto) {
  const last = s.last ? `Last backup: ${ago(s.last).toLowerCase()}` : "";
  if (s.known === false) return last ? `${last}. Ludusavi doesn't know this game, so there won't be new ones` : "Not backed up: Ludusavi doesn't know this game";
  if (!auto) return "Automatic backups off for this game" + (last ? ` · ${last.toLowerCase()}` : "");
  if (last) return `${last} · a new one is made before you play if something changed`;
  if (s.empty) return "Not backed up yet: Ludusavi found no saves for this game";
  if (s.known === null) return "Couldn't ask Ludusavi about this game. Try again later";
  return "No backup yet: one is made the next time you press Play";
}
async function pcStat(id) {
  if (!$("#pcstat") || !(S.tools && S.tools.ludusavi)) return;
  let s;
  try {
    s = { id, ...(await api("/api/game/saves?id=" + encodeURIComponent(id))) };
  } catch (e) {
    s = { id, last: 0, known: null };
  }
  if (!S.cur || S.cur.id !== id || !$("#pcstat")) return;
  S.pcstat = s;
  $("#pcstat").textContent = pcStatus(s, (!S.settings || S.settings.backup_before_launch !== false) && S.cur.backup !== false);
}
async function pcSaves() {
  const box = $("#pcsaves"), id = S.cur.id;
  box.innerHTML = '<p class="hint" style="margin:8px 0 0">Loading backups…</p>';
  try {
    const l = await api("/api/game/backups?id=" + encodeURIComponent(id));
    if (!S.cur || S.cur.id !== id) return;
    box.innerHTML = l.length
      ? l.map((b, i) => `<div class="row" style="margin-top:6px"><span style="flex:1">${new Date(b.time * 1000).toLocaleString()}${i ? "" : ' <small style="color:var(--mute)">· newest</small>'}${b.game ? ` <small style="color:var(--mute)">· backed up as “${esc(b.game)}”</small>` : ""}</span><button class="btn sm" onclick="pcRestore(${jsq(b.id)},${b.time},this,${jsq(b.game || "")})">Put back</button></div>`).join("") + '<p class="hint" style="margin:8px 0 0">Your saves from just before are backed up first, so you can undo this.</p>'
      : '<p class="hint" style="margin:8px 0 0">No backups of this game yet. One is made each time you start it, if Ludusavi knows where it keeps its saves.</p>';
  } catch (e) {
    box.innerHTML = `<p class="hint" style="margin:8px 0 0">${esc(e.message)}</p>`;
  }
}
async function pcRestore(backup, time, btn, game) {
  if (!confirm(`Put back the saves from ${new Date(time * 1000).toLocaleString()}?\n\nThe saves you have now are backed up first.`)) return;
  btn.disabled = true;
  btn.textContent = "Restoring…";
  try {
    toast((await api("/api/game/backup", { id: S.cur.id, backup, game })).message);
  } catch (e) {
    toast(e.message, 1);
  }
  if (!S.cur) return;
  pcSaves();
  pcStat(S.cur.id);
}
async function backup(restore) {
  toast("Backing up…");
  try {
    const r = await api("/api/game/backup", { id: S.cur.id, restore });
    toast(r.message);
  } catch (e) {
    toast(e.message, 1);
  }
  if (S.cur) pcStat(S.cur.id);
}
function randomPick() {
  const pool = S.games.filter((g) => g.primary && g.installed && !g.hidden);
  const back = pool.filter((g) => g.status === "backlog");
  const src = back.length ? back : pool;
  if (!src.length) return toast("No installed games yet");
  const g = src[Math.floor(Math.random() * src.length)];
  modal(`<header><h3>🎲 How about…</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body" style="display:flex;gap:20px;align-items:center">
   <div style="width:160px;flex:none" class="poster">${poster(g, "", 160)}</div><div><h2 style="margin:0 0 6px">${esc(g.title)}</h2><p style="color:var(--mute);margin:0 0 14px">${esc(g.store)} · ${esc(g.platform)}${g.playtime ? ` · ${fmtTime(g.playtime)} played` : " · never played"}</p>
   <p class="hint">${back.length ? "Picked from your backlog." : "Picked from all installed games. Mark games as Backlog to pick from those."}</p>
   <div class="row" style="flex-wrap:wrap"><span class="csub">Or: I've got</span>${[1, 2, 4, 8].map((h) => `<button class="btn sm" onclick="timePick(${h})">${h >= 8 ? "all evening" : h + " hr" + (h > 1 ? "s" : "")}</button>`).join("")}</div></div></div>
   <footer><button class="btn" onclick="randomPick()">🎲 Another</button><button class="btn" onclick="closeModal();openGame(${jsq(g.id)})">Details</button><button class="btn primary" onclick="closeModal();play(${jsq(g.id)})">▶ Play</button></footer>`);
}
function perfBlock(g) {
  const p = g.perf || {},
    t = S.tools || {},
    d = (S.settings && S.settings.perf_defaults) || {};
  const on = (k) => ((p[k] !== undefined ? p[k] : d[k]) ? "checked" : "");
  const cb = (k, l, ok) =>
    `<label class="toggle" style="padding:4px 0;${ok ? "" : "opacity:.45"}"><input type="checkbox" id="pf_${k}" ${on(k)} ${ok ? "" : "disabled"}> ${l}</label>`;
  return `<div class="sec"><h5>Performance</h5><div class="grid2">${cb("mangohud", "MangoHud (FPS overlay)", t.mangohud)}${cb("gamemode", "GameMode (CPU boost)", t.gamemode)}${cb("gamescope", "Gamescope (fullscreen wrapper)", t.gamescope)}${cb("fsr", "FSR upscaling (needs Gamescope)", t.gamescope)}${cb("hdr", "HDR", true)}</div>
   <label class="toggle" style="padding:4px 0;${t.mangohud ? "" : "opacity:.45"}"><input type="checkbox" id="pf_live" ${(p.live ?? d.live) !== false ? "checked" : ""} ${t.mangohud ? "" : "disabled"}> Change the FPS limit and MangoHud while playing: hold Select + Start</label>
   <p class="hint" style="margin:0">This loads MangoHud with the game, hidden. Switch it off if the game has trouble with that.</p>
   ${t.gamemode ? "" : '<p class="hint" style="margin:4px 0 0">GameMode isn\'t installed on this PC, so that switch can\'t do anything.</p>'}
   <p class="hint" style="margin:4px 0 0">HDR works best with Gamescope on. Without it, Windows games use Proton's Wayland mode, which can stop Sunshine and the Steam overlay from getting controller input.</p>
   ${
     S.deck
       ? `<div class="row" style="margin-top:8px;flex-wrap:wrap"><span class="csub">Frame-rate limit (saves battery):</span>${[
           ["", "Off"],
           [30, "30"],
           [40, "40"],
           [45, "45"],
           [60, "60"],
         ]
           .map(
             ([v, l]) =>
               `<button type="button" class="btn sm" onclick="$('#pf_fps').value='${v}';toast('${v ? v + " FPS" : "No limit"} — click Save')">${l}</button>`,
           )
           .join("")}</div>`
       : ""
   }
   <div class="row" style="margin-top:8px"><label class="f" style="flex:1;margin:0"><span>FPS limit</span><input class="in" id="pf_fps" type="number" min="0" placeholder="${d.fps_cap && !g.save_vault && g.source !== "rom" ? "Default (" + d.fps_cap + ")" : "Off"}" value="${p.fps_cap === 0 ? 0 : p.fps_cap || ""}"></label>
   <label class="f" style="flex:1;margin:0"><span>Output size (Gamescope)</span><input class="in" id="pf_res" placeholder="e.g. 2560x1440" value="${p.width ? p.width + "x" + p.height : ""}"></label>
   <label class="f" style="flex:1;margin:0"><span>Render size (for FSR)</span><input class="in" id="pf_rres" placeholder="e.g. 1920x1080" value="${p.render_width ? p.render_width + "x" + p.render_height : ""}"></label></div></div>`;
}
function readPerf() {
  if (!$("#pf_mangohud")) return null;
  const r = (x) => {
    const m = (x || "").match(/(\d+)\s*[x×]\s*(\d+)/);
    return m ? [+m[1], +m[2]] : [null, null];
  };
  const [w, h] = r($("#pf_res").value),
    [rw, rh] = r($("#pf_rres").value);
  return {
    mangohud: $("#pf_mangohud").checked,
    gamemode: $("#pf_gamemode").checked,
    gamescope: $("#pf_gamescope").checked,
    fsr: $("#pf_fsr").checked,
    hdr: $("#pf_hdr").checked,
    live: $("#pf_live").checked,
    fps_cap: $("#pf_fps").value === "" ? null : +$("#pf_fps").value,      // empty: the default; 0: no limit
    width: w,
    height: h,
    render_width: rw,
    render_height: rh,
  };
}
/* ---------- couch mode ---------- */
function couchViews() {
  const v = [
    { kind: "all", label: "All games" },
    { kind: "recent", label: "Recently played" },
    { kind: "fav", label: "★ Favorites" },
  ];
  STATUSES.forEach(([k, l]) => {
    if (S.games.some((g) => g.status === k)) v.push({ kind: "status", val: k, label: l });
  });
  [...new Set(S.games.filter((g) => g.installed && !g.hidden).map((g) => g.platform))]
    .sort()
    .forEach((p) => v.push({ kind: "platform", val: p, label: p }));
  return v;
}
function renderCouchNav() {
  if (!document.body.classList.contains("couch")) return;
  const v = couchViews();
  $("#couchnav").innerHTML = v
    .map((x) => `<span class="${S.view.kind === x.kind && S.view.val === x.val ? "on" : ""}">${esc(x.label)}</span>`)
    .join("");
}
function couchStep(d) {
  const v = couchViews();
  let i = v.findIndex((x) => x.kind === S.view.kind && x.val === S.view.val);
  i = (i + d + v.length) % v.length;
  setView(v[i]);
  renderCouchNav();
  setTimeout(() => focusCard(0), 50);
}
function toggleCouch(on) {
  on = on === undefined ? !document.body.classList.contains("couch") : on;
  if (on && !S.deck && !new URLSearchParams(location.search).get("oldcouch")) return (location.href = "/couch");   // the living-room view
  document.body.classList.toggle("couch", on);
  if (on) {
    document.documentElement.requestFullscreen && document.documentElement.requestFullscreen().catch(() => {});
    renderCouchNav();
    setTimeout(() => focusCard(0), 100);
  } else if (document.fullscreenElement) document.exitFullscreen();
}
/* ---------- 1.3: debug info, screenshots, health ---------- */
async function copyDebug(id) {
  try {
    const r = await api("/api/debug" + (id ? "?id=" + encodeURIComponent(id) : ""));
    try {
      await navigator.clipboard.writeText(r.text);
      toast("Debug info copied — paste it to Claude");
    } catch (_) {
      modal(
        `<header><h3>Debug info</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body"><p class="hint">Copy this and paste it to Claude:</p><textarea class="in" style="min-height:360px;font:12px monospace">${esc(r.text)}</textarea></div>`,
      );
    }
  } catch (e) {
    toast(e.message, 1);
  }
}
async function showLog(id) {
  const r = await api("/api/debug?id=" + encodeURIComponent(id));
  modal(
    `<header><h3>Last launch details</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body"><pre style="white-space:pre-wrap;font:12px/1.5 monospace;background:var(--bg);padding:12px;border-radius:9px;max-height:calc(60vh / var(--z,1));overflow:auto">${esc(r.text)}</pre></div><footer><button class="btn" onclick="copyDebug(${jsq(id)})">Copy</button><button class="btn primary" onclick="closeModal()">Close</button></footer>`,
  );
}
function lastExitLine(g) {
  const x = g.last_exit;
  if (!x) return "";
  const bad = x.code && x.seconds < 60;
  const w = x.why;
  const why = w
    ? `<div style="margin:8px 0 4px"><b>${esc(w.why)}</b><br><span style="color:var(--mute)">${esc(w.fix)}</span>${w.line ? `<pre style="white-space:pre-wrap;font-size:12px;margin:6px 0 0;opacity:.8">${esc(w.line)}</pre>` : ""}</div>
       <div class="row" style="margin-bottom:6px"><button class="btn sm primary" onclick="play(${jsq(g.id)})">↻ Launch again</button>${w.retry_proton ? `<button class="btn sm" onclick="gameTab('settings');document.querySelector('#winesec')?.scrollIntoView()" title="Automatic already moves on to the next Proton version on the next launch">Choose a Proton version…</button>` : ""}</div>`
    : "";
  return `<div class="sec" style="${bad ? "border-color:#ff5d5d80" : ""}"><h5>${w ? "⚠ Didn't start" : "Last launch"}</h5>${why}<div class="row"><span style="flex:1">${bad ? `Closed with error ${x.code} after ${x.seconds}s` : `Ran for ${fmtTime(Math.round(x.seconds / 60)) || "under a minute"}`} · ${ago(x.time)}</span><button class="btn sm" onclick="showLog(${jsq(g.id)})">Show log</button><button class="btn sm" onclick="copyDebug(${jsq(g.id)})">Copy debug info</button></div></div>`;
}
function launchHistory(g) {
  const l = g.launches || [];
  if (!l.length) return `<p class="hint">${g.last_exit ? "" : "Nothing yet. "}Each launch from Gameshelf is listed here, with its log.</p>`;
  const how = (x) => (x.forced ? "Force quit" : x.why ? esc(x.why) : x.code ? `Ended with error ${x.code}` : "Closed normally");
  return `<div class="sec hist"><h5>${l.length === 1 ? "Launches" : `The last ${l.length} launches`}</h5>${l
    .map((x) => `<div class="row"><span style="flex:1">${new Date(x.start * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} · ${x.seconds < 60 ? x.seconds + " s" : fmtTime(Math.round(x.seconds / 60))}<br><small style="color:var(--mute)">${how(x)}${x.proton ? " · " + esc(x.proton) : ""}</small></span><button class="btn sm ghost" onclick="showOldLog(${jsq(g.id)},${x.start})">Log</button></div>`)
    .join("")}</div>`;
}
async function showOldLog(id, t) {
  try {
    const r = await api(`/api/game/log?id=${encodeURIComponent(id)}&t=${t}`);
    S._log = r.text;
    modal(`<header><h3>Log from ${new Date(t * 1000).toLocaleString()}</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body"><pre class="logbox">${esc(r.text)}</pre></div><footer><button class="btn" onclick="copyText(S._log,'Log copied')">Copy</button><button class="btn primary" onclick="closeModal()">Close</button></footer>`);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function copyText(t, msg) {
  try {
    await navigator.clipboard.writeText(t);
    toast(msg);
  } catch (e) {
    toast("Couldn't copy it", 1);
  }
}
/* ---------- disc check ---------- */
const DISC = { good: ["✅", "Verified copy"], intact: ["👍", "Nothing missing"], bad: ["⛔", "Problem found"], unknown: ["❔", "Can't tell"], error: ["⚠️", "Not checked"] };
function discSec(g) {
  if (!g.emu_settings) return "";
  const r = g.disc_check,
    d = r && DISC[r.state];
  return `<div class="sec" id="discsec"><h5>Disc check</h5><div class="row"><span style="flex:1">${d ? `${d[0]} <b>${d[1]}</b> · ${ago(r.time)}<br><small style="color:var(--mute);white-space:pre-line">${esc(r.text)}</small>` : `<span style="color:var(--mute)">${g.emu_settings === "ps3" ? "Check that nothing is missing from this copy." : "Compare this copy with Redump's list of verified discs. Takes up to a minute or two."}</span>`}</span>
    <button class="btn sm" onclick="checkDisc(${jsq(g.id)},this)">${d ? "Check again" : "Check"}</button></div></div>`;
}
async function checkDisc(id, btn) {
  btn.disabled = true;
  try {
    await api("/api/discs/check", { ids: [id] });
    for (;;) {
      const r = await api("/api/discs");
      if (r.now.id !== id && !r.waiting) break;
      btn.textContent = r.now.id === id && r.now.total ? `${Math.min(99, Math.floor((100 * r.now.done) / r.now.total))}%` : r.now.id === id ? "Checking…" : "Waiting…";
      await new Promise((f) => setTimeout(f, 800));
    }
  } catch (e) {
    toast(e.message, 1);
  }
  if (S.cur && S.cur.id === id) openGame(id);
}
async function pageDiscs() {
  const r = await api("/api/discs");
  const busy = !!r.now.id;
  if (busy) setTimeout(() => S.view.kind === "page" && S.view.val === "discs" && !S.cur && renderPage(2), 1500);
  const done = r.games.filter((g) => g.result).length;
  return `<p class="csub" style="margin:0 0 14px;white-space:normal">Finds bad and incomplete copies of your PlayStation games. PS1 and PS2 discs are compared with Redump's list of verified discs. PS3 games are only checked for missing parts, because copies that play in RPCS3 are decrypted and never match the originals. Nothing is changed.</p>
   <div class="sec"><div class="row"><span style="flex:1">${busy ? `Checking <b>${esc(r.now.title || "…")}</b>${r.now.total ? ` · ${Math.min(99, Math.floor((100 * r.now.done) / r.now.total))}%` : ""} · ${r.waiting} waiting` : `${done} of ${r.games.length} games checked`}</span>
   ${busy ? `<button class="btn" onclick="api('/api/discs/stop',{}).then(()=>setTimeout(()=>renderPage(2),500))">Stop</button>` : `<button class="btn primary" onclick="api('/api/discs/check',{all:true}).then(()=>setTimeout(()=>renderPage(2),400))" ${r.games.length ? "" : "disabled"}>Check all</button>`}</div>
   ${busy ? "" : '<p class="hint" style="margin:8px 0 0">Every disc is read in full, so a big library can take an hour or more. It runs in the background.</p>'}</div>
   ${r.games.map((g) => { const x = g.result, d = x && DISC[x.state]; return `<div class="lrow" style="grid-template-columns:28px 1fr auto;padding:8px 0"><span>${d ? d[0] : "·"}</span><div style="min-width:0"><b style="font-weight:600">${esc(g.title)}</b> <small style="color:var(--mute)">${esc(g.platform)}</small><div class="csub" style="white-space:pre-line">${x ? esc(x.text) : "Not checked yet"}</div></div><button class="btn sm ghost" onclick="openGame(${jsq(g.id)})">Open</button></div>`; }).join("") || '<div class="empty">No PS1, PS2 or PS3 games found.</div>'}`;
}
/* ---------- achievements ---------- */
const achPct = (g) => (g.ach_total ? Math.floor((100 * g.ach_got) / g.ach_total) : 0);
const achDone = (g) => g.ach_total > 0 && g.ach_got >= g.ach_total;
const achAlmost = (g) => g.ach_total >= 5 && !achDone(g) && achPct(g) >= 70;
async function loadAch(id) {
  try {
    const a = await api("/api/achievements?id=" + encodeURIComponent(id));
    const box = $("#ach");
    if (!box || !S.cur || S.cur.id !== id) return;
    if (!a.total) {
      box.innerHTML = "";
      return;
    }
    S._ach = a;
    renderAch(false);
  } catch (e) {}
}
function renderAch(all) {
  const a = S._ach,
    box = $("#ach");
  if (!a || !box) return;
  const pct = Math.floor((100 * a.got) / a.total);
  const items = [...a.list.filter((x) => x.unlocked).sort((x, y) => y.time - x.time), ...a.list.filter((x) => !x.unlocked)];
  const show = all ? items : items.slice(0, 8);
  const row = (x) => {
    const secret = x.hidden && !x.unlocked;
    return `<div class="achrow ${x.unlocked ? "" : "locked"}">${x.icon ? `<img src="${esc(x.icon)}" loading="lazy" alt="" onerror="this.outerHTML='<span class=achph>🏆</span>'">` : '<span class="achph">🏆</span>'}
      <span style="flex:1;min-width:0"><b>${esc(secret ? "Hidden achievement" : x.name)}</b><small>${esc(secret ? "Keep playing to find out" : x.desc || "")}</small></span>
      <small class="achdate">${x.unlocked ? (x.time ? new Date(x.time * 1000).toLocaleDateString() : "Unlocked") : ""}</small></div>`;
  };
  box.innerHTML = `<div class="sec"><h5>Achievements · ${a.got} / ${a.total} (${pct}%)${a.url ? ` <a href="${esc(a.url)}" target="_blank" style="font-weight:400;color:var(--mute)">${esc(a.source)} ↗</a>` : ""}</h5>
    <div class="achbar"><span style="width:${pct}%"></span></div>${show.map(row).join("")}
    ${items.length > show.length ? `<button class="btn sm" style="margin-top:8px" onclick="renderAch(true)">Show all ${items.length}</button>` : ""}</div>`;
}
/* ---------- screenshots ---------- */
async function loadShots(id) {
  try {
    const s = await api("/api/screens?id=" + encodeURIComponent(id));
    const box = $("#shots");
    if (!box || !S.cur || S.cur.id !== id) return;
    box.innerHTML = s.length
      ? `<div class="sec"><h5>Screenshots · ${s.length}</h5><div class="shotgrid">${s
          .slice(0, 24)
          .map((x, i) => `<img src="${x.url}" loading="lazy" decoding="async" onclick="lightbox(${i})">`)
          .join("")}</div>${s.length > 24 ? `<button class="btn sm" style="margin-top:8px" onclick="openShotsPage()">See all ${s.length}</button>` : ""}</div>`
      : "";
    S._shots = s.map((x) => ({ ...x, id, title: S.cur.title }));
  } catch (e) {}
}
function lightbox(i) {
  const s = S._shots || [];
  if (!s.length) return;
  i = (i + s.length) % s.length;
  S._lb = i;
  const x = s[i];
  modal(`<div class="lb"><img src="${x.url}">
  <button class="btn lbnav" style="left:10px" onclick="lightbox(S._lb-1)" title="Previous (←)" aria-label="Previous (←)">‹</button><button class="btn lbnav" style="right:10px" onclick="lightbox(S._lb+1)" title="Next (→)" aria-label="Next (→)">›</button>
  <button class="btn" style="position:absolute;right:10px;top:10px" onclick="closeModal()" aria-label="Close">✕</button>
  <div class="lbbar"><span>${esc(x.title || "")} · ${x.t ? new Date(x.t * 1000).toLocaleString() : ""} · ${i + 1} / ${s.length}</span>
   <span class="row"><button class="btn sm" onclick="shotBackground()">Use as background</button><button class="btn sm" onclick="shotFolder()">Open folder</button></span></div></div>`);
  $("#sheet").style.width = "min(1280px,100%)";
}
document.addEventListener("keydown", (e) => {
  if ($("#modal").classList.contains("show") && $("#sheet .lb")) {
    if (e.key === "ArrowLeft") lightbox(S._lb - 1);
    if (e.key === "ArrowRight") lightbox(S._lb + 1);
  }
});
async function shotBackground() {
  const x = S._shots[S._lb];
  try {
    await api("/api/screens/background", { id: x.id, f: x.f });
    toast("Set as this game's background");
    if (S.cur && S.cur.id === x.id) openGame(x.id);
    load();
  } catch (e) {
    toast(e.message, 1);
  }
}
function shotFolder() {
  const x = S._shots[S._lb];
  api("/api/screens/folder", { id: x.id, f: x.f }).catch((e) => toast(e.message, 1));
}
function openShotsPage() {
  closeModal();
  setView({ kind: "page", val: "shots", label: "📷 Screenshots" });
}
async function pageShots() {
  const rows = await api("/api/screens_all");
  S._shotRows = rows;
  if (!rows.length)
    return `<div class="empty">No screenshots yet. Take some in a game with Steam (F12 / STEAM + R1), your emulator, or Print Screen - Gameshelf finds them and puts them with the game you were playing.</div>`;
  const total = rows.reduce((n, r) => n + r.shots.length, 0);
  return `<p class="csub" style="margin:0 0 14px">${total} screenshots from ${rows.length} game${rows.length > 1 ? "s" : ""}, newest first.</p>` +
    rows
      .map(
        (r, gi) => `<div class="sec"><h5><a href="#" onclick="event.preventDefault();openGame(${jsq(r.id)})">${esc(r.title)}</a> · ${r.shots.length}</h5>
      <div class="shotgrid">${r.shots
        .slice(0, 18)
        .map((x, i) => `<img src="${x.url}" loading="lazy" decoding="async" onclick="pageLightbox(${gi},${i})">`)
        .join("")}</div>${r.shots.length > 18 ? `<button class="btn sm" style="margin-top:8px" onclick="pageLightbox(${gi},18)">+ ${r.shots.length - 18} more</button>` : ""}</div>`,
      )
      .join("");
}
function pageLightbox(gi, i) {
  const r = S._shotRows[gi];
  S._shots = r.shots.map((x) => ({ ...x, id: r.id, title: r.title }));
  lightbox(i);
}
async function healthPanel() {
  const box = $("#health");
  if (!box) return;
  box.innerHTML = '<p class="hint">Checking your emulators…</p>';
  try {
    const h = await api("/api/emulators/health");
    if (!h.length) {
      box.innerHTML = "";
      return;
    }
    const needs = h.some((x) => !x.ok && !x.info_only);
    box.innerHTML = `<div class="sec"><h5>Emulator check</h5>${needs ? `<p><button class="btn sm primary" onclick="setupAllEmus(this)">Set up all emulators</button> <small style="color:var(--mute)">installs what's missing and sets it up</small></p>` : ""}${h
      .map(
        (
          x,
        ) => `<div class="ver" style="align-items:flex-start"><span><b>${x.ok ? "✅" : "⚠"} ${esc(x.name)}</b> <small style="color:var(--mute)">· ${x.games} game${x.games > 1 ? "s" : ""}</small>${x.details ? `<br><small style="color:var(--mute)">${esc(x.details)}</small>` : ""}${x.problems.map((p) => `<br><small style="color:#ffb3a1">${esc(p)}</small>`).join("")}${(x.notes || []).map((p) => `<br><small style="color:var(--mute)">ℹ ${esc(p)}</small>`).join("")}</span>
    <span class="row" style="flex-wrap:wrap;justify-content:flex-end">${x.fixes.map((f) => `<button class="btn sm ${f.kind === "folder" ? "" : "primary"}" onclick="fixEmu(${jsq(f.kind)},${jsq(f.id)},this)">${esc(f.label)}</button>`).join("")}</span></div>`,
      )
      .join("")}${biosDropZone()}</div>`;
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function fixEmu(kind, id, btn) {
  if (kind === "link") return window.open(id, "_blank");
  if (kind === "bios_add") return pickBios();
  btn.disabled = true;
  try {
    const r = await api("/api/emulators/fix", { kind, id });
    toast(r.message);
    setTimeout(refreshEmuViews, kind === "flatpak" ? 90000 : 1500);
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}
function refreshEmuViews() {
  healthPanel();
  if (S.view && S.view.kind === "page" && S.view.val === "health") renderPage(2);
}
async function setupAllEmus(btn) {
  btn.disabled = true;
  try {
    toast((await api("/api/emulators/setup_all", {})).message);
    setTimeout(refreshEmuViews, 90000);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
// BIOS files, keys and PS3 firmware: pick or drop them, Gameshelf works out where each goes
function pickBios() {
  const inp = document.createElement("input");
  inp.type = "file";
  inp.multiple = true;
  inp.onchange = () => uploadBios([...inp.files]);
  inp.click();
}
async function uploadBios(files) {
  for (const f of files) {
    toast(`Adding ${f.name}…`);
    try {
      const r = await fetch("/api/bios/add", {
        method: "POST",
        headers: { "X-Token": TOKEN, "X-Filename": encodeURIComponent(f.name) },
        body: f,
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      toast(j.message);
    } catch (e) {
      toast(`${f.name}: ${e.message}`, 1);
    }
  }
  setTimeout(refreshEmuViews, 1500);
}
function biosDropZone() {
  return `<div class="biosdrop" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')"
     ondrop="event.preventDefault();this.classList.remove('over');uploadBios([...event.dataTransfer.files])" onclick="pickBios()">
     Drop BIOS files, Switch keys or PS3UPDAT.PUP here (or click) - Gameshelf puts each where its emulator looks</div>`;
}
