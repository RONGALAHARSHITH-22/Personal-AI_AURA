import React, { useEffect, useState } from 'react';
import { ShieldAlert, Check, X } from 'lucide-react';

export default function ApprovalDialog({ request }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    setBusy(false);
    setError('');
  }, [request?.step?.id, request]);

  useEffect(() => {
    if (!request) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') {
        request.onDeny?.();
        request.onClose?.();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [request]);

  if (!request || !request.step) return null;
  const { step, onApprove, onDeny, onClose } = request;
  const perm = (step.permission || 'ADMIN').toUpperCase();
  const badgeClass = perm === 'ADMIN' ? 'badge badge-admin' : perm === 'CONTROL' ? 'badge badge-control' : 'badge badge-read';

  const handleAction = async (fn) => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await fn?.();
    } catch (err) {
      setError(err?.message || 'Action failed.');
    } finally {
      setBusy(false);
      onClose?.();
    }
  };

  return (
    <div className="modal-backdrop">
      <div className="modal-card">
        <div className="row-between">
          <div className="row">
            <ShieldAlert size={18} color="var(--warn)" />
            <strong style={{ fontSize: 15 }}>Permission required</strong>
          </div>
          <span className={badgeClass}>{perm}</span>
        </div>

        <p style={{ fontSize: 13, color: 'var(--text-muted)' }}>
          Aura wants to perform the following action on your device. Review it before allowing.
        </p>

        <div className="list-item" style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 6 }}>
          <div style={{ fontWeight: 600 }}>{step.description}</div>
          <div className="muted" style={{ fontFamily: 'monospace', fontSize: 12, wordBreak: 'break-all' }}>
            Tool: {step.tool}
            {step.params && Object.keys(step.params).length > 0
              ? ` • ${JSON.stringify(step.params)}`
              : ''}
          </div>
        </div>

        {error && (
          <div className="muted" style={{ color: 'var(--danger)', fontSize: 12 }}>
            {error}
          </div>
        )}

        <div className="row" style={{ justifyContent: 'flex-end', marginTop: 4 }}>
          <button className="btn" disabled={busy} onClick={() => handleAction(onDeny)}>
            <X size={14} /> Deny
          </button>
          <button className="btn btn-primary" disabled={busy} onClick={() => handleAction(onApprove)}>
            <Check size={14} /> Allow
          </button>
        </div>
      </div>
    </div>
  );
}
