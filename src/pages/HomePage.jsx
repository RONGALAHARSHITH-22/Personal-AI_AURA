import React, { useState, useRef, useEffect } from 'react';
import { Mic, MicOff, Send, Square, Volume2, Trash2 } from 'lucide-react';
import { speechService } from '../services/SpeechService';

const STATE_LABELS = {
  idle: 'Ready',
  listening: 'Listening…',
  thinking: 'Thinking…',
  speaking: 'Speaking…',
  executing: 'Running task…',
};

export default function HomePage({
  messages,
  assistantState,
  isListening,
  interimTranscript,
  onToggleMic,
  onSendMessage,
  onStopAll,
  onClearChat,
}) {
  const [input, setInput] = useState('');
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, assistantState]);

  const handleSubmit = (e) => {
    e.preventDefault();
    const text = input.trim();
    if (!text) return;
    setInput('');
    onSendMessage(text);
  };

  const isBusy = assistantState === 'thinking' || assistantState === 'executing';

  return (
    <div className="home-wrap">
      {/* Central Voice Interaction Area */}
      <div className="voice-center">
        <button
          className={`voice-ring ${assistantState !== 'idle' ? assistantState : ''}`}
          onClick={onToggleMic}
          title={isListening ? 'Stop listening' : 'Start speaking to Aura'}
          aria-label={isListening ? 'Stop listening' : 'Start speaking'}
        >
          {isListening ? (
            <Mic size={36} color="var(--accent)" />
          ) : (
            <MicOff size={32} color="var(--text-muted)" />
          )}
        </button>

        <div className="state-pill">
          <span className={`status-dot ${assistantState}`} />
          <span>{STATE_LABELS[assistantState] || 'Ready'}</span>
        </div>

        {interimTranscript ? (
          <div className="muted" style={{ maxWidth: 480, textAlign: 'center' }}>
            “{interimTranscript}”
          </div>
        ) : (
          <div className="muted" style={{ textAlign: 'center' }}>
            Tap the microphone to speak, or type a message below.
          </div>
        )}

        {(isBusy || assistantState === 'speaking') && (
          <button className="btn btn-danger" onClick={onStopAll}>
            <Square size={13} /> Stop
          </button>
        )}
      </div>

      {/* Clean Conversation Transcript */}
      <div className="card" style={{ flex: 1, minHeight: 200, display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Conversation</span>
          {messages.length > 0 && (
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={onClearChat}>
              <Trash2 size={13} /> Clear
            </button>
          )}
        </div>

        <div className="msg-list">
          {messages.length === 0 ? (
            <div className="muted" style={{ textAlign: 'center', marginTop: 28 }}>
              Try saying “Hey Aura, how are you?”, “Open Chrome”, or “Check my battery”.
            </div>
          ) : (
            messages.map((m, idx) => (
              <div key={m.id || idx} className={`msg ${m.role === 'user' ? 'user' : 'assistant'}`}>
                <div className="msg-meta">
                  <span>{m.role === 'user' ? 'You' : 'Aura'}</span>
                  {m.role !== 'user' && (
                    <button
                      onClick={() => speechService.speak(m.content)}
                      style={{ background: 'none', border: 'none', color: 'var(--text-muted)', cursor: 'pointer' }}
                      title="Read aloud"
                    >
                      <Volume2 size={13} />
                    </button>
                  )}
                </div>
                <div>{m.content}</div>
              </div>
            ))
          )}
          <div ref={endRef} />
        </div>
      </div>

      {/* Text Input Alternative */}
      <form onSubmit={handleSubmit} className="row">
        <input
          className="input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Message Aura or give a command…"
        />
        <button type="submit" className="btn btn-primary" disabled={!input.trim()}>
          <Send size={15} /> Send
        </button>
      </form>
    </div>
  );
}
