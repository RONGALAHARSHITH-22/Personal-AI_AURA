import React, { useEffect, useState } from 'react';
import { Play, Square, RefreshCw, CheckCircle, XCircle, Clock, Plus, Pause, Trash2, Shield } from 'lucide-react';
import { auraApi } from '../services/AuraApi';
import AssignedTasksPanel from '../components/AssignedTasksPanel';

export default function TasksPage({ activeTask, onRunGoal, onStopAll }) {
  const [goalInput, setGoalInput] = useState('');
  const [history, setHistory] = useState([]);
  const [queuedTasks, setQueuedTasks] = useState([]);
  const [orchStatus, setOrchStatus] = useState({ maxConcurrent: 3, activeTasks: [] });
  const [qTitle, setQTitle] = useState('');
  const [qInstruction, setQInstruction] = useState('');
  const [qSchedule, setQSchedule] = useState('');
  const [qLevel, setQLevel] = useState(1);
  const [qMaxSec, setQMaxSec] = useState(600);
  const [qArmed, setQArmed] = useState(false);
  const [qError, setQError] = useState('');

  const loadTasks = async () => {
    try {
      const [data, q, orch] = await Promise.all([auraApi.tasks(), auraApi.queueList(), auraApi.orchestratorStatus()]);
      setHistory(data.tasks || []);
      setQueuedTasks(q.tasks || []);
      setOrchStatus(orch);
    } catch (_e) {}
  };

  useEffect(() => {
    loadTasks();
    const timer = setInterval(loadTasks, 5000);
    return () => clearInterval(timer);
  }, [activeTask?.status]);

  const handleAssignQueued = async (e) => {
    e.preventDefault();
    if (!qTitle.trim() || !qInstruction.trim()) return;
    setQError('');
    try {
      await auraApi.queueCreate({
        title: qTitle.trim(),
        instruction: qInstruction.trim(),
        schedule: qSchedule.trim() || null,
        autonomy_level: Number(qLevel),
        budget: { max_seconds: Math.max(10, Number(qMaxSec) || 600), max_admin_calls: 0 },
        armed: Boolean(qArmed),
      });
      setQTitle('');
      setQInstruction('');
      setQSchedule('');
      setQArmed(false);
      loadTasks();
    } catch (err) {
      setQError(err.message);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    const g = goalInput.trim();
    if (!g) return;
    setGoalInput('');
    await onRunGoal(g);
    loadTasks();
  };

  const statusBadge = (status) => {
    if (status === 'completed') return 'badge badge-control';
    if (status === 'failed' || status === 'cancelled') return 'badge badge-admin';
    if (status === 'waiting_approval' || status === 'waiting_confirmation' || status === 'running') return 'badge badge-warn';
    return 'badge badge-muted';
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Tasks</h2>
          <p className="muted">Plan and run multi-step autonomous tasks with verification and cancellation.</p>
        </div>
        <button className="btn btn-danger" onClick={onStopAll}>
          <Square size={13} /> Emergency STOP
        </button>
      </div>

      {/* Active Tasks Strip + Expandable Queue Step Logs (Module D4 / B5) */}
      <AssignedTasksPanel orchestratorStatus={orchStatus} queuedTasks={queuedTasks} onRefresh={loadTasks} />

      {/* Launch a goal */}
      <form className="card row" onSubmit={handleSubmit}>
        <input
          className="input"
          value={goalInput}
          onChange={(e) => setGoalInput(e.target.value)}
          placeholder="Describe a task (e.g. “Prepare my development environment” or “Find report in Downloads”)"
        />
        <button type="submit" className="btn btn-primary" disabled={!goalInput.trim()}>
          <Play size={14} /> Run
        </button>
      </form>

      {/* Quick multi-step goals */}
      <div className="row" style={{ flexWrap: 'wrap' }}>
        {[
          'Prepare my development environment',
          'Check battery percentage',
          'Preview organizing my desktop',
          'Take a screenshot',
          'List open windows',
        ].map((g) => (
          <button key={g} className="btn" style={{ fontSize: 12 }} onClick={() => onRunGoal(g)}>
            {g}
          </button>
        ))}
      </div>

      {/* Active task */}
      {activeTask && (
        <div className="card">
          <div className="card-title">
            <span>Active: {activeTask.title}</span>
            <span className={statusBadge(activeTask.status)}>{activeTask.status.replace('_', ' ')}</span>
          </div>
          <div className="table-list">
            {(activeTask.steps || []).map((s, idx) => (
              <div key={s.id || idx} className="list-item">
                <div className="row">
                  {s.status === 'completed' ? (
                    <CheckCircle size={15} color="var(--ok)" />
                  ) : s.status === 'failed' || s.status === 'cancelled' ? (
                    <XCircle size={15} color="var(--danger)" />
                  ) : (
                    <Clock size={15} color="var(--text-muted)" />
                  )}
                  <div>
                    <div style={{ fontWeight: 500 }}>{s.description}</div>
                    <div className="muted">
                      {s.tool} • {s.permission}
                      {s.error ? ` • ${s.error}` : ''}
                    </div>
                  </div>
                </div>
                <span className={statusBadge(s.status)}>{s.status}</span>
              </div>
            ))}
          </div>
          {activeTask.result_summary && (
            <p className="muted" style={{ marginTop: 10 }}>
              Summary: {activeTask.result_summary}
            </p>
          )}
        </div>
      )}

      {/* Persistent Task Assignment Queue (v3.8) */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span className="row"><Shield size={15} /> Persistent Task Assignment Queue</span>
          <span className="badge badge-read">Survives Restart</span>
        </div>

        <form onSubmit={handleAssignQueued} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div className="grid-2">
            <input className="input" value={qTitle} onChange={(e) => setQTitle(e.target.value)} placeholder="Task title (e.g. Morning System Check)" />
            <input className="input" value={qSchedule} onChange={(e) => setQSchedule(e.target.value)} placeholder="Schedule: 5-field cron (e.g. 0 9 * * *)" />
          </div>
          <input className="input" value={qInstruction} onChange={(e) => setQInstruction(e.target.value)} placeholder="Instruction (e.g. Check battery percentage, or list open windows)" />
          <div className="row" style={{ flexWrap: 'wrap', gap: 10 }}>
            <select className="select" style={{ width: 'auto' }} value={qLevel} onChange={(e) => setQLevel(Number(e.target.value))}>
              <option value={1}>Level 1 — READ only</option>
              <option value={2}>Level 2 — Auto READ + CONTROL</option>
              <option value={3}>Level 3 — Scoped Grants</option>
              <option value={4}>Level 4 — Budgeted (ADMIN still paused)</option>
            </select>
            <input className="input" style={{ width: 140 }} type="number" min="10" max="86400" value={qMaxSec} onChange={(e) => setQMaxSec(Number(e.target.value))} title="Max seconds budget" />
            <label className="row" style={{ cursor: 'pointer' }}>
              <input type="checkbox" checked={qArmed} onChange={(e) => setQArmed(e.target.checked)} />
              <span className="muted">Arm schedule</span>
            </label>
            <button type="submit" className="btn btn-primary" disabled={!qTitle.trim() || !qInstruction.trim()}>
              <Plus size={14} /> Assign task
            </button>
          </div>
          {qError && <div className="muted" style={{ color: 'var(--danger)' }}>{qError}</div>}
        </form>

        <div className="table-list">
          {queuedTasks.length === 0 ? (
            <div className="muted">No persistent queued tasks assigned yet.</div>
          ) : (
            queuedTasks.map((qt) => (
              <div key={qt.id} className="list-item" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 6 }}>
                <div className="row-between">
                  <div>
                    <strong>{qt.title}</strong>
                    <span className="muted"> · L{qt.autonomy_level}{qt.schedule ? ` · ${qt.schedule}` : ''}{qt.next_fire_at ? ` · next: ${qt.next_fire_at}` : ''}</span>
                  </div>
                  <div className="row">
                    <span className={statusBadge(qt.state)}>{qt.state}</span>
                    {qt.schedule && (
                      <button
                        className={qt.armed ? 'btn btn-primary' : 'btn'}
                        style={{ padding: '3px 8px', fontSize: 11 }}
                        onClick={() => auraApi.queueArm(qt.id, !qt.armed).then(loadTasks)}
                      >
                        {qt.armed ? 'Armed' : 'Arm'}
                      </button>
                    )}
                    <button className="btn btn-icon" onClick={() => auraApi.queueRun(qt.id).then(loadTasks)} title="Run now">
                      <Play size={12} />
                    </button>
                    <button className="btn btn-icon" onClick={() => auraApi.queuePause(qt.id).then(loadTasks)} title="Pause">
                      <Pause size={12} />
                    </button>
                    <button className="btn btn-icon" onClick={() => auraApi.queueAbort(qt.id).then(loadTasks)} title="Abort">
                      <Square size={11} />
                    </button>
                    <button className="btn btn-icon btn-danger" onClick={() => auraApi.queueDelete(qt.id).then(loadTasks)} title="Delete">
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
                <div className="muted">{qt.instruction}</div>
                {qt.report?.reason && <div className="muted">Report: {qt.report.status} — {qt.report.reason} ({qt.report.completedSteps} ok, {qt.report.failedSteps} err)</div>}
              </div>
            ))
          )}
        </div>
      </div>

      {/* Task history */}
      <div className="card">
        <div className="card-title">
          <span>Execution history</span>
          <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={loadTasks}>
            <RefreshCw size={12} /> Refresh
          </button>
        </div>
        <div className="table-list">
          {history.length === 0 ? (
            <div className="muted">No tasks executed yet.</div>
          ) : (
            history.map((t) => (
              <div key={t.id} className="list-item">
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 500 }}>{t.title}</div>
                  <div className="muted">
                    {t.result_summary || t.error || `${(t.steps || []).length} step(s)`} • {t.planner}
                  </div>
                </div>
                <div className="row">
                  <span className={statusBadge(t.status)}>{t.status}</span>
                  <button
                    className="btn"
                    style={{ padding: '4px 8px', fontSize: 12 }}
                    onClick={() => onRunGoal(t.title)}
                    title="Run again"
                  >
                    <RefreshCw size={12} />
                  </button>
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
