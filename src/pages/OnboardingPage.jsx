import React, { useEffect, useState } from 'react';
import { Shield, CheckCircle } from 'lucide-react';
import { auraApi } from '../services/AuraApi';

export default function OnboardingPage({ onComplete }) {
  const [capabilities, setCapabilities] = useState([]);
  const [startWithWindows, setStartWithWindows] = useState(false);
  const [allowNotifications, setAllowNotifications] = useState(true);
  const [acknowledged, setAcknowledged] = useState(false);

  useEffect(() => {
    auraApi
      .deviceCapabilities()
      .then((d) => setCapabilities(d.capabilities || []))
      .catch(() => {});
  }, []);

  const examplesFor = (lvl) =>
    capabilities
      .filter((c) => c.level === lvl)
      .slice(0, 4)
      .map((c) => c.name)
      .join(', ') || '—';

  const handleContinue = async () => {
    if (!acknowledged) return;
    if (typeof window !== 'undefined' && window.auraDesktop?.setSystemOption) {
      window.auraDesktop.setSystemOption('startWithWindows', startWithWindows);
    }
    if (allowNotifications && typeof Notification !== 'undefined' && Notification.permission === 'default') {
      try {
        await Notification.requestPermission();
      } catch (_e) {}
    }
    await auraApi.updateSettings({ startWithWindows, proactiveNotifications: allowNotifications }).catch(() => {});
    if (typeof window !== 'undefined' && window.auraDesktop?.markFirstRunComplete) {
      await window.auraDesktop.markFirstRunComplete();
    } else {
      try {
        localStorage.setItem('aura_first_run_complete', '1');
      } catch (_e) {}
    }
    onComplete({ startWithWindows, proactiveNotifications: allowNotifications });
  };

  return (
    <div style={{ minHeight: '100vh', width: '100%', background: 'var(--bg)', color: 'var(--text)', padding: '32px 20px', overflowY: 'auto' }}>
      <div className="page-container" style={{ maxWidth: 720 }}>
        <div className="row">
          <Shield size={24} color="var(--accent)" />
          <div>
            <h1 style={{ fontSize: 22, fontWeight: 700 }}>Welcome to AURA</h1>
            <p className="muted">Review what AURA can access on your Windows desktop before getting started.</p>
          </div>
        </div>

        <div className="card">
          <div className="card-title">What AURA can access</div>
          <p className="muted" style={{ fontSize: 13, color: 'var(--text)' }}>
            AURA can read and operate approved local files, processes, desktop windows, clipboard text, screenshots, and network diagnostics through its local Python backend. Data, logs, and artifacts are stored in your user profile folder (<code>%APPDATA%\AURA\</code> in packaged builds).
          </p>
        </div>

        <div className="card">
          <div className="card-title">Capability Levels</div>
          <div className="table-list">
            {[
              { lvl: 'READ', cls: 'badge badge-read', desc: 'Read-only inspection (battery, files, windows, diagnostics).' },
              { lvl: 'CONTROL', cls: 'badge badge-control', desc: 'Reversible desktop actions (open apps, resize windows, screenshots).' },
              { lvl: 'SYSTEM', cls: 'badge badge-warn', desc: 'Bounded system monitoring such as short-lived path watchers.' },
              { lvl: 'ADMIN', cls: 'badge badge-admin', desc: 'Sensitive changes (kill process, services, mouse/keys, commands). Always asks confirmation.' },
            ].map((row) => (
              <div key={row.lvl} className="list-item" style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 4 }}>
                <div className="row">
                  <span className={row.cls}>{row.lvl}</span>
                  <span style={{ fontSize: 13 }}>{row.desc}</span>
                </div>
                <div className="muted">Examples: {examplesFor(row.lvl)}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="card" style={{ borderColor: 'var(--warn)' }}>
          <div className="card-title">Normal vs. Elevated Launch &amp; Windows UIPI</div>
          <p style={{ fontSize: 13, lineHeight: 1.5 }}>
            AURA installs two Start Menu shortcuts: <strong>AURA</strong> (standard non-elevated user, default) and <strong>AURA (Administrator)</strong> (prompts Windows UAC). Elevated mode is needed only to control elevated windows due to Windows UIPI (User Interface Privilege Isolation). Start-with-Windows autostart is always non-elevated (<code>HKCU\...\Run</code>) — to run elevated, close AURA and reopen it from <strong>AURA (Administrator)</strong>. ADMIN tool confirmations stay ON even in elevated mode unless you explicitly change that in Settings.
          </p>
        </div>

        <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={startWithWindows} onChange={(e) => setStartWithWindows(e.target.checked)} />
            <span>Start AURA with Windows (HKCU Run key — no administrator required)</span>
          </label>
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={allowNotifications} onChange={(e) => setAllowNotifications(e.target.checked)} />
            <span>Allow desktop notifications for completed or failed tasks</span>
          </label>
        </div>

        <div className="card row-between">
          <label className="row" style={{ cursor: 'pointer' }}>
            <input type="checkbox" checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)} />
            <span style={{ fontSize: 13 }}>I understand AURA’s permissions and how to stop automation (<code>Ctrl+Shift+X</code>).</span>
          </label>
          <button className="btn btn-primary" disabled={!acknowledged} onClick={handleContinue}>
            <CheckCircle size={15} /> Continue to AURA
          </button>
        </div>
      </div>
    </div>
  );
}
