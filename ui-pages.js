/* Gameshelf: the pages in the sidebar: home, stats, year in review, storage, wishlist. */
/* ---------- pages: stats, storage, wishlist ---------- */
const fmtBytes = (b) =>
  !b
    ? "—"
    : b >= 1e12
      ? (b / 1e12).toFixed(2) + " TB"
      : b >= 1e9
        ? (b / 1e9).toFixed(b >= 1e11 ? 0 : 1) + " GB"
        : b >= 1e6
          ? Math.round(b / 1e6) + " MB"
          : Math.max(1, Math.round(b / 1e3)) + " KB";
const money = (x) => (x == null ? "—" : "$" + (+x).toFixed(2));
const PDB = {
  platinum: "Platinum",
  gold: "Gold",
  silver: "Silver",
  bronze: "Bronze",
  borked: "Borked",
  native: "Native",
  pending: "Pending",
};
async function renderPage(force) {
  $("#viewctl").style.display = "none";
  $("#grid").classList.remove("aslist");
  const v = S.view.val;
  if (v === "home" && S._page === v && S._homeTag !== S._gamesTag + S.q) force = 2;      // the library changed
  if (!force && S._page === v && !(v === "storage" && S._stBusy)) return;
  S._page = v;
  $("#vcount").textContent = "";
  if (force !== 2 && !$("#grid .page"))
    $("#grid").innerHTML = '<div class="page"><p class="hint" style="margin:20px 0">Loading…</p></div>';
  try {
    const html = await (v === "home"
      ? pageHome()
      : v === "year"
      ? pageYear()
      : v === "stats"
      ? pageStats()
      : v === "storage"
        ? pageStorage()
        : v === "recomps"
          ? pageRecomps()
          : v === "dups"
            ? pageDups()
            : v === "plan"
              ? pagePlan()
              : v === "discs"
                ? pageDiscs()
              : v === "health"
                ? pageHealth()
                : v === "shots"
                  ? pageShots()
                  : pageWish());
    if (S.view.kind === "page" && S.view.val === v) {
      const keep = S._place !== undefined && force !== 2 ? S._place : $("#main").scrollTop;
      const at = v === "home" && force === 2 ? [...document.querySelectorAll(".strip")].map((x) => [x.dataset.k, x.scrollLeft]) : [];
      const foc = document.activeElement && document.activeElement.closest(".page .card") ? [document.activeElement.closest(".strip")?.dataset.k, document.activeElement.dataset.id] : null;
      $("#grid").innerHTML = `<div class="page ${v === "home" ? "wide" : ""}">${html}</div>`;
      for (const [k, x] of at) if ($(`.strip[data-k="${k}"]`)) $(`.strip[data-k="${k}"]`).scrollLeft = x;
      if (foc && foc[0] && v === "home") $(`.strip[data-k="${foc[0]}"] .card[data-id="${CSS.escape(foc[1])}"]`)?.focus({ preventScroll: true });
      S._place = undefined;
      $("#main").scrollTop = keep;
      if (v === "plan") planWire();
    }
  } catch (e) {
    $("#grid").innerHTML = `<div class="page"><div class="empty">${esc(e.message)}</div></div>`;
  }
}
const thumb = (c, w) =>
  c
    ? `<img class="${w ? "thumbw" : "thumb"}" src="${esc(c)}" loading="lazy" onerror="this.style.visibility='hidden'">`
    : `<span class="${w ? "thumbw" : "thumb"}"></span>`;
const hbars = (rows, mx) =>
  rows
    .map(
      ([n, m]) =>
        `<div class="hrow"><span>${esc(n)}</span><div class="hbar"><i style="width:${Math.max(1, Math.round((100 * m) / mx))}%"></i></div><span style="text-align:right">${fmtTime(m)}</span></div>`,
    )
    .join("");

/* ---------- home ---------- */
async function pageHome() {
  S._homeTag = S._gamesTag + S.q;
  const L = S.games.filter((g) => g.primary && g.installed && !g.hidden);
  if (!S.games.length) return '<div class="empty">Looking for your games…</div>';
  if (!S._wish || Date.now() - S._wish.t > 600000) S._wish = { t: Date.now(), l: await api("/api/wishlist").catch(() => []) };
  const played = L.filter((g) => g.last_played).sort(SORTS.recent);
  const run = (S.running || [])[0];
  const h = (run && L.find((g) => g.id === run.id)) || played[0] || L[0];
  const rows = [
    ["continue", "Continue playing", played.filter((g) => g !== h && g.status !== "beaten" && g.status !== "dropped").slice(0, 14), { kind: "recent", label: "Recently played" }],
    ["series", "Your recording series", L.filter((g) => g.parts || g.record_on).sort((a, b) => (b.last_recorded || 0) - (a.last_recorded || 0)).slice(0, 14)],
    ["new", "Recently added", [...L].sort(SORTS.added).slice(0, 14)],
    ["fav", "Favorites", L.filter((g) => g.favorite).sort(SORTS.recent).slice(0, 14), { kind: "fav", label: "★ Favorites" }],
    ["backlog", "From your backlog", L.filter((g) => g.status === "backlog").sort((a, b) => (a.hltb_main || 999) - (b.hltb_main || 999)).slice(0, 14), { kind: "status", val: "backlog", label: "☰ Backlog" }],
  ].filter((r) => r[2].length);
  const sales = S._wish.l.filter((x) => x.price != null && x.retail && x.price < x.retail - 0.01 && !x.owned).sort((a, b) => a.price / a.retail - b.price / b.retail).slice(0, 12);
  const all = (v) => (v ? `<button onclick="setView(${esc(JSON.stringify(v))})">See all ›</button>` : "");
  const art = h && (h.hero || h.cover);
  return `${
    h
      ? `<div class="homehero" ${art ? `style="background-image:url(&quot;${esc(art)}&quot;)"` : ""}><div><span class="kick">${run ? "Playing now" : h.last_played ? "Continue playing" : "Your library"}</span>
    ${h.logo ? `<img src="${esc(h.logo)}" alt="${esc(h.title)}" data-t="${esc(h.title)}" onerror="logoFail(this)">` : `<h1>${esc(h.title)}</h1>`}
    <div style="color:#d7dce6;margin-bottom:14px">${[hoursOf(h) ? fmtTime(hoursOf(h)) + " played" : "", h.last_played && !run ? "last played " + ago(h.last_played).toLowerCase() : "", h.parts ? `${h.parts} part${h.parts > 1 ? "s" : ""} recorded` : "", esc(h.platform || "")].filter(Boolean).join(" · ")}</div>
    <div class="row">${run ? "" : `<button class="btn primary play" onclick="play(${jsq(h.id)})">▶ ${h.last_played ? "Resume" : "Play"}</button>`}<button class="btn" onclick="openGame(${jsq(h.id)})">Details</button></div></div></div>`
      : ""
  }${rows.map(([k, t, l, v]) => `<div class="hrowt"><h3>${t}</h3>${all(v)}</div><div class="strip" data-k="${k}">${l.map(cardHtml).join("")}</div>`).join("")}${
    sales.length
      ? `<div class="hrowt"><h3>On sale from your wishlist</h3>${all({ kind: "page", val: "wish", label: "🛒 Wishlist" })}</div><div class="strip sales" data-k="sales">${sales.map((x) => `<a class="salecard" ${x.deal ? `href="https://www.cheapshark.com/redirect?dealID=${encodeURIComponent(x.deal)}" target="_blank" rel="noopener"` : ""}><img src="${esc(x.thumb || "")}" alt="" loading="lazy" onerror="this.style.visibility='hidden'"><div><b>${esc(x.title)}</b><br><b>${money(x.price)}</b> <span class="strike">${money(x.retail)}</span> <span class="sale">−${Math.round(100 * (1 - x.price / x.retail))}%</span></div></a>`).join("")}</div>`
      : ""
  }`;
}
/* ---------- year in review: a picture you can keep or share ---------- */
async function pageYear() {
  const r = await api("/api/year" + (S._year ? "?y=" + S._year : ""));
  S._yr = r;
  if (!r.minutes) return '<div class="empty">Nothing to look back on yet. Gameshelf collects your year as you play.</div>';
  setTimeout(() => drawYear(r).catch((e) => toast(e.message, 1)), 0);
  const late = r.since && r.since.slice(5) > "01-07";
  return `<div class="row" style="margin-bottom:14px;flex-wrap:wrap">${r.years.length > 1 ? `<select class="btn" aria-label="Year" onchange="S._year=+this.value;renderPage(2)">${r.years.map((y) => `<option ${y === r.year ? "selected" : ""}>${y}</option>`).join("")}</select>` : ""}
   <button class="btn primary" onclick="saveYear()">⬇ Save picture</button><button class="btn" onclick="copyYear()">Copy picture</button></div>
   <canvas id="yearpic" width="1080" height="1350" role="img" aria-label="${esc(`${r.year} in games: ${Math.round(r.minutes / 60)} hours, ${r.games} games. Most played: ${r.top.map((g) => g.title).join(", ")}`)}" style="width:min(540px,100%);border-radius:18px;display:block"></canvas>
   ${late ? `<p class="hint">Gameshelf started counting on ${new Date(r.since + "T12:00").toLocaleDateString()}, so this isn't the whole year.</p>` : ""}`;
}
async function drawYear(r) {
  const c = $("#yearpic");
  if (!c) return;
  const x = c.getContext("2d"), css = getComputedStyle(document.documentElement), v = (n) => css.getPropertyValue(n).trim();
  const bg = v("--bg"), text = v("--text"), mute = v("--mute"), acc = v("--accent"), panel = v("--panel2"), F = '"Inter", system-ui, "Segoe UI", sans-serif';
  const imgs = await Promise.all(r.top.map(async (g) => {
    if (!g.cover) return null;
    const i = new Image();
    if (!/^\/img\?/.test(g.cover)) return null;          // a picture from the web can't be put into one you save
    i.src = g.cover;
    return i.decode().then(() => i, () => null);
  }));
  const T = (t, px, py, size, color, w = 700, max = 9999, align = "left") => {
    x.font = `${w} ${size}px ${F}`;
    x.fillStyle = color;
    x.textAlign = align;
    let s = String(t);
    while (x.measureText(s).width > max && s.length > 2) s = s.slice(0, s.endsWith("…") ? -2 : -1).trimEnd() + "…";
    x.fillText(s, px, py);
  };
  const box = (px, py, w, h, rad, fill) => (x.beginPath(), x.roundRect(px, py, w, h, rad), (x.fillStyle = fill), x.fill());
  const cover = (i, g, px, py, w, h) => {
    x.save();
    x.beginPath();
    x.roundRect(px, py, w, h, 16);
    x.clip();
    x.fillStyle = `hsl(${hue(g.title)} 40% 24%)`;
    x.fillRect(px, py, w, h);
    if (i) {
      const k = Math.max(w / i.width, h / i.height);
      x.drawImage(i, px + (w - i.width * k) / 2, py + (h - i.height * k) / 2, i.width * k, i.height * k);
    } else T(g.title, px + 16, py + h - 24, Math.min(30, w / 8), "#fff", 800, w - 32);
    x.restore();
  };
  const plain = (t) => t.replace(/\s*\((?:PC Port|Recomp)\)$/i, "");
  x.fillStyle = bg;
  x.fillRect(0, 0, 1080, 1350);
  const gl = x.createRadialGradient(900, 0, 40, 900, 0, 900);
  gl.addColorStop(0, acc);
  gl.addColorStop(1, bg);
  x.globalAlpha = 0.35;
  x.fillStyle = gl;
  x.fillRect(0, 0, 1080, 1350);
  x.globalAlpha = 1;
  T(r.name ? `${r.name}'s year in games` : "My year in games", 64, 104, 36, mute, 600, 700);
  T(r.year, 60, 236, 150, text, 800);
  const hrs = Math.round(r.minutes / 60);
  T(hrs ? hrs.toLocaleString() : r.minutes, 1016, 190, 110, acc, 800, 500, "right");
  T(hrs ? "hours played" : "minutes played", 1016, 236, 32, mute, 600, 500, "right");
  if (r.top[0]) {
    cover(imgs[0], r.top[0], 64, 290, 320, 480);
    T("MOST PLAYED", 424, 330, 24, acc, 700);
    T(plain(r.top[0].title), 424, 384, 46, text, 800, 592);
    T(`${fmtTime(r.top[0].minutes)} · ${r.top[0].platform || ""}`, 424, 428, 28, mute, 500, 592);
  }
  r.top.slice(1).forEach((g, i) => {
    const y = 462 + i * 78;
    cover(imgs[i + 1], g, 424, y, 46, 66);
    T(i + 2, 494, y + 44, 30, mute, 700);
    T(plain(g.title), 536, y + 44, 27, text, 600, 335);
    T(fmtTime(g.minutes), 1016, y + 44, 27, mute, 600, 160, "right");
  });
  const day = (d) => new Date(d + "T12:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
  [[r.games, "games played"], [r.days, "days played"], [r.streak, r.streak === 1 ? "day in a row" : "days in a row"], [r.platform || "—", "top system"]].forEach(([n, l], i) => {
    const px = 64 + i * 242;
    box(px, 806, 226, 130, 18, panel);
    let size = 50;
    for (x.font = `800 ${size}px ${F}`; x.measureText(String(n)).width > 190 && size > 22; x.font = `800 ${size}px ${F}`) size -= 2;
    T(n, px + 20, 866, size, text, 800, 190);
    T(l, px + 20, 906, 23, mute, 500, 190);
  });
  const mx = Math.max(1, ...r.months);
  T("Hours each month", 64, 994, 26, mute, 600);
  r.months.forEach((m, i) => {
    const px = 64 + i * 79.7, h = Math.max(4, (170 * m) / mx);
    box(px, 1200 - h, 62, h, 8, m === mx ? acc : m ? mute : panel);
    if (m >= 30) T(Math.round(m / 60) || "<1", px + 31, 1190 - h, 20, text, 600, 70, "center");
    T(new Date(2026, i, 5).toLocaleDateString(undefined, { month: "narrow" }), px + 31, 1232, 22, mute, 600, 60, "center");
  });
  const foot = [r.longest ? `Longest session: ${fmtTime(r.longest.minutes)} of ${r.longest.title}` : "", r.busiest ? `Busiest day: ${day(r.busiest.day)}, ${fmtTime(r.busiest.minutes)}` : ""].filter(Boolean);
  T(foot[0] || "", 64, 1286, 24, text, 500, 800);
  T(foot[1] || "", 64, 1320, 24, text, 500, 800);
  T("Gameshelf", 1016, 1320, 26, acc, 800, 300, "right");
}
const yearBlob = () => new Promise((ok, no) => $("#yearpic").toBlob((b) => (b ? ok(b) : no(new Error("Couldn't make the picture"))), "image/png"));
async function saveYear() {
  try {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await yearBlob());
    a.download = `My ${S._yr.year} in games.png`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast("Saved to your Downloads folder");
  } catch (e) {
    toast(e.message, 1);
  }
}
async function copyYear() {
  try {
    await navigator.clipboard.write([new ClipboardItem({ "image/png": await yearBlob() })]);
    toast("Picture copied");
  } catch (e) {
    toast("Couldn't copy it. Use Save picture instead", 1);
  }
}
async function pageStats() {
  const s = await api("/api/stats");
  const md = (d) => new Date(d + "T12:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
  const bars = (arr, lab, pick) => {
    const mx = Math.max(1, ...arr.map((x) => x.minutes));
    return `<div class="bars">${arr.map((x) => `<div class="bcol${pick ? " pick" : ""}" title="${esc(lab(x, 1))}: ${fmtTime(x.minutes)}"${pick ? ` role="button" tabindex="0" aria-label="${esc(lab(x, 1))}: ${fmtTime(x.minutes)}. Correct this day" onclick="fixPlaytime({ day: '${x.day}' })"` : ""}><span class="bval">${x.minutes ? (x.minutes / 60).toFixed(x.minutes < 600 ? 1 : 0) + "h" : ""}</span><div class="bfill" style="height:${Math.round((100 * x.minutes) / mx)}%"></div><small>${esc(lab(x))}</small></div>`).join("")}</div>`;
  };
  const thisWeek = s.weeks.length ? s.weeks[s.weeks.length - 1].minutes : 0;
  const list = (arr, val) =>
    arr
      .map(
        (g) =>
          `<div class="lrow" onclick="openGame(${jsq(g.id)})" style="cursor:pointer">${thumb(g.cover)}<div><b>${esc(g.title)}</b><div class="csub">${esc(g.platform)} · last played ${ago(g.last_played).toLowerCase()}</div></div><b>${fmtTime(val(g))}</b></div>`,
      )
      .join("");
  const st = STATUSES.map(([k, l]) => (s.statuses[k] ? `<span class="pill">${l} · ${s.statuses[k]}</span>` : "")).join(
    "",
  );
  return `<div class="tiles"><div class="tile"><b>${fmtTime(s.total_minutes)}</b><span>played in total</span></div>
    <div class="tile"><b>${fmtTime(thisWeek)}</b><span>played this week</span></div>
    <div class="tile"><b>${s.games_played}</b><span>games played of ${s.games_owned}</span></div>
    <div class="tile"><b>${s.never_played}</b><span>installed but never played</span></div></div>
   ${st ? `<div class="chips" style="margin:-4px 0 16px">${st}</div>` : ""}
   <div class="sec"><h5>Hours per week</h5>${s.tracking_since ? bars(s.weeks, (x, full) => (full ? "Week of " + md(x.week) : md(x.week))) : `<p class="hint" style="margin:0">Your weekly chart starts filling in as you play — Gameshelf logs play time from today on.</p>`}</div>
   ${s.tracking_since ? `<div class="sec"><h5>Last 14 days</h5>${bars(s.days, (x, full) => (full ? md(x.day) : new Date(x.day + "T12:00").toLocaleDateString(undefined, { weekday: "narrow" })), !(S.profile && S.profile.kids))}<p class="hint kidshide" style="margin:10px 0 0">Does a day look wrong? Click it to correct it, or <button class="btn sm" onclick="fixPlaytime({ day: isoDay() })">pick a day…</button></p></div>` : ""}
   ${s.month.length ? `<div class="sec"><h5>Most played this month</h5>${list(s.month, (g) => g.minutes)}</div>` : ""}
   <div class="grid2" style="gap:14px;align-items:start"><div class="sec"><h5>By platform</h5>${hbars(s.by_platform, Math.max(1, ...s.by_platform.map((x) => x[1]))) || '<p class="hint" style="margin:0">No play time yet.</p>'}</div>
   <div class="sec"><h5>By store & launcher</h5>${hbars(s.by_store, Math.max(1, ...s.by_store.map((x) => x[1]))) || '<p class="hint" style="margin:0">No play time yet.</p>'}</div></div>
   <div class="sec"><h5>Most played of all time</h5>${list(s.top, (g) => g.playtime) || '<p class="hint" style="margin:0">No play time yet.</p>'}</div>
   ${s.tracking_since ? `<p class="hint" style="margin:0">Weekly charts count play time since ${md(s.tracking_since)}. All-time totals include play time from Steam, Heroic and Lutris.${(S.profiles && S.profiles.profiles.length > 1) ? " Each profile has its own numbers; weekly charts from before 1.28.1 count for the main profile." : ""}</p>` : ""}`;
}

/* ---------- correcting play time: one game (its total and days) or one day (its games) ---------- */
const isoDay = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const hmFields = (m, what, attrs = "") =>
  `<span class="hm" ${attrs}><input class="in" type="number" min="0" inputmode="numeric" value="${Math.floor(m / 60)}" aria-label="${esc(what)}, hours" oninput="ptTyped(this)"> h <input class="in" type="number" min="0" max="59" inputmode="numeric" value="${m % 60}" aria-label="${esc(what)}, minutes" oninput="ptTyped(this)"> min</span>`;
const hmRead = (el) => {
  const [h, m] = [...el.querySelectorAll("input")].map((x) => Math.max(0, Math.round(+x.value || 0)));
  return h * 60 + m;
};
async function fixPlaytime(what) {
  let r;
  try {
    r = await api("/api/playtime?" + new URLSearchParams(what));
  } catch (e) {
    return toast(e.message, 1);
  }
  S._pt = r;
  const nice = (d) => new Date(d + "T12:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  const rows = r.id
    ? r.days.map((x, i) => `<div class="ptrow"${i > 30 ? " hidden" : ""}><span>${nice(x.day)}</span>${hmFields(x.minutes, nice(x.day), `data-i="${i}"`)}</div>`)
    : r.games.map((x, i) => `<div class="ptrow"><span>${esc(x.title)}<small>${esc(x.platform || "")} · ${fmtTime(x.total)} in total</small></span>${hmFields(x.minutes, x.title, `data-i="${i}"`)}</div>`);
  modal(`<header><h3>Correct play time</h3><button class="btn ghost" onclick="tryClose()" aria-label="Close">✕</button></header><div class="body">
   ${r.id
     ? `<p style="margin-top:0"><b>${esc(r.title)}</b></p><div class="ptrow pttotal"><span>Total</span>${hmFields(r.total, "Total", 'id="pt_total"')}</div>
        ${r.others ? `<p class="hint">Other profiles played ${fmtTime(r.others)} of this game. That stays as it is.</p>` : ""}
        <h5 style="margin:16px 0 8px">Day by day</h5>`
     : `<label class="ptrow pttotal"><span>Day</span><input class="in" type="date" id="pt_day" value="${r.day}" max="${isoDay()}" onchange="this.value && fixPlaytime({ day: this.value })" style="width:auto"></label>`}
   ${rows.join("") || `<p class="hint">${r.id ? "No days recorded for this game yet. The total can still be changed." : "Nothing was played that day."}</p>`}
   ${rows.length > 31 && r.id ? `<button class="btn sm" onclick="document.querySelectorAll('.ptrow[hidden]').forEach((x) => (x.hidden = false)); this.remove()">Show all ${rows.length} days</button>` : ""}
   ${rows.length ? `<label class="toggle" style="padding-left:0;margin-top:10px"><input type="checkbox" id="pt_both" checked onchange="ptTyped()"> ${r.id ? "Change the total by the same amount" : "Change each game's total by the same amount"}</label>` : ""}
   <p class="hint">Your stats, weekly recap and Year in review follow. Time from Steam, Heroic or Lutris won't undo this; what you play from now on is added as usual.</p></div>
   <footer><button class="btn" onclick="tryClose()">Cancel</button><button class="btn primary" onclick="savePlaytime(this)"${rows.length || r.id ? "" : " disabled"}>Save</button></footer>`);
  S._guard = () => Object.keys(ptChanges().totals).length + ptChanges().days.length > 0;
}
/* days you changed, and the totals that go with them */
function ptChanges() {
  const r = S._pt, both = !!($("#pt_both") && $("#pt_both").checked), days = [], totals = {};
  document.querySelectorAll("#sheet .hm[data-i]").forEach((el) => {
    const x = (r.days || r.games)[+el.dataset.i], m = hmRead(el);
    if (m === x.minutes) return;
    days.push({ id: r.id || x.id, day: r.day || x.day, minutes: m });
    if (!r.id && both) totals[x.id] = Math.max(0, x.total + m - x.minutes);
  });
  if (r.id && hmRead($("#pt_total")) !== r.total) totals[r.id] = hmRead($("#pt_total"));
  return { days, totals };
}
/* one game: changing a day moves the total along, unless you typed a total yourself */
function ptTyped(el) {
  const r = S._pt, t = $("#pt_total");
  if (!t) return;
  if (el && t.contains(el)) return void (t.dataset.typed = 1);
  if (t.dataset.typed) return;
  const by = $("#pt_both").checked ? ptChanges().days.reduce((n, d) => n + d.minutes - r.days.find((x) => x.day === d.day).minutes, 0) : 0;
  const m = Math.max(0, r.total + by), f = t.querySelectorAll("input");
  f[0].value = Math.floor(m / 60);
  f[1].value = m % 60;
}
async function savePlaytime(btn) {
  const ch = ptChanges();
  if (!ch.days.length && !Object.keys(ch.totals).length) return closeModal();
  btn.disabled = true;
  try {
    const { was } = await api("/api/playtime", ch);
    closeModal();
    await afterPlaytime();
    toast("Play time corrected", 0, async () => {
      await api("/api/playtime", was);
      await afterPlaytime();
    });
  } catch (e) {
    toast(e.message, 1);
    btn.disabled = false;
  }
}
async function afterPlaytime() {
  await load();
  if (S.view.kind === "page") renderPage(2);
  if (S.cur && $("#detail").classList.contains("show")) await reopenGame();
}

async function pageStorage() {
  const r = await api("/api/storage");
  S._stBusy = r.busy || r.pending > 0;
  clearTimeout(S._stT);
  if (r.busy) S._stT = setTimeout(() => S.view.kind === "page" && S.view.val === "storage" && !S.cur && renderPage(2), 3000);
  const f = S._drive && r.drives.some((d) => d.mount === S._drive) ? S._drive : null;
  const games = r.games.filter((g) => !f || g.mount === f);
  const mx = Math.max(1, ...games.map((g) => g.bytes));
  const drives = r.drives
    .map((d) => {
      const gp = (100 * d.games) / d.total,
        op = Math.max(0, (100 * (d.used - d.games)) / d.total);
      return `<div class="tile drive ${f === d.mount ? "on" : ""}" onclick="S._drive=${f === d.mount ? "null" : jsq(d.mount)};renderPage(2)" style="cursor:pointer"><div class="row" style="justify-content:space-between"><b style="font-size:15px">${esc(d.label)}</b><span class="csub">${fmtBytes(d.free)} free of ${fmtBytes(d.total)}</span></div>
     <div class="hbar" style="display:flex;margin:10px 0 6px"><i style="width:${gp}%"></i><i class="o" style="width:${op}%"></i></div><span>Games use ${fmtBytes(d.games)}${d.label !== d.mount ? ` · ${esc(d.mount)}` : ""}</span></div>`;
    })
    .join("");
  return `<div class="row" style="margin-bottom:12px"><span class="csub" style="flex:1">${S._stBusy ? `Measuring your games… ${r.pending ? r.pending + " left" : ""}` : `${r.games.length} installed games · ${fmtBytes(r.games.reduce((a, g) => a + g.bytes, 0))} in total. Click a drive to show only its games.`}</span>
     <button class="btn sm" onclick="openLeftovers()">🧹 Clean up leftovers</button><button class="btn sm" onclick="api('/api/storage/scan',{}).then(()=>{S._stBusy=true;toast('Measuring again…')})">↻ Measure again</button></div>
   <div class="tiles" style="grid-template-columns:repeat(auto-fill,minmax(280px,1fr))">${drives}</div>
   <div class="sec">${
     games
       .map(
         (
           g,
         ) => `<div class="lrow" style="grid-template-columns:44px 1fr 160px auto">${thumb(g.cover)}<div style="min-width:0;cursor:pointer" onclick="openGame(${jsq(g.id)})"><b>${esc(g.title)}</b><div class="csub">${esc(g.store)} · ${esc(g.platform)} · ${g.last_played ? "played " + ago(g.last_played).toLowerCase() : "never played"}</div></div>
     <div><b>${fmtBytes(g.bytes)}</b><div class="hbar" style="margin-top:5px"><i style="width:${Math.max(1, Math.round((100 * g.bytes) / mx))}%"></i></div></div>
     <button class="btn sm" onclick="api('/api/open',{id:${jsq(g.id)}}).catch(e=>toast(e.message,1))">📂 Open folder</button></div>`,
       )
       .join("") || `<p class="hint" style="margin:0">${S._stBusy ? "Measuring…" : "No installed games found."}</p>`
   }</div>`;
}

async function pageWish() {
  const w = await api("/api/wishlist");
  S.wishN = w.length;
  const row = (x) => {
    const sale = x.price != null && x.retail && x.price < x.retail - 0.01,
      pct = sale ? Math.round(100 * (1 - x.price / x.retail)) : 0,
      low = x.price != null && x.lowest != null && x.price <= x.lowest + 0.01;
    return `<div class="lrow" style="grid-template-columns:120px 1fr auto">${thumb(x.thumb, 1)}<div style="min-width:0"><b>${esc(x.title)}</b> ${x.owned ? '<span class="pill" style="font-size:11px">In your library</span>' : ""}
      <div class="csub">${x.cs_id ? (x.price != null ? `<b style="color:var(--text)">${money(x.price)}</b> ${sale ? `<span class="strike">${money(x.retail)}</span> <span class="sale">−${pct}%</span>` : ""} at ${esc(x.store)}${low ? ' · <b style="color:var(--ok)">lowest price ever</b>' : x.lowest != null ? ` · lowest ever ${money(x.lowest)}` : ""}` : "Checking price…") : "Price not tracked for this game"}</div></div>
      <div class="row">${x.cs_id ? `<label class="csub" title="Get a notification when it's at or below this price. Leave empty to be told about any sale.">Alert at $<input class="in" style="width:96px;padding:5px 7px" type="number" min="0" step="0.01" value="${x.target ?? ""}" placeholder="any sale" onchange="api('/api/wishlist/target',{id:${x.id},target:this.value}).then(()=>toast('Saved'))"></label>` : ""}
       ${x.deal ? `<a class="btn sm" href="https://www.cheapshark.com/redirect?dealID=${encodeURIComponent(x.deal)}" target="_blank" rel="noopener">View deal ↗</a>` : ""}<button class="btn sm ghost" onclick="wlRemove(${x.id})">✕</button></div></div>`;
  };
  return `<div class="sec"><h5>Add a game</h5><div class="row"><input class="in" id="wl_q" placeholder="Search for a game…" onkeydown="if(event.key==='Enter')wlSearch()"><button class="btn" onclick="wlSearch()">Search</button><button class="btn" onclick="wlImport(this)">⬇ Import Steam wishlist</button></div><div id="wl_res"></div></div>
   <div class="row" style="margin:4px 0 10px"><span class="csub" style="flex:1">${w.length} game${w.length == 1 ? "" : "s"} · prices in USD from Steam, GOG, Epic, Humble, Fanatical and more. You get a desktop notification when one goes on sale, or reaches the price you set.</span><button class="btn sm" onclick="wlRefresh(this)">↻ Check prices now</button></div>
   <div class="sec">${w.map(row).join("") || '<p class="hint" style="margin:0">Your wishlist is empty. Search for a game above, or import your Steam wishlist.</p>'}</div>`;
}
async function wlSearch() {
  const q = $("#wl_q").value.trim();
  if (!q) return;
  $("#wl_res").innerHTML = '<p class="hint" style="margin:10px 0 0">Searching…</p>';
  try {
    S._wlres = await api("/api/wishlist/search", { q });
    $("#wl_res").innerHTML = S._wlres.length
      ? S._wlres
          .map(
            (r, i) =>
              `<div class="lrow" style="grid-template-columns:120px 1fr auto">${thumb(r.thumb, 1)}<div><b>${esc(r.title)}</b><div class="csub">From ${money(r.cheapest)}</div></div><button class="btn sm primary" onclick="wlAdd(${i},this)">＋ Add</button></div>`,
          )
          .join("")
      : '<p class="hint" style="margin:10px 0 0">No matches. Try a shorter name.</p>';
  } catch (e) {
    $("#wl_res").innerHTML = `<p class="hint" style="margin:10px 0 0">${esc(e.message)}</p>`;
  }
}
async function wlAdd(i, btn) {
  const r = S._wlres[i];
  btn.disabled = true;
  try {
    await api("/api/wishlist/add", { cs_id: r.cs_id, title: r.title, steam_appid: r.steam_appid, thumb: r.thumb });
    btn.textContent = "✓ Added";
    toast(r.title + " added to your wishlist");
    setTimeout(() => renderPage(2), 2500);
  } catch (e) {
    btn.disabled = false;
    toast(e.message, 1);
  }
}
async function wlRemove(id) {
  await api("/api/wishlist/remove", { id });
  renderPage(2);
}
async function wlRefresh(btn) {
  btn.disabled = true;
  toast("Checking prices…");
  try {
    const r = await api("/api/wishlist/refresh", {});
    toast(r.alerts ? `${r.alerts} game${r.alerts > 1 ? "s are" : " is"} on sale!` : "Prices updated");
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
}
async function wlImport(btn) {
  btn.disabled = true;
  btn.textContent = "Importing…";
  try {
    const r = await api("/api/wishlist/import", {});
    toast(
      `Imported ${r.added} game${r.added == 1 ? "" : "s"}${r.skipped ? ` (${r.skipped} already here or owned)` : ""}`,
    );
    renderPage(2);
  } catch (e) {
    toast(e.message, 1);
  }
  btn.disabled = false;
  btn.textContent = "⬇ Import Steam wishlist";
}
