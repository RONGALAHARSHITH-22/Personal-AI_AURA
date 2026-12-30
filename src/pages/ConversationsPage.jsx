import React, { useEffect, useState } from 'react';
import { MessageSquare, Plus, Trash2, Volume2, Copy, Check } from 'lucide-react';
import { auraApi } from '../services/AuraApi';
import { speechService } from '../services/SpeechService';

export default function ConversationsPage({ activeConversationId, onOpenConversation, onNewConversation }) {
  const [conversations, setConversations] = useState([]);
  const [selectedId, setSelectedId] = useState(activeConversationId);
  const [messages, setMessages] = useState([]);
  const [copiedId, setCopiedId] = useState(null);

  const loadList = async () => {
    try {
      const data = await auraApi.listConversations();
      setConversations(data.conversations || []);
    } catch (_e) {}
  };

  useEffect(() => {
    loadList();
  }, []);

  useEffect(() => {
    if (!selectedId) {
      setMessages([]);
      return;
    }
    auraApi
      .getConversation(selectedId)
      .then((d) => setMessages(d.messages || []))
      .catch(() => setMessages([]));
  }, [selectedId]);

  const handleDelete = async (id) => {
    await auraApi.deleteConversation(id).catch(() => {});
    if (selectedId === id) {
      setSelectedId(null);
      setMessages([]);
    }
    loadList();
  };

  const handleClearAll = async () => {
    if (!window.confirm('Delete all saved conversations?')) return;
    await auraApi.clearConversations().catch(() => {});
    setConversations([]);
    setSelectedId(null);
    setMessages([]);
    onNewConversation();
  };

  const handleCopy = (id, text) => {
    navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Conversations</h2>
          <p className="muted">Browse, resume, or clear past chats saved in SQLite.</p>
        </div>
        <div className="row">
          <button className="btn" onClick={onNewConversation}>
            <Plus size={14} /> New chat
          </button>
          {conversations.length > 0 && (
            <button className="btn btn-danger" onClick={handleClearAll}>
              <Trash2 size={14} /> Clear all
            </button>
          )}
        </div>
      </div>

      <div className="grid-2" style={{ gridTemplateColumns: '280px 1fr' }}>
        <div className="card" style={{ maxHeight: '70vh', overflowY: 'auto' }}>
          <div className="table-list">
            {conversations.length === 0 ? (
              <div className="muted">No saved conversations yet.</div>
            ) : (
              conversations.map((c) => (
                <div
                  key={c.id}
                  className="list-item"
                  style={{
                    cursor: 'pointer',
                    borderColor: selectedId === c.id ? 'var(--accent)' : undefined,
                    background: selectedId === c.id ? 'var(--accent-soft)' : undefined,
                  }}
                  onClick={() => setSelectedId(c.id)}
                >
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {c.title}
                    </div>
                    <div className="muted">{c.message_count || 0} messages</div>
                  </div>
                  <button
                    className="btn btn-icon"
                    style={{ border: 'none', background: 'transparent' }}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleDelete(c.id);
                    }}
                    title="Delete conversation"
                  >
                    <Trash2 size={14} color="var(--text-muted)" />
                  </button>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12, minHeight: 360, maxHeight: '70vh' }}>
          <div className="card-title" style={{ marginBottom: 0 }}>
            <span className="row">
              <MessageSquare size={15} />
              Transcript
            </span>
            {selectedId && (
              <button className="btn btn-primary" style={{ padding: '5px 10px', fontSize: 12 }} onClick={() => onOpenConversation(selectedId, messages)}>
                Resume on Home
              </button>
            )}
          </div>
          <div className="msg-list">
            {messages.length === 0 ? (
              <div className="muted">Select a conversation on the left to view messages.</div>
            ) : (
              messages.map((m) => (
                <div key={m.id} className={`msg ${m.role === 'user' ? 'user' : 'assistant'}`}>
                  <div className="msg-meta">
                    <span>{m.role === 'user' ? 'You' : 'Aura'}</span>
                    <div className="row" style={{ gap: 6 }}>
                      {m.role !== 'user' && (
                        <button
                          onClick={() => speechService.speak(m.content)}
                          style={{ background: 'none', border: 'none', color: 'var(--text-muted)', cursor: 'pointer' }}
                        >
                          <Volume2 size={12} />
                        </button>
                      )}
                      <button
                        onClick={() => handleCopy(m.id, m.content)}
                        style={{ background: 'none', border: 'none', color: 'var(--text-muted)', cursor: 'pointer' }}
                      >
                        {copiedId === m.id ? <Check size={12} color="var(--ok)" /> : <Copy size={12} />}
                      </button>
                    </div>
                  </div>
                  <div>{m.content}</div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
