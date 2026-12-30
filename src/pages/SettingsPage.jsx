import React, { useEffect, useState } from 'react';
import { Save, Volume2, Sun, Moon } from 'lucide-react';
import { speechService } from '../services/SpeechService';

export default function SettingsPage({ settings, apiKey, onSave }) {
  const [form, setForm] = useState(settings);
  const [localApiKey, setLocalApiKey] = useState(apiKey || '');
  const [voices, setVoices] = useState([]);
  const [savedNotice, setSavedNotice] = useState('');

  useEffect(() => {
    setForm(settings);
  }, [settings]);

  useEffect(() => {
    setVoices(speechService.getVoices());
  }, []);

  const setField = (k, v) => setForm((prev) => ({ ...prev, [k]: v }));

  const handleSave = async () => {
    await onSave(form, localApiKey);
    setSavedNotice('Settings saved.');
    setTimeout(() => setSavedNotice(''), 2000);
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Settings</h2>
          <p className="muted">Configure appearance, voice behavior, wake word, and AI provider fallback.</p>
        </div>
        <button className="btn btn-primary" onClick={handleSave}>
          <Save size={14} /> Save changes
        </button>
      </div>

      {savedNotice && <div className="card" style={{ padding: '10px 14px', borderColor: 'var(--ok)' }}>{savedNotice}</div>}

      {/* Appearance */}
      <div className="card">
        <div className="card-title">Appearance</div>
        <div className="row">
          <button
            className={form.theme === 'dark' ? 'btn btn-primary' : 'btn'}
            onClick={() => setField('theme', 'dark')}
          >
            <Moon size={14} /> Dark
          </button>
          <button
            className={form.theme === 'light' ? 'btn btn-primary' : 'btn'}
            onClick={() => setField('theme', 'light')}
          >
            <Sun size={14} /> Light
          </button>
        </div>
      </div>

      {/* Voice */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Voice & conversation</span>
          <button
            className="btn"
            style={{ padding: '4px 10px', fontSize: 12 }}
            onClick={() => {
              speechService.applyConfig(form);
              speechService.speak("I'm doing great! What can I help you with today?");
            }}
          >
            <Volume2 size={13} /> Test voice
          </button>
        </div>

        <div className="grid-2">
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Voice</span>
            <select className="select" value={form.voiceName || ''} onChange={(e) => setField('voiceName', e.target.value)}>
              <option value="">Auto (best English voice)</option>
              {voices.map((v) => (
                <option key={v.name} value={v.name}>
                  {v.name} ({v.lang})
                </option>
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

        <div className="row" style={{ flexWrap: 'wrap', gap: 16, marginTop: 4 }}>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={Boolean(form.voiceEnabled)} onChange={(e) => setField('voiceEnabled', e.target.checked)} />
            <span>Speak responses aloud</span>
          </label>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={Boolean(form.continuousConversation)} onChange={(e) => setField('continuousConversation', e.target.checked)} />
            <span>Continuous conversation mode</span>
          </label>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={Boolean(form.wakeWordEnabled)} onChange={(e) => setField('wakeWordEnabled', e.target.checked)} />
            <span>Optional wake word (“Hey Aura”)</span>
          </label>
        </div>
        <p className="muted">Wake-word listening only runs while the microphone is active and never transmits audio silently in the background.</p>
      </div>

      {/* AI Provider & Fallback */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>AI Brain & Provider Fallback</div>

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
            <input className="input" value={form.model || ''} onChange={(e) => setField('model', e.target.value)} placeholder="e.g. gemini-2.0-flash, gpt-4o-mini, llama3" />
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
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">API key (stored only in your local browser storage, never logged or returned by the backend)</span>
            <input type="password" className="input" value={localApiKey} onChange={(e) => setLocalApiKey(e.target.value)} placeholder="Enter provider API key…" />
          </label>
        )}
      </div>
    </div>
  );
}
