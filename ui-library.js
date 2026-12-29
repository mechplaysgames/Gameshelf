/* Gameshelf: the sidebar, the grid and list, the right-click menu and selecting several games. */
/* ---------- sidebar ---------- */
function renderSide() {
  const shown = S.games.filter((g) => !g.hidden && (g.installed || S.showOff));
  const live = S.hideBeaten ? shown.filter((g) => g.status !== "beaten") : shown;
  const cnt = (f) => live.filter(f).length,
    by = (k) => {
      const m = {};
      live.forEach((g) => (m[g[k]] = (m[g[k]] || 0) + 1));
      return Object.entries(m).sort((a, b) => b[1] - a[1]);
    };
  const own = (S.settings.ui || {}).beaten || {};       // shelves with a choice of their own count their games by it
  const count = (v, n) =>
    own[placeKey(v)] === undefined ? n : v.kind === "smart" ? smartGames(smarts().find((c) => c.id === v.val)).filter((g) => g.status !== "beaten" || !beatenHidden(v)).length : inPlace(v).length;
  const nav = (kind, val, label, n) =>
    `<div class="nav ${S.view.kind === kind && S.view.val === val ? "on" : ""}" role="button" tabindex="0" onclick="setView(${esc(JSON.stringify({ kind, val, label }))})"><span>${esc(label)}</span><small>${count({ kind, val }, n)}</small></div>`;
  const off = S.games.filter((g) => !g.installed && !g.hidden).length,
    hid = S.games.filter((g) => g.hidden && !g.removed).length,
    rem = S.games.filter((g) => g.removed).length;
  $("#side").innerHTML = `<h4>Library</h4>${nav("page", "home", "🏠 Home", "")}${nav(
    "all",
    undefined,
    "All games",
    cnt((g) => g.primary),
  )}${nav(
    "fav",
    undefined,
    "★ Favorites",
    cnt((g) => g.primary && g.favorite),
  )}${nav(
    "recent",
    undefined,
    "Recently played",
    cnt((g) => g.primary && g.last_played),
  )}${STATUSES.map(([k, l]) => {
    const c = shown.filter((g) => g.primary && g.status === k).length;
    return c ? nav("status", k, l, c) : "";
  }).join("")}
   <h4>Insights</h4>${nav("page", "stats", "📊 Play stats", "")}${nav("page", "year", "🎁 Year in review", "")}${nav("page", "storage", "💾 Storage", "")}${nav("page", "wish", "🛒 Wishlist", S.wishN || "")}${nav("page", "recomps", "🧩 Recomp finder", "")}${nav("page", "dups", "🧬 Duplicates", "")}${nav("page", "plan", "📋 Backlog planner", "")}${nav("page", "health", "🩺 Health check", "")}${nav("page", "discs", "💿 Disc check", "")}${nav("page", "shots", "📷 Screenshots", "")}<div class="nav" role="button" tabindex="0" onclick="openShare()"><span>🔗 Share my collection</span><small></small></div>
   ${(() => {
     const m = {};
     live.forEach((g) => (g.collections || []).forEach((c) => (m[c] = (m[c] || 0) + 1)));
     const e = Object.entries(m).sort();
     return e.length ? `<h4>Collections</h4>${e.map(([k, n]) => nav("coll", k, k, n)).join("")}` : "";
   })()}
   ${smarts().length ? `<h4>Smart collections</h4>${smarts().map((c) => nav("smart", c.id, c.name, smartGames(c).length)).join("")}` : ""}
   <h4>Shelves</h4>${(() => {
     const d = 86400,
       n = Date.now() / 1000;
     return [
       [
         "new",
         "✦ Recently added",
         (g) => n - (g.added_at || 0) < 30 * d && (g.added_at || 0) > ((S.settings && S.settings.library_created) || 0),
       ],
       ["never", "◌ Never played", (g) => g.installed && !g.last_played && !g.playtime],
       ["old", "↺ Haven't played in a while", (g) => g.last_played && n - g.last_played > 90 * d],
       ["news", "📰 What's new", (g) => g.news_date && n - g.news_date < 14 * d],
       ["coop", "👥 Couch co-op", (g) => (g.features || []).includes("local_coop")],
       ["versus", "🆚 Couch versus", (g) => (g.features || []).includes("local_pvp")],
       ["online", "🌐 Online co-op", (g) => (g.features || []).includes("online_coop")],
       ["almost", "🏆 Almost 100%", achAlmost],
       ["done100", "🏆 100% club", achDone],
     ]
       .map(([k, l, f]) => {
         const c = cnt((g) => g.primary && f(g));
         return c ? nav("shelf", k, l, c) : "";
       })
       .join("");
   })()}
   ${(() => {
     const m = {};
     live
       .filter((g) => g.primary)
       .forEach((g) =>
         (g.genres || "")
           .split(",")
           .map((x) => x.trim())
           .filter(Boolean)
           .forEach((x) => (m[x] = (m[x] || 0) + 1)),
       );
     const e = Object.entries(m)
       .sort((a, b) => b[1] - a[1])
       .slice(0, 12);
     return e.length ? `<h4>Genres</h4>${e.map(([k, c]) => nav("genre", k, k, c)).join("")}` : "";
   })()}
   ${(() => {
     const m = {};
     live
       .filter((g) => g.primary && g.year)
       .forEach((g) => {
         const d = Math.floor(g.year / 10) * 10;
         m[d] = (m[d] || 0) + 1;
       });
     const e = Object.entries(m).sort((a, b) => b[0] - a[0]);
     return e.length ? `<h4>Released</h4>${e.map(([k, c]) => nav("decade", +k, k + "s", c)).join("")}` : "";
   })()}
   <h4>Stores & launchers</h4>${by("store")
     .map(([k, n]) => nav("store", k, k, n))
     .join("")}
   <h4>Platforms</h4>${by("platform")
     .map(([k, n]) => nav("platform", k, k, n))
     .join("")}
   <h4>Filters</h4>${off ? nav("uninstalled", undefined, "Not installed", off) : ""}${hid ? nav("hidden", undefined, "Hidden", hid) : ""}${rem ? nav("removed", undefined, "Removed", rem) : ""}
   <label class="toggle"><input type="checkbox" ${S.showOff ? "checked" : ""} onchange="toggleOff(this.checked)"> Show games that aren't installed</label>
   <label class="toggle"><input type="checkbox" ${S.hideBeaten ? "checked" : ""} onchange="toggleBeaten(this.checked)"> Hide beaten games</label>`;
  foldSide();
}
/* sidebar sections you can fold: the open/closed choice is remembered; the one holding the page you're on opens */
const SIDE_OPEN_DEFAULT = { library: 1, shelves: 1, collections: 1, smartcollections: 1 };
function sideState() {
  if (!S.sideOpen) {
    try {
      S.sideOpen = JSON.parse(localStorage.getItem("gs_side_open") || "null");
    } catch (e) {}
    S.sideOpen = S.sideOpen || { ...SIDE_OPEN_DEFAULT };
  }
  return S.sideOpen;
}
function foldSide() {
  const side = $("#side"),
    st = sideState();
  const kids = [...side.childNodes];
  const out = document.createDocumentFragment();
  let grp = null;
  for (const n of kids) {
    if (n.nodeType === 1 && n.tagName === "H4") {
      const title = n.textContent.trim();
      const key = title.toLowerCase().replace(/[^a-z]+/g, "");
      grp = document.createElement("div");
      grp.className = "sgrp";
      grp.dataset.k = key;
      n.setAttribute("onclick", `toggleSide(${JSON.stringify(key)})`);
      n.setAttribute("tabindex", "0");
      n.setAttribute("role", "button");
      n.innerHTML = `<span class="chev">▸</span>${esc(title)}<small class="scount"></small>`;
      const body = document.createElement("div");
      body.className = "sbody";
      grp.append(n, body);
      out.append(grp);
    } else if (grp && !(n.nodeType === 3 && !n.textContent.trim())) grp.querySelector(".sbody").append(n);
    else if (!grp) out.append(n);
  }
  side.replaceChildren(out);
  for (const g of side.querySelectorAll(".sgrp")) {
    const k = g.dataset.k;
    const items = g.querySelectorAll(".sbody .nav").length;
    g.querySelector(".scount").textContent = items ? items : "";
    const open = st[k] !== undefined ? !!st[k] : !!SIDE_OPEN_DEFAULT[k];
    g.classList.toggle("open", open || !!g.querySelector(".nav.on"));
  }
}
function toggleSide(k) {
  const st = sideState();
  const g = $(`#side .sgrp[data-k="${k}"]`);
  st[k] = g ? !g.classList.contains("open") : !st[k];
  try {
    localStorage.setItem("gs_side_open", JSON.stringify(st));
  } catch (e) {}
  if (g) g.classList.toggle("open", st[k]);
}
const viewKey = (v) => v.kind + ":" + (v.val ?? "");
function goHome() {
  setView(startView());
}
function startView() {
  const st = ((S.settings && S.settings.ui) || {}).start || "home";
  return st === "all" || isCouch() ? { kind: "all", label: "All games" } : { kind: "page", val: "home", label: "Home" };
}
function toggleDrawer(on) {
  const d = $("#side");
  on = d.classList.toggle("open", on);
  $("#menubtn").setAttribute("aria-expanded", on);
  if (on) (d.querySelector(".nav.on") || d.querySelector(".nav")).focus();
}
function setView(v) {
  if (S.sel) stopSelect();
  S.places = S.places || {};                  // where you were in each list, so going back puts you there
  if (S.view) S.places[viewKey(S.view)] = $("#main").scrollTop;
  S._place = S.places[viewKey(v)] || 0;
  toggleDrawerOff();
  S.view = v;
  S._page = null;
  $("#vtitle").textContent = v.label || (v.kind === "decade" ? v.val + "s" : "All games");
  closeDetail();
  renderSide();
  renderGrid();
  goPlace();
}
function goPlace() {
  if (S._place === undefined) return;
  $("#main").scrollTop = S._place;
  if (S.view.kind !== "page") S._place = undefined;      // (pages load a moment later: renderPage does it then)
}
function toggleDrawerOff() {
  $("#side").classList.remove("open");
  $("#menubtn").setAttribute("aria-expanded", "false");
}
function toggleBeaten(on) {
  S.hideBeaten = on;
  S.settings.hide_beaten = on;
  S.settings.ui = { ...(S.settings.ui || {}), beaten: {} };
  api("/api/settings", { hide_beaten: on, ui: { beaten: {} } });
  renderSide();
  renderGrid();
}
function toggleBeatenHere() {
  const beaten = { ...((S.settings.ui || {}).beaten || {}), [placeKey(S.view)]: !beatenHidden(S.view) };
  S.settings.ui = { ...(S.settings.ui || {}), beaten };
  api("/api/settings", { ui: { beaten } });
  renderSide();
  renderGrid();
}
async function toggleOff(on) {
  S.showOff = on;
  S.settings.show_uninstalled = on;
  api("/api/settings", { show_uninstalled: on });
  renderSide();
  renderGrid();
}

/* ---------- grid ---------- */
// covers that aren't poster-shaped (square PS1 boxes, wide N64/SNES boxes, banners) are shown whole over a blurred copy
function fitCover(img) {
  const ar = img.naturalWidth / img.naturalHeight;
  if (!ar || Math.abs(ar - 2 / 3) <= 0.1) return;
  img.classList.add("fit");
  const p = img.parentElement;
  p.classList.add("fitbg");
  p.style.setProperty("--bg", `url("${img.src.replace(/"/g, "%22")}")`);
}
/* Covers come as small copies sized for the card (the files are 600x900 or more): the card's width times the
   screen's pixel density, rounded up to one of the sizes Gameshelf keeps. */
function coverUrl(url, cssW) {
  if (!url || !/^\/img\?/.test(url)) return url;
  const need = (cssW || cardPx()) * (window.devicePixelRatio || 1) * applySize();
  return url + "&w=" + (need <= 240 ? 240 : need <= 360 ? 360 : need <= 480 ? 480 : 640);
}
let _cardPx = 0;
function cardPx() {
  // cards stretch to fill the row, up to about 1.3x the size slider's width
  if (!_cardPx) _cardPx = Math.round((parseInt(getComputedStyle(document.documentElement).getPropertyValue("--card")) || 158) * 1.3);
  return _cardPx;
}
function poster(g, cls = "", cssW = 0) {
  return g.cover
    ? `<img loading="lazy" decoding="async" src="${esc(coverUrl(g.cover, cssW))}" alt="" onload="fitCover(this)" onerror="this.replaceWith(phEl(this.dataset.t))" data-t="${esc(g.title)}">`
    : `<div class="ph" style="--h:${hue(g.title)}">${esc(g.title)}</div>`;
}
function logoFail(img) {
  const h = document.createElement("h1");
  h.className = "htitle";
  h.textContent = img.dataset.t;
  img.replaceWith(h);
}
function phEl(t) {
  const d = document.createElement("div");
  d.className = "ph";
  d.style.setProperty("--h", hue(t || ""));
  d.textContent = t;
  return d;
}
function cardHtml(g) {
  return `<div class="card ${g.installed ? "" : "off"}" tabindex="0" data-id="${esc(g.id)}" aria-label="${esc(g.title)}" onclick="cardClick(event,this)" onkeydown="cardKey(event,this)">
   <div class="poster">${poster(g)}<div class="badges"><span>${g.status === "beaten" ? '<span class="chip beat" title="Beaten" role="img" aria-label="Beaten">✔</span>' : ""}</span><span style="display:flex;gap:4px;align-self:flex-start">${g.protondb && PDB[g.protondb] && g.protondb !== "pending" ? `<span class="chip pdb pdb-${g.protondb}" title="ProtonDB: ${PDB[g.protondb]}">${PDB[g.protondb]}</span>` : ""}${g.favorite ? '<span class="chip star">★</span>' : ""}${achDone(g) ? '<span class="chip" title="Every achievement unlocked">🏆</span>' : ""}</span></div>
   ${g.versions > 1 && g.primary ? `<span class="vbadge">${g.versions} versions</span>` : ""}${g.update_available ? '<span class="ubadge">UPDATE</span>' : ""}
   ${g.installed ? `<button class="play-mini" title="Play" aria-label="Play ${esc(g.title)}" onclick="event.stopPropagation();play(${jsq(g.id)})">▶</button>` : ""}</div>
   <div class="cname">${esc(g.title)}</div><div class="csub cfoot"><span>${g.removed ? (hoursOf(g) ? fmtTime(hoursOf(g)) + " played" : "Never played") : g.installed ? (g.last_played ? ago(g.last_played) : esc(g.platform)) : "Not installed"}</span><span class="cstore" title="${esc(g.store)}">${esc(g.store)}</span></div></div>`;
}
const LCOLS = [["name", "Name"], ["platform", "Platform", "opt"], [null, "Store", "opt"], ["status", "Status", "opt"], ["playtime", "Played", "num opt"], ["recent", "Last played", "num"], ["size", "Size", "num opt"]];
function listHead() {
  return `<div class="lhead"><span></span>${LCOLS.map(([k, l, c]) => (k ? `<button class="${c || ""} ${S.sort === k ? "on" : ""}" onclick="setSort('${k}')" aria-label="Sort by ${l}">${l}${S.sort === k ? (S.rev ? " ▲" : " ▼") : ""}</button>` : `<button class="${c}" disabled>${l}</button>`)).join("")}<span></span></div>`;
}
function rowHtml(g) {
  const st = STATUSES.find((x) => x[0] === g.status);
  return `<div class="card lcard ${g.installed ? "" : "off"}" tabindex="0" data-id="${esc(g.id)}" aria-label="${esc(g.title)}" onclick="cardClick(event,this)" onkeydown="cardKey(event,this)">
   <div class="lthumb">${g.cover ? `<img loading="lazy" decoding="async" src="${esc(coverUrl(g.cover, 40))}" alt="" onerror="this.remove()">` : ""}</div>
   <b>${g.favorite ? '<span style="color:#ffcf6b">★</span> ' : ""}${esc(g.title)}</b><span class="opt">${esc(g.platform || "")}</span><span class="opt">${esc(g.store || "")}</span><span class="opt">${st ? st[1] : ""}</span>
   <span class="num opt">${hoursOf(g) ? fmtTime(hoursOf(g)) : "—"}</span><span class="num">${g.installed ? (g.last_played ? ago(g.last_played) : "Never") : "Not installed"}</span><span class="num opt">${g.size ? fmtBytes(g.size) : "—"}</span>
   ${g.installed ? `<button class="lplay" title="Play" aria-label="Play ${esc(g.title)}" onclick="event.stopPropagation();play(${jsq(g.id)})">▶</button>` : "<span></span>"}</div>`;
}
function renderViewCtl() {
  $("#viewctl").style.display = isCouch() ? "none" : "";
  const list = S.layout === "list";
  const lb = $("#layoutbtn");
  lb.textContent = list ? "▦ Covers" : "☰ List";
  lb.title = list ? "Show covers" : "Show a list with columns";
  $("#group").value = S.group;
  const bb = $("#beatenbtn"),
    beat = canHideBeaten(S.view) ? inPlace(S.view, true).filter((g) => g.status === "beaten").length : 0,
    off = beatenHidden(S.view);
  bb.style.display = beat ? "" : "none";
  bb.textContent = off ? `✔ Show beaten (${beat})` : "✔ Hide beaten";
  bb.title = off ? "Show the games you've beaten here again" : "Hide the games you've beaten, only here";
  const c = S.view.kind === "smart" && smarts().find((x) => x.id === S.view.val);
  $("#smartctl").innerHTML = c
    ? `<button class="btn sm ghost" title="Finds: ${esc(c.q)}" onclick="editSmart('${esc(c.id)}')">✎ Rename</button> <button class="btn sm ghost" onclick="editSmart('${esc(c.id)}','remove')">Remove</button>`
    : S.q.trim() && !(S.profile && S.profile.kids)
      ? `<button class="btn sm" title="Keep this search in the sidebar; it stays up to date" onclick="addSmart()">☆ Save search</button>`
      : "";
}
function renderGrid() {
  if (S.view.kind === "page") return renderPage();
  renderViewCtl();
  const list = visible();
  const grid = $("#grid");
  const asList = S.layout === "list" && !isCouch();
  grid.classList.toggle("aslist", asList);
  $("#vcount").textContent = `${list.length} game${list.length == 1 ? "" : "s"}`;
  if (!list.length) {
    grid.innerHTML = `<div class="empty">${S.games.length ? "Nothing here." : "Looking for your games…"}</div>`;
    return;
  }
  // Re-use the cards that haven't changed (same game, same content) so their covers don't flash
  // while the library refreshes in the background; only new or changed cards are rebuilt.
  const old = new Map();
  for (const c of grid.children) if (c._h) old.set(c.dataset.id, c);
  const tmp = document.createElement("div");
  const make = asList ? rowHtml : cardHtml;
  let i = 0;
  const node = (g) => {
    const h = make(g);
    let n = old.get(g.id);
    if (!n || n._h !== h) {
      tmp.innerHTML = h;
      n = tmp.firstElementChild;
      n._h = h;
    }
    n.dataset.i = i++;
    return n;
  };
  const el = (h) => {
    tmp.innerHTML = h;
    return tmp.firstElementChild;
  };
  const nodes = asList ? [el(listHead())] : [];
  if (S.group && !isCouch())
    for (const [name, games] of groupsOf(list)) nodes.push(el(`<h3 class="gsep">${esc(name)}<small>${games.length}</small></h3>`), ...games.map(node));
  else nodes.push(...list.map(node));
  // the library refreshes in the background: the card you're on with the keyboard or a controller stays the one you're on
  const on = document.activeElement && document.activeElement.closest("#grid .card");
  grid.replaceChildren(...nodes);
  if (on) [...grid.children].find((c) => c.dataset.id === on.dataset.id)?.focus({ preventScroll: true });
  if (S.sel) markPicked();
}

/* ---------- right-click menu ---------- */
document.addEventListener("contextmenu", (e) => {
  const card = e.target.closest && e.target.closest("#grid .card");
  if (!card || !S.games.some((g) => g.id === card.dataset.id)) return;
  e.preventDefault();
  const r = card.getBoundingClientRect(), key = e.button !== 2;          // the keyboard's menu key: next to the card
  openCtx(card.dataset.id, key ? r.left + r.width / 2 : e.clientX, key ? r.top + r.height / 3 : e.clientY, card);
});
function closeCtx(refocus) {
  const m = $(".ctx");
  if (!m) return;
  m.remove();
  if (refocus && S._ctxFrom && document.body.contains(S._ctxFrom)) S._ctxFrom.focus();
}
function openCtx(id, x, y, from) {
  closeCtx();
  S._ctxFrom = from;
  const g = S.games.find((z) => z.id === id);
  const ids = S.sel && S.sel.has(id) ? [...S.sel] : [id], many = ids.length > 1;
  const kids = S.profile && S.profile.kids;
  const acts = {
    play: () => play(id),
    open: () => openGame(id),
    fav: () => quick(ids, { favorite: g.favorite ? 0 : 1 }, g.favorite ? "Removed from favorites" : "Added to favorites"),
    coll: async () => {
      const c = await askText(many ? `Add ${ids.length} games to a collection` : `Add ${g.title} to a collection`, "", { ok: "Add" });
      if (c && c.trim()) quick(ids, { collection: c.trim() }, `Added to ${c.trim()}`);
    },
    cover: () => openGame(id).then((ok) => ok && openCovers()),
    edit: () => openGame(id).then((ok) => ok && openEdit()),
    sel: () => pickCard(from),
    hide: () => quick(ids, { hidden: g.hidden ? 0 : 1 }, g.hidden ? "Unhidden" : "Hidden"),
    remove: () => quick(ids, { removed: g.removed ? 0 : 1 }, g.removed ? "Back in your library" : REMOVED_MSG),
  };
  const b = (k, l) => `<button role="menuitem" data-k="${k}">${l}</button>`;
  const m = document.createElement("div");
  m.className = "ctx";
  m.setAttribute("role", "menu");
  m.innerHTML = `<div class="t">${many ? `${ids.length} games` : esc(g.title)}</div>
   ${many ? "" : b("play", g.installed ? "▶ Play" : "⬇ Install") + b("open", "Open its page")}${b("fav", g.favorite ? "☆ Remove from favorites" : "★ Add to favorites")}
   <hr><div class="st">${[...STATUSES, ["", "No status"]].map(([k, l]) => `<button role="menuitem" data-s="${k}" class="${!many && (g.status || "") === k ? "on" : ""}">${l}</button>`).join("")}</div><hr>
   ${b("coll", "＋ Add to collection…")}${many ? "" : b("cover", "🖼 Change cover") + (kids ? "" : b("edit", "✎ Edit…"))}${S.view.kind === "page" || kids || S.sel ? "" : b("sel", "☑ Select")}${kids ? "" : (g.removed ? "" : b("hide", g.hidden ? "👁 Unhide" : "🚫 Hide")) + b("remove", g.removed ? "↩ Put back in library" : REMOVE_LABEL)}`;
  m.onclick = (e) => {
    const t = e.target.closest("button");
    if (!t) return;
    closeCtx(true);
    if ("s" in t.dataset) return quick(ids, { status: t.dataset.s }, t.dataset.s ? `Marked as ${t.dataset.s}` : "Status removed");
    if (t.dataset.k === "play" && !g.installed) return g.source === "heroic" ? heroicInstall(id) : play(id);
    acts[t.dataset.k]();
  };
  m.onkeydown = (e) => {
    const l = [...m.querySelectorAll("button")], i = l.indexOf(document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") l[(i + (e.key === "ArrowDown" ? 1 : l.length - 1)) % l.length].focus();
    else if (e.key === "Escape" || e.key === "Tab") closeCtx(true);
    else return e.key === "Enter" || e.key === " " ? e.stopPropagation() : undefined;
    e.preventDefault();
    e.stopPropagation();
  };
  document.body.append(m);
  const z = applySize(), w = innerWidth / z, h = innerHeight / z;       // positions inside a zoomed page
  m.style.left = Math.max(6, Math.min(x / z, w - m.offsetWidth - 8)) + "px";
  m.style.top = Math.max(6, Math.min(y / z, h - m.offsetHeight - 8)) + "px";
  m.querySelector("button").focus();
}
document.addEventListener("mousedown", (e) => e.target.closest(".ctx") || closeCtx());
document.addEventListener("scroll", (e) => e.target.closest && e.target.closest(".ctx") ? 0 : closeCtx(), true);
async function quick(ids, change, msg) {
  const undo = undoable(ids);
  try {
    await api("/api/games/bulk", { ids, ...change });
    await load();
    if (S.sel) markPicked();
    toast(ids.length > 1 ? `${msg} · ${ids.length} games` : msg, 0, undo);
  } catch (e) {
    toast(e.message, 1);
  }
}

/* out of the library, but its play time and status still count in Play stats and Year in review */
const REMOVE_LABEL = "➖ Remove, keep stats";
const REMOVED_MSG = "Removed. Its play time and stats are kept";

/* ---------- select several games ---------- */
function cardClick(e, el) {
  if (S.view.kind !== "page" && (S.sel || e.ctrlKey || e.metaKey)) return pickCard(el, e.shiftKey);
  openGame(el.dataset.id);
}
function pickCard(el, range) {
  if (!S.sel) {
    if (S.profile && S.profile.kids) return;
    S.sel = new Set();
  }
  const id = el.dataset.id;
  if (range && S._lastPick) {
    const c = [...document.querySelectorAll("#grid .card")];
    const [a, b] = [c.findIndex((x) => x.dataset.id === S._lastPick), c.indexOf(el)].sort((x, y) => x - y);
    if (a >= 0) c.slice(a, b + 1).forEach((x) => S.sel.add(x.dataset.id));
  } else S.sel.has(id) ? S.sel.delete(id) : S.sel.add(id);
  S._lastPick = id;
  markPicked();
}
function markPicked() {
  document.querySelectorAll("#grid .card").forEach((c) => {
    const on = !!S.sel && S.sel.has(c.dataset.id);
    c.classList.toggle("picked", on);
    S.sel ? c.setAttribute("aria-pressed", on) : c.removeAttribute("aria-pressed");
  });
  const bar = $("#bulk");
  document.body.classList.toggle("selecting", !!S.sel);
  if (!S.sel) return (bar.innerHTML = "");
  const n = S.sel.size;
  if (!bar.innerHTML)
    bar.innerHTML = `<b id="bulkn"></b>
     <select class="btn sm" aria-label="Set status" onchange="bulk({status:this.value==='none'?'':this.value},this)"><option value="" selected disabled>Set status…</option>${STATUSES.map(([k, l]) => `<option value="${k}">${l}</option>`).join("")}<option value="none">No status</option></select>
     <input class="in" aria-label="Add to collection" list="bulkcolls" placeholder="+ Add to collection" onkeydown="if(event.key==='Enter'&&this.value.trim())bulk({collection:this.value.trim()},this)"><datalist id="bulkcolls">${[...new Set(S.games.flatMap((x) => x.collections || []))].map((c) => `<option value="${esc(c)}">`).join("")}</datalist>
     <button class="btn sm" onclick="bulk({favorite:1},this)">★ Favorite</button>
     ${S.view.kind === "removed" ? "" : `<button class="btn sm" onclick="bulk({hidden:${S.view.kind === "hidden" ? 0 : 1}},this)">${S.view.kind === "hidden" ? "Unhide" : "Hide"}</button>`}
     <button class="btn sm" title="${S.view.kind === "removed" ? "" : "Out of your library. Play time and stats are kept, and no files are deleted"}" onclick="bulk({removed:${S.view.kind === "removed" ? 0 : 1}},this)">${S.view.kind === "removed" ? "↩ Put back" : "Remove, keep stats"}</button>
     <button class="btn sm" onclick="bulk({refresh:1},this)">↻ Refresh info</button>
     <button class="btn sm ghost" onclick="document.querySelectorAll('#grid .card').forEach((c)=>S.sel.add(c.dataset.id));markPicked()">Select all</button>
     <button class="btn sm primary" onclick="stopSelect()">Done</button>`;
  $("#bulkn").textContent = `${n} selected`;
}
function startSelect() {
  if (S.view.kind === "page") return toast("Open a list of games first");
  if (S.sel) return stopSelect();
  S.sel = new Set();
  markPicked();
}
function stopSelect() {
  S.sel = null;
  markPicked();
}
async function bulk(change, el) {
  const ids = [...S.sel];
  if (!ids.length) {
    if (el.tagName === "SELECT") el.value = "";
    return toast("Pick some games first");
  }
  const undo = change.refresh ? null : undoable(ids);
  try {
    const r = await api("/api/games/bulk", { ids, ...change });
    toast(`${r.changed} game${r.changed === 1 ? "" : "s"} changed`, 0, undo);
    if (el.tagName === "INPUT" || el.tagName === "SELECT") el.value = "";
    if ("hidden" in change || "removed" in change) S.sel.clear();
    await load();
    markPicked();
  } catch (e) {
    toast(e.message, 1);
  }
}
