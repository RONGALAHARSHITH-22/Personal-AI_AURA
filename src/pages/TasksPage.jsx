import React, { useEffect, useState } from 'react';
import { Play, Square, RefreshCw, CheckCircle, XCircle, Clock } from 'lucide-react';
import { auraApi } from '../services/AuraApi';

export default function TasksPage({ activeTask, onRunGoal, onStopAll }) {
  const [goalInput, setGoalInput] = useState('');
  const [history, setHistory] = useState([]);

  const loadTasks = async () => {
    try {
      const data = await auraApi.tasks();
      setHistory(data.tasks || []);
    } catch (_e) {}
  };

  useEffect(() => {
    loadTasks();
  }, [activeTask?.status]);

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
    if (status === 'waiting_approval' || status === 'running') return 'badge badge-warn';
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
