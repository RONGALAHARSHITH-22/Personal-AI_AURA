import React from 'react';

const EMOTION_TO_STATE = {
  neutral: 'idle',
  calm: 'idle',
  happy: 'success',
  excited: 'success',
  curious: 'thinking',
  focused: 'executing',
  concerned: 'error',
  apologetic: 'waiting',
};

/**
 * Lightweight 2D monochrome animated character representing AURA's state.
 * States: idle | listening | thinking | speaking | executing | waiting | error | success
 */
export default function AuraCharacter({ state = 'idle', emotionLabel = '', size = 112, onClick }) {
  const raw = (state || 'idle').toLowerCase();
  const s = raw === 'idle' && emotionLabel && EMOTION_TO_STATE[emotionLabel] ? EMOTION_TO_STATE[emotionLabel] : raw;
  const softened = emotionLabel === 'concerned' || emotionLabel === 'apologetic';

  return (
    <button
      onClick={onClick}
      className={`aura-char-btn aura-state-${s}`}
      style={{ width: size, height: size, opacity: softened ? 0.85 : 1 }}
      title={`Aura — ${s.toUpperCase()}${emotionLabel ? ` (${emotionLabel})` : ''} (click to talk / stop speaking)`}
      aria-label={`Aura status ${s}`}
    >
      <svg
        viewBox="0 0 120 120"
        width={size}
        height={size}
        className="aura-char-svg"
        role="img"
        aria-hidden="true"
      >
        {/* Outer minimalist orbit ring (visible mainly in listening/thinking/executing) */}
        <circle
          cx="60"
          cy="60"
          r="50"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.2"
          strokeDasharray={s === 'executing' ? '10 8' : s === 'thinking' ? '4 8' : '0'}
          className="aura-char-ring"
        />

        {/* Minimal monochrome hooded silhouette / head */}
        <g className="aura-char-body">
          {/* Subtle ears / antennas */}
          <path d="M35 34 L41 20 L48 31" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M85 34 L79 20 L72 31" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />

          {/* Clean rounded head contour */}
          <rect
            x="28"
            y="30"
            width="64"
            height="58"
            rx="28"
            fill="#0a0a0a"
            stroke="currentColor"
            strokeWidth="2"
          />

          {/* Eyes */}
          <g className="aura-char-eyes">
            {s === 'error' ? (
              <>
                <path d="M43 54 L51 62 M51 54 L43 62" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
                <path d="M69 54 L77 62 M77 54 L69 62" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
              </>
            ) : s === 'success' ? (
              <>
                <path d="M41 59 Q47 52 53 59" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
                <path d="M67 59 Q73 52 79 59" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
              </>
            ) : s === 'waiting' ? (
              <>
                <line x1="42" y1="58" x2="52" y2="58" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
                <circle cx="73" cy="58" r="3.6" fill="currentColor" />
              </>
            ) : (
              <>
                <ellipse cx="47" cy="58" rx="3.4" ry={s === 'listening' ? '5.2' : '4'} fill="currentColor" className="aura-eye" />
                <ellipse cx="73" cy="58" rx="3.4" ry={s === 'listening' ? '5.2' : '4'} fill="currentColor" className="aura-eye" />
              </>
            )}
          </g>

          {/* Mouth / Speech indicator */}
          <g className="aura-char-mouth">
            {s === 'speaking' ? (
              <>
                <line x1="50" y1="73" x2="50" y2="73" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" className="aura-wave w1" />
                <line x1="56" y1="73" x2="56" y2="73" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" className="aura-wave w2" />
                <line x1="62" y1="73" x2="62" y2="73" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" className="aura-wave w3" />
                <line x1="68" y1="73" x2="68" y2="73" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" className="aura-wave w4" />
              </>
            ) : s === 'thinking' ? (
              <>
                <circle cx="53" cy="73" r="1.6" fill="currentColor" className="aura-dot d1" />
                <circle cx="60" cy="73" r="1.6" fill="currentColor" className="aura-dot d2" />
                <circle cx="67" cy="73" r="1.6" fill="currentColor" className="aura-dot d3" />
              </>
            ) : s === 'error' ? (
              <path d="M52 75 Q60 69 68 75" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
            ) : s === 'success' ? (
              <path d="M52 71 Q60 78 68 71" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
            ) : s === 'listening' ? (
              <circle cx="60" cy="73" r="2.8" fill="none" stroke="currentColor" strokeWidth="1.8" />
            ) : (
              <line x1="54" y1="73" x2="66" y2="73" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
            )}
          </g>
        </g>
      </svg>
    </button>
  );
}
