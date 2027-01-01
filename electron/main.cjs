const {
  app,
  BrowserWindow,
  clipboard,
  dialog,
  globalShortcut,
  ipcMain,
  Menu,
  net: electronNet,
  protocol,
  screen,
  Tray,
  nativeImage,
} = require('electron');
const { execFileSync, spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const net = require('net');
const path = require('path');
const { pathToFileURL } = require('url');

// Register custom app:// scheme as privileged before app ready (packaged mode)
protocol.registerSchemesAsPrivileged([
  {
    scheme: 'app',
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true,
    },
  },
]);

const ROOT_DIR = path.resolve(__dirname, '..');
const BACKEND_HOST = '127.0.0.1';
const DEFAULT_PORT = Number(process.env.AURA_BACKEND_PORT || 8000);
const DEV_URL = process.env.AURA_DEV_URL || 'http://127.0.0.1:3000';

let backendPort = DEFAULT_PORT;
let isElevated = false;
let mainWindow = null;
let tray = null;
let backendProc = null;
let ollamaProc = null;
let ollamaRestartCount = 0;
let ollamaWindowStart = Date.now();
const MAX_OLLAMA_RESTARTS = 3;
let watchdogTimer = null;
let shortcutsRegistered = false;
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

function detectElevation() {
  if (process.platform !== 'win32') return false;
  try {
    const out = execFileSync(
      'powershell',
      [
        '-NoProfile',
        '-NonInteractive',
        '-Command',
        '([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)',
      ],
      { timeout: 5000, windowsHide: true, encoding: 'utf-8' }
    );
    return out.trim().toLowerCase() === 'true';
  } catch (_e) {
    return false;
  }
}

function getDataDir() {
  return app.isPackaged ? app.getPath('userData') : path.join(ROOT_DIR, 'backend', 'data');
}

function getLogDir() {
  return app.isPackaged ? path.join(app.getPath('userData'), 'logs') : path.join(ROOT_DIR, 'backend', 'data');
}

function getFirstRunMarker() {
  return path.join(getDataDir(), '.first-run-complete');
}

function getDistDir() {
  return app.isPackaged ? path.join(process.resourcesPath, 'dist') : path.join(ROOT_DIR, 'dist');
}

function getBackendDir() {
  return app.isPackaged ? path.join(process.resourcesPath, 'backend') : path.join(ROOT_DIR, 'backend');
}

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

function readLastLogLines(count = 50) {
  try {
    const logPath = path.join(getLogDir(), 'aura.log');
    if (!fs.existsSync(logPath)) return '(no log file yet)';
    const lines = fs.readFileSync(logPath, 'utf-8').split(/\r?\n/);
    return lines.slice(-count).join('\n');
  } catch (err) {
    return `(failed reading log: ${err.message})`;
  }
}

function buildDiagnosticsText(summary) {
  return [
    `AURA v${app.getVersion()} (Electron ${process.versions.electron}, Packaged=${app.isPackaged})`,
    `Port: ${backendPort}`,
    `DataDir: ${getDataDir()}`,
    `LogDir: ${getLogDir()}`,
    `Summary: ${summary}`,
    '--- Last 50 log lines ---',
    readLastLogLines(50),
  ].join('\n');
}

async function showBackendErrorDialog(summary) {
  const logDir = getLogDir();
  const choice = await dialog.showMessageBox(mainWindow || undefined, {
    type: 'error',
    title: 'AURA Backend Error',
    message: summary,
    detail: `Logs are stored in:\n${logDir}`,
    buttons: ['Retry', 'Copy diagnostics', 'Close'],
    defaultId: 0,
    cancelId: 2,
  });
  if (choice.response === 1) {
    clipboard.writeText(buildDiagnosticsText(summary));
    return showBackendErrorDialog(summary);
  }
  return choice.response === 0;
}

function probePortAvailable(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(false));
    server.once('listening', () => {
      server.close(() => resolve(true));
    });
    server.listen(port, BACKEND_HOST);
  });
}

function pickEphemeralPort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, BACKEND_HOST, () => {
      const addr = server.address();
      server.close(() => resolve(addr.port));
    });
  });
}

async function resolveBackendPort() {
  // Packaged builds must ALWAYS spawn their own bundled backend (with AURA_PACKAGED=1,
  // AURA_DATA_DIR, and session token) rather than attaching to a dev server on port 8000
  // whose CORS allowlist excludes app://.
  if (!app.isPackaged && (await checkBackendHealth(DEFAULT_PORT))) {
    return { port: DEFAULT_PORT, alreadyRunning: true };
  }
  if (await probePortAvailable(DEFAULT_PORT)) {
    return { port: DEFAULT_PORT, alreadyRunning: false };
  }
  const ephemeral = await pickEphemeralPort();
  return { port: ephemeral, alreadyRunning: false };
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
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'python', 'python.exe');
  }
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

function checkPythonIntegrity(pythonExe) {
  if (app.isPackaged && !fs.existsSync(pythonExe)) {
    return { ok: false, error: `Bundled Python runtime missing at ${pythonExe}` };
  }
  try {
    execFileSync(pythonExe, ['--version'], { timeout: 5000, windowsHide: true, stdio: 'pipe' });
    execFileSync(pythonExe, ['-c', 'import fastapi,uvicorn,httpx,psutil'], {
      timeout: 8000,
      windowsHide: true,
      stdio: 'pipe',
    });
    return { ok: true };
  } catch (err) {
    return { ok: false, error: `Python runtime check failed: ${err.message}` };
  }
}

function checkBackendHealth(port = backendPort) {
  return new Promise((resolve) => {
    const req = http.get(
      { host: BACKEND_HOST, port, path: '/api/health', timeout: 1000 },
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
    port: backendPort,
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

function registerShortcutsOnce() {
  if (shortcutsRegistered) return;
  shortcutsRegistered = true;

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
  if (isQuitting) return;
  if (!canAttemptRestart()) {
    showBackendErrorDialog('AURA backend crashed repeatedly and the watchdog paused auto-restart.').then((retry) => {
      if (retry) {
        restartCount = 0;
        restartBackoffMs = 2000;
        ensureBackendRunning();
      }
    });
    return;
  }
  restartCount += 1;
  const delay = restartBackoffMs;
  restartBackoffMs = Math.min(30000, restartBackoffMs * 2);
  setTimeout(() => {
    if (!isQuitting) ensureBackendRunning();
  }, delay);
}

async function ensureBackendRunning() {
  const resolved = await resolveBackendPort();
  backendPort = resolved.port;
  if (resolved.alreadyRunning) {
    restartBackoffMs = 2000;
    consecutiveHealthFailures = 0;
    registerShortcutsOnce();
    return { ok: true };
  }

  const backendDir = getBackendDir();
  if (!fs.existsSync(path.join(backendDir, 'main.py'))) {
    return { ok: false, error: `Backend entrypoint missing at ${backendDir}` };
  }

  const pythonExe = findPythonExecutable();
  const integrity = checkPythonIntegrity(pythonExe);
  if (!integrity.ok) {
    return integrity;
  }

  const childEnv = {
    ...process.env,
    PYTHONPATH: backendDir,
    PYTHONUNBUFFERED: '1',
    AURA_SESSION_TOKEN: sessionToken,
    AURA_PACKAGED: app.isPackaged ? '1' : '0',
    AURA_ELEVATED: isElevated ? '1' : '0',
  };
  if (app.isPackaged) {
    const dataDir = getDataDir();
    fs.mkdirSync(dataDir, { recursive: true });
    childEnv.AURA_DATA_DIR = dataDir;
  }

  backendProc = spawn(
    pythonExe,
    ['-m', 'uvicorn', 'main:app', '--app-dir', backendDir, '--host', BACKEND_HOST, '--port', String(backendPort)],
    {
      cwd: backendDir,
      env: childEnv,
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

  // Wait up to 15s for /api/health handshake
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (await checkBackendHealth(backendPort)) {
      restartBackoffMs = 2000;
      consecutiveHealthFailures = 0;
      registerShortcutsOnce();
      return { ok: true };
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  return { ok: false, error: `Timed out waiting for AURA backend on port ${backendPort} (15s).` };
}

function checkOllamaHealth() {
  return new Promise((resolve) => {
    const req = http.get(
      { host: '127.0.0.1', port: 11434, path: '/api/version', timeout: 1000 },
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

async function ensureOllamaRunning() {
  const saved = loadState();
  const autoStart = Boolean(saved.autoStartOllama) || process.env.AURA_AUTO_START_OLLAMA === '1';
  if (!autoStart) return false;
  if (await checkOllamaHealth()) return true;

  const now = Date.now();
  if (now - ollamaWindowStart > 5 * 60 * 1000) {
    ollamaWindowStart = now;
    ollamaRestartCount = 0;
  }
  if (ollamaRestartCount >= MAX_OLLAMA_RESTARTS || ollamaProc) return false;

  try {
    ollamaRestartCount += 1;
    ollamaProc = spawn('ollama', ['serve'], { stdio: 'ignore', windowsHide: true });
    ollamaProc.on('exit', () => {
      ollamaProc = null;
    });
    return true;
  } catch (_e) {
    ollamaProc = null;
    return false;
  }
}

function killProcessTree(proc) {
  if (!proc || !proc.pid) return;
  if (process.platform === 'win32') {
    try {
      execFileSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], {
        timeout: 4000,
        windowsHide: true,
        stdio: 'ignore',
      });
      return;
    } catch (_e) {}
  }
  try {
    proc.kill();
  } catch (_e) {}
}

function startWatchdog() {
  if (watchdogTimer) clearInterval(watchdogTimer);
  watchdogTimer = setInterval(async () => {
    if (isQuitting) return;
    await ensureOllamaRunning();
    const healthy = await checkBackendHealth(backendPort);
    if (healthy) {
      consecutiveHealthFailures = 0;
      return;
    }
    consecutiveHealthFailures += 1;
    if (!backendProc) {
      scheduleBackendRestart();
      return;
    }
    if (consecutiveHealthFailures >= MAX_CONSECUTIVE_FAILURES && canAttemptRestart()) {
      consecutiveHealthFailures = 0;
      killProcessTree(backendProc);
    }
  }, 15000);
}

function registerAppProtocol() {
  const distDir = getDistDir();
  protocol.handle('app', (request) => {
    const reqUrl = new URL(request.url);
    const relPath = reqUrl.pathname === '/' ? '/index.html' : decodeURIComponent(reqUrl.pathname);
    const targetPath = path.normalize(path.join(distDir, relPath));
    // Prevent path traversal including sibling directories sharing distDir prefix
    if (targetPath !== distDir && !targetPath.startsWith(distDir + path.sep)) {
      return new Response('Forbidden', { status: 403 });
    }
    const finalPath = fs.existsSync(targetPath) && fs.statSync(targetPath).isFile()
      ? targetPath
      : path.join(distDir, 'index.html');
    return electronNet.fetch(pathToFileURL(finalPath).toString());
  });
}

function applyModeBounds(mode) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  currentMode = mode === 'companion' ? 'companion' : 'workspace';
  const saved = loadState();
  saveState({ uiMode: currentMode });

  if (currentMode === 'companion') {
    const clamped = clampToDisplays({
      width: saved.companionWidth || 312,
      height: saved.companionHeight || 420,
      x: typeof saved.companionX === 'number' ? saved.companionX : 99999,
      y: typeof saved.companionY === 'number' ? saved.companionY : 99999,
    });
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
  const candidates = app.isPackaged
    ? [path.join(process.resourcesPath, 'dist', 'alya_anime_waifu.png'), path.join(process.resourcesPath, 'alya_anime_waifu.png')]
    : [path.join(ROOT_DIR, 'public', 'alya_anime_waifu.png')];
  for (const iconPath of candidates) {
    if (fs.existsSync(iconPath)) {
      const img = nativeImage.createFromPath(iconPath);
      if (!img.isEmpty()) return img.resize({ width: 16, height: 16 });
    }
  }
  return nativeImage.createFromBuffer(Buffer.from(FALLBACK_TRAY_PNG_BASE64, 'base64'));
}

function createTray() {
  const icon = loadTrayIcon();
  tray = new Tray(icon);
  tray.setToolTip('AURA — Personal AI Companion');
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
  if (app.isPackaged) {
    registerAppProtocol();
  }

  let result = await ensureBackendRunning();
  while (!result.ok && !isQuitting) {
    const retry = await showBackendErrorDialog(result.error || 'Backend failed to start.');
    if (!retry) break;
    result = await ensureBackendRunning();
  }
  if (result.ok) startWatchdog();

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
      webSecurity: true,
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

  if (app.isPackaged) {
    await mainWindow.loadURL('app://./index.html');
  } else {
    const isDev = process.env.AURA_ELECTRON_DEV === '1';
    if (isDev || !fs.existsSync(path.join(getDistDir(), 'index.html'))) {
      await mainWindow.loadURL(DEV_URL);
    } else {
      await mainWindow.loadURL(`http://${BACKEND_HOST}:${backendPort}`);
    }
  }

  createTray();
}

ipcMain.on('aura:get-config-sync', (event) => {
  event.returnValue = {
    apiBase: `http://${BACKEND_HOST}:${backendPort}`,
    token: backendProc ? sessionToken : '',
    port: backendPort,
    isDesktop: true,
    isPackaged: app.isPackaged,
    isElevated,
    dataDir: getDataDir(),
    logDir: getLogDir(),
    firstRunComplete: fs.existsSync(getFirstRunMarker()),
  };
});

ipcMain.handle('aura:get-session-token', () => (backendProc ? sessionToken : ''));
ipcMain.handle('aura:get-diagnostics', () => buildDiagnosticsText('Manual diagnostic capture'));
ipcMain.handle('aura:mark-first-run-complete', () => {
  try {
    const marker = getFirstRunMarker();
    fs.mkdirSync(path.dirname(marker), { recursive: true });
    fs.writeFileSync(marker, new Date().toISOString(), 'utf-8');
    return true;
  } catch (_e) {
    return false;
  }
});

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
  } else if (key === 'autoStartOllama') {
    saveState({ autoStartOllama: Boolean(value) });
    if (value) ensureOllamaRunning();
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

// Packaged builds (both NSIS installer and portable .exe) use %APPDATA%\AURA\ instead of
// package.json name, Temp extraction dir, or Program Files.
if (app.isPackaged) {
  app.setPath('userData', path.join(app.getPath('appData'), 'AURA'));
}

app.whenReady().then(() => {
  isElevated = detectElevation();
  createWindow();
});

app.on('before-quit', () => {
  isQuitting = true;
  if (watchdogTimer) clearInterval(watchdogTimer);
  globalShortcut.unregisterAll();
  if (backendProc) {
    killProcessTree(backendProc);
    backendProc = null;
  }
  if (ollamaProc) {
    killProcessTree(ollamaProc);
    ollamaProc = null;
  }
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
