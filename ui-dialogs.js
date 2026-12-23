/* Gameshelf: windows on top of the page: the window itself, adding a game and editing one. */
/* ---------- modals ---------- */
function modal(html) {
  if ($("#setsaved")) saveSettings();
  S._setWas = S._guard = null;
  if (!$("#modal").classList.contains("show")) S._modalFrom = document.activeElement;
  $("#sheet").innerHTML = html;
  $("#sheet").style.width = "";          // (a screenshot makes it wider)
  $("#modal").classList.add("show");
  $("#modal").setAttribute("aria-label", ($("#sheet h3") || {}).textContent || "Window");
  behindModal(true);
  setTimeout(() => {
    const f = $("#sheet input,#sheet textarea") || $("#sheet");
    f && f.focus();
  }, 50);
}
function closeModal() {
  if ($("#setsaved")) saveSettings();           // a field you were still typing in
  S._setWas = S._guard = null;
  $("#modal").classList.remove("show");
  behindModal(false);
  const back = S._modalFrom;
  S._modalFrom = null;
  if (back && back !== document.body && document.contains(back)) back.focus({ preventScroll: true });
}
/* while a window is open, Tab and screen readers stay inside it */
function behindModal(on) {
  for (const x of document.querySelectorAll(".app,#detail,#bulk,#runbar")) x.inert = on;
}
/* Esc, a click beside the window and the controller's B: ask first if you'd lose what you typed in ✎ Edit */
function tryClose() {
  if (S._guard && S._guard() && !confirm("Close without saving what you typed?")) return;
  closeModal();
}
/* A question with one answer. The browser's own question box doesn't exist in Gameshelf's app window. */
function askText(label, value = "", { type = "text", ok = "OK", options } = {}) {
  return new Promise((done) => {
    const d = document.createElement("dialog");
    d.className = "ask";
    d.innerHTML = `<form method="dialog"><label><span>${esc(label)}</span>${
      options
        ? `<select class="in">${Object.entries(options).map(([k, v]) => `<option value="${esc(k)}" ${k === value ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>`
        : `<input class="in" type="${type}" value="${esc(value)}" ${type === "password" ? 'inputmode="numeric" autocomplete="off"' : ""}>`
    }</label><div class="row"><button class="btn ghost" type="button">Cancel</button><button class="btn primary" value="ok">${esc(ok)}</button></div></form>`;
    d.querySelector("[type=button]").onclick = () => d.close("");
    d.addEventListener("keydown", (e) => e.stopPropagation());
    d.addEventListener("close", () => {
      done(d.returnValue === "ok" ? d.querySelector(".in").value : null);
      d.remove();
    });
    document.body.append(d);
    d.showModal();
    d.querySelector(".in").focus();
  });
}
$("#modal").addEventListener("mousedown", (e) => {
  if (e.target.id === "modal") tryClose();
});
async function pick(kind, target) {
  try {
    const r = await api("/api/pick", { kind });
    if (r.path) {
      $(target).value = r.path;
      $(target).dispatchEvent(new Event("input"));
      $(target).dispatchEvent(new Event("change", { bubbles: true }));
    } else if (r.path === null && kind) toast("No file chosen");
  } catch (e) {
    toast(e.message, 1);
  }
}

function openAdd() {
  modal(`<header><h3>Add a game</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
 <label class="f"><span>Game file — a .exe, AppImage, Linux program, script or ROM</span><div class="row"><input class="in" id="a_file" placeholder="~/Games/My Game/game.exe"><button class="btn" onclick="pick('file','#a_file')">Browse…</button></div></label>
 <p class="hint">Windows games run through Proton automatically. ROMs open in the right emulator.</p>
 <label class="f"><span>…or a command to run</span><input class="in" id="a_cmd" placeholder="e.g. flatpak run com.example.Game"></label>
 <label class="f"><span>Name (optional — we'll guess from the file)</span><input class="in" id="a_title"></label>
 </div><footer><button class="btn" onclick="closeModal()">Cancel</button><button class="btn primary" onclick="doAdd()">Add to library</button></footer>`);
  S._guard = () => !!$("#a_file") && !!($("#a_file").value + $("#a_cmd").value + $("#a_title").value).trim();
}
async function doAdd() {
  try {
    const g = await api("/api/game/add", {
      file: $("#a_file").value,
      command: $("#a_cmd").value,
      title: $("#a_title").value,
    });
    closeModal();
    toast(`Added ${g.title} — fetching artwork…`);
    await load();
    openGame(g.id);
    pollCur();
  } catch (e) {
    toast(e.message, 1);
  }
}

async function resetProton() {
  await api("/api/game/update", { id: S.cur.id, reset_proton: true });
  toast("Proton choice reset");
  closeModal();
  reopenGame();
}
async function openEdit() {
  if (!S.protons) S.protons = await api("/api/protons").catch(() => []);
  const g = S.cur;
  const L = g.launch || {};
  const isFile = L.type === "file";
  modal(`<header><h3>Edit ${esc(g.title)}</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
 <div class="tabs">${["Details", "Artwork", "Launch", "Fixes"].map((t, i) => `<div class="tab ${i ? "" : "on"}" role="tab" tabindex="0" onclick="etab(${i})">${t}</div>`).join("")}</div>
 <div class="etab"><label class="f"><span>Name</span><input class="in" id="e_title" value="${esc(g.title)}"></label>
  <label class="f"><span>Description</span><textarea class="in" id="e_desc">${esc(g.description || "")}</textarea></label>
  <div class="row"><label class="f" style="flex:1"><span>Developer</span><input class="in" id="e_dev" value="${esc(g.developer || "")}"></label><label class="f" style="flex:1"><span>Released</span><input class="in" id="e_rel" value="${esc(g.release || "")}"></label></div>
  <label class="f"><span>Genres</span><input class="in" id="e_gen" value="${esc(g.genres || "")}"></label>
  <div class="grid2" style="margin-top:6px">${Object.entries(FEAT)
    .map(
      ([k, l]) =>
        `<label class="toggle" style="padding:3px 0"><input type="checkbox" class="e_feat" value="${k}" ${(g.features || []).includes(k) ? "checked" : ""}> ${l}</label>`,
    )
    .join("")}
   <label class="toggle" style="padding:3px 0"><input type="checkbox" id="e_kidshide" ${g.mature ? "checked" : ""}> 🔒 Hide from kids profiles</label>
   <label class="toggle" style="padding:3px 0"><input type="checkbox" id="e_sharehide" ${g.share_hide ? "checked" : ""}> 🔗 Leave out of my shared page</label></div></div>
 <div class="etab" style="display:none">
  <label class="f"><span>Cover (tall poster)</span><div class="row"><input class="in" id="e_cover" placeholder="Paste an image link or browse for a file"><button class="btn" onclick="pick('image','#e_cover')">Browse…</button></div></label>
  <label class="f"><span>Background (wide)</span><div class="row"><input class="in" id="e_hero" placeholder="Image link or file"><button class="btn" onclick="pick('image','#e_hero')">Browse…</button></div></label>
  <label class="f"><span>Find the right game on Steam (sets cover, background, logo and info)</span><div class="row"><input class="in" id="e_q" value="${esc(g.title)}" onkeydown="if(event.key==='Enter')findMatches()"><button class="btn" onclick="findMatches()">Search</button></div></label>
  <div class="covers" id="e_matches"></div></div>
 <div class="etab" style="display:none">
  ${L.type === "url" || L.type === "cmd" ? `<p class="hint" style="margin:0 0 14px">This game is launched through ${esc(g.store)}. You can override it with your own file or command below.</p>` : ""}
  ${(g.candidates || []).length > 1 ? `<label class="f"><span>Program to start</span><select class="in" id="e_cand"><option value="">Keep current</option>${g.candidates.map((c) => `<option ${c === L.file ? "selected" : ""} value="${esc(c)}">${esc(c.split("/").slice(-2).join("/"))}</option>`).join("")}</select></label>` : ""}
  <label class="f"><span>${(g.candidates || []).length > 1 ? "…or another file" : "Game file"}</span><div class="row"><input class="in" id="e_file" value="${isFile && !(g.candidates || []).includes(L.file) ? esc(L.file) : ""}" placeholder="${isFile ? esc(L.file) : "Choose a file"}"><button class="btn" onclick="pick('file','#e_file')">Browse…</button></div></label>
  <label class="f"><span>…or a full command</span><input class="in" id="e_cmd" value="${L.type === "command" ? esc(L.command) : ""}"></label>
  ${["file", "rom", "command"].includes(L.type) ? perfBlock(g) : `<p class="hint">Performance options for ${esc(g.store)} games are set in ${esc(g.store)} itself.</p>`}
  ${g.source === "folder" ? `<label class="f"><span>GitHub project (owner/repo) — for one-click updates</span><input class="in" id="e_repo" value="${esc(g.gh_repo || "")}" placeholder="e.g. someone/game-recomp"></label>` : ""}
  ${
    g.source === "rom" && L.platform === "ps2"
      ? `<label class="f"><span>Widescreen for this game (PCSX2)</span><select class="in" onchange="setPs2Ws(this.value)">${[
          ["default", "Same as all PS2 games"],
          ["on", "On"],
          ["off", "Off — this game looks wrong in widescreen"],
        ]
          .map(
            ([v, l]) => `<option value="${v}" ${(g.ps2_widescreen || "default") === v ? "selected" : ""}>${l}</option>`,
          )
          .join("")}</select></label>`
      : ""
  }
  <label class="f"><span>Extra launch options</span><input class="in" id="e_args" value="${esc(g.args || "")}" placeholder="e.g. -windowed   or   VAR=1 gamescope -r 60 -- %command%"></label>
  ${
    isFile && /\.exe$/i.test(L.file || "")
      ? `<label class="f"><span>Proton version</span><select class="in" id="e_proton"><option value="">Automatic — pick the best one for this game (recommended)</option>${(S.protons || []).map((p) => `<option value="${esc(p.value)}" ${g.proton === p.value ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
  <p class="hint">${g.proton_auto && g.proton_auto.good ? `Automatic has found that <b>${esc(((S.protons || []).find((p) => p.value === g.proton_auto.good) || { name: g.proton_auto.good }).name)}</b> works for this game. <a href="#" style="color:var(--accent2)" onclick="event.preventDefault();resetProton()">Start over</a>` : "Automatic applies this game's known fixes and, if it crashes at startup, tries the next Proton version on the next launch."}</p>`
      : ""
  }
  ${isFile && /\.exe$/i.test(L.file || "") ? `<label class="f"><span>Wine/Proton prefix for this game (where its saves live)</span><div class="row"><input class="in" id="e_prefix" value="${esc(g.prefix || "")}" placeholder="${esc(S.settings.wineprefix)}"><button class="btn" onclick="pick('dir','#e_prefix')">Browse…</button></div></label>` : ""}
 </div><div class="etab" style="display:none" id="fixtab"><p class="hint">Loading…</p></div></div><footer><button class="btn" onclick="closeModal()">Cancel</button><button class="btn primary" onclick="saveEdit()">Save</button></footer>`);
  loadFixes();
  const f = () => [...document.querySelectorAll('#sheet [id^="e_"]:not(#e_q)')].map((x) => (x.type === "checkbox" ? x.checked : x.value)).join("\u0001"), was = f();
  S._guard = () => !!$("#e_title") && f() !== was;
}
function etab(i) {
  document.querySelectorAll(".tab").forEach((t, j) => t.classList.toggle("on", i === j));
  if (document.querySelectorAll(".tab")[i] && document.querySelectorAll(".tab")[i].textContent === "Emulators") {
    healthPanel();
    emuDisplayPanel();
  }
  if (document.querySelectorAll(".tab")[i] && document.querySelectorAll(".tab")[i].textContent === "Saves")
    cloudPanel();
  if (document.querySelectorAll(".tab")[i] && document.querySelectorAll(".tab")[i].textContent === "Phone")
    phonePanel();
  if (document.querySelectorAll(".tab")[i] && document.querySelectorAll(".tab")[i].textContent === "Displays") displayPanel();
  if (document.querySelectorAll(".tab")[i] && document.querySelectorAll(".tab")[i].textContent === "Steam Deck")
    deckPanel();
  document.querySelectorAll(".etab").forEach((t, j) => (t.style.display = i === j ? "" : "none"));
}
async function findMatches() {
  const box = $("#e_matches");
  box.innerHTML = '<p class="hint">Searching…</p>';
  try {
    const m = await api("/api/game/matches", { id: S.cur.id, query: $("#e_q").value });
    box.innerHTML = m.length
      ? m
          .map(
            (x) =>
              `<div onclick="useMatch(${x.appid})" title="${esc(x.name)}"><img src="${esc(x.cover)}" onerror="this.src=${jsq(x.header || "")}"><small>${esc(x.name)}</small></div>`,
          )
          .join("")
      : '<p class="hint">No matches. Try a shorter name.</p>';
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function useMatch(appid) {
  await api("/api/game/refresh", { id: S.cur.id, steam_appid: appid, reset_art: true });
  closeModal();
  toast("Updating artwork and info…");
  pollCur();
}
async function saveEdit() {
  const g = S.cur,
    v = (id) => {
      const e = $(id);
      return e ? e.value.trim() : undefined;
    };
  const b = { id: g.id };
  if (v("#e_title") !== g.title) b.title = v("#e_title");
  if (v("#e_desc") !== (g.description || "")) b.description = v("#e_desc");
  if (v("#e_dev") !== (g.developer || "")) b.developer = v("#e_dev");
  if (v("#e_rel") !== (g.release || "")) b.release = v("#e_rel");
  if (v("#e_gen") !== (g.genres || "")) b.genres = v("#e_gen");
  if (v("#e_cover")) b.cover = v("#e_cover");
  if (v("#e_hero")) b.hero = v("#e_hero");
  const curFile = (g.launch || {}).file;
  if (v("#e_file") && v("#e_file") !== curFile) b.launch_file = v("#e_file");
  else if (v("#e_cand") && v("#e_cand") !== curFile) b.launch_file = v("#e_cand");
  if ($("#e_cmd")) b.launch_command = v("#e_cmd");
  b.args = v("#e_args") || "";
  if ($("#e_prefix")) b.prefix = v("#e_prefix");
  if ($("#e_proton")) b.proton = $("#e_proton").value;
  const perf = readPerf(),
    repo = $("#e_repo") ? $("#e_repo").value.trim() : undefined;
  if (perf || repo !== undefined) {
    try {
      await api("/api/game/meta", {
        id: g.id,
        ...(perf ? { perf } : {}),
        ...(repo !== undefined ? { gh_repo: repo } : {}),
      });
    } catch (e) {}
  }
  const fm = {};
  document.querySelectorAll(".e_feat").forEach((x) => {
    if (x.checked !== (g.features || []).includes(x.value)) fm[x.value] = x.checked;
  });
  const kh = $("#e_kidshide") ? $("#e_kidshide").checked : g.mature,
    mx = {};
  if ($("#e_sharehide") && $("#e_sharehide").checked !== !!g.share_hide) mx.share_hide = $("#e_sharehide").checked;
  if (Object.keys(fm).length) mx.features_manual = { ...(g.features_manual || {}), ...fm };
  if (kh !== !!g.mature) {
    mx.kids_hidden = kh;
    mx.kids_ok = !kh;
  }
  if (Object.keys(mx).length) {
    try {
      await api("/api/game/meta", { id: g.id, ...mx });
    } catch (e) {}
  }
  try {
    await api("/api/game/update", b);
    closeModal();
    toast("Saved");
    await load();
    openGame(g.id);
  } catch (e) {
    toast(e.message, 1);
  }
}
