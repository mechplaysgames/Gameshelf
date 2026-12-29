/* Gameshelf: basics every other part uses: talking to the server, messages and undo, the library's data, sorting, smart collections and groups. */
/* Interface size: a 4K screen without display scaling would show everything tiny, so Automatic grows with the window. */
function applySize() {
  const set = +document.documentElement.dataset.size || 0;
  const z = set ? set / 100 : innerWidth > 2600 ? Math.min(2, Math.round((innerWidth / 2560) * 20) / 20) : 1;
  document.documentElement.style.setProperty("--z", z);
  document.documentElement.classList.toggle("narrow", innerWidth / z <= 860);
  document.documentElement.classList.toggle("tiny", innerWidth / z <= 620);
  return z;
}
applySize();
window.addEventListener("resize", applySize);
const S = {
  games: [],
  view: { kind: "all" },
  q: "",
  sort: localStorage.getItem("gs_sort") || "recent",
  showOff: false,
  hideBeaten: false,
  showHidden: false,
  settings: null,
  cur: null,
  layout: localStorage.getItem("gs_layout") || "grid",
  group: localStorage.getItem("gs_group") || "",
  rev: localStorage.getItem("gs_rev") === "1",
};
const lessMotion = () => document.documentElement.dataset.motion === "less" || window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const isCouch = () => document.body.classList.contains("couch");
const jsq = (x) => esc(JSON.stringify(x ?? "")); // embed a value as a JS string inside an HTML attribute
const $ = (s) => document.querySelector(s),
  esc = (s) =>
    (s ?? "")
      .toString()
      .replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
async function api(path, body) {
  const r = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "X-Token": TOKEN, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(j.error || "Error " + r.status), { status: r.status });
  return j;
}
/* a button whose request failed says why, also where nothing else looks at the error */
window.addEventListener("unhandledrejection", (e) => {
  if (!e.reason || !e.reason.status) return;
  e.preventDefault();
  toast(e.reason.message, 1);
});
function toast(m, err, undo) {
  const t = $("#toast"), now = Date.now();
  if (undo) {
    S._undo = undo;
    S._undoTill = now + 8000;
  }
  const left = S._undo && S._undoTill > now ? S._undoTill - now : 0;      // another message doesn't take the button away
  t.textContent = m;
  if (left) {
    const b = document.createElement("button");
    b.textContent = "Undo";
    b.onclick = doUndo;
    t.append(b);
  }
  t.className = "toast show" + (err ? " err" : "");
  clearTimeout(t._t);
  t._t = setTimeout(() => (t.className = "toast"), Math.max(left, err ? 5000 : 2600));
}
/* ---------- undo: puts back status, collections, favorite, hidden and removed as they were ---------- */
const undoable = (ids) => {
  const was = S.games.filter((g) => ids.includes(g.id)).map((g) => ({ id: g.id, status: g.status || "", collections: g.collections || [], favorite: g.favorite ? 1 : 0, hidden: g.hidden ? 1 : 0, removed: g.removed ? 1 : 0 }));
  return was.length ? () => api("/api/games/restore", { items: was }) : null;
};
async function doUndo() {
  const f = S._undo;
  if (!f) return toast("Nothing to undo");
  S._undo = null;
  S._undoTill = 0;
  try {
    await f();
    await load();
    if (S.cur && $("#detail").classList.contains("show")) await reopenGame();
    if (S.sel) markPicked();
    toast("Undone");
  } catch (e) {
    toast(e.message, 1);
  }
}
const hue = (s) => {
  let h = 0;
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
};
const fmtTime = (m) => (!m ? "Never" : m < 60 ? `${m} min` : `${(m / 60).toFixed(m < 600 ? 1 : 0)} hrs`);
const ago = (t) => {
  if (!t) return "Never";
  const d = Date.now() / 1000 - t;
  if (d < 3600) return "Just now";
  if (d < 86400) return Math.floor(d / 3600) + "h ago";
  if (d < 86400 * 30) return Math.floor(d / 86400) + "d ago";
  return new Date(t * 1000).toLocaleDateString();
};

/* ---------- data ---------- */
async function load() {
  S.tools = S.tools || (await api("/api/tools").catch(() => ({})));
  // the browser asks "changed since last time?" (ETag): when it hasn't, keep the list we have
  const r = await fetch("/api/games", { headers: { "X-Token": TOKEN } });
  if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).error || "Error " + r.status), { status: r.status });
  const tag = r.headers.get("ETag");
  if (!S.games || !tag || tag !== S._gamesTag) {
    S.games = await r.json();
    S._gamesTag = tag;
  }
  S.settings = S.settings || (await api("/api/settings"));
  S.showOff = !!S.settings.show_uninstalled;
  S.hideBeaten = !!S.settings.hide_beaten;
  renderSide();
  renderGrid();
  renderCouchNav();
}
const STATUSES = [
  ["playing", "▶ Playing"],
  ["backlog", "☰ Backlog"],
  ["beaten", "✔ Beaten"],
  ["dropped", "✕ Dropped"],
];
/* Beaten games can be hidden on one shelf, with the button at the top of it, or everywhere, with the switch in the sidebar.
   A shelf's own choice wins; using the switch in the sidebar clears them all. */
const placeKey = (v) => v.kind + ":" + (v.val ?? "");
const canHideBeaten = (v) => !["page", "status", "removed", "hidden"].includes(v.kind) && !(v.kind === "shelf" && v.val === "done100");
function beatenHidden(v) {
  if (S._allBeaten || !canHideBeaten(v)) return false;
  const own = (((S.settings && S.settings.ui) || {}).beaten || {})[placeKey(v)];
  return own === undefined ? S.hideBeaten : !!own;
}
/* the games of a place without the search box; all: also the beaten ones hidden there */
function inPlace(v, all) {
  const was = [S.view, S._qp, S._allBeaten];
  [S.view, S._qp, S._allBeaten] = [v, null, all];
  try {
    return S.games.filter(inView);
  } finally {
    [S.view, S._qp, S._allBeaten] = was;
  }
}
function inView(g) {
  const v = S.view;
  if (v.kind === "removed") return !!g.removed;
  if (v.kind === "hidden") return !!g.hidden && !g.removed;
  if (g.hidden) return false;
  if (g.status === "beaten" && beatenHidden(v) && !(S._qp && S._qp.filters.some((f) => f.label === "Beaten"))) return false; // searching "beaten" still finds them
  if (v.kind === "smart") return !!S._smart && S._smart.has(g.id);
  if (!g.primary && !["store", "platform", "uninstalled"].includes(v.kind)) return false;
  const day = 86400,
    now = Date.now() / 1000;
  if (v.kind === "shelf") {
    if (v.val === "new")
      return (
        now - (g.added_at || 0) < 30 * day && (g.added_at || 0) > ((S.settings && S.settings.library_created) || 0)
      );
    if (v.val === "never") return g.installed && !g.last_played && !g.playtime;
    if (v.val === "old") return g.last_played && now - g.last_played > 90 * day;
    if (v.val === "news") return g.news_date && now - g.news_date < 14 * day;
    if (v.val === "coop") return (g.features || []).includes("local_coop");
    if (v.val === "versus") return (g.features || []).includes("local_pvp");
    if (v.val === "online") return (g.features || []).includes("online_coop");
    if (v.val === "almost") return achAlmost(g);
    if (v.val === "done100") return achDone(g);
  }
  if (v.kind === "genre")
    return (g.genres || "")
      .split(",")
      .map((x) => x.trim())
      .includes(v.val);
  if (v.kind === "decade") return g.year && Math.floor(g.year / 10) * 10 === v.val;
  if (v.kind === "status") return g.status === v.val;
  if (v.kind === "coll") return (g.collections || []).includes(v.val);
  if (!g.installed && !S.showOff && v.kind !== "uninstalled") return false;
  if (v.kind === "fav") return !!g.favorite;
  if (v.kind === "recent") return !!g.last_played;
  if (v.kind === "store") return g.store === v.val;
  if (v.kind === "platform") return g.platform === v.val;
  if (v.kind === "uninstalled") return !g.installed;
  return true;
}
const byTitle = (a, b) => a.title.localeCompare(b.title);
const hoursOf = (g) => g.group_playtime || g.playtime || 0;
const STATUS_ORDER = { playing: 0, backlog: 1, beaten: 2, dropped: 3 };
const SORTS = {
  name: byTitle,
  added: (a, b) => (b.added_at || 0) - (a.added_at || 0),
  playtime: (a, b) => hoursOf(b) - hoursOf(a) || byTitle(a, b),
  year: (a, b) => (b.year || 0) - (a.year || 0) || byTitle(a, b),
  rating: (a, b) => (b.rating || 0) - (a.rating || 0) || (b.playtime || 0) - (a.playtime || 0),
  platform: (a, b) => (a.platform || "").localeCompare(b.platform || "") || byTitle(a, b),
  status: (a, b) => (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9) || byTitle(a, b),
  size: (a, b) => (b.size || 0) - (a.size || 0) || byTitle(a, b),
  recent: (a, b) => (b.last_played || 0) - (a.last_played || 0) || byTitle(a, b),
};
function sorted(list) {
  list.sort(SORTS[S.sort] || SORTS.recent);
  return S.rev ? list.reverse() : list;
}
function setSort(k, rev) {
  S.rev = rev === undefined ? (S.sort === k ? !S.rev : false) : rev;
  S.sort = k;
  localStorage.setItem("gs_sort", k);
  localStorage.setItem("gs_rev", S.rev ? "1" : "0");
  $("#sort").value = k;
  renderGrid();
}
/* ---------- smart collections: a saved search (and the list it was made in) that stays up to date ---------- */
const smarts = () => (S.settings && S.settings.smart) || [];
function smartGames(c) {
  const v = S.view, q = S._qp;
  S.view = c.view || { kind: "all" };
  S._qp = qparse(c.q);
  try {
    return S.games.filter((g) => inView(g) && qmatch(g));
  } finally {
    S.view = v;
    S._qp = q;
  }
}
async function saveSmarts(list) {
  S.settings.smart = list;
  await api("/api/settings", { smart: list });
  renderSide();
}
async function addSmart() {
  const q = S.q.trim();
  const name = await askText("Name this smart collection", (qparse(q).filters.map((f) => f.label).join(" · ") || q).slice(0, 40), { ok: "Save" });
  if (!name || !name.trim()) return;
  const c = { id: "s" + Date.now().toString(36), name: name.trim().slice(0, 60), q, ...(S.view.kind === "all" || S.view.kind === "smart" ? {} : { view: { kind: S.view.kind, val: S.view.val } }) };
  await saveSmarts([...smarts(), c]);
  $("#q").value = S.q = "";
  setView({ kind: "smart", val: c.id, label: c.name });
  toast("Saved. New games that match show up here by themselves");
}
async function editSmart(id, what) {
  const c = smarts().find((x) => x.id === id);
  if (!c) return;
  if (what === "remove") {
    const before = smarts();
    await saveSmarts(before.filter((x) => x.id !== id));
    setView({ kind: "all" });
    return toast(`Removed “${c.name}” (your games aren't touched)`, 0, () => saveSmarts(before));
  }
  const name = await askText("Rename this smart collection", c.name, { ok: "Rename" });
  if (!name || !name.trim()) return;
  await saveSmarts(smarts().map((x) => (x.id === id ? { ...x, name: name.trim().slice(0, 60) } : x)));
  $("#vtitle").textContent = name.trim();
}
/* ---------- groups ---------- */
function seriesKeys(list) {
  // "Jak II", "Jak 3" and "Jak and Daxter: The Precursor Legacy" belong together: the part before a colon or dash, without
  // numbers; a key that another one starts with is the same series
  const key = (t) => {
    const k = t.replace(/\((?:pc port|recomp)[^)]*\)|[™®©]/gi, "").split(/\s*[:–]\s*|\s+-\s+/)[0].toLowerCase().replace(/^the\s+/, "").replace(/[^\p{L}\p{N}&' ]+/gu, " ");
    return k.replace(/\s+(?:\d{1,2}|[ivx]+|remastered|remake|hd|reignited|trilogy|collection|legacy edition)\b.*$/, "").trim() || k.trim();
  };
  const all = [...new Set(list.map((g) => key(g.title)))].sort((a, b) => a.length - b.length);
  const root = {};
  for (const k of all) root[k] = k.length >= 3 ? all.find((x) => x.length >= 3 && x.length < k.length && k.startsWith(x + " ")) || k : k;
  return (g) => root[key(g.title)];
}
function groupsOf(list) {
  let of, order;
  if (S.group === "platform") of = (g) => g.platform || "Other";
  else if (S.group === "status") (of = (g) => (STATUSES.find((x) => x[0] === g.status) || [0, "No status"])[1]), (order = [...STATUSES.map((x) => x[1]), "No status"]);
  else if (S.group === "decade") of = (g) => (g.year ? Math.floor(g.year / 10) * 10 + "s" : "Unknown year");
  else {
    const k = seriesKeys(list);
    of = k;
  }
  const m = new Map();
  for (const g of list) {
    const k = of(g);
    m.has(k) ? m.get(k).push(g) : m.set(k, [g]);
  }
  let e = [...m];
  if (S.group === "series") {
    const rest = e.filter((x) => x[1].length < 2).flatMap((x) => x[1]);
    // the name as the games write it ("TimeSplitters"), found again in one of their titles
    const proper = (k, l) => {
      const re = new RegExp(k.split(" ").map((w) => w.replace(/[^\p{L}\p{N}]/gu, "\\$&")).join("[^\\p{L}\\p{N}&']+").replace(/\\'/g, "'").replace(/\\&/g, "&"), "iu");
      const m = l.map((g) => re.exec(g.title)).find(Boolean);
      return m ? m[0] : k[0].toUpperCase() + k.slice(1);
    };
    e = e.filter((x) => x[1].length > 1).map(([k, l]) => [proper(k, l), l]);
    e.sort((a, b) => a[0].localeCompare(b[0]));
    return rest.length ? [...e, ["Everything else", sorted(rest)]] : e;
  }
  if (order) return e.sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]));
  if (S.group === "decade") return e.sort((a, b) => (a[0] === "Unknown year") - (b[0] === "Unknown year") || b[0].localeCompare(a[0]));
  return e.sort((a, b) => a[0].localeCompare(b[0]));
}
function setGroup(v) {
  S.group = v;
  localStorage.setItem("gs_group", v);
  renderGrid();
}
function setLayout(v) {
  S.layout = v;
  if (v === "grid" && S.rev) setSort(S.sort, false);        // the arrow that shows a reversed order is in the list's header
  localStorage.setItem("gs_layout", v);
  renderGrid();
}
function visible() {
  const sm = S.view.kind === "smart" && smarts().find((x) => x.id === S.view.val);
  S._smart = sm ? new Set(smartGames(sm).map((g) => g.id)) : null;
  S._qp = qparse(S.q);
  let list = S.games.filter((g) => inView(g) && qmatch(g));
  S._qtext = false;
  if (!list.length && S._qp.filters.length) {
    const alt = qparse(S.q, true);
    const save = S._qp;
    S._qp = alt;
    const l2 = S.games.filter((g) => inView(g) && qmatch(g));
    if (l2.length) {
      list = l2;
      S._qtext = true;
    } else S._qp = save;
  } // e.g. "phantasy star online": a title, not "online co-op"
  qchips();
  return sorted(list);
}
