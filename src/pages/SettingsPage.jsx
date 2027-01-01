import React, { useEffect, useState } from 'react';
import { Save, Volume2, Sun, Moon, Cloud, Shield, RefreshCw, LogOut, Loader2, Eye, EyeOff } from 'lucide-react';
import { auraApi } from '../services/AuraApi';
import { speechService } from '../services/SpeechService';

const CLOUD_PROVIDERS = ['gemini', 'openai', 'anthropic', 'openrouter'];
const DEFAULT_MODELS = {
  builtin: 'aura-local',
  ollama: 'qwen2.5:7b',
  gemini: 'gemini-2.5-flash',
  openai: 'gpt-4o-mini',
  anthropic: 'claude-3-5-sonnet-20240620',
  openrouter: 'deepseek/deepseek-r1:free',
};
const isLocalOnlyModel = (m) => {
  const s = (m || '').trim().toLowerCase();
  if (!s || s.includes('/')) return false;
  return s === 'aura-local' || s.startsWith('qwen') || s.startsWith('llama');
};
const PROVIDER_LABELS = {
  builtin: 'Built-in',
  ollama: 'Ollama',
  gemini: 'Google Gemini',
  openai: 'OpenAI',
  anthropic: 'Anthropic Claude',
  openrouter: 'OpenRouter',
};

export default function SettingsPage({ settings, apiKey, fallbackApiKey, authUser, authEnabled, onSetupAuth, onLogout, onSave, onSttStatusChange, onSwitchToCompanion, onRerunOnboarding }) {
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

  // Ollama runtime state
  const [ollamaStatus, setOllamaStatus] = useState(null);
  const [ollamaModels, setOllamaModels] = useState([]);
  const [pullModelName, setPullModelName] = useState('qwen2.5:7b');
  const [pullStatus, setPullStatus] = useState('');
  const [isPulling, setIsPulling] = useState(false);

  // Ephemeral provider connection test & save UI state (keys stay in localStorage only)
  const [testingProvider, setTestingProvider] = useState(false);
  const [providerTestResult, setProviderTestResult] = useState(null);
  const [showPrimaryKey, setShowPrimaryKey] = useState(false);
  const [showFallbackKey, setShowFallbackKey] = useState(false);
  const [savingProvider, setSavingProvider] = useState(false);
  const [providerSaveStatus, setProviderSaveStatus] = useState(null);

  const validateProviderConfig = () => {
    const primary = form.provider || 'builtin';
    const fallback = form.fallbackProvider || 'builtin';
    const model = (form.model || '').trim();
    if (CLOUD_PROVIDERS.includes(primary) && isLocalOnlyModel(model)) {
      return `Select a valid ${PROVIDER_LABELS[primary] || primary} model`;
    }
    if (
      CLOUD_PROVIDERS.includes(fallback) &&
      localApiKey.trim() &&
      localFallbackApiKey.trim() &&
      localFallbackApiKey.trim() === localApiKey.trim()
    ) {
      return 'Fallback API key must differ from Primary API key (set Fallback to Built-in/Ollama or use a separate key)';
    }
    if (CLOUD_PROVIDERS.includes(fallback) && fallback === primary && !localFallbackApiKey.trim()) {
      return 'Fallback provider cannot match Primary without a separate isolated API key';
    }
    return '';
  };

  const handleSaveProvider = async () => {
    if (savingProvider) return;
    const validationError = validateProviderConfig();
    if (validationError) {
      setProviderSaveStatus({ ok: false, text: validationError });
      return;
    }
    setSavingProvider(true);
    setProviderSaveStatus(null);
    try {
      await onSave(
        {
          ...form,
          provider: form.provider || 'builtin',
          fallbackProvider: form.fallbackProvider || 'builtin',
        },
        localApiKey,
        localFallbackApiKey
      );
      if (typeof window !== 'undefined' && window.auraDesktop?.setSystemOption) {
        window.auraDesktop.setSystemOption('autoStartOllama', Boolean(form.autoStartOllama));
      }
      const ts = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      setProviderSaveStatus({ ok: true, text: `Saved · ${ts}` });
    } catch (err) {
      setProviderSaveStatus({ ok: false, text: `Failed to save: ${err?.message || 'unknown error'}` });
    } finally {
      setSavingProvider(false);
    }
  };

  const handleTestProvider = async () => {
    if (testingProvider) return;
    const provider = form.provider || 'builtin';
    const model = (form.model || '').trim();
    if (CLOUD_PROVIDERS.includes(provider) && isLocalOnlyModel(model)) {
      setProviderTestResult({ ok: false, latency_ms: 0, error: `Select a valid ${PROVIDER_LABELS[provider] || provider} model` });
      return;
    }
    setTestingProvider(true);
    setProviderTestResult(null);
    try {
      const res = await auraApi.providersTest(provider, provider === 'ollama' || provider === 'builtin' ? '' : localApiKey, model);
      setProviderTestResult(res);
    } catch (err) {
      setProviderTestResult({ ok: false, latency_ms: 0, error: err?.message || 'connection failed' });
    } finally {
      setTestingProvider(false);
    }
  };

  // Local STT status & user-consented provisioning (v4.2.1 / v4.2.2)
  const [sttStatus, setSttStatus] = useState(null);
  const [fetchingStt, setFetchingStt] = useState(false);
  const [installingStt, setInstallingStt] = useState(false);
  const [sttFetchMsg, setSttFetchMsg] = useState('');

  const loadSttStatus = async (sizeOverride) => {
    try {
      const st = await auraApi.sttStatus(sizeOverride || form.sttModelSize || 'base');
      setSttStatus(st);
      onSttStatusChange?.(st);
    } catch (_e) {
      const fallback = {
        available: false,
        engineInstalled: false,
        modelReady: false,
        canInstallEngine: false,
        engine: 'none',
        engineAvailable: 'none',
        installHint: 'Backend unreachable.',
      };
      setSttStatus(fallback);
      onSttStatusChange?.(fallback);
    }
  };

  const handleInstallSttEngine = async () => {
    if (installingStt) return;
    if (!window.confirm('Install optional Local STT engine (faster-whisper) into the active Python runtime? In packaged mode, AURA will display the exact PowerShell command instead.')) return;
    setInstallingStt(true);
    setSttFetchMsg('Installing faster-whisper engine…');
    try {
      const res = await auraApi.sttInstallEngine(true);
      if (res.ok) {
        setSttFetchMsg(res.message || 'Engine installed. Now fetch a model.');
      } else if (res.command) {
        setSttFetchMsg(`${res.error || 'Manual step required.'} Run: ${res.command}`);
      } else {
        setSttFetchMsg(`Failed: ${res.error || res.status}`);
      }
      await loadSttStatus();
    } catch (err) {
      setSttFetchMsg(`Error: ${err?.message || 'install failed'}`);
    } finally {
      setInstallingStt(false);
    }
  };

  const handleFetchSttModel = async () => {
    const size = form.sttModelSize || 'base';
    if (fetchingStt) return;
    if (!window.confirm(`Download local Whisper '${size}' model into AURA data directory? This may download 75–500 MB depending on size.`)) return;
    setFetchingStt(true);
    setSttFetchMsg(`Downloading '${size}' model…`);
    try {
      const res = await auraApi.sttFetchModel(size, true);
      setSttFetchMsg(res.ok ? `Ready: ${res.modelPath}` : `Failed: ${res.error || res.status}`);
      await loadSttStatus(size);
    } catch (err) {
      setSttFetchMsg(`Error: ${err?.message || 'download failed'}`);
    } finally {
      setFetchingStt(false);
    }
  };

  // Local account change-password state
  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [pwMsg, setPwMsg] = useState('');

  const handleChangePassword = async () => {
    setPwMsg('');
    try {
      const res = await auraApi.authChangePassword(curPw, newPw);
      if (res.token) {
        try { sessionStorage.setItem('aura_user_token', res.token); } catch (_e) {}
      }
      setCurPw('');
      setNewPw('');
      setPwMsg('Password updated.');
    } catch (err) {
      setPwMsg(`Error: ${err?.message || 'could not update password'}`);
    }
  };

  // Personality traits (Module C2/C5)
  const [traits, setTraits] = useState(settings.personality || { warmth: 0.7, formality: 0.4, humour: 0.3, energy: 0.6, verbosity: 0.5 });

  const applyVoicePreset = async (presetName) => {
    const res = await auraApi.applyPersonalityPreset(presetName).catch(() => null);
    if (res) {
      setTraits(res.traits);
      setForm((prev) => ({ ...prev, ...res.tts, personality: res.traits }));
      speechService.applyConfig(res.tts);
    }
  };

  const previewSentence = (() => {
    if (traits.formality >= 0.7) return 'Good evening. All subsystems are nominal and standing by for your directive.';
    if (traits.warmth >= 0.75 && traits.humour >= 0.45) return "Hey there! Everything's running smoothly — ready to tackle whatever's next.";
    if (traits.verbosity < 0.35) return 'Ready. What do you need?';
    return "I'm ready to help whenever you'd like to get started.";
  })();

  const loadOllama = async (urlOverride) => {
    const url = urlOverride ?? form.ollamaUrl;
    try {
      const [st, ml] = await Promise.all([auraApi.ollamaStatus(url), auraApi.ollamaModels(url)]);
      setOllamaStatus(st);
      setOllamaModels(ml.models || []);
    } catch (_e) {
      setOllamaStatus({ connected: false, models: [] });
      setOllamaModels([]);
    }
  };

  const handlePullModel = async () => {
    const name = pullModelName.trim();
    if (!name || isPulling) return;
    setIsPulling(true);
    setPullStatus(`Pulling ${name}…`);
    try {
      await auraApi.ollamaPullStream(name, form.ollamaUrl, (evt) => {
        if (evt.type === 'progress') {
          const pct = evt.percent !== null && evt.percent !== undefined ? ` (${evt.percent}%)` : '';
          setPullStatus(`${evt.status || 'pulling'}${pct}`);
        } else if (evt.type === 'done') {
          setPullStatus(`Installed ${name}.`);
          loadOllama();
        } else if (evt.type === 'error') {
          setPullStatus(`Error: ${evt.error}`);
        }
      });
    } catch (err) {
      setPullStatus(`Error: ${err.message}`);
    } finally {
      setIsPulling(false);
    }
  };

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
    loadOllama();
    loadSttStatus();
  };

  useEffect(() => {
    setForm(settings);
    if (settings?.personality) {
      setTraits(settings.personality);
    }
  }, [settings]);

  useEffect(() => {
    setLocalApiKey(apiKey || '');
  }, [apiKey]);

  useEffect(() => {
    setLocalFallbackApiKey(fallbackApiKey || '');
  }, [fallbackApiKey]);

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
      window.auraDesktop.setSystemOption('autoStartOllama', Boolean(form.autoStartOllama));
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
          <button className="btn" disabled={testingProvider} onClick={handleTestProvider}>
            {testingProvider && <Loader2 size={14} style={{ animation: 'auraSpin 1s linear infinite' }} />}
            Test connection
          </button>
          <button className="btn btn-primary" onClick={handleSave}>
            <Save size={14} /> Save changes
          </button>
        </div>
      </div>

      {savedNotice && <div className="card" style={{ padding: '10px 14px', borderColor: 'var(--ok)' }}>{savedNotice}</div>}
      {providerTestResult && (
        <div
          className="card"
          style={{
            padding: '10px 14px',
            borderColor: providerTestResult.ok ? 'var(--ok)' : 'var(--danger)',
            color: providerTestResult.ok ? 'var(--ok)' : 'var(--danger)',
            fontSize: 13,
          }}
        >
          {providerTestResult.ok
            ? `Connected · ${Math.round(providerTestResult.latency_ms ?? 0)} ms${typeof providerTestResult.models === 'number' ? ` · ${providerTestResult.models} model(s)` : ''}`
            : `Failed: ${providerTestResult.error || 'connection failed'}`}
        </div>
      )}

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
        <div className="divider" />
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Speech-to-text engine</span>
            <select className="select" value={form.sttEngine || 'auto'} onChange={(e) => setField('sttEngine', e.target.value)}>
              <option value="auto">Auto (Web Speech in Chrome, Local in Desktop)</option>
              <option value="webspeech">Browser Web Speech API</option>
              <option value="local">Local Offline STT (Whisper / Vosk)</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Local STT model size</span>
            <div className="row">
              <select
                className="select"
                value={form.sttModelSize || 'base'}
                onChange={(e) => {
                  setField('sttModelSize', e.target.value);
                  loadSttStatus(e.target.value);
                }}
              >
                <option value="tiny">tiny (fastest CPU)</option>
                <option value="base">base (balanced en/te)</option>
                <option value="small">small (higher accuracy)</option>
              </select>
              <button type="button" className="btn btn-icon" onClick={() => loadSttStatus()} title="Refresh local STT status">
                <RefreshCw size={13} />
              </button>
            </div>
          </label>
        </div>
        {sttStatus && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div className="row" style={{ gap: 10, flexWrap: 'wrap', fontSize: 11 }}>
              <span className="pill" style={{ color: (sttStatus.engineInstalled ?? sttStatus.packageInstalled) ? 'var(--ok)' : 'var(--warn)' }}>
                Engine: {(sttStatus.engineInstalled ?? sttStatus.packageInstalled) ? `${sttStatus.engineAvailable || sttStatus.engine} installed` : 'missing'}
              </span>
              <span className="pill" style={{ color: (sttStatus.modelReady ?? sttStatus.available) ? 'var(--ok)' : 'var(--warn)' }}>
                Model ({sttStatus.size || sttStatus.modelSize || form.sttModelSize || 'base'}): {(sttStatus.modelReady ?? sttStatus.available) ? 'ready' : 'missing'}
              </span>
            </div>
            <div className="row-between" style={{ flexWrap: 'wrap', gap: 8 }}>
              <span className="muted" style={{ fontSize: 12, color: (sttStatus.modelReady ?? sttStatus.available) ? 'var(--ok)' : 'var(--warn)' }}>
                {(sttStatus.modelReady ?? sttStatus.available)
                  ? `Local STT ready: ${sttStatus.engineAvailable || sttStatus.engine} (${sttStatus.size || sttStatus.modelSize})`
                  : sttStatus.installHint || 'Local STT unavailable.'}
              </span>
              <div className="row" style={{ gap: 6 }}>
                {!(sttStatus.engineInstalled ?? sttStatus.packageInstalled) && (
                  <button type="button" className="btn" style={{ padding: '4px 10px', fontSize: 12 }} disabled={installingStt} onClick={handleInstallSttEngine}>
                    {installingStt ? 'Installing…' : sttStatus.canInstallEngine ? 'Install engine' : 'Show setup command'}
                  </button>
                )}
                {(sttStatus.engineInstalled ?? sttStatus.packageInstalled) && !sttStatus.modelReady && (
                  <button type="button" className="btn" style={{ padding: '4px 10px', fontSize: 12 }} disabled={fetchingStt} onClick={handleFetchSttModel}>
                    {fetchingStt ? 'Fetching…' : 'Fetch model'}
                  </button>
                )}
              </div>
            </div>
            {!(sttStatus.engineInstalled ?? sttStatus.packageInstalled) && sttStatus.setupCommand && (
              <div className="muted" style={{ fontSize: 11 }}>
                Setup command: <code>{sttStatus.setupCommand}</code>
              </div>
            )}
            {sttStatus.modelPath && (
              <div className="muted" style={{ fontSize: 11 }}>Model path: <code>{sttStatus.modelPath}</code></div>
            )}
            {sttFetchMsg && <div className="muted" style={{ fontSize: 12 }}>{sttFetchMsg}</div>}
          </div>
        )}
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
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>AI Brain & Fallback</span>
          {providerTestResult && (
            <span style={{ fontSize: 12, fontWeight: 500, color: providerTestResult.ok ? 'var(--ok)' : 'var(--danger)' }}>
              {providerTestResult.ok
                ? `Connected · ${Math.round(providerTestResult.latency_ms ?? 0)} ms${typeof providerTestResult.models === 'number' ? ` · ${providerTestResult.models} model(s)` : ''}`
                : `Failed: ${providerTestResult.error || 'connection failed'}`}
            </span>
          )}
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          Primary: <strong>{PROVIDER_LABELS[form.provider || 'builtin'] || form.provider}</strong> · <code>{form.model || DEFAULT_MODELS[form.provider || 'builtin'] || 'default'}</code>
          {' · '}
          Fallback: <strong>{PROVIDER_LABELS[form.fallbackProvider || 'builtin'] || form.fallbackProvider}</strong>
        </div>
        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Primary provider</span>
            <select
              className="select"
              value={form.provider || 'builtin'}
              onChange={(e) => {
                const next = e.target.value;
                setField('provider', next);
                if (next === 'builtin') {
                  setField('model', 'aura-local');
                } else if (next === 'ollama') {
                  setField('model', ollamaModels[0]?.name || 'qwen2.5:7b');
                } else if (CLOUD_PROVIDERS.includes(next)) {
                  const cur = (form.model || '').trim();
                  if (!cur || isLocalOnlyModel(cur)) {
                    setField('model', DEFAULT_MODELS[next] || '');
                  }
                }
                setProviderTestResult(null);
                setProviderSaveStatus(null);
              }}
            >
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
            <input
              className="input"
              value={form.model || ''}
              placeholder={DEFAULT_MODELS[form.provider || 'builtin'] || ''}
              onChange={(e) => {
                setField('model', e.target.value);
                setProviderTestResult(null);
                setProviderSaveStatus(null);
              }}
            />
            {CLOUD_PROVIDERS.includes(form.provider) && isLocalOnlyModel(form.model) && (
              <span className="muted" style={{ color: 'var(--warn)', fontSize: 12 }}>
                Select a valid {PROVIDER_LABELS[form.provider] || form.provider} model
              </span>
            )}
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Fallback provider</span>
            <select
              className="select"
              value={form.fallbackProvider || 'builtin'}
              onChange={(e) => {
                setField('fallbackProvider', e.target.value);
                setProviderSaveStatus(null);
              }}
            >
              <option value="builtin">Built-in (local)</option>
              <option value="ollama">Ollama (local)</option>
              <option value="gemini">Google Gemini</option>
              <option value="openai">OpenAI</option>
              <option value="anthropic">Anthropic Claude</option>
              <option value="openrouter">OpenRouter</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Ollama URL</span>
            <input className="input" value={form.ollamaUrl || 'http://localhost:11434'} onChange={(e) => setField('ollamaUrl', e.target.value)} />
          </label>
        </div>

        {CLOUD_PROVIDERS.includes(form.provider) && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Primary API Key ({PROVIDER_LABELS[form.provider] || form.provider} — stored locally only)</span>
            <div className="row">
              <input
                type={showPrimaryKey ? 'text' : 'password'}
                className="input"
                autoComplete="off"
                value={localApiKey}
                onChange={(e) => {
                  setLocalApiKey(e.target.value);
                  setProviderSaveStatus(null);
                }}
                placeholder={localApiKey ? 'Key stored locally' : `Paste ${PROVIDER_LABELS[form.provider] || form.provider} API key…`}
              />
              <button
                type="button"
                className="btn btn-icon"
                onClick={() => setShowPrimaryKey((v) => !v)}
                title={showPrimaryKey ? 'Hide primary API key' : 'Show primary API key'}
                aria-label={showPrimaryKey ? 'Hide primary API key' : 'Show primary API key'}
              >
                {showPrimaryKey ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
            {!localApiKey.trim() && (
              <span className="muted" style={{ color: 'var(--warn)', fontSize: 12 }}>
                API key required for {PROVIDER_LABELS[form.provider] || form.provider}
              </span>
            )}
          </div>
        )}

        {CLOUD_PROVIDERS.includes(form.fallbackProvider) && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Fallback API Key ({PROVIDER_LABELS[form.fallbackProvider] || form.fallbackProvider} — isolated, stored locally only)</span>
            <div className="row">
              <input
                type={showFallbackKey ? 'text' : 'password'}
                className="input"
                autoComplete="off"
                value={localFallbackApiKey}
                onChange={(e) => {
                  setLocalFallbackApiKey(e.target.value);
                  setProviderSaveStatus(null);
                }}
                placeholder={localFallbackApiKey ? 'Fallback key stored locally' : `Paste ${PROVIDER_LABELS[form.fallbackProvider] || form.fallbackProvider} fallback API key…`}
              />
              <button
                type="button"
                className="btn btn-icon"
                onClick={() => setShowFallbackKey((v) => !v)}
                title={showFallbackKey ? 'Hide fallback API key' : 'Show fallback API key'}
                aria-label={showFallbackKey ? 'Hide fallback API key' : 'Show fallback API key'}
              >
                {showFallbackKey ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            </div>
            {!localFallbackApiKey.trim() && (
              <span className="muted" style={{ color: 'var(--warn)', fontSize: 12 }}>
                API key required for {PROVIDER_LABELS[form.fallbackProvider] || form.fallbackProvider}
              </span>
            )}
            {localApiKey.trim() && localFallbackApiKey.trim() && localFallbackApiKey.trim() === localApiKey.trim() && (
              <span className="muted" style={{ color: 'var(--danger)', fontSize: 12 }}>
                Fallback key cannot match Primary key. Use a separate key or switch Fallback to Built-in/Ollama.
              </span>
            )}
          </div>
        )}

        <div className="row-between" style={{ flexWrap: 'wrap', gap: 8 }}>
          <div className="row">
            <button type="button" className="btn btn-primary" disabled={savingProvider} onClick={handleSaveProvider}>
              {savingProvider ? <Loader2 size={14} style={{ animation: 'auraSpin 1s linear infinite' }} /> : <Save size={14} />}
              Save Provider Settings
            </button>
            <button type="button" className="btn" disabled={testingProvider} onClick={handleTestProvider}>
              {testingProvider && <Loader2 size={14} style={{ animation: 'auraSpin 1s linear infinite' }} />}
              Test connection
            </button>
          </div>
          {providerSaveStatus && (
            <span style={{ fontSize: 12, fontWeight: 500, color: providerSaveStatus.ok ? 'var(--ok)' : 'var(--danger)' }}>
              {providerSaveStatus.text}
            </span>
          )}
        </div>

        {/* Local Ollama Runtime Status & Model Manager */}
        <div className="divider" />
        <div className="row-between">
          <div className="row">
            <span style={{ fontWeight: 600, fontSize: 13 }}>Local Ollama Runtime</span>
            <span className={ollamaStatus?.connected ? 'badge badge-control' : 'badge badge-muted'}>
              {ollamaStatus?.connected
                ? `Connected${ollamaStatus.version ? ` v${ollamaStatus.version}` : ''}${ollamaStatus.latencyMs != null ? ` · ${Math.round(ollamaStatus.latencyMs)} ms` : ''}`
                : 'Offline'}
            </span>
          </div>
          <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => loadOllama()}>
            <RefreshCw size={12} /> Refresh
          </button>
        </div>
        {ollamaStatus && !ollamaStatus.connected && ollamaStatus.binaryAvailable === false && (
          <div className="muted" style={{ fontSize: 12, color: 'var(--warn)' }}>
            Ollama is not installed locally. Install it from https://ollama.com/download to run offline models (Built-in and Gemini keep working meanwhile).
          </div>
        )}

        {ollamaModels.length > 0 && (
          <div className="row" style={{ flexWrap: 'wrap' }}>
            {ollamaModels.map((m) => (
              <button
                key={m.name}
                className={form.model === m.name && form.provider === 'ollama' ? 'btn btn-primary' : 'btn'}
                style={{ padding: '4px 10px', fontSize: 12 }}
                onClick={() => {
                  setField('provider', 'ollama');
                  setField('model', m.name);
                }}
              >
                {m.name}
              </button>
            ))}
          </div>
        )}

        <div className="row">
          <input
            className="input"
            value={pullModelName}
            onChange={(e) => setPullModelName(e.target.value)}
            placeholder="Model to pull (e.g. qwen2.5:7b, llama3.2:3b)"
          />
          <button className="btn btn-primary" disabled={isPulling || !pullModelName.trim()} onClick={handlePullModel}>
            {isPulling ? 'Pulling…' : 'Pull Model'}
          </button>
        </div>
        {pullStatus && <div className="muted">{pullStatus}</div>}
        <label className="row">
          <input type="checkbox" checked={Boolean(form.autoStartOllama)} onChange={(e) => setField('autoStartOllama', e.target.checked)} />
          <span>Auto-start local Ollama server (<code>ollama serve</code>) in desktop app</span>
        </label>
      </div>

      {/* PERSONALITY & VOICE PRESETS (Module C2 / C5) */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Personality & Voice Style</span>
          <div className="row">
            {['calm', 'jarvis', 'friendly'].map((p) => (
              <button key={p} className="btn" style={{ padding: '4px 10px', fontSize: 12, textTransform: 'capitalize' }} onClick={() => applyVoicePreset(p)}>
                {p === 'jarvis' ? 'JARVIS' : p}
              </button>
            ))}
          </div>
        </div>
        <div className="grid-3">
          {['warmth', 'formality', 'humour', 'energy', 'verbosity'].map((k) => (
            <label key={k} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <span className="muted" style={{ textTransform: 'capitalize' }}>{k} ({Number(traits[k] ?? 0.5).toFixed(2)})</span>
              <input
                type="range"
                min="0"
                max="1"
                step="0.05"
                value={traits[k] ?? 0.5}
                onChange={(e) => {
                  const next = { ...traits, [k]: Number(e.target.value) };
                  setTraits(next);
                  setField('personality', next);
                }}
              />
            </label>
          ))}
        </div>
        <div className="list-item muted">Preview: “{previewSentence}”</div>
      </div>

      {/* DESKTOP & PERMISSIONS (mirrors Onboarding summary) */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Desktop &amp; Permissions</span>
          {onRerunOnboarding && (
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={onRerunOnboarding}>
              Re-run onboarding
            </button>
          )}
        </div>
        <p className="muted" style={{ fontSize: 13 }}>
          AURA runs as a standard user (<code>asInvoker</code>) and does not elevate at launch. Windows prevents standard apps from controlling elevated windows (UIPI). Data, logs, and artifacts are stored in <code>{(typeof window !== 'undefined' && window.auraConfig?.dataDir) || 'backend/data'}</code>.
        </p>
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
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Max concurrent tasks ({form.maxConcurrentTasks ?? 3})</span>
            <input type="range" min="1" max="5" step="1" value={form.maxConcurrentTasks ?? 3} onChange={(e) => setField('maxConcurrentTasks', Number(e.target.value))} />
          </label>
        </div>
        <label className="row">
          <input
            type="checkbox"
            checked={Boolean(form.autonomyL4Unlocked)}
            onChange={(e) => {
              if (e.target.checked && !window.confirm('Unlock Level 4 autonomy? Commands remain restricted to AUTONOMOUS_COMMAND_ALLOWLIST.')) return;
              setField('autonomyL4Unlocked', e.target.checked);
            }}
          />
          <span>Unlock Level 4 task autonomy (explicit confirmation required)</span>
        </label>
        <label className="row">
          <input
            type="checkbox"
            checked={Boolean(form.skipAdminConfirmationsInElevated)}
            onChange={(e) => {
              if (
                e.target.checked &&
                !window.confirm(
                  'WARNING: Skipping ADMIN confirmations while AURA runs as administrator removes the last pre-step safety check and allows full system impact. Continue?'
                )
              ) {
                return;
              }
              setField('skipAdminConfirmationsInElevated', e.target.checked);
            }}
          />
          <span>Skip ADMIN confirmations when running elevated (not recommended)</span>
        </label>
        <div className="row" style={{ flexWrap: 'wrap', gap: 16 }}>
          <label className="row"><input type="checkbox" checked={Boolean(form.alwaysOnTop)} onChange={(e) => setField('alwaysOnTop', e.target.checked)} /><span>Always on top</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.clickThrough)} onChange={(e) => setField('clickThrough', e.target.checked)} /><span>Click-through mode</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.startWithWindows)} onChange={(e) => setField('startWithWindows', e.target.checked)} /><span>Start with Windows</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.proactiveNotifications)} onChange={(e) => setField('proactiveNotifications', e.target.checked)} /><span>Quiet proactive notices</span></label>
          <label className="row"><input type="checkbox" checked={Boolean(form.dailyDeviceScan)} onChange={(e) => setField('dailyDeviceScan', e.target.checked)} /><span>Daily read-only device scan</span></label>
        </div>
        <p className="muted">Shortcuts: <code>Ctrl+Shift+A</code> activate/listen · <code>Ctrl+Shift+H</code> hide/show · <code>Ctrl+Shift+X</code> Emergency STOP.</p>
      </div>

      {/* LOCAL OFFLINE ACCOUNT (v4.0) */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Local Account &amp; Offline Login</span>
          <span className={authEnabled ? 'badge badge-control' : 'badge badge-muted'}>
            {authEnabled ? `Enabled (${authUser?.username || 'signed in'})` : 'Not set up'}
          </span>
        </div>
        {!authEnabled ? (
          <div className="row-between">
            <span className="muted" style={{ fontSize: 12 }}>Protect AURA with a local PBKDF2-SHA256 login (optional, offline only).</span>
            {onSetupAuth && (
              <button className="btn" onClick={onSetupAuth}>Set up login</button>
            )}
          </div>
        ) : (
          <>
            <div className="grid-2">
              <input type="password" className="input" value={curPw} onChange={(e) => setCurPw(e.target.value)} placeholder="Current password" />
              <input type="password" className="input" value={newPw} onChange={(e) => setNewPw(e.target.value)} placeholder="New password (min 8 chars)" />
            </div>
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <button className="btn" disabled={!curPw || newPw.length < 8} onClick={handleChangePassword}>Change password</button>
              {onLogout && (
                <button className="btn btn-danger" onClick={onLogout}><LogOut size={13} /> Log out</button>
              )}
            </div>
            {pwMsg && <div className="muted" style={{ fontSize: 12 }}>{pwMsg}</div>}
          </>
        )}
      </div>
    </div>
  );
}
