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
let watchdogTimer = null;
let isQuitting = false;
let currentMode = 'workspace';
let restartBackoffMs = 2000;
let consecutiveHealthFailures = 0;
let restartCount = 0;
const MAX_CONSECUTIVE_FAILURES = 3;
const MAX_RESTARTS_PER_WINDOW = 5;
let restartWindowStart = Date.now();
const sessionToken = crypto.randomBytes(24).toString('hex');

const FALLBACK_TRAY_PNG_BASE64 =
  'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAQAAAC1+jfqAAAAJ0lEQVR42mP8z8BQz0AEYBxVSF+F/6kYGCjNQE1FVDGQq5C+CgEAbV4IAdZ+mSAAAAAASUVORK5CYII=';

function getStateFile() {
  return path.join(app.getPath('userData'), 'companion-state.json');
}

function loadState() {
  try {
    const p = getStateFile();
    if (fs.existsSync(p)) return JSON.parse(fs.readFileSync(p, 'utf-8'));
  } catch (_e) {}
  return {};
}

function saveState(patch) {
  try {
    const next = { ...loadState(), ...patch };
    fs.writeFileSync(getStateFile(), JSON.stringify(next, null, 2), 'utf-8');
  } catch (_e) {}
}

function clampToDisplays(bounds) {
  const displays = screen.getAllDisplays();
  const valid = displays.some((d) => {
    const area = d.workArea;
    return (
      bounds.x + 60 >= area.x &&
      bounds.x <= area.x + area.width - 60 &&
      bounds.y + 60 >= area.y &&
      bounds.y <= area.y + area.height - 60
    );
  });
  if (valid) return bounds;
  const primary = screen.getPrimaryDisplay().workArea;
  return {
    ...bounds,
    x: primary.x + primary.width - bounds.width - 24,
    y: primary.y + primary.height - bounds.height - 24,
  };
}

function findPythonExecutable() {
  const candidates = [
    path.join(ROOT_DIR, 'backend', '.venv', 'Scripts', 'python.exe'),
    path.join(process.env.LOCALAPPDATA || '', 'Python', 'bin', 'python.exe'),
    'python',
  ];
  for (const candidate of candidates) {
    if (candidate === 'python' || fs.existsSync(candidate)) return candidate;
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

function triggerIndependentEmergencyStop() {
  const req = http.request({
    host: BACKEND_HOST,
    port: BACKEND_PORT,
    path: '/api/control/stop',
    method: 'POST',
    headers: backendProc ? { 'X-AURA-Token': sessionToken } : {},
    timeout: 1500,
  });
  req.on('error', () => {});
  req.end();
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('aura:event', 'emergency-stop');
  }
}

function canAttemptRestart() {
  const now = Date.now();
  if (now - restartWindowStart > 5 * 60 * 1000) {
    restartWindowStart = now;
    restartCount = 0;
  }
  return restartCount < MAX_RESTARTS_PER_WINDOW;
}

function scheduleBackendRestart() {
  if (isQuitting || !canAttemptRestart()) return;
  restartCount += 1;
  const delay = restartBackoffMs;
  restartBackoffMs = Math.min(30000, restartBackoffMs * 2);
  setTimeout(() => {
    if (!isQuitting) ensureBackendRunning();
  }, delay);
}

async function ensureBackendRunning() {
  if (await checkBackendHealth()) {
    restartBackoffMs = 2000;
    consecutiveHealthFailures = 0;
    return true;
  }
  const backendMain = path.join(ROOT_DIR, 'backend', 'main.py');
  if (!fs.existsSync(backendMain)) return false;

  const pythonExe = findPythonExecutable();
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
      scheduleBackendRestart();
    }
  });

  for (let i = 0; i < 25; i++) {
    if (await checkBackendHealth()) {
      restartBackoffMs = 2000;
      consecutiveHealthFailures = 0;
      return true;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

function startWatchdog() {
  if (watchdogTimer) clearInterval(watchdogTimer);
  watchdogTimer = setInterval(async () => {
    if (isQuitting) return;
    const healthy = await checkBackendHealth();
    if (healthy) {
      consecutiveHealthFailures = 0;
      return;
    }
    consecutiveHealthFailures += 1;
    if (!backendProc) {
      if (canAttemptRestart()) {
        restartCount += 1;
        await ensureBackendRunning();
      }
      return;
    }
    // Recover hung backend processes (alive PID, failing health checks)
    if (consecutiveHealthFailures >= MAX_CONSECUTIVE_FAILURES && canAttemptRestart()) {
      consecutiveHealthFailures = 0;
      try {
        backendProc.kill();
      } catch (_e) {}
    }
  }, 15000);
}

function applyModeBounds(mode) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  currentMode = mode === 'companion' ? 'companion' : 'workspace';
  const saved = loadState();
  saveState({ uiMode: currentMode });

  if (currentMode === 'companion') {
    const raw = {
      width: saved.companionWidth || 312,
      height: saved.companionHeight || 420,
      x: typeof saved.companionX === 'number' ? saved.companionX : 99999,
      y: typeof saved.companionY === 'number' ? saved.companionY : 99999,
    };
    const clamped = clampToDisplays(raw);
    mainWindow.setMinimumSize(260, 320);
    mainWindow.setAlwaysOnTop(saved.alwaysOnTop !== false, 'floating');
    mainWindow.setBounds(clamped);
  } else {
    mainWindow.setIgnoreMouseEvents(false);
    mainWindow.setMinimumSize(780, 540);
    mainWindow.setAlwaysOnTop(false);
    mainWindow.setSize(1080, 740);
    mainWindow.center();
  }
}

function loadTrayIcon() {
  const iconPath = path.join(ROOT_DIR, 'public', 'alya_anime_waifu.png');
  if (fs.existsSync(iconPath)) {
    const img = nativeImage.createFromPath(iconPath);
    if (!img.isEmpty()) return img.resize({ width: 16, height: 16 });
  }
  return nativeImage.createFromBuffer(Buffer.from(FALLBACK_TRAY_PNG_BASE64, 'base64'));
}

function createTray() {
  const icon = loadTrayIcon();

  tray = new Tray(icon);
  tray.setToolTip('AURA 3.5 — Ambient AI Companion');
  tray.setContextMenu(
    Menu.buildFromTemplate([
      {
        label: 'Activate & Listen (Ctrl+Shift+A)',
        click: () => {
          if (!mainWindow) return;
          mainWindow.show();
          mainWindow.focus();
          mainWindow.webContents.send('aura:event', 'activate-voice');
        },
      },
      {
        label: 'Show / Hide Companion (Ctrl+Shift+H)',
        click: () => {
          if (!mainWindow) return;
          if (mainWindow.isVisible()) mainWindow.hide();
          else mainWindow.show();
        },
      },
      {
        label: 'Open Settings',
        click: () => {
          if (!mainWindow) return;
          mainWindow.show();
          mainWindow.focus();
          mainWindow.webContents.send('aura:event', 'open-settings');
        },
      },
      { type: 'separator' },
      {
        label: 'Emergency STOP (Ctrl+Shift+X)',
        click: () => triggerIndependentEmergencyStop(),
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
  startWatchdog();

  const saved = loadState();
  currentMode = saved.uiMode === 'companion' ? 'companion' : 'workspace';
  const initialBounds =
    currentMode === 'companion'
      ? clampToDisplays({
          width: saved.companionWidth || 312,
          height: saved.companionHeight || 420,
          x: typeof saved.companionX === 'number' ? saved.companionX : 99999,
          y: typeof saved.companionY === 'number' ? saved.companionY : 99999,
        })
      : { width: 1080, height: 740 };

  mainWindow = new BrowserWindow({
    ...initialBounds,
    minWidth: currentMode === 'companion' ? 260 : 780,
    minHeight: currentMode === 'companion' ? 320 : 540,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    alwaysOnTop: currentMode === 'companion' && saved.alwaysOnTop !== false,
    skipTaskbar: false,
    hasShadow: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (currentMode === 'workspace') mainWindow.center();

  mainWindow.on('moved', () => {
    if (currentMode === 'companion' && mainWindow && !mainWindow.isDestroyed()) {
      const b = mainWindow.getBounds();
      saveState({ companionX: b.x, companionY: b.y });
    }
  });

  mainWindow.on('resized', () => {
    if (currentMode === 'companion' && mainWindow && !mainWindow.isDestroyed()) {
      const b = mainWindow.getBounds();
      saveState({ companionWidth: b.width, companionHeight: b.height });
    }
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
ipcMain.on('aura:set-view-mode', (_event, mode) => applyModeBounds(mode));
ipcMain.on('aura:set-system-option', (_event, key, value) => {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (key === 'alwaysOnTop') {
    saveState({ alwaysOnTop: Boolean(value) });
    if (currentMode === 'companion') mainWindow.setAlwaysOnTop(Boolean(value), 'floating');
  } else if (key === 'clickThrough') {
    mainWindow.setIgnoreMouseEvents(Boolean(value), { forward: true });
  } else if (key === 'startWithWindows') {
    try {
      app.setLoginItemSettings({ openAtLogin: Boolean(value) });
    } catch (_e) {}
  }
});

ipcMain.on('aura:window-control', (_event, action) => {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (action === 'minimize') mainWindow.minimize();
  else if (action === 'hide') mainWindow.hide();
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
    mainWindow.show();
    mainWindow.focus();
    mainWindow.webContents.send('aura:event', 'activate-voice');
  });

  globalShortcut.register('CommandOrControl+Shift+H', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isVisible()) mainWindow.hide();
    else {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  globalShortcut.register('CommandOrControl+Shift+X', () => {
    triggerIndependentEmergencyStop();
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
  if (process.platform !== 'darwin') app.quit();
});
