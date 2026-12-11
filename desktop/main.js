// Gameshelf's own window: the library in a real app window (not a browser), with a tray icon.
// Gameshelf itself keeps running on your PC outside this app (it launches your games), and this window shows it.
// Started by `gameshelf` with --url=<address of Gameshelf> and --couch for big-screen mode.
const { app, BrowserWindow, Tray, Menu, shell, nativeImage } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { spawn } = require('child_process');

app.setName('Gameshelf');
app.commandLine.appendSwitch('class', 'Gameshelf');   // X11 window class = the menu entry's StartupWMClass
if (app.setDesktopName) app.setDesktopName('gameshelf.desktop');   // match the window to Gameshelf's menu entry and icon

const argOf = (argv, n) => { const a = argv.find((x) => x.startsWith(`--${n}=`)); return a ? a.slice(n.length + 3) : ''; };
let url = argOf(process.argv, 'url') || 'http://127.0.0.1:8766/';
let couch = process.argv.includes('--couch') || !!process.env.SteamGamepadUI || !!process.env.GAMESCOPE_WAYLAND_DISPLAY;
const origin = () => new URL(url).origin;

let win = null, tray = null, quitting = false, startedServer = false;

if (!app.requestSingleInstanceLock()) { app.quit(); }
app.on('second-instance', (_e, argv) => {
  const u = argOf(argv, 'url');
  if (u && u !== url) { url = u; if (win) load(); }
  if (argv.includes('--couch') && win) win.setFullScreen(true);
  show();
});

const stateFile = () => path.join(app.getPath('userData'), 'window.json');
function readState() { try { return JSON.parse(fs.readFileSync(stateFile(), 'utf8')); } catch { return { width: 1400, height: 900 }; } }
function saveState() {
  if (!win || win.isDestroyed() || win.isFullScreen() || win.isMinimized()) return;
  try { fs.writeFileSync(stateFile(), JSON.stringify({ ...win.getNormalBounds(), maximized: win.isMaximized() })); } catch {}
}

function load() {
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
  win.once('ready-to-show', () => win.show());
  win.webContents.on('did-fail-load', (_e, code, _d, failed) => {
    if (code === -3) return;                         // aborted by a newer load
    if (!failed || failed.startsWith(origin())) { startServer(); setTimeout(load, 1500); }
  });
  win.webContents.setWindowOpenHandler(({ url: u }) => {
    if (/^https?:/.test(u) && !u.startsWith(origin())) shell.openExternal(u);
    else if (u.startsWith(origin())) win.loadURL(u);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, u) => { if (!u.startsWith(origin())) { e.preventDefault(); shell.openExternal(u); } });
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

function show() {
  if (!win) createWindow();
  else { if (win.isMinimized()) win.restore(); win.show(); win.focus(); }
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
    { label: 'Couch mode (full screen)', click: () => { show(); win.setFullScreen(!win.isFullScreen()); } },
    { label: 'Rescan games', click: () => inPage("typeof rescan === 'function' && rescan()") },
    { type: 'separator' },
    { label: 'Close window', click: () => { quitting = true; app.quit(); } },
  ]));
  tray.on('click', () => { if (win && win.isVisible() && win.isFocused()) win.hide(); else show(); });
}

app.whenReady().then(() => { makeTray(); createWindow(); });
app.on('before-quit', () => { quitting = true; });
app.on('window-all-closed', () => { if (!tray || couch) app.quit(); });
