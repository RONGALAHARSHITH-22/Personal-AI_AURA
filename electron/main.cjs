const { app, BrowserWindow, globalShortcut, ipcMain, Menu, Tray, nativeImage } = require('electron');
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
let watchdogTimer = null;
let isQuitting = false;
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
      { host: BACKEND_HOST, port: BACKEND_PORT, path: '/api/health', timeout: 1000 },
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
  if (await checkBackendHealth()) return true;

  const pythonExe = findPythonExecutable();
  const backendMain = path.join(ROOT_DIR, 'backend', 'main.py');
  if (!fs.existsSync(backendMain)) return false;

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
    if (!isQuitting) {
      // Self-healing: attempt automatic restart if backend exited unexpectedly
      setTimeout(() => {
        if (!isQuitting) ensureBackendRunning();
      }, 2000);
    }
  });

  for (let i = 0; i < 25; i++) {
    if (await checkBackendHealth()) return true;
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

function startHealthWatchdog() {
  if (watchdogTimer) clearInterval(watchdogTimer);
  watchdogTimer = setInterval(async () => {
    if (isQuitting) return;
    const healthy = await checkBackendHealth();
    if (!healthy && !backendProc) {
      await ensureBackendRunning();
    }
  }, 15000);
}

function createTray() {
  const iconPath = path.join(ROOT_DIR, 'public', 'alya_anime_waifu.png');
  let icon = fs.existsSync(iconPath) ? nativeImage.createFromPath(iconPath) : nativeImage.createEmpty();
  if (!icon.isEmpty()) {
    icon = icon.resize({ width: 16, height: 16 });
  }

  tray = new Tray(icon);
  tray.setToolTip('AURA — Personal AI Assistant');
  tray.setContextMenu(
    Menu.buildFromTemplate([
      {
        label: 'Show / Hide AURA (Ctrl+Shift+A)',
        click: () => {
          if (!mainWindow) return;
          if (mainWindow.isVisible()) mainWindow.hide();
          else {
            mainWindow.show();
            mainWindow.focus();
          }
        },
      },
      { type: 'separator' },
      { label: 'Quit AURA', click: () => app.quit() },
    ])
  );
  tray.on('click', () => {
    if (!mainWindow) return;
    mainWindow.show();
    mainWindow.focus();
  });
}

async function createWindow() {
  await ensureBackendRunning();
  startHealthWatchdog();

  mainWindow = new BrowserWindow({
    width: 1120,
    height: 760,
    minWidth: 780,
    minHeight: 560,
    frame: false,
    backgroundColor: '#0f1115',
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
ipcMain.handle('aura:set-overlay-mode', () => false);
ipcMain.on('aura:set-ignore-mouse', () => {});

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
  isQuitting = true;
  if (watchdogTimer) clearInterval(watchdogTimer);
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
