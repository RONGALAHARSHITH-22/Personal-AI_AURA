import React, { useEffect, useState } from 'react';
import { Mic, MicOff, ArrowUp, Maximize2, EyeOff, Pause, Play, VolumeX, Square, MousePointerClick } from 'lucide-react';
import AuraCharacter from './AuraCharacter';

/**
 * Optional AURA 3.5 Floating Companion styled like an iPhone Message floating card.
 * Keeps Version 3.0 Workspace intact as the default mode.
 */
export default function AmbientCompanion({
  state = 'idle',
  emotionLabel = '',
  characterScale = 0.82,
  locale = 'en-IN',
  isListening = false,
  isPaused = false,
  isMuted = false,
  clickThrough = false,
  transcript = '',
  lastUserMsg = '',
  lastReply = '',
  proactiveCount = 0,
  onToggleMic,
  onPauseResume,
  onToggleMute,
  onToggleClickThrough,
  onStopAll,
  onOpenPanel,
  onHide,
  onQuickSend,
}) {
  const [now, setNow] = useState(() => new Date());
  const [text, setText] = useState('');

  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(t);
  }, []);

  const dateLocale = locale && locale !== 'auto' ? locale : undefined;
  const weekday = new Intl.DateTimeFormat(dateLocale, { weekday: 'short' }).format(now);
  const dateStr = new Intl.DateTimeFormat(dateLocale, { day: 'numeric', month: 'short' }).format(now);
  const timeStr = new Intl.DateTimeFormat(dateLocale, { hour: '2-digit', minute: '2-digit' }).format(now);

  const charSize = Math.round(52 * Math.max(0.7, Math.min(1.3, characterScale || 0.85)));
  const isBusy = state === 'executing' || state === 'thinking' || state === 'speaking';

  const handleSubmit = (e) => {
    e.preventDefault();
    if (!text.trim()) return;
    onQuickSend(text.trim());
    setText('');
  };

  return (
    <div className="imsg-float-root">
      {/* Header (draggable in Electron) */}
      <div className="imsg-header">
        <div className="imsg-header-left">
          <div className="imsg-avatar-wrap">
            <AuraCharacter state={state} emotionLabel={emotionLabel} size={charSize} onClick={onToggleMic} />
          </div>
          <div className="imsg-identity">
            <div className="imsg-name-row">
              <span className="imsg-name">Aura</span>
              <span className={`ambient-dot ${state}`} />
            </div>
            <div className="imsg-sub">
              {weekday}, {dateStr} · {timeStr}
            </div>
          </div>
        </div>

        <div className="imsg-header-actions">
          {proactiveCount > 0 && (
            <button className="amb-btn" onClick={() => onOpenPanel('device')} title={`${proactiveCount} notice(s)`}>
              •{proactiveCount}
            </button>
          )}
          <button
            className="amb-btn"
            onClick={onToggleClickThrough}
            title={clickThrough ? 'Disable click-through' : 'Enable click-through'}
          >
            <MousePointerClick size={13} opacity={clickThrough ? 1 : 0.6} />
          </button>
          <button
            className="amb-btn"
            onClick={() => onOpenPanel('home')}
            title="Switch back to Version 3.0 Workspace"
          >
            <Maximize2 size={13} />
          </button>
          <button
            className="amb-btn"
            onClick={onHide}
            title="Hide companion (Ctrl+Shift+H)"
          >
            <EyeOff size={13} />
          </button>
        </div>
      </div>

      {/* Compact iPhone-style message stream */}
      <div className="imsg-stream">
        {!lastUserMsg && !lastReply && !transcript && (
          <div className="imsg-bubble incoming">
            Hi! Tap the mic or message me anytime.
          </div>
        )}

        {lastUserMsg && (
          <div className="imsg-bubble outgoing">
            {lastUserMsg}
          </div>
        )}

        {transcript && (
          <div className="imsg-bubble outgoing draft">
            {transcript}…
          </div>
        )}

        {lastReply && (
          <div className="imsg-bubble incoming">
            {lastReply}
          </div>
        )}

        {(state === 'thinking' || state === 'executing') && (
          <div className="imsg-typing">
            <span />
            <span />
            <span />
          </div>
        )}
      </div>

      {/* Subtle voice status bar */}
      <div className="imsg-quick-row">
        <button className="imsg-chip" onClick={onPauseResume} title={isPaused ? 'Resume listening' : 'Pause listening'}>
          {isPaused ? <Play size={10} /> : <Pause size={10} />}
          <span>{isPaused ? 'Resume' : 'Pause'}</span>
        </button>
        <button className={`imsg-chip ${isMuted ? 'on' : ''}`} onClick={onToggleMute} title={isMuted ? 'Unmute mic' : 'Mute mic'}>
          <VolumeX size={10} />
          <span>{isMuted ? 'Muted' : 'Mute'}</span>
        </button>
        {isBusy && (
          <button className="imsg-chip stop" onClick={onStopAll} title="Emergency STOP (Ctrl+Shift+X)">
            <Square size={9} />
            <span>Stop</span>
          </button>
        )}
      </div>

      {/* iPhone Message-style pill input */}
      <form className="imsg-composer" onSubmit={handleSubmit}>
        <button
          type="button"
          className={`imsg-circle-btn ${isListening ? 'listening' : ''}`}
          onClick={onToggleMic}
          title={isListening ? 'Stop listening' : 'Start speaking'}
          aria-label={isListening ? 'Stop listening' : 'Start speaking'}
        >
          {isListening ? <Mic size={14} /> : <MicOff size={14} />}
        </button>

        <input
          className="imsg-input"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Message Aura"
        />

        <button
          type="submit"
          className="imsg-circle-btn send"
          disabled={!text.trim()}
          title="Send message"
          aria-label="Send message"
        >
          <ArrowUp size={14} strokeWidth={2.5} />
        </button>
      </form>
    </div>
  );
}
