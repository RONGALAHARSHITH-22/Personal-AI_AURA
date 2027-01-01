// Unified client for AURA FastAPI backend (supports dynamic Electron port, custom app:// scheme & dev proxy)

function resolveApiBase() {
  if (typeof window !== 'undefined' && window.auraConfig?.apiBase) {
    return window.auraConfig.apiBase.replace(/\/$/, '');
  }
  return '';
}

function computeDeviceControlDisabled() {
  if (typeof window === 'undefined') return false;
  if (window.auraConfig?.isDesktop || window.auraDesktop?.isDesktop) return false;
  const host = window.location?.hostname || '';
  return host !== 'localhost' && host !== '127.0.0.1' && host !== '';
}

export const API_BASE = resolveApiBase();
export const deviceControlDisabled = computeDeviceControlDisabled();

function buildUrl(path) {
  return path.startsWith('http') ? path : `${API_BASE}${path}`;
}

async function getHeaders() {
  const headers = { 'Content-Type': 'application/json' };
  if (typeof window !== 'undefined') {
    if (window.auraConfig?.token) {
      headers['X-AURA-Token'] = window.auraConfig.token;
    } else if (window.auraDesktop?.getSessionToken) {
      try {
        const token = await window.auraDesktop.getSessionToken();
        if (token) headers['X-AURA-Token'] = token;
      } catch (_e) {}
    }
    try {
      const userTok = sessionStorage.getItem('aura_user_token') || '';
      if (userTok) headers['X-AURA-User-Token'] = userTok;
    } catch (_e) {}
  }
  return headers;
}

export function setUserAuthToken(token) {
  try {
    if (token) sessionStorage.setItem('aura_user_token', token);
    else sessionStorage.removeItem('aura_user_token');
  } catch (_e) {}
}

async function request(path, options = {}, retries = 1) {
  const headers = await getHeaders();
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const res = await fetch(buildUrl(path), {
        ...options,
        headers: { ...headers, ...(options.headers || {}) },
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const err = new Error(data.detail || `Request failed (${res.status})`);
        err.status = res.status;
        err.data = data;
        throw err;
      }
      return data;
    } catch (err) {
      lastErr = err;
      if (err.status && err.status < 500) throw err;
      if (attempt < retries) {
        await new Promise((r) => setTimeout(r, 250 * (attempt + 1)));
      }
    }
  }
  throw lastErr;
}

async function readSseStream(path, body, onEvent, signal) {
  const headers = await getHeaders();
  const res = await fetch(buildUrl(path), {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok) {
    const errData = await res.json().catch(() => ({}));
    throw new Error(errData.detail || `Stream request failed (${res.status})`);
  }
  const reader = res.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split('\n\n');
    buffer = parts.pop() || '';
    for (const part of parts) {
      const line = part.split('\n').find((l) => l.startsWith('data: '));
      if (!line) continue;
      try {
        onEvent(JSON.parse(line.slice(6)));
      } catch (_e) {}
    }
  }
}

export const auraApi = {
  // Health & Self-Healing
  health: () => request('/api/health', {}, 0),
  fullHealth: () => request('/api/health/full', {}, 0),
  incidents: () => request('/api/incidents'),
  analyzeIncidents: () => request('/api/incidents/analyze'),
  recoverComponent: (component) =>
    request('/api/incidents/recover', { method: 'POST', body: JSON.stringify({ component }) }, 0),
  logs: () => request('/api/logs'),

  // Telemetry & Emergency Stop
  systemInfo: () => request('/api/system/info', {}, 0),
  processes: (limit = 12) => request(`/api/system/processes?limit=${limit}`, {}, 0),
  emergencyStop: () => request('/api/control/stop', { method: 'POST' }, 0),
  resetStop: () => request('/api/control/reset-stop', { method: 'POST' }, 0),

  // Settings
  getSettings: () => request('/api/settings'),
  updateSettings: (payload) =>
    request('/api/settings', { method: 'PUT', body: JSON.stringify(payload) }),

  // Conversations
  listConversations: () => request('/api/conversations'),
  createConversation: (title) =>
    request('/api/conversations', { method: 'POST', body: JSON.stringify({ title }) }),
  getConversation: (id) => request(`/api/conversations/${id}`),
  deleteConversation: (id) => request(`/api/conversations/${id}`, { method: 'DELETE' }),
  clearConversations: () => request('/api/conversations', { method: 'DELETE' }),

  // Memory
  listMemories: (query = '') =>
    request(`/api/memories${query ? `?query=${encodeURIComponent(query)}` : ''}`),
  saveMemory: (payload) =>
    request('/api/memories', { method: 'POST', body: JSON.stringify(payload) }),
  updateMemory: (id, payload) =>
    request(`/api/memories/${id}`, { method: 'PUT', body: JSON.stringify(payload) }),
  deleteMemory: (id) => request(`/api/memories/${id}`, { method: 'DELETE' }),

  // Chat
  chat: (payload) => request('/api/chat', { method: 'POST', body: JSON.stringify(payload) }, 1),
  chatStream: (payload, onEvent, signal) => readSseStream('/api/chat/stream', payload, onEvent, signal),

  // Local Ollama Runtime & Provider Verification
  providersTest: (provider, apiKey = '', model = '') =>
    request('/api/providers/test', { method: 'POST', body: JSON.stringify({ provider, apiKey: apiKey || undefined, model: model || undefined }) }, 0),
  sttStatus: (modelSize = '') =>
    request(`/api/stt/status${modelSize ? `?modelSize=${encodeURIComponent(modelSize)}` : ''}`, {}, 0),
  sttTranscribe: (audioBase64, language = '', modelSize = '') =>
    request('/api/stt/transcribe', { method: 'POST', body: JSON.stringify({ audioBase64, language: language || undefined, modelSize: modelSize || undefined }) }, 0),
  sttInstallEngine: (confirm = false) =>
    request('/api/stt/install-engine', { method: 'POST', body: JSON.stringify({ confirm }) }, 0),
  sttFetchModel: (modelSize = 'base', confirm = false) =>
    request('/api/stt/fetch-model', { method: 'POST', body: JSON.stringify({ modelSize, size: modelSize, confirm }) }, 0),
  ollamaStatus: (ollamaUrl = '') =>
    request(`/api/runtime/ollama/status${ollamaUrl ? `?ollamaUrl=${encodeURIComponent(ollamaUrl)}` : ''}`, {}, 0),
  ollamaModels: (ollamaUrl = '') =>
    request(`/api/runtime/ollama/models${ollamaUrl ? `?ollamaUrl=${encodeURIComponent(ollamaUrl)}` : ''}`, {}, 0),
  ollamaPullStream: (model, ollamaUrl, onEvent, signal) =>
    readSseStream('/api/runtime/ollama/pull', { model, ollamaUrl: ollamaUrl || undefined }, onEvent, signal),

  // Proactive & Languages
  languages: () => request('/api/languages'),
  proactiveCheck: () => request('/api/proactive/check', {}, 0),

  // Permissions & UAC
  parseVerbalApproval: (text) =>
    request('/api/permissions/parse-verbal', { method: 'POST', body: JSON.stringify({ text }) }, 0),
  activePermissions: () => request('/api/permissions/active'),
  permissionHistory: () => request('/api/permissions/history'),
  grantPermission: (payload) =>
    request('/api/permissions/grant', { method: 'POST', body: JSON.stringify(payload) }, 0),
  revokePermission: (id) =>
    request(`/api/permissions/revoke/${id}`, { method: 'DELETE' }, 0),
  revokeAllPermissions: () =>
    request('/api/permissions/revoke-all', { method: 'POST' }, 0),
  uacExecute: (command, reason, confirmed) =>
    request(
      '/api/permissions/uac-execute',
      { method: 'POST', body: JSON.stringify({ command, reason, confirmed }) },
      0
    ),

  // OneDrive
  onedriveStatus: () => request('/api/onedrive/status', {}, 0),
  onedriveConfig: (payload) =>
    request('/api/onedrive/config', { method: 'PUT', body: JSON.stringify(payload) }, 0),
  onedriveAuthStart: () => request('/api/onedrive/auth/start', { method: 'POST' }, 0),
  onedriveAuthPoll: () => request('/api/onedrive/auth/poll', { method: 'POST' }, 0),
  onedriveDisconnect: () => request('/api/onedrive/disconnect', { method: 'POST' }, 0),
  onedriveSync: () => request('/api/onedrive/sync', { method: 'POST' }, 0),
  onedriveExportMemory: () => request('/api/onedrive/export-memory', {}, 0),

  // Local Offline Auth (v4.0)
  authStatus: () => request('/api/auth/status', {}, 0),
  authSetup: (username, password) =>
    request('/api/auth/setup', { method: 'POST', body: JSON.stringify({ username, password }) }, 0),
  authLogin: (username, password) =>
    request('/api/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) }, 0),
  authLogout: () => request('/api/auth/logout', { method: 'POST' }, 0),
  authMe: () => request('/api/auth/me', {}, 0),
  authChangePassword: (currentPassword, newPassword) =>
    request('/api/auth/change-password', { method: 'POST', body: JSON.stringify({ currentPassword, newPassword }) }, 0),

  // Read-Only Device Health / Security / Driver Scanner (v4.0)
  deviceScan: (categories = null) =>
    request('/api/device/scan', { method: 'POST', body: JSON.stringify(categories ? { categories } : {}) }, 0),
  deviceScanLatest: () => request('/api/device/scan/latest', {}, 0),
  deviceFindingDismiss: (id, snoozeHours = 24, reason = '') =>
    request(`/api/device/findings/${id}/dismiss`, { method: 'POST', body: JSON.stringify({ snooze_hours: snoozeHours, reason }) }, 0),
  deviceFindingFix: (id, recipeId = null, confirm = true) =>
    request(`/api/device/findings/${id}/fix`, { method: 'POST', body: JSON.stringify({ confirm, recipe_id: recipeId || undefined }) }, 0),

  // v4.0 Capabilities, Emotion, Personality & Orchestrator
  deviceCapabilities: () => request('/api/device/capabilities', {}, 0),
  emotionState: () => request('/api/emotion/state', {}, 0),
  setEmotion: (payload) => request('/api/emotion/set', { method: 'POST', body: JSON.stringify(payload) }, 0),
  getPersonality: () => request('/api/personality', {}, 0),
  setPersonality: (payload) => request('/api/personality', { method: 'PUT', body: JSON.stringify(payload) }, 0),
  applyPersonalityPreset: (preset) =>
    request('/api/personality/preset', { method: 'POST', body: JSON.stringify({ preset }) }, 0),
  orchestratorStatus: () => request('/api/orchestrator/status', {}, 0),
  tasksAssign: (payload) => request('/api/tasks/assign', { method: 'POST', body: JSON.stringify(payload) }, 0),
  tasksRunNow: (id) => request(`/api/tasks/${id}/run-now`, { method: 'POST' }, 0),
  tasksSteps: (id) => request(`/api/tasks/${id}/steps`, {}, 0),
  tasksPause: (id) => request(`/api/tasks/${id}/pause`, { method: 'POST' }, 0),
  tasksResume: (id) => request(`/api/tasks/${id}/resume`, { method: 'POST' }, 0),
  tasksConfirm: (id, approved, stepId = null, note = '') =>
    request(`/api/tasks/${id}/confirm`, { method: 'POST', body: JSON.stringify({ approved, step_id: stepId, note }) }, 0),
  tasksAbort: (id) => request(`/api/tasks/${id}/abort`, { method: 'POST' }, 0),

  // Tasks & Device Control
  queueList: () => request('/api/queue'),
  queueCreate: (payload) =>
    request('/api/queue', { method: 'POST', body: JSON.stringify(payload) }, 0),
  queueGet: (id) => request(`/api/queue/${id}`),
  queueArm: (id, armed) =>
    request(`/api/queue/${id}/arm`, { method: 'POST', body: JSON.stringify({ armed }) }, 0),
  queueRun: (id) => request(`/api/queue/${id}/run`, { method: 'POST' }, 0),
  queuePause: (id) => request(`/api/queue/${id}/pause`, { method: 'POST' }, 0),
  queueAbort: (id) => request(`/api/queue/${id}/abort`, { method: 'POST' }, 0),
  queueDelete: (id) => request(`/api/queue/${id}`, { method: 'DELETE' }, 0),
  tools: () => request('/api/agent/tools'),
  tasks: () => request('/api/agent/tasks'),
  saveTask: (payload) =>
    request('/api/agent/tasks', { method: 'POST', body: JSON.stringify(payload) }),
  auditLogs: () => request('/api/agent/audit'),
  planTask: (payload) =>
    request('/api/agent/plan', { method: 'POST', body: JSON.stringify(payload) }, 0),
  executeStep: (step, confirmed = false, taskId = null) =>
    request(
      '/api/agent/execute-step',
      { method: 'POST', body: JSON.stringify({ step, confirmed, taskId }) },
      0
    ),
};
