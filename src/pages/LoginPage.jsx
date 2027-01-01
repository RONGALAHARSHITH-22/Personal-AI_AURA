import React, { useState } from 'react';
import { Lock, UserPlus, LogIn } from 'lucide-react';
import { auraApi, setUserAuthToken } from '../services/AuraApi';

export default function LoginPage({ setupRequired = false, onAuthenticated, onCancel }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (busy) return;
    setError('');
    if (username.trim().length < 3) {
      setError('Username must be at least 3 characters.');
      return;
    }
    if (password.length < 8) {
      setError('Password must be at least 8 characters.');
      return;
    }
    if (setupRequired && password !== confirm) {
      setError('Passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      const res = setupRequired
        ? await auraApi.authSetup(username.trim(), password)
        : await auraApi.authLogin(username.trim(), password);
      if (res.token) setUserAuthToken(res.token);
      onAuthenticated?.(res.user);
    } catch (err) {
      setError(err?.message || 'Authentication failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, background: 'var(--bg)' }}>
      <form className="card" onSubmit={handleSubmit} style={{ width: '100%', maxWidth: 380, display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div className="row" style={{ gap: 10 }}>
          <Lock size={20} color="var(--accent)" />
          <div>
            <h2 style={{ fontSize: 18, fontWeight: 600, margin: 0 }}>
              {setupRequired ? 'Create Local AURA Account' : 'Sign in to AURA'}
            </h2>
            <div className="muted" style={{ fontSize: 12 }}>
              Offline credentials stored locally with PBKDF2-SHA256.
            </div>
          </div>
        </div>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="muted">Username</span>
          <input className="input" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="Enter username" />
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="muted">Password</span>
          <input type="password" className="input" autoComplete={setupRequired ? 'new-password' : 'current-password'} value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Min 8 characters" />
        </label>

        {setupRequired && (
          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="muted">Confirm password</span>
            <input type="password" className="input" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} placeholder="Repeat password" />
          </label>
        )}

        {error && (
          <div className="muted" style={{ color: 'var(--danger)', fontSize: 12 }}>
            {error}
          </div>
        )}

        <div className="row" style={{ justifyContent: onCancel ? 'space-between' : 'flex-end' }}>
          {onCancel && (
            <button type="button" className="btn" onClick={onCancel}>
              Cancel
            </button>
          )}
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {setupRequired ? <UserPlus size={14} /> : <LogIn size={14} />}
            {busy ? 'Please wait…' : setupRequired ? 'Create Account' : 'Sign In'}
          </button>
        </div>
      </form>
    </div>
  );
}
