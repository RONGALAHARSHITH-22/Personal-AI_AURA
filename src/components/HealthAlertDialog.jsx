import React, { useState } from 'react';
import { ShieldAlert, ChevronDown, ChevronRight, Check, X } from 'lucide-react';
import { auraApi } from '../services/AuraApi';

const SEV_COLOR = {
  critical: 'badge badge-admin',
  high: 'badge badge-admin',
  medium: 'badge badge-warn',
  low: 'badge badge-muted',
};

export default function HealthAlertDialog({ findings = [], onClose, onResolved }) {
  const [expandedId, setExpandedId] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState('');
  const [handledIds, setHandledIds] = useState(() => new Set());

  const active = findings.filter((f) => !f.dismissed && !handledIds.has(f.id));
  if (active.length === 0) return null;

  const markHandled = (id) => {
    setHandledIds((prev) => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
  };

  const handleFix = async (finding) => {
    const recipeId = finding.proposed_action?.recipe_id;
    if (!recipeId || busyId) return;
    setBusyId(finding.id);
    setError('');
    try {
      await auraApi.deviceFindingFix(finding.id, recipeId, true);
      markHandled(finding.id);
      onResolved?.();
    } catch (err) {
      setError(err?.message || 'Fix failed.');
    } finally {
      setBusyId(null);
    }
  };

  const handleDismiss = async (finding) => {
    if (busyId) return;
    setBusyId(finding.id);
    setError('');
    try {
      await auraApi.deviceFindingDismiss(finding.id, 24, 'user_snoozed');
      markHandled(finding.id);
      onResolved?.();
    } catch (err) {
      setError(err?.message || 'Could not snooze finding.');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="modal-backdrop">
      <div className="modal-card" style={{ maxWidth: 560, maxHeight: '80vh', overflowY: 'auto' }}>
        <div className="row-between">
          <div className="row">
            <ShieldAlert size={18} color="var(--warn)" />
            <strong style={{ fontSize: 15 }}>Do you want AURA to deal with it?</strong>
          </div>
          <button className="btn btn-icon" onClick={onClose} title="Close">
            <X size={14} />
          </button>
        </div>

        <p className="muted" style={{ fontSize: 12, margin: 0 }}>
          {active.length} active finding(s) detected. Choose <strong>Yes</strong> to run the predefined safe recipe (ADMIN actions invoke UAC) or <strong>No</strong> to snooze for 24h.
        </p>

        {error && (
          <div className="muted" style={{ color: 'var(--danger)', fontSize: 12 }}>
            {error}
          </div>
        )}

        <div className="table-list">
          {active.map((f) => {
            const isOpen = expandedId === f.id;
            const act = f.proposed_action || {};
            return (
              <div key={f.id} className="list-item" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
                <div className="row-between">
                  <button
                    type="button"
                    onClick={() => setExpandedId(isOpen ? null : f.id)}
                    style={{ background: 'none', border: 'none', display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', color: 'inherit', fontWeight: 500, textAlign: 'left' }}
                  >
                    {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    <span>{f.title}</span>
                  </button>
                  <div className="row">
                    <span className={SEV_COLOR[f.severity] || 'badge badge-muted'}>{f.severity}</span>
                    {act.requires_admin && <span className="badge badge-admin">ADMIN</span>}
                  </div>
                </div>

                {isOpen && (
                  <div style={{ paddingLeft: 20, fontSize: 12, display: 'flex', flexDirection: 'column', gap: 4 }}>
                    <div>{f.details}</div>
                    {f.evidence && <code className="muted" style={{ wordBreak: 'break-all' }}>{f.evidence}</code>}
                    {!act.auto_fixable && (
                      <div style={{ color: 'var(--warn)' }}>
                        Manual action required — AURA will only open the relevant Windows tool or guide you.
                      </div>
                    )}
                  </div>
                )}

                <div className="row" style={{ justifyContent: 'flex-end', gap: 6 }}>
                  <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} disabled={busyId === f.id} onClick={() => handleDismiss(f)}>
                    No (Snooze 24h)
                  </button>
                  {act.recipe_id && (
                    <button className="btn btn-primary" style={{ padding: '4px 10px', fontSize: 12 }} disabled={busyId === f.id} onClick={() => handleFix(f)}>
                      <Check size={12} /> Yes — {act.label}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
