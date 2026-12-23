// Gameshelf's own window: the library in a real app window (not a browser), with a tray icon.
// Gameshelf itself keeps running on your PC outside this app (it launches your games), and this window shows it.
// Started by `gameshelf` with --url=<address of Gameshelf> and --couch for big-screen mode.
const { app, BrowserWindow, Tray, Menu, shell, nativeImage, screen } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { spawn, execFile } = require('child_process');

app.setName('Gameshelf');
app.commandLine.appendSwitch('class', 'Gameshelf');   // X11 window class = the menu entry's StartupWMClass
if (app.setDesktopName) app.setDesktopName('gameshelf.desktop');   // match the window to Gameshelf's menu entry and icon

const argOf = (argv, n) => { const a = argv.find((x) => x.startsWith(`--${n}=`)); return a ? a.slice(n.length + 3) : ''; };
let url = argOf(process.argv, 'url') || 'http://127.0.0.1:8766/';
let couch = process.argv.includes('--couch') || !!process.env.SteamGamepadUI || !!process.env.GAMESCOPE_WAYLAND_DISPLAY;
const origin = () => new URL(url).origin;
const ours = (u) => { try { return new URL(u).origin === origin(); } catch { return false; } };   // one of Gameshelf's own pages

let win = null, tray = null, overlay = null, quitting = false, startedServer = false;
const wantOverlay = process.argv.includes('--overlay');
// --hidden: started by Gameshelf when you log in, so the window is ready (page loaded) and opens instantly later
let startHidden = process.argv.includes('--hidden');

if (!app.requestSingleInstanceLock()) { app.quit(); }
app.on('second-instance', (_e, argv) => {
  if (argv.includes('--hidden')) { if (!win) createWindow(); return; }   // already running: nothing to do
  const u = argOf(argv, 'url');
  if (argv.includes('--overlay')) {       // the page behind the game stays as it is
    if (u && !ours(u)) { url = u; if (win) load(); }
    showOverlay();
    return;
  }
  if (argv.includes('--couch')) { openCouch(u); return; }
  if (u && u !== url) { url = u; if (win) load(); }
  show();
});

// Couch mode, full screen. The address asked for last says nothing about the page you're on now ("Exit to desktop" leaves
// couch mode inside the page), so look at the page itself; if it's couch mode already, keep your place.
function onCouch() {
  const u = win ? win.webContents.getURL() : '';
  return ours(u) && new URL(u).pathname === '/couch';
}
function openCouch(u) {
  url = u || new URL('/couch', origin()).toString();
  if (win) {
    if (!onCouch()) load();
    win.setFullScreen(true);
  }
  show();                                 // no window yet: this opens one, and it goes full screen when the page is there
}
function toggleCouch() {
  if (!onCouch() || !win.isVisible()) { openCouch(); return; }
  url = new URL('/?desktop=1', origin()).toString();
  load();                                 // leaves full screen too (did-navigate)
}

// ---------- in-game overlay (Gameshelf opens it when you hold Select + Start in a game) ----------
const OVERLAY_TITLE = 'Gameshelf Overlay';

function kwin(js, name = 'gameshelf-overlay') {
  // KDE won't let a window jump in front by itself (focus stealing prevention); ask KWin to raise and focus it.
  const f = path.join(os.tmpdir(), `${name}-${process.pid}.js`);
  try { fs.writeFileSync(f, js); } catch { return; }
  const call = (args, cb) => execFile('gdbus', ['call', '--session', '--dest', 'org.kde.KWin', ...args], { timeout: 3000 }, cb);
  call(['--object-path', '/Scripting', '--method', 'org.kde.kwin.Scripting.unloadScript', name], () => {
    call(['--object-path', '/Scripting', '--method', 'org.kde.kwin.Scripting.loadScript', f, name], (err, out) => {
      const m = !err && /(-?\d+)/.exec(out || '');
      if (!m || +m[1] < 0) return;
      call(['--object-path', `/Scripting/Script${m[1]}`, '--method', 'org.kde.kwin.Script.run'], () => {
        setTimeout(() => call(['--object-path', '/Scripting', '--method', 'org.kde.kwin.Scripting.unloadScript', name], () => {}), 1500);
      });
    });
  });
}
// the main window: found by this app's process id (never another program's window), not the overlay
const RAISE_MAIN = `
const all = workspace.windowList ? workspace.windowList() : workspace.clientList();
for (const w of all) {
  if (w.pid === ${process.pid} && w.caption !== "Gameshelf Overlay" && w.normalWindow !== false) {
    if (w.minimized) w.minimized = false;
    if (workspace.activeWindow !== undefined) workspace.activeWindow = w; else workspace.activeClient = w;
  }
}`;
const RAISE = `
const all = workspace.windowList ? workspace.windowList() : workspace.clientList();
for (const w of all) {
  if (w.caption === "${OVERLAY_TITLE}") {
    w.keepAbove = true; w.skipTaskbar = true; w.skipSwitcher = true;
    if (workspace.activeWindow !== undefined) workspace.activeWindow = w; else workspace.activeClient = w;
  }
}`;

function showOverlay() {
  const d = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  if (!overlay) {
    overlay = new BrowserWindow({
      ...d.bounds, frame: false, transparent: true, backgroundColor: '#00000000', alwaysOnTop: true, skipTaskbar: true,
      resizable: false, movable: false, minimizable: false, maximizable: false, roundedCorners: false, show: false, title: OVERLAY_TITLE,
      icon: path.join(__dirname, 'icon.png'), webPreferences: { contextIsolation: true, sandbox: true },
    });
    overlay.setMenu(null);
    overlay.setAlwaysOnTop(true, 'screen-saver');
    overlay.on('page-title-updated', (e) => e.preventDefault());       // KWin finds it by this title
    overlay.on('close', (e) => { if (!quitting) { e.preventDefault(); hideOverlay(); } });   // Resume = window.close()
    overlay.webContents.on('will-navigate', (e, u) => {               // "Go to Gameshelf"
      e.preventDefault();
      hideOverlay();
      if (ours(u)) show();
    });
    overlay.on('blur', () => { /* stays until you choose; clicking the dimmed area resumes */ });
  } else {
    overlay.setBounds(d.bounds);
  }
  overlay.loadURL(new URL('/overlay', origin()).toString()).catch(() => {});
  overlay.webContents.once('did-finish-load', () => {
    overlay.show();
    overlay.focus();
    kwin(RAISE);
    setTimeout(() => kwin(RAISE), 400);    // once more, in case the game grabbed focus back
  });
}

function hideOverlay() {
  if (overlay && !overlay.isDestroyed()) overlay.hide();   // KDE hands focus back to the game
}

const stateFile = () => path.join(app.getPath('userData'), 'window.json');
function readState() { try { return JSON.parse(fs.readFileSync(stateFile(), 'utf8')); } catch { return { width: 1400, height: 900 }; } }
function saveState() {
  if (!win || win.isDestroyed() || win.isFullScreen() || win.isMinimized()) return;
  try { fs.writeFileSync(stateFile(), JSON.stringify({ ...win.getNormalBounds(), maximized: win.isMaximized() })); } catch {}
}

function load() {
  if (!win) return;                       // closed while it was waiting to try again
  win.loadURL(url).catch(() => {});
}

function startServer() {
  // Normally Gameshelf is already running (it starts when you log in). If it isn't, start it.
  if (startedServer) return;
  startedServer = true;
  const exe = path.join(os.homedir(), '.local/bin/gameshelf');
  if (!fs.existsSync(exe)) return;
  try { spawn(exe, ['serve'], { detached: true, stdio: 'ignore' }).unref(); } catch {}
}

function createWindow() {
  const st = readState();
  win = new BrowserWindow({
    x: st.x, y: st.y, width: st.width || 1400, height: st.height || 900, minWidth: 640, minHeight: 420,
    title: 'Gameshelf', icon: path.join(__dirname, 'icon.png'), backgroundColor: '#0d0f14', show: false,
    autoHideMenuBar: true, fullscreen: couch,
    webPreferences: { contextIsolation: true, sandbox: true, spellcheck: false },
  });
  win.setMenu(null);
  if (st.maximized && !couch) win.maximize();
  win.once('ready-to-show', () => { if (!startHidden) { win.show(); raise(); } });
  win.webContents.on('did-fail-load', (_e, code, _d, failed) => {
    if (code === -3) return;                         // aborted by a newer load
    if (!failed || ours(failed)) { startServer(); setTimeout(load, 1500); }
  });
  win.webContents.setWindowOpenHandler(({ url: u }) => {
    if (/^https?:/.test(u) && !ours(u)) shell.openExternal(u);
    else if (ours(u)) win.loadURL(u);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, u) => { if (!ours(u)) { e.preventDefault(); shell.openExternal(u); } });
  win.webContents.on('did-navigate', (_e, u) => {       // couch mode is full screen; "Exit to desktop" leaves it
    try {
      const p = new URL(u);
      if (p.pathname === '/couch' && !win.isFullScreen()) win.setFullScreen(true);
      else if (p.searchParams.get('desktop') && win.isFullScreen()) win.setFullScreen(false);
    } catch {}
  });
  win.webContents.on('before-input-event', (e, i) => {
    if (i.type !== 'keyDown') return;
    if (i.key === 'F11') { win.setFullScreen(!win.isFullScreen()); e.preventDefault(); }
    else if (i.key === 'F5' || (i.control && i.key.toLowerCase() === 'r')) { win.webContents.reload(); e.preventDefault(); }
    else if (i.control && (i.key === '=' || i.key === '+')) { win.webContents.setZoomLevel(win.webContents.getZoomLevel() + 0.5); e.preventDefault(); }
    else if (i.control && i.key === '-') { win.webContents.setZoomLevel(win.webContents.getZoomLevel() - 0.5); e.preventDefault(); }
    else if (i.control && i.key === '0') { win.webContents.setZoomLevel(0); e.preventDefault(); }
  });
  for (const ev of ['resize', 'move']) win.on(ev, () => { clearTimeout(win._st); win._st = setTimeout(saveState, 500); });
  win.on('close', (e) => {
    saveState();
    // Closing hides the window to the tray, so it opens again instantly. In Steam's Game Mode there's no tray: quit.
    if (!quitting && tray && !couch) { e.preventDefault(); win.hide(); }
  });
  win.on('closed', () => { win = null; });
  load();
}

function raise() {
  if (process.platform !== 'linux') return;
  kwin(RAISE_MAIN, 'gameshelf-main');
  setTimeout(() => kwin(RAISE_MAIN, 'gameshelf-main'), 1500);   // once more, if something took focus back
}

function show() {
  startHidden = false;
  if (!win) createWindow();
  else { if (win.isMinimized()) win.restore(); win.show(); win.focus(); raise(); }
}

function writeCaps() {
  // tells Gameshelf what this version of the window can do (it starts it hidden at login only if it understands that)
  try {
    const dir = path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local/share'), 'gameshelf', 'desktop');
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'caps.json'), JSON.stringify({ hidden: true, raise: true, version: app.getVersion() }));
  } catch {}
}

function inPage(js) {
  if (!win) createWindow();
  win.webContents.executeJavaScript(js).catch(() => {});
}

function makeTray() {
  if (couch) return;
  try {
    tray = new Tray(nativeImage.createFromPath(path.join(__dirname, 'tray.png')));
  } catch { tray = null; return; }
  tray.setToolTip('Gameshelf');
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open Gameshelf', click: show },
    { label: 'Couch mode (full screen)', click: toggleCouch },
    { label: 'Rescan games', click: () => inPage("typeof rescan === 'function' && rescan()") },
    { type: 'separator' },
    { label: 'Close window', click: () => { quitting = true; app.quit(); } },
  ]));
  tray.on('click', () => { if (win && win.isVisible() && win.isFocused()) win.hide(); else show(); });
}

app.whenReady().then(() => { writeCaps(); makeTray(); if (wantOverlay) showOverlay(); else createWindow(); });
app.on('before-quit', () => { quitting = true; });
app.on('window-all-closed', () => { if ((!tray || couch) && !(overlay && !overlay.isDestroyed())) app.quit(); });
