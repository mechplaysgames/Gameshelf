/* Gameshelf: the Settings window. */
/* ---------- settings ---------- */
const ftype = (f, i) =>
  `<select class="in" onchange="fset(${i},'type',this.value)"><option value="games" ${f.type === "games" ? "selected" : ""}>Folder of games</option><option value="game" ${f.type === "game" ? "selected" : ""}>One game</option><option value="roms" ${f.type === "roms" ? "selected" : ""}>ROMs</option></select>`;
const fplat = (f, i) =>
  f.type === "roms"
    ? `<select class="in" onchange="fset(${i},'platform',this.value)">${Object.entries(S.settings.platforms)
        .map(([k, n]) => `<option value="${k}" ${f.platform === k ? "selected" : ""}>${esc(n)}</option>`)
        .join("")}</select>`
    : "<span></span>";
const frows = () =>
  S.settings.folders
    .map(
      (f, i) =>
        `<div class="frow"><input class="in" value="${esc(f.path)}" onchange="fset(${i},'path',this.value)">${ftype(f, i)}${fplat(f, i)}<button class="btn sm" onclick="fdel(${i})" aria-label="Remove this folder">✕</button><small class="fnote"></small></div>`,
    )
    .join("");
async function openSettings() {
  S.settings = await api("/api/settings");
  const s = S.settings;
  const P = s.platforms;
  const det = s.detected;
  modal(`<header><h3>Settings</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
 <input class="in setfind" id="setfind" type="search" placeholder="Search settings…" aria-label="Search settings" oninput="findSetting(this.value)" autocomplete="off"><div class="setres" id="setres"></div>
 <div class="tabs">${["Sources", "Game folders", "Emulators", "Windows games", "Artwork", "Game Mode", "Saves", "Phone", ...(S.deck ? ["Steam Deck"] : []), "Backup", "Updates", "Look", "Displays"].map((t, i) => `<div class="tab ${i ? "" : "on"}" role="tab" tabindex="0" onclick="etab(${i})">${t}</div>`).join("")}</div>
 <div class="etab">${[
   ["steam", "Steam", det.steam],
   ["heroic", "Heroic (Epic, GOG, Amazon)", det.heroic],
   ["lutris", "Lutris", det.lutris],
   ["itch", "itch.io", det.itch],
   ["bottles", "Bottles", det.bottles],
   ["wine", "EA, Ubisoft and Battle.net games inside Wine", det.wine],
   ["folders", "Game & ROM folders", s.folders.map((f) => f.path)],
 ]
   .map(
     ([k, n, d]) =>
       `<label class="toggle" style="padding-left:0"><input type="checkbox" id="src_${k}" ${s.sources[k] !== false ? "checked" : ""}> <b>${n}</b> <span style="color:var(--mute)">— ${d && d.length ? "found" : "not found"}</span></label>`,
   )
   .join("")}
   <p class="hint" style="margin-top:10px">Gameshelf checks for new games every 15 minutes and whenever you click Rescan.</p><button class="btn" onclick="rescan()">↻ Rescan now</button>
   <label class="toggle" style="padding-left:0;margin-top:16px"><input type="checkbox" id="s_ng" ${s.auto_hide_nongames !== false ? "checked" : ""}> Hide launchers and tools that aren't games <span style="color:var(--mute)">(Epic Games Store, Borderless Gaming, soundtracks…)</span></label>
   <button class="btn sm" onclick="rerunNongames(this)">Check again now</button>
   <label class="toggle" style="padding-left:0;margin-top:12px"><input type="checkbox" id="s_recap" ${s.recap !== false ? "checked" : ""}> Weekly recap notification on Sunday evenings</label>
   <button class="btn sm" onclick="showRecap()">Show this week's recap</button><div class="sec" style="margin-top:14px"><h5>🏆 RetroAchievements</h5><p class="hint" style="margin:0 0 8px">See your RetroAchievements on your emulated games' pages. Your web API key is on retroachievements.org → Settings → Keys. (Steam achievements need nothing: they're read from Steam on this PC.)</p>
  <div class="row" style="gap:8px;flex-wrap:wrap"><input class="in" id="ra_user" placeholder="Username" style="width:180px" value="${esc(s.ra_user || "")}"><input class="in" id="ra_key" type="password" placeholder="Web API key" style="width:260px" value="${esc(s.ra_key || "")}"><button class="btn sm primary" onclick="raConnect(this)">Connect</button></div></div>
  <div class="sec"><h5>💬 Discord status</h5><label class="toggle" style="padding-left:0"><input type="checkbox" id="s_dc_on" ${s.discord && s.discord.on ? "checked" : ""}> Show the game I'm playing on my Discord profile <span style="color:var(--mute)">(hidden games are never shown)</span></label>
  <label class="f" style="max-width:340px"><span>Discord application ID</span><input class="in" id="s_dc_id" inputmode="numeric" placeholder="A long number" value="${esc((s.discord && s.discord.app_id) || "")}"></label>
  <p class="hint" style="margin:0">Free, once: discord.com/developers/applications → New Application → name it “Gameshelf” → copy its Application ID here. It isn't a password.</p></div></div>
 <div class="etab" style="display:none"><div class="flist" id="flist">${frows()}</div>
   <div class="row" style="margin-top:6px"><button class="btn" onclick="fadd()">＋ Add folder…</button><button class="btn ghost" onclick="fdetect()">Detect from ~/Games again</button></div>
   <div class="sec" style="margin-top:14px"><h5>Drop-in folder</h5><p class="hint" style="margin:0 0 8px">Drop a ROM, disc image or .zip here and Gameshelf works out the console, unzips it, moves it into that console's ROM folder above and adds it with its cover.</p>
    <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_drop_en" ${s.drop && s.drop.enabled ? "checked" : ""}> Watch a drop-in folder</label>
    <div class="row"><input class="in" id="s_drop_path" value="${esc((s.drop && s.drop.path) || "~/Games/Drop Here")}"><button class="btn" onclick="pick('dir','#s_drop_path')">Browse…</button></div></div>
   <p class="hint" style="margin-top:12px"><b>Folder of games</b>: each sub-folder is a game. <b>One game</b>: the folder itself is a game. <b>ROMs</b>: each ROM file (or ROM sub-folder) is a game.</p></div>
 <div class="etab" style="display:none"><div id="emudisp"></div><div id="health"></div><p class="hint" style="margin:0 0 12px">Command used to start each system's games. <code>{rom}</code> is the game file; <code>{core:name}</code> picks a RetroArch core.</p>
   ${Object.entries(P)
     .map(
       ([k, n]) =>
         `<label class="f"><span>${esc(n)}</span><input class="in" data-emu="${k}" value="${esc(s.emulators[k] || "")}" placeholder="Not set"></label>`,
     )
     .join("")}</div>
 <div class="etab" style="display:none"><label class="f"><span>Proton version (umu downloads it automatically)</span><input class="in" id="s_proton" value="${esc(s.proton)}"></label>
   <label class="f"><span>Default Wine prefix (where Windows games keep their saves)</span><div class="row"><input class="in" id="s_prefix" value="${esc(s.wineprefix)}"><button class="btn" onclick="pick('dir','#s_prefix')">Browse…</button></div></label>
   <p class="hint">umu-run: ${det.umu ? esc(det.umu) : "<b>not found</b> — Windows games need it (Bazzite includes it)"}</p></div>
 <div class="etab" style="display:none"><p class="hint" style="margin:0 0 12px">Covers and info come from Steam, the libretro box-art project and Wikipedia — no account needed. For even better artwork on games that aren't on Steam, add a free SteamGridDB key (steamgriddb.com → Preferences → API).</p>
   <label class="f"><span>SteamGridDB API key (optional)</span><input class="in" id="s_sgdb" value="${esc(s.steamgriddb_key)}"></label></div>
 <div class="etab" style="display:none"><p class="hint" style="margin:0 0 12px">Adds your non-Steam games to Steam with their artwork, so they show up in Bazzite's Game Mode and Big Picture. They launch through Gameshelf, so Proton choice, performance options and save backups all still apply.</p>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="ss_en" ${s.steam_sync && s.steam_sync.enabled ? "checked" : ""}> Keep Steam updated automatically (after each scan)</label>
   <p class="hint" style="margin:10px 0 4px">Include games from:</p><div class="grid2">${[
     ["folder", "Your game folders & recomps"],
     ["rom", "Emulated games (ROMs)"],
     ["heroic", "Heroic (Epic/GOG/Amazon)"],
     ["lutris", "Lutris"],
     ["itch", "itch.io"],
     ["bottles", "Bottles"],
     ["wine", "EA, Ubisoft and Battle.net"],
     ["manual", "Games you added"],
   ]
     .map(
       ([k, l]) =>
         `<label class="toggle" style="padding:3px 0"><input type="checkbox" class="ss_src" value="${k}" ${((s.steam_sync && s.steam_sync.sources) || []).includes(k) ? "checked" : ""}> ${l}</label>`,
     )
     .join("")}</div>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="ss_gs" ${!s.steam_sync || s.steam_sync.add_gameshelf !== false ? "checked" : ""}> Also add Gameshelf itself (opens in couch mode)</label>
   <p class="hint">Close Steam before syncing (Steam menu → Exit); it reads the list when it starts again.</p><button class="btn primary" onclick="syncSteam(this)">Sync to Steam now</button>
    <h5 style="margin:22px 0 8px;color:var(--mute);letter-spacing:.8px;text-transform:uppercase;font-size:12px">Couch mode</h5>
    <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_couchpad" ${s.couch_on_controller !== false ? "checked" : ""}> Open couch mode when I turn on a controller <span style="color:var(--mute)">(not while a game is running)</span></label></div>
 <div class="etab" style="display:none"><p class="hint" style="margin:0 0 12px">Save backups use <b>Ludusavi</b>, which knows where thousands of games keep their saves (including inside Proton prefixes). Backups go to <code>~/Games/Save Backups</code>. Emulated games are backed up by Gameshelf itself (DuckStation, PCSX2, RPCS3, Dolphin, PPSSPP, Ryujinx, RetroArch, mGBA and melonDS).</p>
   <p>Ludusavi: ${S.tools && S.tools.ludusavi ? '<b style="color:var(--ok)">installed</b>' : '<b>not installed</b> <button class="btn sm primary" onclick="installLudusavi(this)">Install (Flatpak, ~10 MB)</button>'}</p>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_bk" ${s.backup_before_launch !== false ? "checked" : ""}> Back up a game's saves every time I launch it</label>
   <button class="btn" onclick="api('/api/backups/open',{})">Open backups folder</button>
   <h5 style="margin:22px 0 8px;color:var(--mute);letter-spacing:.8px;text-transform:uppercase;font-size:12px">Default performance options</h5>
   <label class="f" style="max-width:340px;margin:0 0 8px"><span>FPS limit for every PC game</span><input class="in" id="pd_fps" type="number" min="0" placeholder="Off (e.g. 141 for a 144 Hz screen)" value="${(s.perf_defaults && s.perf_defaults.fps_cap) || ""}"></label>
   <p class="hint" style="margin:0 0 8px">A game's page can set its own limit, or 0 for none. Emulated consoles keep their own speed.</p>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="pd_mh" ${s.perf_defaults && s.perf_defaults.mangohud ? "checked" : ""}> MangoHud on for every game</label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="pd_live" ${!s.perf_defaults || s.perf_defaults.live !== false ? "checked" : ""}> Change the FPS limit and MangoHud while playing <span style="color:var(--mute)">(hold Select + Start; loads MangoHud hidden with every game)</span></label>
   <label class="toggle" style="padding-left:0;${S.tools && !S.tools.gamemode ? "opacity:.45" : ""}"><input type="checkbox" id="pd_gm" ${!s.perf_defaults || s.perf_defaults.gamemode !== false ? "checked" : ""} ${S.tools && !S.tools.gamemode ? "disabled" : ""}> GameMode on for every game${S.tools && !S.tools.gamemode ? " (not installed on this PC)" : ""}</label><div id="cloud"></div></div>
 <div class="etab" style="display:none" id="phone"></div>
 ${S.deck ? '<div class="etab" style="display:none" id="deckp"></div>' : ""}
 <div class="etab" style="display:none"><p class="hint" style="margin:0 0 12px">One file with everything you've set yourself: favorites, hidden games, statuses, collections, ratings, notes, play time and history, names and covers you picked, game fixes and performance settings, profiles, your wishlist and your settings. Restore it here or on another PC or Steam Deck - games that aren't installed there yet are restored when they show up. Folders and emulators stay as they are on each machine.</p>
  <div class="row" style="gap:8px;flex-wrap:wrap"><button class="btn primary" onclick="downloadBackup(this)">Download backup</button><button class="btn" onclick="pickRestore()">Restore from a backup…</button></div>
  <p class="hint" style="margin-top:12px">Gameshelf also keeps a weekly backup by itself (the last 4) in <code>~/.local/share/gameshelf/backups</code>.</p></div>
 <div class="etab" style="display:none"><p style="margin-top:0">You're on <b>Gameshelf ${esc(S.version || "")}</b>${S.upd && S.upd.test && S.upd.latest === S.version ? " (a test version)" : ""}.</p>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_auto" ${s.auto_update !== false ? "checked" : ""}> Install updates automatically</label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_test" ${s.test_updates ? "checked" : ""}> Get test versions first <span style="color:var(--mute)">(new versions arrive here before everyone else gets them)</span></label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_autostart" ${s.autostart !== false ? "checked" : ""}> Start Gameshelf in the background when I log in <span style="color:var(--mute)">(instant window, playtime tracking, updates)</span></label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" id="s_winready" ${s.window_ready !== false ? "checked" : ""}> Keep the app window ready in the tray, so Gameshelf and couch mode open instantly <span style="color:var(--mute)">(uses a little memory)</span></label>
   <p class="hint" style="margin-top:6px">Gameshelf checks for a new version when it starts and every 6 hours, installs it quietly, and restarts itself (never while a game you launched from here is running).</p>
   <button class="btn" onclick="checkUpdate(this)">Check for updates now</button> <button class="btn" onclick="copyDebug()">Copy debug info</button> <span class="hint" id="upd_msg"></span>
   <p class="hint" style="margin-top:10px">Each update is tested on a copy of your library before it's installed. If it still won't start afterwards, Gameshelf goes back to the version you had.</p>
   ${S.upd && S.upd.skip_version ? `<p class="hint">${esc(S.upd.skip_version)} was rolled back, so it won't be installed by itself. “Check for updates now” tries it again.</p>` : ""}
   ${S.upd && S.upd.previous ? `<p style="margin-top:10px">Something wrong since the last update? <button class="btn sm" onclick="rollBack(this, '${esc(S.upd.previous)}')">Go back to ${esc(S.upd.previous)}</button></p>` : ""}</div>
 <div class="etab" style="display:none"><h5 style="margin:0 0 10px">Theme</h5>${themePicker()}
   <p class="hint">Couch mode follows the theme too. True black turns an OLED TV's pixels off, so it's easy on the screen.</p>
   <label class="f" style="max-width:340px;margin-top:16px"><span>Interface size</span><select class="in" onchange="setLook('size',+this.value)">${[[0, "Automatic (bigger on a 4K screen)"], [100, "100%"], [125, "125%"], [150, "150%"], [175, "175%"], [200, "200%"]].map(([v, l]) => `<option value="${v}" ${+document.documentElement.dataset.size === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
   <label class="f" style="max-width:340px"><span>Gameshelf opens on</span><select class="in" onchange="setLook('start',this.value)"><option value="home">Home</option><option value="all" ${(s.ui || {}).start === "all" ? "selected" : ""}>All games</option></select></label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" ${(s.ui || {}).colors !== false ? "checked" : ""} onchange="setLook('colors',this.checked)"> Color each game's page from its artwork</label>
   <label class="toggle" style="padding-left:0"><input type="checkbox" ${(s.ui || {}).motion === "less" ? "checked" : ""} onchange="setLook('motion',this.checked?'less':'system')"> Reduce motion <span style="color:var(--mute)">(also on by itself when your system asks for it)</span></label></div>
 <div class="etab" style="display:none" id="disppanel"><p class="hint">Looking at your screens…</p></div>
 </div><footer><span id="setsaved" role="status">Changes are saved as you make them</span><button class="btn primary" onclick="closeModal()">Done</button></footer>`);
  S._setWas = settingsBody();
  $("#sheet .body").addEventListener("change", queueSettings);
  folderNotes();
}
/* ---------- settings save themselves: only what changed is sent, a moment after each change and when you close ---------- */
function queueSettings() {
  if (!S._setWas) return;
  clearTimeout(S._setT);
  S._setT = setTimeout(saveSettings, 500);
}
async function saveSettings() {
  clearTimeout(S._setT);
  if (!S._setWas || !$("#setsaved")) return;
  const now = settingsBody(), was = S._setWas;
  const diff = Object.fromEntries(Object.entries(now).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(was[k])));
  if (!Object.keys(diff).length) return;
  S._setWas = JSON.parse(JSON.stringify(now));
  Object.assign(S.settings, diff);
  const note = (t) => $("#setsaved") && ($("#setsaved").textContent = t);
  try {
    await api("/api/settings", diff);
    note("✓ Saved");
    if (diff.sources || diff.folders) {
      const old = was.folders.map((f) => f.path), info = diff.folders ? await folderNotes(2) : [];
      const gone = info.find((f) => !f.found && !old.includes(f.path));       // still saved: its drive may just not be mounted
      note(gone ? `Saved, but there's no folder at ${gone.path || "an empty path"} right now` : "✓ Saved, looking for games…");
      setTimeout(load, 2500);
    }
  } catch (e) {
    S._setWas = was;
    note("Not saved");
    toast("Couldn't save that setting: " + e.message, 1);
  }
}
/* ---------- display profiles ---------- */
async function displayPanel() {
  const box = $("#disppanel");
  let r;
  try {
    r = await api("/api/displays");
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
    return;
  }
  S.settings.displays = r.profiles;
  const one = (k, name, sub, now) => {
    const p = r.profiles[k] || {};
    return `<div class="sec" data-disp="${esc(k)}"><h5 style="text-transform:none;letter-spacing:0;font-size:14px;color:var(--text)">${esc(name)} ${now ? '<span class="pill" style="color:var(--ok)">in use now</span>' : ""}</h5><p class="hint" style="margin:0 0 10px">${esc(sub)}</p>
     <div class="row" style="flex-wrap:wrap;align-items:flex-end;gap:14px"><label class="f" style="margin:0;width:150px"><span>FPS limit at most</span><input class="in" type="number" min="0" data-f="fps_cap" placeholder="No change" value="${p.fps_cap || ""}"></label>
     <label class="f" style="margin:0;width:190px"><span>HDR</span><select class="in" data-f="hdr"><option value="">As each game is set</option><option value="off" ${p.hdr === "off" ? "selected" : ""}>Off for every game</option></select></label>
     <label class="f" style="margin:0;width:180px"><span>Gamescope output size</span><input class="in" data-f="size" placeholder="e.g. 3840x2160" value="${p.width ? p.width + "x" + p.height : ""}"></label>
     <label class="toggle" style="padding:0 0 9px"><input type="checkbox" data-f="mangohud" ${p.mangohud ? "checked" : ""}> Show MangoHud</label></div></div>`;
  };
  const about = (s) => (s.off ? "Not connected right now" : [s.connector, s.width ? `${s.width}×${s.height}` : "", s.hz ? s.hz + " Hz" : ""].filter(Boolean).join(" · "));
  box.innerHTML = `<p class="hint" style="margin:0 0 14px">Gameshelf checks where you're playing each time it starts a game, and uses that screen's options on top of your defaults. With several screens on, your main one counts. Leave everything empty to change nothing.</p>
   ${r.screens.map((s) => one(s.key, s.name, about(s), !s.off && r.current === s.key)).join("") || '<p class="hint">No screens found.</p>'}
   ${r.sunshine || r.profiles.stream ? one("stream", "Streaming with Sunshine", "Used whenever a stream is running, whichever screen is on. Set the TV's refresh rate or lower as the FPS limit (for example 60 or 120).", r.current === "stream") : ""}
   <p class="hint">A lower FPS limit on a game's own page stays, and 0 there still means no limit. Emulators keep the console's speed. The Gamescope size only matters for games with Gamescope switched on. Applies to games Gameshelf starts itself, not ones Steam or Heroic start.</p>`;
  box.onchange = saveDisplays;
}
async function saveDisplays() {
  const out = {};
  document.querySelectorAll("#disppanel [data-disp]").forEach((d) => {
    const f = (k) => d.querySelector(`[data-f="${k}"]`), m = /^\s*(\d{3,5})\s*[x×]\s*(\d{3,5})\s*$/i.exec(f("size").value);
    if (f("size").value.trim() && !m) toast("Write the size like 3840x2160", 1);
    const p = { fps_cap: +f("fps_cap").value || null, hdr: f("hdr").value || null, width: m ? +m[1] : null, height: m ? +m[2] : null, mangohud: f("mangohud").checked || null };
    if (Object.values(p).some(Boolean)) out[d.dataset.disp] = p;
  });
  try {
    await api("/api/settings", { displays: out });
    S.settings.displays = out;
    if ($("#setsaved")) $("#setsaved").textContent = "✓ Saved";
  } catch (e) {
    toast(e.message, 1);
  }
}
/* ---------- finding a setting ---------- */
const SET_EXTRA = {
  Emulators: ["Emulator check: missing emulators and BIOS files", "Widescreen and higher resolution for PCSX2, DuckStation and Dolphin"],
  Saves: ["Cloud copy of save backups: Google Drive, Dropbox, OneDrive"],
  Displays: ["FPS limit per screen", "HDR off on a screen", "Streaming to a TV with Sunshine"],
  Phone: ["Phone access: browse and start games from your phone", "Pair a phone"],
};
function settingIndex() {
  const tabs = [...document.querySelectorAll("#sheet .tab")].map((t) => t.textContent), out = [];
  document.querySelectorAll("#sheet .etab").forEach((p, i) => {
    const seen = new Set();
    for (const el of p.querySelectorAll("label.f > span, label.toggle, h5, .btn, .themes")) {
      const t = (el.matches(".themes") ? "Theme and colours" : el.textContent).replace(/\s+/g, " ").trim();
      if (t.length > 2 && !seen.has(t)) seen.add(t), out.push({ tab: tabs[i], i, t, el });
    }
    for (const t of SET_EXTRA[tabs[i]] || []) out.push({ tab: tabs[i], i, t });
    out.push({ tab: tabs[i], i, t: tabs[i] });
  });
  return out;
}
function findSetting(q) {
  const w = q.toLowerCase().split(/\s+/).filter(Boolean);
  const hits = w.length ? settingIndex().filter((x) => w.every((y) => (x.t + " " + x.tab).toLowerCase().includes(y))).slice(0, 12) : [];
  S._setHits = hits;
  $("#setres").innerHTML = hits.map((x, i) => `<button onclick="goSetting(S._setHits[${i}])">${esc(x.t.slice(0, 110))}<small>${esc(x.tab)}</small></button>`).join("") || (w.length ? '<p class="hint" style="margin:10px 13px">No setting matches that.</p>' : "");
}
function goSetting(x) {
  $("#setfind").value = "";
  $("#setres").innerHTML = "";
  etab(x.i);
  if (!x.el) return;
  x.el.scrollIntoView({ block: "center" });
  x.el.classList.add("flash");
  setTimeout(() => x.el.classList.remove("flash"), 1700);
  const f = x.el.closest("label") && x.el.closest("label").querySelector("input,select,textarea");
  if (f) f.focus({ preventScroll: true });
}
async function openSetting(q, tab) {
  await openSettings();
  const l = settingIndex().filter((x) => x.tab === tab);
  goSetting(l.find((x) => x.t.toLowerCase().includes(q.toLowerCase())) || l[l.length - 1]);
}
const THEMES = [
  ["midnight", "Midnight", ["#11141b", "#ff7a45"]],
  ["oled", "True black", ["#000", "#ff7a45"]],
  ["contrast", "High contrast", ["#000", "#ffd400"]],
  ["ocean", "Ocean", ["#0d1b27", "#37b6ff"]],
  ["forest", "Forest", ["#111b14", "#6fce7c"]],
  ["violet", "Violet", ["#171124", "#b48cff"]],
];
const themePicker = () => `<div class="themes">${THEMES.map(([k, l, c]) => `<button class="theme" data-t="${k}" aria-pressed="${document.documentElement.dataset.theme === k}" onclick="setLook('theme','${k}')"><span style="background:linear-gradient(135deg,${c[0]} 55%,${c[1]} 55%)"></span>${l}</button>`).join("")}</div>`;
async function setLook(k, v) {
  if (k === "theme" || k === "size") document.documentElement.dataset[k] = v;
  if (k === "motion") document.documentElement.dataset.motion = v;
  S.settings.ui = { ...(S.settings.ui || {}), [k]: v };
  applySize();
  document.querySelectorAll(".theme").forEach((b) => b.setAttribute("aria-pressed", b.dataset.t === document.documentElement.dataset.theme));
  await api("/api/settings", { ui: { [k]: v } });
  if ($("#setsaved")) $("#setsaved").textContent = "✓ Saved";
  if (S.cur) colorPage(S.cur, $("#detail"));
}
function fset(i, k, v) {
  S.settings.folders[i][k] = v;
  if (k === "type") {
    if (v === "roms" && !S.settings.folders[i].platform) S.settings.folders[i].platform = "ps2";
    redrawFolders();
  }
  queueSettings();
}
function fdel(i) {
  const [f] = S.settings.folders.splice(i, 1), was = { ...f };
  redrawFolders();
  queueSettings();
  toast(`Removed ${was.path || "that folder"} from Gameshelf. Its files aren't touched`, 0, async () => {
    clearTimeout(S._setT);
    const l = S.settings.folders.map((x) => ({ ...x }));
    l.splice(Math.min(i, l.length), 0, was);
    await api("/api/settings", { folders: l });
    S.settings.folders = l;
    if (!$("#flist")) return;
    if (S._setWas) S._setWas.folders = l.map((x) => ({ ...x }));
    redrawFolders();
    queueSettings();          // (other changes made just before)
    $("#setsaved").textContent = "✓ Saved, looking for games…";
    folderNotes(2);
  });
}
/* under each folder: whether it's there, and how many games came from it */
async function folderNotes(more = 0) {
  clearTimeout(S._foldT);
  if (!$("#flist")) return [];
  const r = await api("/api/folders").catch(() => null);
  if (!r || !$("#flist")) return [];
  S._folders = r;
  drawFolderNotes();
  if (r.scanning || more) {
    clearTimeout(S._foldT);
    S._foldT = setTimeout(() => folderNotes(Math.max(0, more - 1)), 1200);
  }
  return r.folders;
}
function drawFolderNotes() {
  const r = S._folders || { folders: [] };
  document.querySelectorAll("#flist .fnote").forEach((el, i) => {
    const f = S.settings.folders[i], x = r.folders.find((y) => y.path === f.path && y.type === f.type && (y.type !== "roms" || y.platform === f.platform));
    el.classList.toggle("bad", !!x && !x.found);
    el.textContent = !x ? "" : !x.found ? "Not found (is the drive mounted?)" : x.games ? `${x.games} game${x.games === 1 ? "" : "s"}` : r.scanning ? "Looking for games…" : "No games found here";
  });
}
async function fadd() {
  const r = await api("/api/pick", { kind: "dir" });
  if (r.path) {
    S.settings.folders.push({ path: r.path, type: "games" });
    redrawFolders();
    queueSettings();
  }
}
async function fdetect() {
  const r = await api("/api/settings/detect", {});
  S.settings.folders = r.folders;
  redrawFolders();
  queueSettings();
  toast(`Found ${r.folders.length} folders`);
}
function redrawFolders() {
  $("#flist").innerHTML = frows();
  drawFolderNotes();
}
function settingsBody() {
  const s = S.settings;
  const em = {};
  document.querySelectorAll("[data-emu]").forEach((e) => (em[e.dataset.emu] = e.value.trim()));
  return {
    sources: {
      steam: $("#src_steam").checked,
      heroic: $("#src_heroic").checked,
      lutris: $("#src_lutris").checked,
      itch: $("#src_itch").checked,
      bottles: $("#src_bottles").checked,
      wine: $("#src_wine").checked,
      folders: $("#src_folders").checked,
    },
    folders: s.folders.map((f) => ({ ...f })),
    emulators: em,
    auto_update: $("#s_auto").checked,
    test_updates: $("#s_test").checked,
    autostart: $("#s_autostart").checked,
    window_ready: $("#s_winready").checked,
    backup_before_launch: $("#s_bk").checked,
    perf_defaults: { mangohud: $("#pd_mh").checked, gamemode: $("#pd_gm").checked, live: $("#pd_live").checked, fps_cap: +$("#pd_fps").value || null },
    steam_sync: {
      enabled: $("#ss_en").checked,
      sources: [...document.querySelectorAll(".ss_src:checked")].map((x) => x.value),
      add_gameshelf: $("#ss_gs").checked,
    },
    proton: $("#s_proton").value.trim() || "GE-Proton",
    wineprefix: $("#s_prefix").value.trim(),
    steamgriddb_key: $("#s_sgdb").value.trim(),
    auto_hide_nongames: $("#s_ng").checked,
    recap: $("#s_recap").checked,
    couch_on_controller: $("#s_couchpad").checked,
    discord: { on: $("#s_dc_on").checked, app_id: $("#s_dc_id").value.replace(/\D/g, "") },
    drop: { enabled: $("#s_drop_en").checked, path: $("#s_drop_path").value.trim() },
  };
}
async function raConnect(btn) {
  btn.disabled = true;
  try {
    toast((await api("/api/ra/connect", { user: $("#ra_user").value, key: $("#ra_key").value })).message);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
async function downloadBackup(btn) {
  btn.disabled = true;
  try {
    const r = await fetch("/api/backup", { headers: { "X-Token": TOKEN } });
    if (!r.ok) throw new Error("Error " + r.status);
    const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [])[1] || "gameshelf.gsbackup";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await r.blob());
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast("Backup saved to your Downloads folder");
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
function pickRestore() {
  const inp = document.createElement("input");
  inp.type = "file";
  inp.accept = ".gsbackup,.zip";
  inp.onchange = async () => {
    const f = inp.files[0];
    if (!f || !confirmRestore(f.name)) return;
    try {
      const r = await fetch("/api/restore", { method: "POST", headers: { "X-Token": TOKEN }, body: f });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || "Error " + r.status);
      toast(`Restored ${j.games} game${j.games == 1 ? "" : "s"}` + (j.waiting ? `, ${j.waiting} more when they're installed` : "") + (j.wishlist ? `, ${j.wishlist} wishlist items` : ""));
      S.settings = null;
      await load();
    } catch (e) {
      toast(e.message, 1);
    }
  };
  inp.click();
}
function confirmRestore(name) {
  return window.confirm(`Restore ${name}?\n\nYour favorites, notes, ratings, settings and so on will be set from the backup. Play time is never lowered.`);
}
async function syncSteam(btn) {
  btn.disabled = true;
  try {
    await api("/api/settings", {
      steam_sync: {
        enabled: $("#ss_en").checked,
        sources: [...document.querySelectorAll(".ss_src:checked")].map((x) => x.value),
        add_gameshelf: $("#ss_gs").checked,
      },
    });
    const r = await api("/api/steam/sync", {});
    toast(`Added ${r.games} games to Steam — start Steam (or Game Mode) to see them`);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
async function installLudusavi(btn) {
  btn.disabled = true;
  btn.textContent = "Installing…";
  try {
    await api("/api/ludusavi/install", {});
    toast("Installing Ludusavi — this takes a minute");
    setTimeout(async () => {
      S.tools = await api("/api/tools");
      toast(S.tools.ludusavi ? "Ludusavi installed ✓" : "Still installing… reopen Settings in a minute");
    }, 45000);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function rescan() {
  await api("/api/rescan", {});
  toast("Rescanning your games…");
  setTimeout(load, 3000);
}

async function rollBack(btn, prev) {
  if (!confirm(`Go back to Gameshelf ${prev}?\n\nGameshelf restarts on ${prev}, and ${S.version} won't be installed again by itself. Your library and settings stay as they are.`)) return;
  btn.disabled = true;
  try {
    await api("/api/update/rollback", {});
    toast(`Going back to ${prev}… Gameshelf restarts in a moment.`);
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}
async function checkUpdate(btn) {
  btn.disabled = true;
  $("#upd_msg").textContent = " Checking…";
  try {
    await saveSettings();           // "Get test versions first" may have been ticked a moment ago
    const r = await api("/api/update/check", {});
    $("#upd_msg").textContent = r.error
      ? ` Couldn't check: ${r.error}`
      : r.installing
        ? ` Installing ${r.latest}${r.test ? " (a test version)" : ""}… Gameshelf will refresh itself.`
        : r.latest
          ? ` You're up to date (latest is ${r.latest}).`
          : " No published versions yet.";
  } catch (e) {
    $("#upd_msg").textContent = " " + e.message;
  }
  btn.disabled = false;
}
