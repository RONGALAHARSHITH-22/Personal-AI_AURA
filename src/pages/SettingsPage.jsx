import React, { useEffect, useState } from 'react';
import { Save, Volume2, Sun, Moon, Cloud, Shield, RefreshCw, LogOut } from 'lucide-react';
import { auraApi } from '../services/AuraApi';
import { speechService } from '../services/SpeechService';

export default function SettingsPage({ settings, apiKey, fallbackApiKey, onSave, onSwitchToCompanion }) {
  const [form, setForm] = useState(settings);
  const [localApiKey, setLocalApiKey] = useState(apiKey || '');
  const [localFallbackApiKey, setLocalFallbackApiKey] = useState(fallbackApiKey || '');
  const [voices, setVoices] = useState([]);
  const [savedNotice, setSavedNotice] = useState('');

  // OneDrive state
  const [odStatus, setOdStatus] = useState(null);
  const [odClientId, setOdClientId] = useState('');
  const [odTenantId, setOdTenantId] = useState('common');
  const [odMsg, setOdMsg] = useState('');

  // Permissions state
  const [activePerms, setActivePerms] = useState([]);
  const [isAdmin, setIsAdmin] = useState(false);

  const loadMeta = async (hydrateInputs = false) => {
    try {
      const [od, pm] = await Promise.all([auraApi.onedriveStatus(), auraApi.activePermissions()]);
      setOdStatus(od);
      if (hydrateInputs && od) {
        if (od.clientId) setOdClientId(od.clientId);
        if (od.tenantId) setOdTenantId(od.tenantId);
      }
      setActivePerms(pm.grants || []);
      setIsAdmin(Boolean(pm.isAdmin));
    } catch (_e) {}
  };

  useEffect(() => {
    setForm(settings);
  }, [settings]);

  useEffect(() => {
    // Subscribe asynchronously so voices populated after 'voiceschanged' update the dropdown
    const unsub = speechService.onVoicesChanged((list) => {
      setVoices([...(list || [])]);
    });
    loadMeta(true);
    return unsub;
  }, []);

  const setField = (k, v) => setForm((prev) => ({ ...prev, [k]: v }));

  const handleSave = async () => {
    await onSave(form, localApiKey, localFallbackApiKey);
    if (typeof window !== 'undefined' && window.auraDesktop?.setSystemOption) {
      window.auraDesktop.setSystemOption('startWithWindows', Boolean(form.startWithWindows));
      window.auraDesktop.setSystemOption('alwaysOnTop', Boolean(form.alwaysOnTop));
      window.auraDesktop.setSystemOption('clickThrough', Boolean(form.clickThrough));
    }
    setSavedNotice('Settings saved.');
    setTimeout(() => setSavedNotice(''), 2000);
  };

  const handleSaveOdConfig = async () => {
    await auraApi.onedriveConfig({
      clientId: odClientId,
      tenantId: odTenantId || 'common',
      rootFolder: 'Aura',
      autoSync: Boolean(form.autoSyncOneDrive),
    });
    setOdMsg('OneDrive app configuration saved.');
    loadMeta();
  };

  const handleOdConnect = async () => {
    if (odClientId.trim()) {
      await auraApi.onedriveConfig({ clientId: odClientId.trim(), tenantId: odTenantId || 'common' });
    }
    const res = await auraApi.onedriveAuthStart().catch((e) => ({ status: 'ERROR', error: e.message }));
    if (res.status === 'PENDING_USER_CONSENT') {
      setOdMsg(`Open ${res.verification_uri} and enter code: ${res.user_code}`);
    } else {
      setOdMsg(res.error || res.message || res.status);
    }
    loadMeta();
  };

  const handleOdPoll = async () => {
    const res = await auraApi.onedriveAuthPoll().catch((e) => ({ status: 'ERROR', error: e.message }));
    setOdMsg(res.status === 'CONNECTED' ? 'Connected to Microsoft OneDrive.' : res.message || res.status);
    loadMeta();
  };

  const handleOdSync = async () => {
    const res = await auraApi.onedriveSync().catch((e) => ({ status: 'ERROR', error: e.message }));
    setOdMsg(res.status === 'SYNCED' ? `Synced ${res.synced} item(s). ${res.remaining} remaining.` : `${res.status}: ${res.remaining ?? 0} queued offline.`);
    loadMeta();
  };

  const handleRevokeAll = async () => {
    await auraApi.revokeAllPermissions().catch(() => {});
    loadMeta();
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Settings</h2>
          <p className="muted">Voice, language, OneDrive sync, device permissions, AI brain, and desktop behavior.</p>
        </div>
        <div className="row">
          {onSwitchToCompanion && (
            <button className="btn" onClick={onSwitchToCompanion}>
              Switch to Float 3.5
            </button>
          )}
          <button className="btn btn-primary" onClick={handleSave}>
            <Save size={14} /> Save changes
          </button>
        </div>
      </div>

      {savedNotice && <div className="card" style={{ padding: '10px 14px', borderColor: 'var(--ok)' }}>{savedNotice}</div>}

      {/* VOICE */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Voice</span>
          <button
            className="btn"
            style={{ padding: '4px 10px', fontSize: 12 }}
            onClick={() => {
              speechService.applyConfig(form);
              speechService.speak(
                form.language === 'te-IN'
                  ? 'నేను బాగున్నాను! ఈరోజు నేను మీకు ఎలా సహాయం చేయగలను?'
                  : "I'm doing great! What can I help you with today?"
              );
            }}
          >
            <Volume2 size={13} /> Test voice
          </button>
        </div>
        <div className="grid-3">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Voice selection</span>
            <select className="select" value={form.voiceName || ''} onChange={(e) => setField('voiceName', e.target.value)}>
              <option value="">Auto (best match)</option>
              {voices.map((v) => (
                <option key={v.name} value={v.name}>{v.name} ({v.lang})</option>
              ))}
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Speed ({Number(form.voiceRate || 1).toFixed(2)}x)</span>
            <input type="range" min="0.7" max="1.4" step="0.05" value={form.voiceRate ?? 1} onChange={(e) => setField('voiceRate', Number(e.target.value))} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Volume ({Math.round((form.voiceVolume ?? 1) * 100)}%)</span>
            <input type="range" min="0" max="1" step="0.05" value={form.voiceVolume ?? 1} onChange={(e) => setField('voiceVolume', Number(e.target.value))} />
          </label>
        </div>
        <div className="row" style={{ flexWrap: 'wrap', gap: 16 }}>
          <label className="row"><input type="checkbox" checked={Boolean(form.voiceEnabled)} onChange={(e) => setField('voiceEnabled', e.target.checked)} /><span>Speak responses aloud</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.continuousConversation)} onChange={(e) => setField('continuousConversation', e.target.checked)} /><span>Continuous listening</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.wakeWordEnabled)} onChange={(e) => setField('wakeWordEnabled', e.target.checked)} /><span>Wake word (“Hey Aura”)</span></label>
        </div>
      </div>

      {/* LANGUAGE */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>Language & region</div>
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Preferred language</span>
            <select
              className="select"
              value={form.language || 'auto'}
              onChange={(e) => {
                const v = e.target.value;
                setField('language', v);
                if (v === 'te-IN') setField('speechLocale', 'te-IN');
                else if (v === 'en-US') setField('speechLocale', 'en-US');
                else setField('speechLocale', 'en-IN');
              }}
            >
              <option value="auto">Auto-detect (English / Telugu)</option>
              <option value="en-IN">English (India)</option>
              <option value="en-US">English (US)</option>
              <option value="te-IN">Telugu (తెలుగు)</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Speech recognition locale</span>
            <select className="select" value={form.speechLocale || 'en-IN'} onChange={(e) => setField('speechLocale', e.target.value)}>
              <option value="en-IN">English (India) — en-IN</option>
              <option value="en-US">English (US) — en-US</option>
              <option value="te-IN">Telugu — te-IN</option>
            </select>
          </label>
        </div>
        <p className="muted">Mixed-language commands such as “Aura, open Chrome. Tarvatha naa project open cheyyi.” are supported.</p>
      </div>

      {/* STORAGE & ONEDRIVE */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span className="row"><Cloud size={15} /> Storage & Microsoft OneDrive</span>
          <span className={odStatus?.connected ? 'badge badge-control' : 'badge badge-muted'}>
            {odStatus?.connected ? 'Connected' : 'Offline / Not connected'}
          </span>
        </div>

        <div className="grid-2">
          <input className="input" placeholder="Microsoft App (Client) ID" value={odClientId} onChange={(e) => setOdClientId(e.target.value)} />
          <input className="input" placeholder="Tenant ID (default: common)" value={odTenantId} onChange={(e) => setOdTenantId(e.target.value)} />
        </div>

        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button className="btn" onClick={handleSaveOdConfig}>Save App ID</button>
          <button className="btn btn-primary" onClick={handleOdConnect}>Connect OneDrive (OAuth Device Code)</button>
          <button className="btn" onClick={handleOdPoll}>Check sign-in</button>
          <button className="btn" onClick={handleOdSync}><RefreshCw size={13} /> Sync queue ({odStatus?.queuedCount ?? 0})</button>
          {odStatus?.connected && (
            <button className="btn btn-danger" onClick={() => auraApi.onedriveDisconnect().then(loadMeta)}>
              <LogOut size={13} /> Disconnect
            </button>
          )}
        </div>

        {odMsg && <div className="muted" style={{ color: 'var(--text)' }}>{odMsg}</div>}
        <div className="muted">
          OAuth tokens are encrypted locally via {odStatus?.tokenProtection || 'local protection'} and never ask for your password. Folder structure: <code>OneDrive/Aura/{(odStatus?.folders || ['Memory', 'Conversations', 'Tasks']).slice(0, 5).join(', ')}…</code>
          {odStatus?.deadLetterCount > 0 ? ` · ${odStatus.deadLetterCount} item(s) in dead-letter queue.` : ''}
        </div>
        <label className="row"><input type="checkbox" checked={Boolean(form.autoSyncOneDrive)} onChange={(e) => setField('autoSyncOneDrive', e.target.checked)} /><span>Queue approved memories for automatic OneDrive sync</span></label>
      </div>

      {/* DEVICE ACCESS */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span className="row"><Shield size={15} /> Device Access & Permissions</span>
          <span className={isAdmin ? 'badge badge-admin' : 'badge badge-read'}>
            {isAdmin ? 'Running Elevated' : 'Standard User (UAC for Admin)'}
          </span>
        </div>
        <div className="row-between">
          <span className="muted">Active temporary grants: {activePerms.length}</span>
          <button className="btn btn-danger" style={{ padding: '4px 10px', fontSize: 12 }} onClick={handleRevokeAll} disabled={activePerms.length === 0}>
            Revoke all
          </button>
        </div>
      </div>

      {/* AI BRAIN */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>AI Brain & Fallback</div>
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Primary provider</span>
            <select className="select" value={form.provider || 'builtin'} onChange={(e) => setField('provider', e.target.value)}>
              <option value="builtin">Built-in (local, no key)</option>
              <option value="ollama">Ollama (local)</option>
              <option value="gemini">Google Gemini</option>
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic Claude</option>
              <option value="openrouter">OpenRouter</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Primary model</span>
            <input className="input" value={form.model || ''} onChange={(e) => setField('model', e.target.value)} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Fallback provider</span>
            <select className="select" value={form.fallbackProvider || 'builtin'} onChange={(e) => setField('fallbackProvider', e.target.value)}>
              <option value="builtin">Built-in (local)</option>
              <option value="ollama">Ollama (local)</option>
              <option value="gemini">Google Gemini</option>
              <option value="openai">OpenAI</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Ollama URL</span>
            <input className="input" value={form.ollamaUrl || 'http://localhost:11434'} onChange={(e) => setField('ollamaUrl', e.target.value)} />
          </label>
        </div>
        {form.provider !== 'builtin' && form.provider !== 'ollama' && (
          <input type="password" className="input" value={localApiKey} onChange={(e) => setLocalApiKey(e.target.value)} placeholder="Primary provider API key (stored locally only)…" />
        )}
        {form.fallbackProvider && form.fallbackProvider !== 'builtin' && form.fallbackProvider !== 'ollama' && form.fallbackProvider !== form.provider && (
          <input type="password" className="input" value={localFallbackApiKey} onChange={(e) => setLocalFallbackApiKey(e.target.value)} placeholder="Fallback provider API key (stored locally only)…" />
        )}
      </div>

      {/* SYSTEM */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>System & Interface Mode</div>
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Default interface mode</span>
            <select
              className="select"
              value={form.uiMode || 'workspace'}
              onChange={(e) => setField('uiMode', e.target.value)}
            >
              <option value="workspace">Version 3.0 Workspace (default)</option>
              <option value="companion">AURA 3.5 Floating Companion (iPhone Message UI)</option>
            </select>
          </label>
          <div className="row" style={{ alignItems: 'flex-end' }}>
            <button className={form.theme === 'dark' ? 'btn btn-primary' : 'btn'} onClick={() => setField('theme', 'dark')}><Moon size={14} /> Dark</button>
            <button className={form.theme === 'light' ? 'btn btn-primary' : 'btn'} onClick={() => setField('theme', 'light')}><Sun size={14} /> Light</button>
          </div>
        </div>
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Character size ({Math.round((form.companionSize ?? 1) * 100)}%)</span>
            <input type="range" min="0.7" max="1.4" step="0.05" value={form.companionSize ?? 1} onChange={(e) => setField('companionSize', Number(e.target.value))} />
          </label>
        </div>
        <div className="row" style={{ flexWrap: 'wrap', gap: 16 }}>
          <label className="row"><input type="checkbox" checked={Boolean(form.alwaysOnTop)} onChange={(e) => setField('alwaysOnTop', e.target.checked)} /><span>Always on top</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.clickThrough)} onChange={(e) => setField('clickThrough', e.target.checked)} /><span>Click-through mode</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.startWithWindows)} onChange={(e) => setField('startWithWindows', e.target.checked)} /><span>Start with Windows</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.proactiveNotifications)} onChange={(e) => setField('proactiveNotifications', e.target.checked)} /><span>Quiet proactive notices</span></label>
        </div>
        <p className="muted">Shortcuts: <code>Ctrl+Shift+A</code> activate/listen · <code>Ctrl+Shift+H</code> hide/show · <code>Ctrl+Shift+X</code> Emergency STOP.</p>
      </div>
    </div>
  );
}
