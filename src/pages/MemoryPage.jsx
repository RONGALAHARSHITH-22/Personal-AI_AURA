import React, { useEffect, useState } from 'react';
import { Plus, Trash2, Edit2, Check, X } from 'lucide-react';
import { auraApi } from '../services/AuraApi';

export default function MemoryPage({ memoryEnabled, onToggleMemory }) {
  const [memories, setMemories] = useState([]);
  const [query, setQuery] = useState('');
  const [keyInput, setKeyInput] = useState('');
  const [valInput, setValInput] = useState('');
  const [catInput, setCatInput] = useState('preference');
  const [editingId, setEditingId] = useState(null);
  const [editVal, setEditVal] = useState('');

  const loadMemories = async (q = query) => {
    try {
      const data = await auraApi.listMemories(q);
      setMemories(data.memories || []);
    } catch (_e) {}
  };

  useEffect(() => {
    loadMemories('');
  }, []);

  const handleAdd = async (e) => {
    e.preventDefault();
    if (!keyInput.trim() || !valInput.trim()) return;
    await auraApi.saveMemory({ key: keyInput, value: valInput, category: catInput }).catch(() => {});
    setKeyInput('');
    setValInput('');
    loadMemories();
  };

  const handleSaveEdit = async (id) => {
    await auraApi.updateMemory(id, { value: editVal }).catch(() => {});
    setEditingId(null);
    loadMemories();
  };

  const handleDelete = async (id) => {
    await auraApi.deleteMemory(id).catch(() => {});
    loadMemories();
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Memory</h2>
          <p className="muted">View, edit, or delete what Aura remembers across sessions.</p>
        </div>
        <button className={memoryEnabled ? 'btn btn-primary' : 'btn'} onClick={onToggleMemory}>
          Memory: {memoryEnabled ? 'On' : 'Off'}
        </button>
      </div>

      {/* Add Memory */}
      <form className="card" onSubmit={handleAdd} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="grid-3">
          <input className="input" placeholder="Label (e.g. Favorite editor)" value={keyInput} onChange={(e) => setKeyInput(e.target.value)} />
          <input className="input" placeholder="Value (e.g. Antigravity)" value={valInput} onChange={(e) => setValInput(e.target.value)} />
          <div className="row">
            <select className="select" value={catInput} onChange={(e) => setCatInput(e.target.value)}>
              <option value="preference">Preference</option>
              <option value="project">Project</option>
              <option value="app">App</option>
              <option value="instruction">Instruction</option>
              <option value="general">General</option>
            </select>
            <button type="submit" className="btn btn-primary" disabled={!memoryEnabled || !keyInput.trim() || !valInput.trim()}>
              <Plus size={14} /> Add
            </button>
          </div>
        </div>
      </form>

      {/* Search & List */}
      <div className="card">
        <div className="row" style={{ marginBottom: 12 }}>
          <input
            className="input"
            placeholder="Search saved memories…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              loadMemories(e.target.value);
            }}
          />
        </div>

        <div className="table-list">
          {memories.length === 0 ? (
            <div className="muted">No memories saved yet. Try saying “Remember my project is AURA”.</div>
          ) : (
            memories.map((m) => (
              <div key={m.id} className="list-item">
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="row" style={{ marginBottom: 4 }}>
                    <strong>{m.key}</strong>
                    <span className="badge badge-muted">{m.category}</span>
                    {m.task_id ? <span className="badge badge-read">Task #{m.task_id}</span> : null}
                  </div>
                  {editingId === m.id ? (
                    <input className="input" value={editVal} onChange={(e) => setEditVal(e.target.value)} />
                  ) : (
                    <div className="muted" style={{ fontSize: 13, color: 'var(--text)' }}>{m.value}</div>
                  )}
                </div>
                <div className="row">
                  {editingId === m.id ? (
                    <>
                      <button className="btn btn-icon btn-primary" onClick={() => handleSaveEdit(m.id)}>
                        <Check size={14} />
                      </button>
                      <button className="btn btn-icon" onClick={() => setEditingId(null)}>
                        <X size={14} />
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        className="btn btn-icon"
                        onClick={() => {
                          setEditingId(m.id);
                          setEditVal(m.value);
                        }}
                      >
                        <Edit2 size={14} />
                      </button>
                      <button className="btn btn-icon btn-danger" onClick={() => handleDelete(m.id)}>
                        <Trash2 size={14} />
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
