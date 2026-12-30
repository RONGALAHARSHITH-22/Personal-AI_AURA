const { app, BrowserWindow, globalShortcut, ipcMain, Menu, Tray, nativeImage, screen } = require('electron');
const { spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const path = require('path');

const ROOT_DIR = path.resolve(__dirname, '..');
const BACKEND_HOST = '127.0.0.1';
const BACKEND_PORT = Number(process.env.AURA_BACKEND_PORT || 8000);
const DEV_URL = process.env.AURA_DEV_URL || 'http://127.0.0.1:3000';
const DIST_INDEX = path.join(ROOT_DIR, 'dist', 'index.html');

let mainWindow = null;
let tray = null;
let backendProc = null;
let isOverlayMode = false;
const sessionToken = crypto.randomBytes(24).toString('hex');

function findPythonExecutable() {
  const candidates = [
    path.join(ROOT_DIR, 'backend', '.venv', 'Scripts', 'python.exe'),
    path.join(process.env.LOCALAPPDATA || '', 'Python', 'bin', 'python.exe'),
    'python',
  ];
  for (const candidate of candidates) {
    if (candidate === 'python' || fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return 'python';
}

function checkBackendHealth() {
  return new Promise((resolve) => {
    const req = http.get(
      { host: BACKEND_HOST, port: BACKEND_PORT, path: '/api/health', timeout: 800 },
      (res) => {
        res.resume();
        resolve(res.statusCode === 200);
      }
    );
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function ensureBackendRunning() {
  const alreadyUp = await checkBackendHealth();
  if (alreadyUp) return;

  const pythonExe = findPythonExecutable();
  const backendMain = path.join(ROOT_DIR, 'backend', 'main.py');
  if (!fs.existsSync(backendMain)) return;

  backendProc = spawn(
    pythonExe,
    ['-m', 'uvicorn', 'main:app', '--host', BACKEND_HOST, '--port', String(BACKEND_PORT)],
    {
      cwd: path.join(ROOT_DIR, 'backend'),
      env: { ...process.env, AURA_SESSION_TOKEN: sessionToken },
      stdio: 'ignore',
      windowsHide: true,
    }
  );

  backendProc.on('exit', () => {
    backendProc = null;
  });

  for (let i = 0; i < 25; i++) {
    if (await checkBackendHealth()) break;
    await new Promise((r) => setTimeout(r, 250));
  }
}

function setOverlayState(enabled) {
  isOverlayMode = Boolean(enabled);
  if (!mainWindow || mainWindow.isDestroyed()) return;

  if (isOverlayMode) {
    const { width, height } = screen.getPrimaryDisplay().workAreaSize;
    mainWindow.setAlwaysOnTop(true, 'screen-saver');
    mainWindow.setResizable(false);
    mainWindow.setBounds({ x: 0, y: 0, width, height });
    mainWindow.setIgnoreMouseEvents(true, { forward: true });
  } else {
    mainWindow.setIgnoreMouseEvents(false);
    mainWindow.setAlwaysOnTop(false);
    mainWindow.setResizable(true);
    mainWindow.setSize(1360, 860);
    mainWindow.center();
  }
  mainWindow.webContents.send('aura:overlay-changed', isOverlayMode);
}

function createTray() {
  const iconPath = path.join(ROOT_DIR, 'public', 'alya_anime_waifu.png');
  let icon = fs.existsSync(iconPath) ? nativeImage.createFromPath(iconPath) : nativeImage.createEmpty();
  if (!icon.isEmpty()) {
    icon = icon.resize({ width: 16, height: 16 });
  }

  tray = new Tray(icon);
  tray.setToolTip('AURA JARVIS Holographic Companion');

  const buildMenu = () =>
    Menu.buildFromTemplate([
      {
        label: 'Summon / Focus AURA (Ctrl+Shift+A)',
        click: () => {
          if (!mainWindow) return;
          mainWindow.show();
          mainWindow.focus();
        },
      },
      {
        label: isOverlayMode ? 'Switch to Full Dashboard' : 'Switch to Hologram Overlay',
        click: () => setOverlayState(!isOverlayMode),
      },
      { type: 'separator' },
      {
        label: 'Quit AURA',
        click: () => app.quit(),
      },
    ]);

  tray.setContextMenu(buildMenu());
  tray.on('click', () => {
    if (!mainWindow) return;
    if (mainWindow.isVisible()) {
      mainWindow.focus();
    } else {
      mainWindow.show();
    }
  });
}

async function createWindow() {
  await ensureBackendRunning();

  mainWindow = new BrowserWindow({
    width: 1360,
    height: 860,
    minWidth: 960,
    minHeight: 640,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    hasShadow: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  const isDev = process.env.AURA_ELECTRON_DEV === '1';
  if (isDev) {
    await mainWindow.loadURL(DEV_URL);
  } else if (fs.existsSync(DIST_INDEX)) {
    await mainWindow.loadURL(`http://${BACKEND_HOST}:${BACKEND_PORT}`);
  } else {
    await mainWindow.loadURL(DEV_URL);
  }

  createTray();
}

ipcMain.handle('aura:get-session-token', () => (backendProc ? sessionToken : ''));

ipcMain.handle('aura:set-overlay-mode', (_event, enabled) => {
  setOverlayState(enabled);
  return isOverlayMode;
});

ipcMain.on('aura:set-ignore-mouse', (_event, ignore) => {
  if (!mainWindow || mainWindow.isDestroyed() || !isOverlayMode) return;
  mainWindow.setIgnoreMouseEvents(Boolean(ignore), { forward: true });
});

ipcMain.on('aura:window-control', (_event, action) => {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (action === 'minimize') mainWindow.minimize();
  else if (action === 'maximize') {
    if (mainWindow.isMaximized()) mainWindow.unmaximize();
    else mainWindow.maximize();
  } else if (action === 'close') {
    mainWindow.close();
  }
});

app.whenReady().then(async () => {
  await createWindow();

  globalShortcut.register('CommandOrControl+Shift+A', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isVisible() && mainWindow.isFocused()) {
      mainWindow.hide();
    } else {
      mainWindow.show();
      mainWindow.focus();
    }
  });
});

app.on('before-quit', () => {
  globalShortcut.unregisterAll();
  if (backendProc) {
    try {
      backendProc.kill();
    } catch (_e) {}
    backendProc = null;
  }
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});
