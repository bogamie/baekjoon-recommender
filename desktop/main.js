// Kote Coach desktop shell: one Electron window around the local Python server.
// Opening the app starts the server and shows it at once, pulling data behind it; closing the window stops it
// like `make stop` (wait for AI jobs, pause timers, push), unless it was already running before.
const { app, BrowserWindow, Menu, ipcMain, shell } = require('electron');
const { spawn, execFile } = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');

// The checkout the app drives: KOTE_ROOT, else the one recorded at build time, else the repo this file sits in.
function findRoot() {
  if (process.env.KOTE_ROOT) return process.env.KOTE_ROOT;
  try { return JSON.parse(fs.readFileSync(path.join(process.resourcesPath, 'root.json'), 'utf8')).root; } catch {}
  return path.resolve(__dirname, '..');
}
const ROOT = findRoot();
const PORT = +(process.env.KOTE_PORT || process.env.PORT || 8765);
const URL = `http://127.0.0.1:${PORT}`;
const PY = process.env.KOTE_PYTHON || 'python3';
const ENV = { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' };

// Started from the app menu, the app lacks what the shell rc files add to PATH (nvm, ~/.npm-global, …),
// where the gemini or codex CLI may live; take PATH from a login shell, as VS Code does.
function shellPath() {
  const sh = process.env.SHELL;
  if (!sh || process.platform === 'win32') return Promise.resolve();
  return new Promise(resolve => {
    const p = execFile(sh, ['-ilc', 'printf "\\n__KOTE_PATH__%s__KOTE_PATH__" "$PATH"'], { encoding: 'utf8', timeout: 4000 }, (err, out) => {
      const m = !err && out.match(/__KOTE_PATH__(.*)__KOTE_PATH__/);
      if (m && m[1]) ENV.PATH = [...new Set([...m[1].split(':'), ...(ENV.PATH || '').split(':')].filter(Boolean))].join(':');
      resolve();
    });
    p.stdin?.end();
  });
}

let win = null;
let ownServer = false;   // started by this app, so closing the window stops it
let stopping = false;  // closing: waiting for the server to stop and the data to be pushed
let stopped = false;
let pulling = null;      // the background pull; closing waits for it before pushing

function run(...args) {
  return new Promise(resolve => {
    const p = spawn(PY, args, { cwd: ROOT, env: ENV, stdio: ['ignore', 'pipe', 'pipe'] });
    let out = '';
    p.stdout.on('data', d => { out += d; process.stdout.write(d); });
    p.stderr.on('data', d => { out += d; process.stderr.write(d); });
    p.on('error', e => resolve({ code: -1, out: String(e) }));
    p.on('close', code => resolve({ code, out }));
  });
}

function up() {
  return new Promise(resolve => {
    const req = http.get(URL + '/', res => { res.resume(); resolve(res.statusCode < 500); });
    req.on('error', () => resolve(false));
    req.setTimeout(1000, () => { req.destroy(); resolve(false); });
  });
}

function page(msg) {
  const html = `<!DOCTYPE html><meta charset="utf-8"><title>코테 코치</title>
<body style="margin:0;height:100vh;display:grid;place-items:center;background:#171717;color:#8C8C88;font:13px system-ui,sans-serif">
<div style="max-width:520px;white-space:pre-wrap">${msg.replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' })[c])}</div>`;
  return 'data:text/html;charset=utf-8,' + encodeURIComponent(html);
}

async function boot() {
  if (!fs.existsSync(path.join(ROOT, 'coach', 'server.py'))) {
    win.loadURL(page(`코테 코치 폴더를 찾지 못했습니다: ${ROOT}\nKOTE_ROOT로 저장소 위치를 지정하거나, 저장소에서 다시 빌드하세요.`));
    return;
  }
  if (!(await up())) {
    await shellPath();
    const r = await run('coach/run.py', 'start', String(PORT));
    ownServer = r.code === 0 && !/Already running/.test(r.out);
    for (let i = 0; i < 40 && !(await up()); i++) await new Promise(f => setTimeout(f, 250));
    if (!(await up())) {
      win.loadURL(page(`서버를 켜지 못했습니다.\n\n${r.out.trim()}\n\n${path.join(ROOT, '.server.log')}를 확인하세요.`));
      return;
    }
    // The window opens on local data at once and the pull (~0.7 s of network) runs behind it (user decision
    // 2026-12-18). The server reads data from disk per request, so pulled records only need a reload.
    pulling = run('coach/sync.py', 'pull').then(afterPull);
  }
  win.loadURL(URL);
}

function afterPull({ out }) {
  if (!win || win.isDestroyed() || stopping) return;
  if (/Pulled records/.test(out)) win.webContents.reload();
  else if (/diverged/.test(out)) {
    const msg = '다른 컴퓨터의 기록과 갈라졌어요. 아무것도 덮어쓰지 않았으니 터미널에서 Claude에게 합쳐 달라고 하세요';
    win.webContents.executeJavaScript(`typeof toast === 'function' && toast(${JSON.stringify(msg)})`).catch(() => {});
  }
}

function external(url) {
  return !url.startsWith(URL + '/') && url !== URL && !url.startsWith('data:');
}

function createWindow() {
  win = new BrowserWindow({
    width: 1440, height: 900, minWidth: 900, minHeight: 560,
    backgroundColor: '#171717',
    title: '코테 코치',
    icon: path.join(__dirname, 'icon.png'),
    autoHideMenuBar: true,
    // no system title bar: the page moves its status bar up as the title bar (class .wco in index.html)
    titleBarStyle: 'hidden',
    titleBarOverlay: { color: '#171717', symbolColor: '#C9C9C5', height: 32 },
    webPreferences: { contextIsolation: true, sandbox: true, spellcheck: false, preload: path.join(__dirname, 'preload.js') },
  });
  win.setMenuBarVisibility(false);
  win.webContents.on('did-start-loading', () => { if (ovAt) overlay(false); });   // a reload starts out of focus mode
  // BOJ and other outside links open in the system browser, not in the app
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    if (external(url)) { e.preventDefault(); if (/^https?:/.test(url)) shell.openExternal(url); }
  });
  boot();
}

// Focus mode (index.html): the window buttons fade with the frame, from #171717 to pure black and their symbols to
// the faint grey, in steps over the page's 0.3 s on its curve (CSS ease), so the buttons and the frame change as one.
const OV = { off: [[0x17, 0x17, 0x17], [0xC9, 0xC9, 0xC5]], on: [[0, 0, 0], [0x62, 0x62, 0x5E]] };
let ovAt = 0, ovTimer = null;
// CSS `ease` = cubic-bezier(.25, .1, .25, 1): find the curve's t for time x, return its progress y
function ease(x) {
  const c = (a, b, t) => 3 * a * t * (1 - t) ** 2 + 3 * b * t * t * (1 - t) + t ** 3;
  let lo = 0, hi = 1;
  for (let i = 0; i < 20; i++) { const m = (lo + hi) / 2; if (c(.25, .25, m) < x) lo = m; else hi = m; }
  return c(.1, 1, (lo + hi) / 2);
}
const hex = c => '#' + c.map(v => Math.round(v).toString(16).padStart(2, '0')).join('');
function overlay(on) {
  if (!win || win.isDestroyed()) return;
  clearInterval(ovTimer);
  const from = ovAt, to = on ? 1 : 0, t0 = Date.now();
  ovTimer = setInterval(() => {
    const k = Math.min((Date.now() - t0) / 300, 1);
    ovAt = from + (to - from) * ease(k);
    const mix = i => OV.off[i].map((v, j) => v + (OV.on[i][j] - v) * ovAt);
    try { win.setTitleBarOverlay({ color: hex(mix(0)), symbolColor: hex(mix(1)), height: 32 }); } catch {}
    if (k === 1) clearInterval(ovTimer);
  }, 30);
}
ipcMain.on('focus', (e, on) => { if (win && !win.isDestroyed() && e.sender === win.webContents) overlay(on); });

async function shutdown() {
  if (stopping) return;
  stopping = true;
  if (win && !win.isDestroyed()) win.hide();
  if (pulling) await pulling;   // two git runs at once in data/ would collide
  if (ownServer) await run('coach/run.py', 'stop', String(PORT));
  stopped = true;
  app.quit();
}

// The menu bar stays hidden; the menu is kept for its shortcuts (zoom, reload, dev tools).
Menu.setApplicationMenu(Menu.buildFromTemplate([
  { label: 'View', submenu: [
    { role: 'reload' }, { role: 'forceReload' }, { role: 'toggleDevTools' }, { type: 'separator' },
    { role: 'resetZoom' }, { role: 'zoomIn' }, { role: 'zoomIn', accelerator: 'CommandOrControl+=', visible: false },
    { role: 'zoomOut' }, { type: 'separator' }, { role: 'togglefullscreen' },
  ] },
  { label: 'Edit', submenu: [
    { role: 'undo' }, { role: 'redo' }, { type: 'separator' },
    { role: 'cut' }, { role: 'copy' }, { role: 'paste' }, { role: 'selectAll' },
  ] },
]));

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.setName('kote-coach');
  app.on('second-instance', () => {
    if (win && !win.isDestroyed() && !stopping) { if (win.isMinimized()) win.restore(); win.show(); win.focus(); }
  });
  app.whenReady().then(createWindow);
  // Closing the window, Ctrl+Q, logout (SIGTERM) all end here: stop the server first if this app started it.
  app.on('window-all-closed', shutdown);
  app.on('before-quit', e => { if (!stopped) { e.preventDefault(); shutdown(); } });
}
