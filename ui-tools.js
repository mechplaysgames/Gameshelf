/* Gameshelf: cover picker, fixes and troubleshooting, recomps, duplicates, profiles, planner, health check, sharing, Steam Deck. */
/* ---------- cover picker, ProtonDB / HowLongToBeat ---------- */
async function openCovers(q) {
  modal(`<header><h3>Change cover</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
  <div class="row"><input class="in" id="cv_q" placeholder="Search under a different name…" value="${esc(q || "")}" onkeydown="if(event.key==='Enter')openCovers(this.value)"><button class="btn" onclick="openCovers($('#cv_q').value)">Search</button><button class="btn" onclick="coverFile()">Use an image file…</button></div>
  <div id="cv_list" class="covers"><p class="hint" style="margin:10px 0;grid-column:1/-1">Looking for covers…</p></div></div>`);
  try {
    const r = await api("/api/game/covers", { id: S.cur.id, query: q || "" });
    const box = $("#cv_list");
    if (!box) return;
    box.innerHTML = r.length
      ? r
          .map(
            (c) =>
              `<div onclick="useCover(${jsq(c.url)})" title="${esc(c.source + " · " + c.label)}"><img src="${esc(c.url)}" loading="lazy" onerror="this.parentNode.remove()"><small>${esc(c.source)} · ${esc(c.label)}</small></div>`,
          )
          .join("")
      : '<p class="hint" style="margin:10px 0;grid-column:1/-1">Nothing found. Try another name.</p>';
  } catch (e) {
    $("#cv_list") && ($("#cv_list").innerHTML = `<p class="hint" style="grid-column:1/-1">${esc(e.message)}</p>`);
  }
}
async function useCover(url) {
  toast("Saving cover…");
  try {
    await api("/api/game/update", { id: S.cur.id, cover: url });
    closeModal();
    await load();
    reopenGame();
    toast("Cover changed");
  } catch (e) {
    toast(e.message, 1);
  }
}
async function coverFile() {
  const r = await api("/api/pick", { kind: "image" });
  if (r.path) useCover(r.path);
}
async function loadExtras(id) {
  const box = $("#xinfo");
  if (!box) return;
  box.innerHTML =
    '<div class="fact"><span>How long to beat</span><span style="color:var(--mute)">Looking up…</span></div>';
  try {
    const x = await api("/api/game/extras", { id });
    if (!S.cur || S.cur.id !== id || !$("#xinfo")) return;
    const rows = [];
    if (x.protondb && x.protondb.tier)
      rows.push([
        "ProtonDB",
        `<a class="pdb pdb-${esc(x.protondb.tier)}" style="font-weight:700;text-decoration:none" href="https://www.protondb.com/app/${encodeURIComponent(S.cur.steam_appid)}" target="_blank" rel="noopener">${esc(PDB[x.protondb.tier] || x.protondb.tier)} ↗</a>`,
      ]);
    const h = x.hltb;
    if (h && h.id) {
      const link = `https://howlongtobeat.com/game/${encodeURIComponent(h.id)}`;
      [
        ["Main story", h.main],
        ["Main + extras", h.plus],
        ["Completionist", h.all],
      ].forEach(
        ([l, v]) =>
          v &&
          rows.push([
            l,
            `<a href="${link}" target="_blank" rel="noopener" style="color:inherit;text-decoration:none">${v} hrs</a>`,
          ]),
      );
    }
    $("#xinfo").innerHTML = rows.map(([a, b]) => `<div class="fact"><span>${a}</span><span>${b}</span></div>`).join("");
  } catch (e) {
    $("#xinfo") && ($("#xinfo").innerHTML = "");
  }
}

/* ---------- 1.8: fixes, troubleshoot, recomp finder, picker, ratings, news, leftovers, phone ---------- */
async function heroicInstall(id) {
  try {
    await api("/api/heroic/install", { id });
    toast("Opening Heroic — confirm the install there. Gameshelf picks the game up when it's done.");
  } catch (e) {
    toast(e.message, 1);
  }
}
function stars(g) {
  return `<span class="stars" title="Your rating">${[1, 2, 3, 4, 5].map((i) => `<b class="${i <= (g.rating || 0) ? "on" : ""}" onclick="rate(${i === g.rating ? 0 : i})">★</b>`).join("")}</span>`;
}
async function rate(n) {
  const g = S.cur;
  await api("/api/game/meta", { id: g.id, rating: n });
  g.rating = n;
  if (S.cur === g) document.querySelector(".stars").outerHTML = stars(g);
  const x = S.games.find((y) => y.id === g.id);
  if (x) x.rating = n;
}
/* Notes save themselves: a moment after you stop typing, and before the page they're on goes away */
function typeNotes() {
  clearTimeout(S._noteT);
  S._noteT = setTimeout(saveNotes, 900);
}
async function saveNotes(quiet) {
  clearTimeout(S._noteT);
  const box = $("#notes"), g = S.cur;
  if (!box || !g || box.dataset.id !== g.id || box.value === (g.notes || "")) return;
  const was = g.notes, v = (g.notes = box.value);
  try {
    await api("/api/game/meta", { id: g.id, notes: v });
    if (quiet !== true) toast("Notes saved");
  } catch (e) {
    g.notes = was;
    toast("Your notes weren't saved: " + e.message, 1);
  }
}
window.addEventListener("pagehide", () => {
  const box = $("#notes");
  if (box && S.cur && box.value !== (S.cur.notes || "")) fetch("/api/game/meta", { method: "POST", keepalive: true, headers: { "X-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify({ id: S.cur.id, notes: box.value }) });
});
async function loadNews(id) {
  const box = $("#news");
  if (!box) return;
  try {
    const n = await api("/api/game/news", { id });
    if (!S.cur || S.cur.id !== id || !$("#news")) return;
    $("#news").innerHTML = n.length
      ? `<div class="sec"><h5>News & updates</h5>${n
          .slice(0, 4)
          .map(
            (x) =>
              `<div class="ver" style="display:block;padding:8px 0"><a href="${esc(x.url)}" target="_blank" rel="noopener" style="color:var(--text);font-weight:600;text-decoration:none">${esc(x.title)} ↗</a> <small style="color:var(--mute)">· ${new Date(x.date * 1000).toLocaleDateString()}</small><div class="csub" style="white-space:normal;margin-top:3px">${esc(x.text.slice(0, 220))}${x.text.length > 220 ? "…" : ""}</div></div>`,
          )
          .join("")}</div>`
      : "";
  } catch (e) {}
}

async function loadFixes() {
  const box = $("#fixtab");
  if (!box) return;
  try {
    const f = await api("/api/game/fixes", { id: S.cur.id });
    S._fx = f;
    if (!f.supported) {
      box.innerHTML = `<p class="hint" style="margin:0">Fixes work for Windows games that Gameshelf starts itself.${f.steam_hint ? " For Steam games, right-click the game in Steam → Properties → Launch options. For example <code>PROTON_USE_WINED3D=1 %command%</code> switches to the OpenGL renderer." : ""}</p>`;
      return;
    }
    const job = f.job && f.job.state === "running" && Date.now() / 1000 - f.job.t < 1800;
    box.innerHTML = `<p class="hint" style="margin:0 0 10px">Switches for common problems with older Windows games. Changes apply the next time you launch. Not sure which one? Use 🩺 Troubleshoot on the game's page.</p>
   ${f.available.map((x) => `<label class="toggle" style="padding:6px 0;align-items:flex-start"><input type="checkbox" ${f.fixes[x.key] ? "checked" : ""} onchange="setFix('${x.key}',this.checked)"><span><b>${esc(x.label)}</b>${x.key === "dx8" && f.bundled_d3d8 ? ` <small style="color:var(--accent2)">· ${f.bundled_d3d8 === "on" ? "this game ships its own d3d8.dll" : "bundled d3d8.dll is set aside"}</small>` : ""}<br><small style="color:var(--mute)">${esc(x.help)}</small></span></label>`).join("")}
   <h5 style="margin:18px 0 8px;color:var(--mute);letter-spacing:.8px;text-transform:uppercase;font-size:12px">Windows components</h5>
   <p class="hint" style="margin:0 0 8px">Installed into this game's Proton prefix with winetricks. Each takes a minute or two.</p>
   <div class="grid2">${f.runtimes.map((r) => `<label class="toggle" style="padding:3px 0"><input type="checkbox" class="rt" value="${r.verb}" ${f.installed.includes(r.verb) ? "disabled checked" : ""}> ${esc(r.label)}${f.installed.includes(r.verb) ? ' <small style="color:var(--ok)">✓ installed</small>' : ""}</label>`).join("")}</div>
   <button class="btn" style="margin-top:10px" ${job ? "disabled" : ""} onclick="installRt(this)">${job ? "Installing " + f.job.verbs.join(", ") + "…" : "Install selected"}</button>${f.job && f.job.state === "failed" ? ' <small style="color:#ffb3a1">The last install didn\'t finish.</small>' : ""}`;
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function setFix(k, on) {
  const fx = { ...((S._fx && S._fx.fixes) || {}), [k]: on };
  const r = await api("/api/game/fixes", { id: S.cur.id, fixes: fx });
  S._fx = r;
  toast((on ? "Turned on: " : "Turned off: ") + r.available.find((x) => x.key === k).label);
}
async function installRt(btn, verbs) {
  verbs = verbs || [...document.querySelectorAll(".rt:checked:not(:disabled)")].map((x) => x.value);
  if (!verbs.length) return toast("Pick something to install");
  try {
    await api("/api/game/runtimes", { id: S.cur.id, verbs });
    toast("Installing in the background — you'll get a message when it's done");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Installing…";
    }
  } catch (e) {
    toast(e.message, 1);
  }
}

async function troubleshoot() {
  const g = S.cur;
  modal(
    `<header><h3>🩺 Troubleshoot ${esc(g.title)}</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body" id="ts"><p class="hint">Reading the logs…</p></div>`,
  );
  try {
    const r = await api("/api/game/troubleshoot", { id: g.id });
    S._ts = r;
    const L = r.last || {};
    $("#ts").innerHTML =
      `${L.time ? `<p class="csub" style="margin:0 0 12px">Last launch ${ago(L.time).toLowerCase()} · ${L.code ? `closed with error ${L.code} after ${L.seconds}s` : `ran for ${fmtTime(Math.round((L.seconds || 0) / 60)) || "under a minute"}`}${r.sources.length ? ` · checked ${esc(r.sources.join(", "))}` : ""}</p>` : `<p class="csub" style="margin:0 0 12px;white-space:normal">${r.sources.length ? `Checked the game's own ${esc(r.sources.join(", "))}.` : "Launch the game from Gameshelf once so there's a log to read."}</p>`}
    ${r.note ? `<div class="sec"><p style="margin:0">${esc(r.note)}</p></div>` : ""}
    ${
      r.findings
        .map(
          (f, i) =>
            `<div class="sec"><b>${esc(f.title)}</b><p class="csub" style="white-space:normal;margin:4px 0 10px">${esc(f.detail)}</p><div class="row" style="flex-wrap:wrap">${f.fixes.map((x, j) => `<button class="btn sm ${j ? "" : "primary"}" onclick="tsFix(${i},${j},this)">${esc(x.label)}</button>`).join("") || '<small class="csub">Already applied.</small>'}</div></div>`,
        )
        .join("") ||
      (L.time && !r.note
        ? `<div class="sec"><p style="margin:0">${L.code && L.seconds < 60 ? "Nothing in the logs points to a known problem." : "No problems found in the last launch."} If the game misbehaves, try the switches in ✎ Edit → Fixes, or copy the debug info and paste it to Claude.</p></div>`
        : "")
    }
    ${r.excerpt ? `<details><summary class="csub" style="cursor:pointer">Error lines from the logs</summary><pre style="white-space:pre-wrap;font:11.5px/1.45 monospace;background:var(--bg);padding:10px;border-radius:8px;max-height:220px;overflow:auto">${esc(r.excerpt)}</pre></details>` : ""}
    <div class="row" style="margin-top:12px"><button class="btn sm" onclick="copyDebug(${jsq(g.id)})">Copy debug info</button>${r.can_fix ? `<button class="btn sm" onclick="closeModal();openEdit().then(()=>etab(3))">All fixes…</button>` : ""}</div>`;
  } catch (e) {
    $("#ts").innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function tsFix(i, j, btn) {
  const a = S._ts.findings[i].fixes[j].action;
  btn.disabled = true;
  try {
    if (a.type === "fix") {
      const cur = await api("/api/game/fixes", { id: S.cur.id });
      await api("/api/game/fixes", { id: S.cur.id, fixes: { ...cur.fixes, [a.key]: true } });
      toast("Done — launch the game again to try it");
    } else if (a.type === "runtimes") {
      await api("/api/game/runtimes", { id: S.cur.id, verbs: a.verbs });
      toast("Installing in the background — you'll get a message when it's done, then launch again");
    } else if (a.type === "proton_next") {
      const r = await api("/api/game/proton_next", { id: S.cur.id });
      toast(`Next launch will use ${r.next}`);
    } else if (a.type === "emulators") {
      closeModal();
      await openSettings();
      etab(2);
      return;
    }
    btn.textContent = "✓ " + btn.textContent;
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}

function timePick(h) {
  modal(`<header><h3>⏱ I've got ${h >= 8 ? "all evening" : h + " hour" + (h > 1 ? "s" : "")}</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body" id="tp"><p class="hint">Looking through your games…</p></div>
  <footer>${[1, 2, 4, 8].map((x) => `<button class="btn ${x === h ? "primary" : ""}" onclick="timePick(${x})">${x >= 8 ? "Evening" : x + " hr" + (x > 1 ? "s" : "")}</button>`).join("")}</footer>`);
  api("/api/suggest", { hours: h })
    .then((r) => {
      const sec = (t, a) =>
        a.length
          ? `<div class="sec"><h5>${t}</h5>${a.map((g) => `<div class="lrow" style="grid-template-columns:44px 1fr auto">${thumb(g.cover)}<div style="cursor:pointer;min-width:0" onclick="closeModal();openGame(${jsq(g.id)})"><b>${esc(g.title)}</b><div class="csub">${esc(g.why)}</div></div><button class="btn sm primary" onclick="closeModal();play(${jsq(g.id)})">▶ Play</button></div>`).join("")}</div>`
          : "";
      $("#tp").innerHTML =
        sec("You could finish one of these", r.finish) +
          sec("Short games you haven't started", r.short) +
          sec("Pick up where you left off", r.keep) || '<p class="hint">Nothing fits yet.</p>';
      if (r.known < r.total)
        $("#tp").innerHTML +=
          `<p class="hint" style="margin:8px 0 0">Game lengths come from HowLongToBeat. Gameshelf knows them for ${r.known} of your ${r.total} installed games so far, and looks up the rest in the background.</p>`;
    })
    .catch((e) => ($("#tp").innerHTML = `<p class="hint">${esc(e.message)}</p>`));
}

async function pageRecomps() {
  const r = await api("/api/recomps");
  S._rcBusy = r.some((x) => x.job && ["downloading", "installing"].includes(x.job.state));
  if (S._rcBusy)
    setTimeout(() => {
      if (S.view.val === "recomps") renderPage(2);
    }, 4000);
  return `<p class="csub" style="margin:0 0 14px;white-space:normal">Native PC ports and recompilations of console games you own as ROMs. They run natively, usually with widescreen, high frame rates and mods, and you bring your own ROM, which you already have.</p>
   ${
     r
       .map((x) => {
         const j = x.job || {};
         const busy = ["downloading", "installing"].includes(j.state);
         return `<div class="sec"><div class="row" style="align-items:flex-start;gap:14px"><div style="flex:1;min-width:0"><b style="font-size:15px">${esc(x.name)}</b> <span class="csub">· plays ${esc(x.plays)} (${esc(x.platform)})</span>
     <div class="csub" style="white-space:normal;margin-top:4px">You own: ${x.roms.map((r) => esc(r.title)).join(", ")}</div>
     <div class="csub" style="margin-top:2px"><a href="https://github.com/${esc(x.repo)}" target="_blank" rel="noopener" style="color:var(--accent2)">${esc(x.repo)}</a>${x.tag ? ` · ${esc(x.tag)}` : ""}${x.size ? ` · ${fmtBytes(x.size)}` : ""}</div>
     ${j.state === "failed" ? `<div class="csub" style="color:#ffb3a1;white-space:normal">Install failed: ${esc(j.error || "")}</div>` : ""}</div>
     ${x.installed || j.state === "done" ? '<span class="pill">✓ In your library</span>' : busy ? `<button class="btn" disabled>${j.state === "downloading" ? "Downloading…" : "Installing…"}</button>` : x.available ? `<button class="btn primary" onclick="installRecomp(${jsq(x.repo)},this)">⬇ Install</button>` : `<span class="csub">${x.error ? "Couldn't check GitHub" : "No Linux download yet"}</span>`}</div></div>`;
       })
       .join("") ||
     '<div class="sec"><p style="margin:0">No matches yet. Gameshelf looks for Ocarina of Time, Majora\'s Mask, Super Mario 64, Mario Kart 64, Star Fox 64, Perfect Dark, Jak and Daxter and Sonic Unleashed among your ROMs.</p></div>'
   }
   <p class="hint">Installs go to your Recomp Library folder with one-click updates. The first time a port starts, it asks for your ROM.</p>`;
}
async function installRecomp(repo, btn) {
  btn.disabled = true;
  btn.textContent = "Starting…";
  try {
    await api("/api/recomps/install", { repo });
    toast("Downloading — this can take a few minutes");
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
    btn.textContent = "⬇ Install";
  }
}

async function openLeftovers() {
  modal(
    `<header><h3>🧹 Clean up leftovers</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body" id="lo"><p class="hint">Looking for leftovers from uninstalled games… this can take a minute.</p></div><footer id="lof"></footer>`,
  );
  try {
    const r = await api("/api/leftovers", {});
    S._lo = r;
    if (!r.length) {
      $("#lo").innerHTML = '<p style="margin:0">Nothing to clean up. 🎉</p>';
      return;
    }
    const ge = r.filter((x) => x.kind === "Old GE-Proton").length;
    $("#lo").innerHTML =
      (ge ? `<p class="hint" style="margin:0 0 6px"><b>${ge} old GE-Proton version${ge > 1 ? "s" : ""}</b> that no game uses — the newest two, and any version a game in Gameshelf, Steam, Heroic or Lutris is set to use, are always kept.</p>` : "") +
      `<p class="hint" style="margin:0 0 10px">Things left behind by games that aren't installed any more, and copies Gameshelf can make again. <b>Proton prefixes can hold save files</b>, so they're left unticked. Tick one only if you don't need its saves, or back them up first.</p>
    ${r.map((x, i) => `<label class="lrow" style="grid-template-columns:24px 1fr auto;cursor:pointer"><input type="checkbox" class="lo" value="${i}" ${x.warn ? "" : "checked"} onchange="loSum()"><div style="min-width:0"><b>${esc(x.title)}</b><div class="csub">${esc(x.kind)} · ${esc(x.store)}${x.warn ? ' · <span style="color:#ffb3a1">may contain saves</span>' : ""}</div></div><b>${fmtBytes(x.bytes)}</b></label>`).join("")}`;
    $("#lof").innerHTML =
      '<span class="csub" id="losum" style="margin-right:auto"></span><button class="btn" onclick="closeModal()">Cancel</button><button class="btn primary" onclick="removeLeftovers(this)">Remove selected</button>';
    loSum();
  } catch (e) {
    $("#lo").innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
function loSel() {
  return [...document.querySelectorAll(".lo:checked")].map((x) => S._lo[+x.value]);
}
function loSum() {
  const s = loSel();
  $("#losum").textContent = s.length
    ? `${s.length} selected · ${fmtBytes(s.reduce((a, x) => a + x.bytes, 0))}`
    : "Nothing selected";
}
async function removeLeftovers(btn) {
  const s = loSel();
  if (!s.length) return;
  if (!confirm(`Remove ${s.length} item${s.length > 1 ? "s" : ""} (${fmtBytes(s.reduce((a, x) => a + x.bytes, 0))})?`))
    return;
  btn.disabled = true;
  btn.textContent = "Removing…";
  try {
    const r = await api("/api/leftovers/remove", { paths: s.map((x) => x.path) });
    closeModal();
    toast(
      `Freed ${fmtBytes(r.freed)}${r.trash ? " — moved to the Trash" : ""}${r.failed ? ` (${r.failed} couldn't be removed)` : ""}`,
    );
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}

async function phonePanel() {
  const box = $("#phone");
  if (!box) return;
  try {
    const p = await api("/api/phone");
    S._ph = p;
    box.innerHTML = `<p class="hint" style="margin:0 0 12px">Browse your library, check wishlist sales and start games on this PC from your phone's browser. Your phone needs to be on the same Wi-Fi. Only phones you pair with a code can use it.</p>
   <label class="toggle" style="padding-left:0"><input type="checkbox" ${p.enabled ? "checked" : ""} onchange="phoneOn(this.checked)"> <b>Allow phone access</b></label>
   ${
     p.enabled
       ? `${
           p.running
             ? `<div class="sec" style="margin-top:10px"><div class="csub">On your phone, open</div><div style="font-size:20px;font-weight:800;margin:4px 0 10px;user-select:all">${esc(p.url)}</div>
     ${p.code ? `<div class="csub">and type this code (valid for 5 minutes):</div><div style="font-size:34px;font-weight:800;letter-spacing:8px;color:var(--accent2)">${p.code.slice(0, 3)} ${p.code.slice(3)}</div>` : `<button class="btn primary" onclick="phonePair()">Pair a phone</button>`}</div>`
             : '<p class="hint" style="color:#ffb3a1">Phone access is on but couldn\'t start (the port may be in use). Try turning it off and on.</p>'
         }
    <h5 style="margin:16px 0 6px;color:var(--mute);letter-spacing:.8px;text-transform:uppercase;font-size:12px">Paired phones</h5>
    ${p.devices.map((d) => `<div class="ver"><span>${esc(d.name)} <small class="csub">· paired ${new Date(d.added * 1000).toLocaleDateString()}${d.last ? ` · last used ${ago(d.last).toLowerCase()}` : ""}</small></span><button class="btn sm" onclick="phoneRemove(${jsq(d.id)})">Remove</button></div>`).join("") || '<p class="hint" style="margin:0">None yet.</p>'}`
       : ""
   }`;
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function phoneOn(on) {
  try {
    await api("/api/phone/enable", { on });
    phonePanel();
  } catch (e) {
    toast(e.message, 1);
    phonePanel();
  }
}
async function phonePair() {
  try {
    await api("/api/phone/pair", {});
    phonePanel();
    clearInterval(S._phT);
    S._phT = setInterval(() => {
      if (!$("#phone")) {
        clearInterval(S._phT);
        return;
      }
      phonePanel();
    }, 4000);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function phoneRemove(id) {
  await api("/api/phone/remove", { id });
  phonePanel();
}

/* ---------- 1.9: duplicates, emulator display, co-op, profiles, cloud, recap, drop folder ---------- */
async function pageDups() {
  const r = await api("/api/duplicates");
  return `<p class="csub" style="margin:0 0 14px;white-space:normal">Games you have more than once, like two copies of the same ROM or two folders for the same port. Gameshelf suggests keeping the one you've played (marked <b>Keep</b>). <b>Hide</b> just takes a copy off your shelf. <b>Move to Trash</b> removes the file, and you can get it back from the Trash.</p>
   ${
     r
       .map(
         (
           d,
           gi,
         ) => `<div class="sec"><div class="row" style="justify-content:space-between"><b style="font-size:15px">${esc(d.title)}</b><span class="csub">${d.items.length} copies${d.extra_bytes ? ` · ${fmtBytes(d.extra_bytes)} in the extras` : ""}</span></div>
     ${d.items
       .map(
         (
           x,
         ) => `<div class="lrow" style="grid-template-columns:44px 1fr auto">${thumb(x.cover)}<div style="min-width:0"><b>${esc(x.name || x.title)}</b> ${x.id === d.keep ? '<span class="pill" style="font-size:11px;color:var(--ok)">Keep</span>' : ""}${x.hidden ? '<span class="pill" style="font-size:11px">Hidden</span>' : ""}
       <div class="csub">${fmtBytes(x.bytes)} · ${x.playtime ? fmtTime(x.playtime) + " played" : "never played"} · ${esc(x.store)}</div><div class="csub" style="font-size:11px">${esc(x.path || "")}</div></div>
       <div class="row">${x.id === d.keep ? "" : `${x.hidden ? "" : `<button class="btn sm" onclick="dupAct([${jsq(x.id)}],'hide')">Hide</button>`}<button class="btn sm" onclick="dupAct([${jsq(x.id)}],'trash',${jsq(x.name || x.title)})">🗑 Move to Trash</button>`}</div></div>`,
       )
       .join("")}
     <div class="row" style="margin-top:6px"><button class="btn sm ghost" onclick="dupAct(${esc(JSON.stringify(d.items.map((x) => x.id)))},'keep')">These aren't duplicates</button></div></div>`,
       )
       .join("") || '<div class="sec"><p style="margin:0">No duplicates found. 🎉</p></div>'
   }`;
}
async function dupAct(ids, action, name) {
  if (action === "trash" && !confirm(`Move ${name} to the Trash?`)) return;
  try {
    const r = await api("/api/duplicates/act", { ids, action });
    toast(
      action === "trash"
        ? r.done
          ? `Moved to the Trash — freed ${fmtBytes(r.freed)}`
          : "Couldn't move it to the Trash"
        : action === "hide"
          ? "Hidden"
          : "Got it — they won't show here again",
    );
    await load();
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
  }
}

async function emuDisplayPanel() {
  const box = $("#emudisp");
  if (!box) return;
  try {
    const r = await api("/api/emu_display");
    if (!r.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = `<div class="sec" style="margin-bottom:14px"><h5>Widescreen & HD</h5><p class="hint" style="margin:0 0 8px">Changes the emulator's own settings. Close the emulator first. Widescreen uses each emulator's built-in patches or hacks, which a few games don't like; you can switch it off per PS2 game in ✎ Edit → Launch.</p>
   ${r
     .map(
       (
         e,
       ) => `<div class="ver" style="gap:10px;flex-wrap:wrap"><span><b>${esc(e.name)}</b> <small class="csub">${esc(e.consoles.join(", "))}${e.found ? "" : " · start it once first"}</small></span>
    <span class="row"><label class="toggle" style="padding:0"><input type="checkbox" ${e.widescreen ? "checked" : ""} ${e.found ? "" : "disabled"} onchange="setEmuDisp('${e.emu}')" id="ews_${e.emu}"> Widescreen</label>
    <select class="in" style="width:auto;padding:5px 8px" id="esc_${e.emu}" ${e.found ? "" : "disabled"} onchange="setEmuDisp('${e.emu}')">${[
      [1, "Native"],
      [2, "2× (720p)"],
      [3, "3× (1080p)"],
      [4, "4× (1440p)"],
      [6, "6× (4K)"],
    ]
      .map(([v, l]) => `<option value="${v}" ${e.scale === v ? "selected" : ""}>${l}</option>`)
      .join("")}</select></span></div>`,
     )
     .join("")}</div>`;
  } catch (e) {
    box.innerHTML = "";
  }
}
async function setEmuDisp(emu) {
  try {
    await api("/api/emu_display", { emu, widescreen: $("#ews_" + emu).checked, scale: +$("#esc_" + emu).value });
    toast("Saved — takes effect next time the emulator starts");
  } catch (e) {
    toast(e.message, 1);
    emuDisplayPanel();
  }
}
async function setPs2Ws(v) {
  try {
    await api("/api/game/ps2_widescreen", { id: S.cur.id, mode: v });
    S.cur.ps2_widescreen = v;
    toast("Saved");
  } catch (e) {
    toast(e.message, 1);
  }
}
const FEAT = { local_coop: "👥 Couch co-op", local_pvp: "🆚 Couch versus", online_coop: "🌐 Online co-op" };

function profBtn() {
  const p = S.profile || { name: "Me", color: "#ff7a45" };
  return `<button class="btn" onclick="openProfiles()" title="Switch profile" style="padding:6px 10px;display:flex;gap:7px;align-items:center"><span style="width:22px;height:22px;border-radius:50%;background:${esc(p.color)};display:inline-flex;align-items:center;justify-content:center;font-weight:800;color:#160b05;font-size:12px">${esc((p.name || "?")[0].toUpperCase())}</span><span style="max-width:90px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.name)}</span></button>`;
}
async function loadProfiles() {
  try {
    const r = await api("/api/profiles");
    S.profiles = r;
    S.profile = r.profiles.find((p) => p.id === r.active) || r.profiles[0];
    $("#profbtn").innerHTML = profBtn();
    document.body.classList.toggle("kids", !!S.profile.kids);
  } catch (e) {}
}
function openProfiles() {
  const r = S.profiles;
  modal(`<header><h3>Who's playing?</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
  <div class="tiles" style="grid-template-columns:repeat(auto-fill,minmax(130px,1fr))">${r.profiles.map((p) => `<div class="tile ${p.id === r.active ? "on" : ""}" style="cursor:pointer;text-align:center" onclick="switchProfile('${p.id}')"><div style="width:56px;height:56px;border-radius:50%;background:${esc(p.color)};margin:4px auto 10px;display:flex;align-items:center;justify-content:center;font-size:24px;font-weight:800;color:#160b05">${esc(p.name[0].toUpperCase())}</div><b style="font-size:15px">${esc(p.name)}</b><span style="display:block">${p.kids ? "Kids" : p.id === "main" ? "Main profile" : "&nbsp;"}</span></div>`).join("")}</div>
  <p class="hint" style="margin:0">Each profile has its own favorites, statuses, ratings, notes, play time and "continue playing". Kids profiles only show games that aren't rated mature.</p></div>
  <footer>${S.profile && S.profile.kids ? "" : '<button class="btn" onclick="manageProfiles()">Manage profiles…</button>'}</footer>`);
}
async function switchProfile(id) {
  if (id === S.profiles.active) return closeModal();
  let pin;
  const target = S.profiles.profiles.find((p) => p.id === id);
  if (S.profile.kids && !target.kids) {
    pin = await askText("Enter the PIN to leave the kids profile", "", { type: "password", ok: "Leave" });
    if (pin === null) return;
  }
  try {
    await api("/api/profiles/switch", { id, pin });
    closeModal();
    await loadProfiles();
    await load();
    toast(`Hi, ${target.name}!`);
  } catch (e) {
    toast(e.message, 1);
  }
}
function manageProfiles() {
  const r = S.profiles;
  S._pe = JSON.parse(JSON.stringify(r.profiles));
  const draw = () => {
    $("#pe").innerHTML = S._pe
      .map(
        (p, i) => `<div class="row" style="margin-bottom:8px">
   <input type="color" value="${esc(p.color)}" onchange="S._pe[${i}].color=this.value" style="width:40px;height:36px;border:none;background:none">
   <input class="in" value="${esc(p.name)}" onchange="S._pe[${i}].name=this.value" style="flex:1">
   ${p.id === "main" ? '<span class="csub" style="width:150px">Main profile</span>' : `<label class="toggle" style="padding:0;width:150px"><input type="checkbox" ${p.kids ? "checked" : ""} onchange="S._pe[${i}].kids=this.checked"> Kids profile</label><button class="btn sm ghost" onclick="S._pe.splice(${i},1);S._peDraw()">✕</button>`}</div>`,
      )
      .join("");
  };
  S._peDraw = draw;
  modal(`<header><h3>Manage profiles</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body"><div id="pe"></div>
   <button class="btn" onclick="S._pe.push({name:'Player ${S._pe.length + 1}',color:['#7aa2ff','#62d394','#ffcf6b','#c88bff','#ff6b9a'][S._pe.length%5],kids:false});S._peDraw()">＋ Add a profile</button>
   <label class="f" style="margin-top:16px"><span>PIN for leaving kids profiles ${r.has_pin ? "(set — type a new one to change it)" : "(needed if you add a kids profile)"}</span><input class="in" id="pe_pin" type="password" inputmode="numeric" maxlength="8" placeholder="4–8 digits"></label>
   <p class="hint">Kids profiles hide games Steam rates mature, and any you mark with "Hide from kids" in ✎ Edit. Games that aren't from Steam are shown unless you mark them.</p></div>
   <footer><button class="btn" onclick="closeModal()">Cancel</button><button class="btn primary" onclick="saveProfilesUI()">Save</button></footer>`);
  draw();
}
async function saveProfilesUI() {
  try {
    await api("/api/profiles", { profiles: S._pe, pin: $("#pe_pin").value.trim() });
    closeModal();
    await loadProfiles();
    await load();
    toast("Profiles saved");
  } catch (e) {
    toast(e.message, 1);
  }
}

async function cloudPanel() {
  const box = $("#cloud");
  if (!box) return;
  try {
    const c = await api("/api/cloud");
    const busy = c.job && ["connecting", "uploading", "downloading"].includes(c.job.state);
    const names = { drive: "Google Drive", dropbox: "Dropbox", onedrive: "OneDrive" };
    box.innerHTML = `<h5 style="margin:22px 0 8px;color:var(--mute);letter-spacing:.8px;text-transform:uppercase;font-size:12px">Cloud copy</h5>
   <p class="hint" style="margin:0 0 8px">Also keep your save backups in the cloud, so a dead drive doesn't take your saves with it. Uses rclone, which Gameshelf downloads if needed.</p>
   ${
     c.connected
       ? `<p style="margin:0 0 8px">Connected to <b>${esc(names[c.provider] || c.provider || "your cloud")}</b>${c.last ? ` · last upload ${ago(c.last).toLowerCase()}` : ""}</p>
     ${c.pending ? `<div class="sec" style="margin:0 0 10px"><p style="margin:0 0 8px"><b>There are save backups in this cloud already.</b> Nothing is uploaded from this PC until you choose.</p><div class="row" style="flex-wrap:wrap"><button class="btn primary" ${busy ? "disabled" : ""} onclick="cloudGet()">⬇ Get my backups</button><button class="btn" ${busy ? "disabled" : ""} onclick="cloudOnlyUpload()">Don't get them, just upload</button></div></div>` : ""}
     <label class="toggle" style="padding-left:0"><input type="checkbox" ${c.auto ? "checked" : ""} onchange="api('/api/cloud/auto',{on:this.checked})"> Upload after every save backup</label>
     <div class="row" style="flex-wrap:wrap">${c.pending ? "" : `<button class="btn" ${busy ? "disabled" : ""} onclick="cloudGet()">⬇ Get backups from the cloud</button>`}<button class="btn" ${busy || c.pending ? "disabled" : ""} onclick="api('/api/cloud/upload',{}).then(()=>{toast('Uploading…');setTimeout(cloudPanel,1500)})">Upload now</button><button class="btn ghost" onclick="cloudConnect(true)">Switch account…</button></div>`
       : `<div class="row"><select class="in" id="cl_p" style="width:auto">${Object.entries(names)
           .map(([k, v]) => `<option value="${k}">${v}</option>`)
           .join(
             "",
           )}</select><button class="btn primary" ${busy ? "disabled" : ""} onclick="cloudConnect()">Connect</button></div>`
   }
   ${c.job ? `<p class="hint" style="margin-top:8px;${c.job.state === "failed" ? "color:#ffb3a1" : ""}">${esc(c.job.msg || "")}</p>` : ""}`;
    if (busy) setTimeout(cloudPanel, 3000);
  } catch (e) {
    box.innerHTML = "";
  }
}
async function cloudGet() {
  try {
    await api("/api/cloud/download", {});
    toast("Getting your save backups…");
    setTimeout(cloudPanel, 800);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function cloudOnlyUpload() {
  if (!confirm("Upload this PC's backups without getting the ones in the cloud?\n\nFor PC games that are in both, this PC's list of backups replaces the one in the cloud, so the older ones there can't be restored any more.")) return;
  try {
    await api("/api/cloud/upload", { start: true });
    toast("Uploading…");
    setTimeout(cloudPanel, 1500);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function cloudConnect(sw) {
  const p = sw
    ? await askText("Which one do you want to use?", "drive", { options: { drive: "Google Drive", dropbox: "Dropbox", onedrive: "OneDrive" }, ok: "Connect" })
    : $("#cl_p").value;
  if (!p) return;
  try {
    await api("/api/cloud/connect", { provider: p.trim() });
    toast("Your browser will open — sign in and allow access");
    setTimeout(cloudPanel, 1500);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function showRecap() {
  try {
    const r = await api("/api/recap", {});
    modal(
      `<header><h3>📅 ${esc(r.title)}</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">${r.lines.map((l) => `<p style="margin:0 0 10px">${esc(l)}</p>`).join("")}</div>`,
    );
  } catch (e) {
    toast(e.message, 1);
  }
}
async function rerunNongames(btn) {
  btn.disabled = true;
  try {
    const r = await api("/api/nongames/run", {});
    toast(
      r.hidden
        ? `Hid ${r.hidden} launcher${r.hidden > 1 ? "s" : ""}/tool${r.hidden > 1 ? "s" : ""}`
        : "Nothing new to hide",
    );
    await load();
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}

const fmtm = (m) => (m < 60 ? Math.round(m) + " min" : (m / 60).toFixed(m < 600 ? 1 : 0).replace(/\.0$/, "") + " hrs");
/* ---------- 1.10: search words, backlog planner, health check, share page ---------- */
const QPLAT = {
  ps1: "PlayStation",
  psx: "PlayStation",
  ps2: "PlayStation 2",
  ps3: "PlayStation 3",
  psp: "PSP",
  n64: "Nintendo 64",
  gc: "GameCube",
  gamecube: "GameCube",
  wii: "Wii",
  switch: "Nintendo Switch",
  switch2: "Switch 2",
  gba: "Game Boy Advance",
  gbc: "Game Boy Color",
  gb: "Game Boy",
  ds: "Nintendo DS",
  nds: "Nintendo DS",
  "3ds": "Nintendo 3DS",
  snes: "Super Nintendo",
  nes: "NES",
  genesis: "Genesis",
  megadrive: "Genesis",
  dreamcast: "Dreamcast",
  dc: "Dreamcast",
  xbox: "Xbox",
  x360: "Xbox 360",
  xbox360: "Xbox 360",
  pc: "PC",
};
const QGENRE = {
  rpg: "rpg|role",
  jrpg: "rpg|role",
  shooter: "shoot",
  fps: "shoot",
  platformer: "platform",
  horror: "horror",
  racing: "racing",
  fighting: "fight",
  puzzle: "puzzle",
  strategy: "strategy",
  sports: "sport",
  sim: "simulation",
  simulation: "simulation",
  action: "action",
  adventure: "adventure",
  indie: "indie",
  stealth: "stealth",
  survival: "survival",
  open: "open world",
  roguelike: "rogue",
  metroidvania: "metroidvania",
};
function qparse(q, textOnly) {
  const words = [],
    filters = [];
  const toks = (q || "").match(/"[^"]*"|\S+/g) || [];
  const hl = (g) => g.hltb_main || 0;
  for (const raw of toks) {
    const t = raw.toLowerCase();
    let f = null;
    if (/^".*"$/.test(raw)) {
      words.push(t.slice(1, -1));
      continue;
    }
    if (textOnly) {
      words.push(t);
      continue;
    }
    if (QPLAT[t]) f = [QPLAT[t], (g) => g.platform === QPLAT[t]];
    else if (["steam", "epic", "gog", "amazon", "lutris", "heroic"].includes(t))
      f = [
        t[0].toUpperCase() + t.slice(1),
        (g) => (g.store || "").toLowerCase().includes(t) || (t === "heroic" && g.source === "heroic"),
      ];
    else if (["emulated", "rom", "roms", "retro"].includes(t)) f = ["Emulated", (g) => g.source === "rom"];
    else if (["recomp", "recomps", "port", "ports"].includes(t))
      f = ["PC ports", (g) => /\(PC Port\)|recomp|port/i.test(g.title) || g.store === "Recomp Library"];
    else if (["playing", "backlog", "beaten", "dropped"].includes(t))
      f = [t[0].toUpperCase() + t.slice(1), (g) => g.status === t];
    else if (["finished", "completed", "done"].includes(t)) f = ["Beaten", (g) => g.status === "beaten"];
    else if (["unplayed", "untouched", "neverplayed"].includes(t))
      f = ["Never played", (g) => g.installed && !g.playtime && !g.last_played];
    else if (t === "played") f = ["Played", (g) => g.playtime > 0];
    else if (t === "installed") f = ["Installed", (g) => g.installed];
    else if (["uninstalled", "notinstalled"].includes(t)) f = ["Not installed", (g) => !g.installed];
    else if (["fav", "favs", "favorite", "favorites", "★"].includes(t)) f = ["★ Favorites", (g) => g.favorite];
    else if (t === "short") f = ["Short (≤ 8 hrs)", (g) => hl(g) && hl(g) <= 8];
    else if (t === "medium") f = ["8–25 hrs", (g) => hl(g) > 8 && hl(g) <= 25];
    else if (t === "long") f = ["Long (25+ hrs)", (g) => hl(g) > 25];
    else if (/^[<>]\d+h?$/.test(t)) {
      const n = +t.slice(1).replace("h", "");
      f = [(t[0] === "<" ? "Under " : "Over ") + n + " hrs", (g) => hl(g) && (t[0] === "<" ? hl(g) < n : hl(g) > n)];
    } else if (["coop", "co-op", "couch"].includes(t))
      f = ["👥 Couch co-op", (g) => (g.features || []).includes("local_coop")];
    else if (["versus", "pvp"].includes(t)) f = ["🆚 Couch versus", (g) => (g.features || []).includes("local_pvp")];
    else if (t === "online") f = ["🌐 Online co-op", (g) => (g.features || []).includes("online_coop")];
    else if (["multiplayer", "mp"].includes(t))
      f = ["Multiplayer", (g) => (g.features || []).some((x) => /coop|pvp/.test(x))];
    else if (QGENRE[t])
      f = [
        { rpg: "RPG", jrpg: "RPG", fps: "Shooter", sim: "Simulation", open: "Open world" }[t] ||
          t[0].toUpperCase() + t.slice(1),
        (g) => new RegExp(QGENRE[t], "i").test(g.genres || ""),
      ];
    else if (/^(\d0)s$/.test(t) || /^(19|20)\d0s$/.test(t)) {
      let d = +t.slice(0, -1);
      if (d < 100) d += d < 30 ? 2000 : 1900;
      f = [d + "s", (g) => g.year >= d && g.year < d + 10];
    } else if (/^(19[5-9]\d|20\d\d)$/.test(t)) f = [t, (g) => g.year === +t];
    else if (/^[1-5]★\+?$/.test(t) || /^[1-5]stars?\+?$/.test(t)) {
      const n = +t[0];
      f = [n + "★ and up", (g) => (g.rating || 0) >= n];
    } else if (t === "rated") f = ["Rated", (g) => g.rating > 0];
    else if (t === "unrated") f = ["Not rated", (g) => !g.rating];
    else if (["platinum", "gold", "silver", "bronze", "borked"].includes(t))
      f = ["ProtonDB " + t, (g) => g.protondb === t];
    if (f) filters.push({ tok: raw, label: f[0], fn: f[1] });
    else words.push(t);
  }
  return { words, filters };
}
function qchips() {
  const box = $("#qchips");
  if (!box) return;
  if (S._qtext) {
    box.innerHTML = '<span class="csub">Searching titles</span>';
    return;
  }
  const { filters, words } = qparse(S.q);
  box.innerHTML = filters.length
    ? filters
        .map(
          (f) =>
            `<span class="chip on" style="cursor:pointer" title="Remove" onclick="qdrop(${jsq(f.tok)})">${esc(f.label)} ✕</span>`,
        )
        .join("") + (words.length ? `<span class="csub">+ “${esc(words.join(" "))}”</span>` : "")
    : "";
}
function qdrop(tok) {
  S.q = (S.q.match(/"[^"]*"|\S+/g) || []).filter((x) => x !== tok).join(" ");
  $("#q").value = S.q;
  renderGrid();
}
function qmatch(g) {
  const { words, filters } = S._qp || qparse(S.q);
  const hay = (g.title + " " + (g.store || "") + " " + (g.platform || "")).toLowerCase();
  return filters.every((f) => f.fn(g)) && words.every((w) => hay.includes(w));
}

async function pagePlan() {
  const r = await api("/api/plan");
  S._plan = r;
  const opts = S.games.filter((g) => g.primary && !g.hidden && !r.items.some((i) => i.id === g.id));
  const fd = (d) =>
    new Date(d + "T12:00").toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      year: new Date(d).getFullYear() !== new Date().getFullYear() ? "numeric" : undefined,
    });
  const last = [...r.items].reverse().find((i) => i.done_by);
  return `<div class="sec"><div class="row" style="flex-wrap:wrap;gap:18px"><div style="flex:1;min-width:240px"><b style="font-size:17px">${r.items.length ? `${r.items.length} game${r.items.length > 1 ? "s" : ""} · about ${fmtm(r.total_remaining)} to go` : "Plan the games you want to finish"}</b>
    <div class="csub" style="white-space:normal">${r.items.length && last ? `At ${r.weekly_guess ? "about 5 hrs a week (a guess until Gameshelf has a few weeks of your play time)" : `your usual ${fmtm(r.weekly)} a week`}, you'll be through ${r.unknown ? "the ones with known lengths" : "the list"} around <b style="color:var(--accent2)">${fd(last.done_by)}</b>.` : "Add games in the order you want to play them. Lengths come from HowLongToBeat, or set your own."}</div></div>
    <div class="row" style="min-width:300px;flex:1"><input class="in" list="planopts" id="plan_add" placeholder="Add a game…" onkeydown="if(event.key==='Enter')planAddByName()"><datalist id="planopts">${opts
      .slice(0, 3000)
      .map((g) => `<option value="${esc(g.title)}">`)
      .join("")}</datalist><button class="btn primary" onclick="planAddByName()">＋ Add</button></div></div></div>
   <div class="sec" id="planlist">${
     r.items
       .map(
         (
           x,
           i,
         ) => `<div class="lrow plan" draggable="true" data-id="${esc(x.id)}" style="grid-template-columns:18px 44px 1fr 170px auto">
     <span class="csub" style="cursor:grab" title="Drag to reorder">⋮⋮</span>${thumb(x.cover)}
     <div style="min-width:0;cursor:pointer" onclick="openGame(${jsq(x.id)})"><b>${i + 1}. ${esc(x.title)}</b><div class="csub">${esc(x.platform)} · ${x.played ? fmtm(x.played) + " played" : "not started"}${x.est ? ` of ~${fmtm(x.est)}${x.est_custom ? " (your estimate)" : ""}` : " · length unknown"}</div></div>
     <div>${x.est ? `<div class="hbar"><i style="width:${Math.round(100 * (x.progress || 0))}%"></i></div><div class="csub" style="margin-top:4px">${Math.round(100 * (x.progress || 0))}% · ${x.remaining ? fmtm(x.remaining) + " left" : "almost done"}${x.done_by ? ` · ~${fd(x.done_by)}` : ""}</div>` : `<button class="btn sm" onclick="planHours(${jsq(x.id)})">Set length…</button>`}</div>
     <div class="row" style="gap:4px"><button class="btn sm ghost" title="Move up" ${i ? "" : "disabled"} onclick="planMove(${i},-1)" aria-label="Move up">▲</button><button class="btn sm ghost" title="Move down" ${i < r.items.length - 1 ? "" : "disabled"} onclick="planMove(${i},1)" aria-label="Move down">▼</button>
      ${x.est ? `<button class="btn sm ghost" title="Change length" onclick="planHours(${jsq(x.id)})" aria-label="Change length">⏱</button>` : ""}<button class="btn sm" title="Finished it" onclick="planDone(${jsq(x.id)})">✓ Beat it</button><button class="btn sm ghost" title="Take off the plan" onclick="planRemove(${jsq(x.id)})" aria-label="Take off the plan">✕</button></div></div>`,
       )
       .join("") ||
     '<p class="hint" style="margin:0">Nothing planned yet. Add games above, or use “📋 Add to plan” on any game\'s page.</p>'
   }</div>`;
}
function planWire() {
  const list = $("#planlist");
  if (!list) return;
  let drag = null;
  list.querySelectorAll(".plan").forEach((el) => {
    el.ondragstart = () => {
      drag = el;
      el.style.opacity = 0.4;
    };
    el.ondragend = () => {
      el.style.opacity = 1;
      const ids = [...list.querySelectorAll(".plan")].map((x) => x.dataset.id);
      api("/api/plan", { ids }).then(() => renderPage(2));
    };
    el.ondragover = (e) => {
      e.preventDefault();
      if (!drag || drag === el) return;
      const r = el.getBoundingClientRect();
      el.parentNode.insertBefore(drag, e.clientY < r.top + r.height / 2 ? el : el.nextSibling);
    };
  });
}
async function planAddByName() {
  const v = $("#plan_add").value.trim().toLowerCase();
  const g =
    S.games.find((x) => x.primary && x.title.toLowerCase() === v) ||
    S.games.find((x) => x.primary && x.title.toLowerCase().includes(v));
  if (!v) return;
  if (!g) return toast("No game by that name");
  await planAdd(g.id);
}
async function planAdd(id) {
  await api("/api/plan/add", { id });
  toast("Added to your plan");
  if (S.view.kind === "page") renderPage(2);
  else if (S.cur && S.cur.id === id) openGame(id);
}
async function planRemove(id) {
  await api("/api/plan/remove", { id });
  renderPage(2);
}
async function planMove(i, d) {
  const ids = S._plan.items.map((x) => x.id);
  [ids[i], ids[i + d]] = [ids[i + d], ids[i]];
  await api("/api/plan", { ids });
  renderPage(2);
}
async function planHours(id) {
  const x = S._plan.items.find((i) => i.id === id);
  const v = await askText(
    `How many hours do you think ${x.title} takes? (leave empty to use HowLongToBeat)`,
    x.est_custom ? Math.round(x.est / 6) / 10 : "",
  );
  if (v === null) return;
  await api("/api/game/meta", { id, plan_hours: v.trim() ? +v : null });
  renderPage(2);
}
async function planDone(id) {
  await api("/api/game/meta", { id, status: "beaten" });
  await api("/api/plan/remove", { id });
  toast("Nice! Marked as beaten 🎉");
  await load();
  renderPage(2);
}

async function pageHealth() {
  const r = await api("/api/health_check");
  const ic = { error: "⛔", warn: "⚠️", info: "ℹ️" };
  const emu = r.issues.some((i) => i.kind === "emulator" && i.level !== "info");
  return `<p class="csub" style="margin:0 0 14px;white-space:normal">Checked ${r.checked} installed games for anything that would stop them from starting. ${r.issues.some((i) => i.level === "error") ? "" : "Nothing serious found."}</p>
   ${emu ? `<div class="sec"><button class="btn primary" onclick="setupAllEmus(this)">Set up all emulators</button> <small style="color:var(--mute)">installs the missing ones and sets them up</small>${biosDropZone()}</div>` : ""}
   ${
     r.issues
       .map(
         (
           x,
         ) => `<div class="sec"><b>${ic[x.level]} ${esc(x.title)}</b>${x.detail ? `<p class="csub" style="white-space:normal;margin:4px 0 8px">${esc(x.detail)}</p>` : ""}
    ${(x.fixes || []).length ? `<div class="row" style="flex-wrap:wrap">${x.fixes.map((f) => `<button class="btn sm primary" onclick="fixEmu('${f.kind}',${jsq(f.id)},this)">${esc(f.label)}</button>`).join("")}</div>` : ""}
    ${(x.games || [])
      .slice(0, 12)
      .map(
        (
          g,
        ) => `<div class="lrow" style="grid-template-columns:1fr auto;padding:6px 0"><div style="min-width:0"><b style="font-weight:600">${esc(g.title)}</b>${x.kind === "missing" ? `<div class="csub" style="font-size:11px">${esc(g.path || "")}</div>` : ""}</div>
      <div class="row">${(x.actions || [])
        .map(
          (a) =>
            ({
              locate: `<button class="btn sm" onclick="hcLocate(${jsq(g.id)})">Locate file…</button>`,
              hide: `<button class="btn sm ghost" onclick="hcHide(${jsq(g.id)})">Hide</button>`,
              troubleshoot: `<button class="btn sm" onclick="openGame(${jsq(g.id)}).then((ok)=>ok&&troubleshoot())">🩺 Troubleshoot</button>`,
              cover: `<button class="btn sm" onclick="openGame(${jsq(g.id)}).then((ok)=>ok&&openCovers())">🖼 Change cover</button>`,
              open: `<button class="btn sm" onclick="openGame(${jsq(g.id)})">Open</button>`,
            })[a] || "",
        )
        .join("")}</div></div>`,
      )
      .join("")}
    ${(x.games || []).length > 12 ? `<p class="csub" style="margin:6px 0 0">…and ${x.games.length - 12} more</p>` : ""}</div>`,
       )
       .join("") || '<div class="sec"><p style="margin:0">✅ Everything looks good.</p></div>'
   }
   <button class="btn" onclick="renderPage(2)">↻ Check again</button>`;
}
async function hcLocate(id) {
  const r = await api("/api/pick", { kind: "file" });
  if (!r.path) return;
  try {
    await api("/api/game/update", { id, launch_file: r.path });
    toast("Updated");
    await load();
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
  }
}
async function hcHide(id) {
  await api("/api/game/flag", { id, hidden: 1 });
  await load();
  renderPage(2);
}

function openShare() {
  const p = S.profile || {};
  modal(`<header><h3>🔗 Share my collection</h3><button class="btn ghost" onclick="closeModal()" aria-label="Close">✕</button></header><div class="body">
  <p class="hint" style="margin:0 0 12px">Makes a single web page of your games, with covers, search and platform filters, that you can send to anyone or put online. It opens in any browser, nothing to install.</p>
  <label class="f"><span>Whose games</span><input class="in" id="sh_name" value="${esc(p.id === "main" || !p.name ? "" : p.name)}" placeholder="Your name (shown as “Name's games”)"></label>
  <label class="toggle" style="padding-left:0"><input type="radio" name="sh_sc" value="installed" checked> Installed games</label>
  <label class="toggle" style="padding-left:0"><input type="radio" name="sh_sc" value="all"> Everything I own (including not installed)</label>
  <label class="toggle" style="padding-left:0;margin-top:6px"><input type="checkbox" id="sh_h" checked> Show hours played</label>
  <label class="toggle" style="padding-left:0"><input type="checkbox" id="sh_r" checked> Show my ratings</label>
  <p class="hint">Hidden games are always left out. To leave out others, tick “Leave out of my shared page” in a game's ✎ Edit → Details.</p><div id="sh_res"></div></div>
  <footer><button class="btn" onclick="closeModal()">Close</button><button class="btn primary" id="sh_go" onclick="buildShare()">Make the page</button></footer>`);
}
async function buildShare() {
  const b = $("#sh_go");
  b.disabled = true;
  b.textContent = "Making it…";
  try {
    const r = await api("/api/share", {
      name: $("#sh_name").value.trim(),
      scope: document.querySelector("input[name=sh_sc]:checked").value,
      hours: $("#sh_h").checked,
      ratings: $("#sh_r").checked,
    });
    S._share = r;
    $("#sh_res").innerHTML =
      `<div class="sec" style="margin-top:8px"><b>✓ Saved ${r.games} games</b> <span class="csub">· ${fmtBytes(r.bytes)}</span><div class="csub" style="margin:4px 0 10px">${esc(r.path)}</div>
    <div class="row"><button class="btn primary" onclick="api('/api/open_path',{path:S._share.path})">Open it</button><button class="btn" onclick="api('/api/open_path',{path:S._share.path,folder:true})">Show in folder</button></div>
    <p class="hint" style="margin:10px 0 0">Send the file to friends, or upload it to any web host (for example Netlify Drop or GitHub Pages) to get a link. Covers from Steam load from the internet; the rest are inside the file.</p></div>`;
  } catch (e) {
    toast(e.message, 1);
  }
  b.disabled = false;
  b.textContent = "Make it again";
}

/* ---------- Steam Deck ---------- */
async function deckPanel() {
  const box = $("#deckp");
  if (!box) return;
  try {
    const d = await api("/api/deck");
    const ok = (x) => (x ? '<b style="color:var(--ok)">✓</b>' : '<b style="color:#ffb3a1">✗</b>');
    box.innerHTML = `<p class="hint" style="margin:0 0 12px">${d.edition === "deck" ? "You're on the Steam Deck build of Gameshelf." : "These settings are for using Gameshelf on a Steam Deck."} ${d.game_mode ? "Running in Game Mode." : "Running in Desktop Mode."}</p>
   <div class="sec"><h5>Game Mode</h5><p class="csub" style="white-space:normal;margin:0 0 8px">Adds Gameshelf to your Steam library (under Non-Steam) with its own artwork, so you can open it from Game Mode like a game. It opens fullscreen in controller mode.</p>
    ${d.shortcut ? '<p style="margin:0 0 8px">✓ Gameshelf is in your Steam library.</p>' : ""}
    <div class="row"><button class="btn ${d.shortcut ? "" : "primary"}" onclick="deckShortcut(this,false)">${d.shortcut ? "Add it again" : "Add Gameshelf to Steam"}</button>${d.steam_running ? '<button class="btn" onclick="deckShortcut(this,true)">Close Steam, add it and reopen Steam</button>' : ""}</div>
    ${d.steam_running ? '<p class="hint" style="margin:6px 0 0">Steam has to be closed for a moment to add it, otherwise it overwrites the change.</p>' : ""}
    <div class="ver" style="margin-top:8px"><span>A Chromium-based browser for the Gameshelf window</span>${d.chromium ? ok(true) : '<span class="csub">Install Chromium from Discover</span>'}</div></div>
   <div class="sec"><h5>EmuDeck & SD card</h5>${d.emulation_roots.length ? `<p class="csub" style="margin:0 0 6px">Found: ${d.emulation_roots.map(esc).join(", ")}</p>` : '<p class="csub" style="margin:0">No EmuDeck or RetroDECK folders found.</p>'}
    ${d.emudeck_folders.map((f) => `<div class="ver"><span>${esc(f.path)}</span><small class="csub">${esc(f.platform)}</small></div>`).join("")}
    ${Object.keys(d.appimage_emulators).length ? `<p class="csub" style="margin:8px 0 4px">Emulator AppImages: ${Object.keys(d.appimage_emulators).map(esc).join(", ")}</p>` : ""}
    <button class="btn" style="margin-top:8px" onclick="api('/api/deck/setup',{}).then(r=>{toast(Object.keys(r.done).length?'Added '+Object.entries(r.done).map(([k,v])=>v+' '+k.replace('_',' ')).join(', '):'Nothing new found');load();deckPanel()})">Look for ROMs and emulators again</button></div>
   <div class="sec"><h5>Battery</h5><label class="toggle" style="padding-left:0"><input type="checkbox" id="s_bat" ${d.battery_saver ? "checked" : ""} onchange="api('/api/settings',{battery_saver:this.checked}).then(()=>toast('Saved'))"> Battery saver: only look things up online (covers, ratings, prices, sizes) while plugged in</label>
    <p class="csub" style="margin:4px 0 0">${d.on_battery ? "On battery right now." : "Plugged in right now."} For per-game frame-rate limits, use ✎ Edit → Launch → FPS limit. Steam's own Performance menu (…) applies to everything you start from Gameshelf.</p></div>`;
  } catch (e) {
    box.innerHTML = `<p class="hint">${esc(e.message)}</p>`;
  }
}
async function deckShortcut(btn, close) {
  btn.disabled = true;
  if (close) toast("Closing Steam for a moment…");
  try {
    await api("/api/deck/shortcut", { close_steam: close });
    toast("Added! Find Gameshelf in Steam under Library → Non-Steam");
    deckPanel();
  } catch (e) {
    toast(e.message === "steam-running" ? "Steam is open — use “Close Steam, add it and reopen Steam”" : e.message, 1);
    btn.disabled = false;
  }
}
