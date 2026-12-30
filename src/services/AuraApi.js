// Unified client for AURA FastAPI v3 backend (handles desktop session token & retries)

async function getHeaders() {
  const headers = { 'Content-Type': 'application/json' };
  if (typeof window !== 'undefined' && window.auraDesktop?.getSessionToken) {
    try {
      const token = await window.auraDesktop.getSessionToken();
      if (token) headers['X-AURA-Token'] = token;
    } catch (_e) {}
  }
  return headers;
}

async function request(path, options = {}, retries = 1) {
  const headers = await getHeaders();
  let lastErr;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const res = await fetch(path, {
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

  // Tasks & Device Control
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
