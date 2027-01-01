import React, { useState, useRef, useEffect } from 'react';
import { Mic, MicOff, Send, Square, Volume2, Trash2 } from 'lucide-react';
import { speechService } from '../services/SpeechService';

const STATE_LABELS = {
  idle: 'Ready',
  listening: 'Listening…',
  thinking: 'Thinking…',
  speaking: 'Speaking…',
  executing: 'Running task…',
  setup_required: 'Voice setup required (Local STT engine/model missing)',
};

// Lightweight XSS-safe formatter for inline **bold** and `code` tokens in chat bubbles (no extra deps)
function renderFormattedText(text) {
  const lines = String(text || '').split('\n');
  return lines.map((line, li) => {
    const clean = line.replace(/^#{1,3}\s+/, '');
    const tokens = clean.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
    return (
      <React.Fragment key={li}>
        {tokens.map((tok, ti) => {
          if (tok.startsWith('**') && tok.endsWith('**') && tok.length > 4) {
            return <strong key={ti}>{tok.slice(2, -2)}</strong>;
          }
          if (tok.startsWith('`') && tok.endsWith('`') && tok.length > 2) {
            return <code key={ti}>{tok.slice(1, -1)}</code>;
          }
          return tok;
        })}
        {li < lines.length - 1 && <br />}
      </React.Fragment>
    );
  });
}

export default function HomePage({
  messages,
  assistantState,
  isListening,
  isMuted = false,
  wakeWordEnabled = false,
  speechError = '',
  isDesktop = false,
  sttSupported = true,
  voiceSetupRequired = false,
  localSttStatus = null,
  interimTranscript,
  onToggleMic,
  onOpenVoiceSetup,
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
  const showSetupRequired = Boolean(voiceSetupRequired && !isBusy && assistantState !== 'speaking');
  const displayState = showSetupRequired ? 'setup_required' : assistantState;
  const effectiveListening = Boolean(isListening && !showSetupRequired);
  const setupDetail = localSttStatus && !localSttStatus.engineInstalled
    ? 'Local STT engine missing'
    : localSttStatus && !localSttStatus.modelReady
    ? `Local STT model '${localSttStatus.size || 'base'}' missing`
    : 'Local STT engine/model missing';

  return (
    <div className="home-wrap">
      {/* Central Voice Interaction Area */}
      <div className="voice-center">
        <button
          className={`voice-ring ${displayState !== 'idle' && displayState !== 'setup_required' ? displayState : ''}`}
          onClick={showSetupRequired && onOpenVoiceSetup ? onOpenVoiceSetup : onToggleMic}
          title={
            showSetupRequired
              ? 'Set up Local STT in Settings → Voice'
              : assistantState === 'speaking'
              ? 'Interrupt Aura and listen'
              : effectiveListening
              ? 'Stop listening'
              : 'Start speaking to Aura'
          }
          aria-label={
            showSetupRequired
              ? 'Set up Local STT'
              : assistantState === 'speaking'
              ? 'Interrupt and listen'
              : effectiveListening
              ? 'Stop listening'
              : 'Start speaking'
          }
        >
          {isMuted ? (
            <MicOff size={32} color="var(--danger)" />
          ) : showSetupRequired ? (
            <MicOff size={32} color="var(--warn)" />
          ) : effectiveListening ? (
            <Mic size={36} color="var(--accent)" />
          ) : (
            <Mic size={32} color="var(--text-muted)" />
          )}
        </button>

        <div className="state-pill">
          <span
            className={`status-dot ${showSetupRequired ? '' : displayState}`}
            style={showSetupRequired ? { background: 'var(--warn)' } : undefined}
          />
          <span>
            {isMuted
              ? 'Muted'
              : showSetupRequired
              ? `Voice setup required (${setupDetail})`
              : STATE_LABELS[displayState] || 'Ready'}
          </span>
        </div>

        {showSetupRequired && (
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
            <div className="muted" style={{ maxWidth: 520, textAlign: 'center', fontSize: 12 }}>
              Text chat and spoken TTS work normally. Set up Local STT for offline voice input inside Electron, or open <code>http://127.0.0.1:8000</code> in Chrome.
            </div>
            {onOpenVoiceSetup && (
              <button type="button" className="btn btn-primary" style={{ padding: '6px 14px', fontSize: 12 }} onClick={onOpenVoiceSetup}>
                Set up Local STT
              </button>
            )}
          </div>
        )}

        {!showSetupRequired && isDesktop && (!sttSupported || /network|service blocked/i.test(speechError)) && (
          <div className="muted" style={{ maxWidth: 520, textAlign: 'center', color: 'var(--warn)', fontSize: 12 }}>
            Electron Chromium lacks Google Web Speech keys. Text chat and spoken TTS work here. For voice input inside the desktop app, enable <strong>Local Offline STT</strong> in Settings → Voice, or open <code>http://127.0.0.1:8000</code> in Chrome.
          </div>
        )}
        {speechError && !showSetupRequired && (
          <div className="muted" style={{ maxWidth: 520, textAlign: 'center', color: 'var(--danger)' }}>
            {speechError}
          </div>
        )}

        {!showSetupRequired && (
          interimTranscript ? (
            <div className="muted" style={{ maxWidth: 480, textAlign: 'center' }}>
              “{interimTranscript}”
            </div>
          ) : (
            <div className="muted" style={{ textAlign: 'center' }}>
              {effectiveListening && wakeWordEnabled
                ? 'Wake word enabled — say “Hey Aura” followed by your command.'
                : effectiveListening
                ? 'Listening — speak a command like “what’s my battery” or “open calculator”.'
                : 'Tap the microphone to speak, or type a message below.'}
            </div>
          )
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
                <div>{m.role === 'user' ? m.content : renderFormattedText(m.content)}</div>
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
