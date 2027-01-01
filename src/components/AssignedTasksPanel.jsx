import React, { useState } from 'react';
import { Lock, Play, Pause, Square, ChevronDown, ChevronRight, Eye, X } from 'lucide-react';
import { auraApi, deviceControlDisabled } from '../services/AuraApi';

export default function AssignedTasksPanel({ orchestratorStatus, queuedTasks, onRefresh }) {
  const [expandedId, setExpandedId] = useState(null);
  const [previewTask, setPreviewTask] = useState(null);
  const [confirmBusyId, setConfirmBusyId] = useState(null);
  const [confirmError, setConfirmError] = useState(null);

  const handleConfirm = async (taskId, approved) => {
    if (confirmBusyId === taskId) return;
    setConfirmBusyId(taskId);
    setConfirmError(null);
    try {
      await auraApi.tasksConfirm(taskId, approved);
    } catch (err) {
      setConfirmError({ taskId, message: err?.message || 'Could not submit confirmation.' });
    } finally {
      setConfirmBusyId(null);
      await onRefresh?.();
    }
  };

  const active = orchestratorStatus?.activeTasks || [];
  const maxConc = orchestratorStatus?.maxConcurrent || 3;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {deviceControlDisabled && (
        <div className="card" style={{ borderColor: 'var(--warn)', background: 'var(--warn-soft)' }}>
          <strong>Desktop build required for device control.</strong>
          <div className="muted" style={{ color: 'var(--text)', marginTop: 4 }}>
            Background task assignment executes local tools and is disabled in hosted web previews.
          </div>
        </div>
      )}
      {/* Active Tasks Strip (Module D4) */}
      <div className="card">
        <div className="card-title" style={{ marginBottom: 8 }}>
          <span>Active Tasks ({active.length}/{maxConc})</span>
          <span className="muted">Priority Orchestrator</span>
        </div>
        {active.length === 0 ? (
          <div className="muted">No tasks currently running.</div>
        ) : (
          <div className="table-list">
            {active.map((t) => {
              const pct = t.totalSteps > 0 ? Math.round((t.currentStep / t.totalSteps) * 100) : 0;
              return (
                <div key={t.taskId} className="list-item" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
                  <div className="row-between">
                    <div className="row">
                      <strong>{t.title || `Task #${t.taskId}`}</strong>
                      <span className="badge badge-muted">{t.priority}</span>
                      {t.lockedResource && (
                        <span className="badge badge-warn">
                          <Lock size={10} style={{ marginRight: 3 }} />
                          {t.lockedResource}
                        </span>
                      )}
                    </div>
                    <div className="row">
                      <button className="btn btn-icon" onClick={() => auraApi.tasksPause(t.taskId).then(onRefresh)} title="Pause between steps">
                        <Pause size={12} />
                      </button>
                      <button className="btn btn-icon btn-danger" onClick={() => auraApi.tasksAbort(t.taskId).then(onRefresh)} title="Abort">
                        <Square size={11} />
                      </button>
                    </div>
                  </div>
                  <div style={{ height: 5, borderRadius: 99, background: 'var(--bg-elevated)', overflow: 'hidden' }}>
                    <div style={{ width: `${pct}%`, height: '100%', background: 'var(--accent)', transition: 'width 0.2s ease' }} />
                  </div>
                  <div className="muted">Step {t.currentStep}/{t.totalSteps}</div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Expandable Step Logs + Plan Preview Trigger */}
      {queuedTasks.length > 0 && (
        <div className="card">
          <div className="card-title">Assigned Queue Step Logs</div>
          <div className="table-list">
            {queuedTasks.map((qt) => {
              const isOpen = expandedId === qt.id;
              const adminCount = (qt.steps || []).filter((s) => ['run_command', 'kill_process', 'send_keys', 'click_at', 'drag', 'lock_screen', 'organize_desktop', 'start_service', 'stop_service'].includes(s.tool)).length;
              return (
                <div key={qt.id} className="list-item" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
                  <div className="row-between">
                    <button
                      onClick={() => setExpandedId(isOpen ? null : qt.id)}
                      style={{ background: 'none', border: 'none', display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', color: 'inherit', fontWeight: 500 }}
                    >
                      {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      {qt.title}
                    </button>
                    <div className="row">
                      <button
                        className="btn"
                        style={{ padding: '3px 8px', fontSize: 11 }}
                        onClick={() => setPreviewTask({ ...qt, adminCount })}
                      >
                        <Eye size={11} /> Preview
                      </button>
                      <button className="btn btn-icon" disabled={deviceControlDisabled} onClick={() => auraApi.tasksRunNow(qt.id).then(onRefresh)} title="Run now">
                        <Play size={12} />
                      </button>
                    </div>
                  </div>
                  {isOpen && (
                    <div style={{ paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      {qt.next_fire_at && (
                        <div className="muted">Next scheduled run: {qt.next_fire_at}</div>
                      )}
                      {(qt.steps || []).map((s, idx) => (
                        <div key={s.id || idx} className="row-between muted">
                          <span>#{idx + 1} {s.tool}</span>
                          <span className="badge badge-muted">{s.state}</span>
                        </div>
                      ))}
                    </div>
                  )}
                  {qt.state === 'waiting_confirmation' && (
                    <div className="row-between" style={{ paddingLeft: 18, paddingTop: 4 }}>
                      <span className="muted" style={{ color: 'var(--warn)' }}>
                        Awaiting approval: {(qt.steps || []).find((s) => s.state === 'waiting_confirmation')?.tool || 'next step'}
                      </span>
                      <div className="row">
                        <button
                          className="btn btn-primary"
                          style={{ padding: '3px 8px', fontSize: 11 }}
                          disabled={deviceControlDisabled || confirmBusyId === qt.id}
                          onClick={() => handleConfirm(qt.id, true)}
                        >
                          Approve
                        </button>
                        <button
                          className="btn btn-danger"
                          style={{ padding: '3px 8px', fontSize: 11 }}
                          disabled={confirmBusyId === qt.id}
                          onClick={() => handleConfirm(qt.id, false)}
                        >
                          Deny
                        </button>
                      </div>
                    </div>
                  )}
                  {confirmError?.taskId === qt.id && (
                    <div className="muted" style={{ paddingLeft: 18, color: 'var(--danger)', fontSize: 12 }}>
                      {confirmError.message}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Plan Preview Modal */}
      {previewTask && (
        <div className="modal-backdrop">
          <div className="modal-card">
            <div className="row-between">
              <strong>Plan Preview: {previewTask.title}</strong>
              <button className="btn btn-icon" onClick={() => setPreviewTask(null)}><X size={14} /></button>
            </div>
            <div className="muted">
              Steps: {(previewTask.steps || []).length} · ADMIN steps: {previewTask.adminCount} · Est. duration: {Math.max(2, (previewTask.steps || []).length * 3)}s
            </div>
            <div className="table-list">
              {(previewTask.steps || []).map((s, i) => (
                <div key={i} className="list-item">
                  <span>#{i + 1} <strong>{s.tool}</strong></span>
                  <span className="muted">{JSON.stringify(s.args || {})}</span>
                </div>
              ))}
            </div>
            <div className="row" style={{ justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setPreviewTask(null)}>Close</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
