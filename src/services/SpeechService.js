// AURA 3.5 Always-Available Voice Engine
// Supports continuous listening, real-time barge-in, echo guard, pause/resume/mute,
// optional wake word ("Hey Aura"), and English / Indian English / Telugu speech locales.

const WAKE_RE = /^(?:hey\s+aura|hi\s+aura|ok\s+aura|okay\s+aura|aura|హే\s*ఆరా|ఆరా)[,\s:]*(.*)$/i;
const TELUGU_RE = /[\u0C00-\u0C7F]/;

class SpeechService {
  constructor() {
    this.synth = typeof window !== 'undefined' ? window.speechSynthesis : null;
    this.recognition = null;
    this.isSupported = false;
    this.isListening = false;
    this.isPaused = false;
    this.isMuted = false;
    this.isSpeaking = false;

    // Configurable settings
    this.voiceEnabled = true;
    this.wakeWordEnabled = false;
    this.continuousConversation = true;
    this.speechLocale = 'en-IN';
    this.voiceRate = 1.0;
    this.voiceVolume = 1.0;
    this.voicePitch = 1.0;
    this.selectedVoiceName = '';
    this.availableVoices = [];

    // Internal barge-in / echo suppression
    this._shouldKeepListening = false;
    this._awaitingCommandAfterWake = false;
    this._lastWakeAt = 0;
    this._lastSpokenText = '';
    this._lastSpokenEndedAt = 0;

    // Callbacks
    this.onFinalTranscript = null;
    this.onInterimTranscript = null;
    this.onWakeWord = null;
    this.onSpeakingChange = null;
    this.onListeningChange = null;
    this.onStateMeta = null;
    this.onError = null;
    this._voiceListeners = new Set();

    this._initRecognition();
    this._loadVoices();
  }

  applyConfig(cfg = {}) {
    if (typeof cfg.voiceEnabled === 'boolean') this.voiceEnabled = cfg.voiceEnabled;
    if (typeof cfg.wakeWordEnabled === 'boolean') this.wakeWordEnabled = cfg.wakeWordEnabled;
    if (typeof cfg.continuousConversation === 'boolean') this.continuousConversation = cfg.continuousConversation;
    if (typeof cfg.speechLocale === 'string' && cfg.speechLocale) {
      this.speechLocale = cfg.speechLocale;
      if (this.recognition) this.recognition.lang = cfg.speechLocale;
    }
    if (cfg.voiceRate !== undefined) this.voiceRate = Math.max(0.6, Math.min(1.6, Number(cfg.voiceRate) || 1.0));
    if (cfg.voiceVolume !== undefined) this.voiceVolume = Math.max(0, Math.min(1, Number(cfg.voiceVolume) ?? 1.0));
    if (cfg.voicePitch !== undefined) this.voicePitch = Math.max(0.7, Math.min(1.4, Number(cfg.voicePitch) || 1.0));
    if (typeof cfg.voiceName === 'string') this.selectedVoiceName = cfg.voiceName;
  }

  getVoices() {
    return this.availableVoices;
  }

  onVoicesChanged(callback) {
    if (typeof callback !== 'function') return () => {};
    this._voiceListeners.add(callback);
    // Immediately invoke with currently loaded voices
    callback(this.availableVoices);
    return () => this._voiceListeners.delete(callback);
  }

  _pickVoice(text = '') {
    if (!this.availableVoices.length) return null;
    if (TELUGU_RE.test(text)) {
      const te = this.availableVoices.find((v) => v.lang.toLowerCase().startsWith('te'));
      if (te) return te;
    }
    if (this.selectedVoiceName) {
      const exact = this.availableVoices.find((v) => v.name === this.selectedVoiceName);
      if (exact) return exact;
    }
    if (this.speechLocale.toLowerCase().startsWith('en-in')) {
      const enIn = this.availableVoices.find((v) => v.lang.toLowerCase().startsWith('en-in'));
      if (enIn) return enIn;
    }
    return (
      this.availableVoices.find(
        (v) =>
          v.lang.startsWith('en') &&
          /natural|aria|jenny|sonia|samantha|neerja|prabhat|google uk english female|google us english|zira/i.test(v.name)
      ) ||
      this.availableVoices.find((v) => v.lang.startsWith('en')) ||
      this.availableVoices[0]
    );
  }

  _loadVoices() {
    if (!this.synth) return;
    const update = () => {
      this.availableVoices = this.synth.getVoices() || [];
      this._voiceListeners.forEach((cb) => {
        try {
          cb(this.availableVoices);
        } catch (_e) {}
      });
    };
    update();
    if (typeof this.synth.addEventListener === 'function') {
      this.synth.addEventListener('voiceschanged', update);
    } else if (this.synth.onvoiceschanged !== undefined) {
      this.synth.onvoiceschanged = update;
    }
  }

  _isLikelyEcho(candidate) {
    if (!this._lastSpokenText) return false;
    const withinWindow = this.isSpeaking || Date.now() - this._lastSpokenEndedAt < 900;
    if (!withinWindow) return false;
    const a = candidate.toLowerCase().replace(/[^a-z0-9\u0C00-\u0C7F]+/g, ' ').trim();
    const b = this._lastSpokenText.toLowerCase().replace(/[^a-z0-9\u0C00-\u0C7F]+/g, ' ').trim();
    if (!a || a.length < 4) return false;
    return b.includes(a);
  }

  _initRecognition() {
    if (typeof window === 'undefined') return;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      this.isSupported = false;
      return;
    }
    this.isSupported = true;
    const rec = new SR();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = this.speechLocale;

    rec.onstart = () => {
      this.isListening = true;
      if (this.onListeningChange) this.onListeningChange(true);
      if (this.onStateMeta) this.onStateMeta({ isPaused: this.isPaused, isMuted: this.isMuted });
    };

    rec.onresult = (event) => {
      if (this.isPaused || this.isMuted) return;

      let interim = '';
      let finalText = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const chunk = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += chunk;
        else interim += chunk;
      }

      const display = (finalText || interim).trim();
      if (!display) return;

      // Echo guard: ignore Aura's own spoken output looping back through mic
      if (this._isLikelyEcho(display)) return;

      if (this.onInterimTranscript) this.onInterimTranscript(display);

      // Real-time barge-in: stop TTS immediately on fresh user speech
      if (this.isSpeaking && display.length >= 3) {
        this.stopSpeaking();
      }

      if (!finalText.trim()) return;
      const cleanFinal = finalText.trim();

      if (this.wakeWordEnabled && !this._awaitingCommandAfterWake) {
        const match = cleanFinal.match(WAKE_RE);
        if (match) {
          const now = Date.now();
          if (now - this._lastWakeAt > 1200) {
            this._lastWakeAt = now;
            const remainder = (match[1] || '').trim();
            if (remainder.length > 0) {
              if (this.onInterimTranscript) this.onInterimTranscript('');
              if (this.onFinalTranscript) this.onFinalTranscript(remainder);
            } else {
              this._awaitingCommandAfterWake = true;
              if (this.onWakeWord) this.onWakeWord();
            }
          }
        }
        return;
      }

      this._awaitingCommandAfterWake = false;
      if (this.onInterimTranscript) this.onInterimTranscript('');
      if (this.onFinalTranscript) this.onFinalTranscript(cleanFinal);

      if (!this.continuousConversation && !this.wakeWordEnabled) {
        this.stopListening();
      }
    };

    rec.onerror = (err) => {
      if (err.error !== 'aborted' && err.error !== 'no-speech' && this.onError) {
        this.onError(err.error);
      }
      if (err.error === 'not-allowed' || err.error === 'service-not-allowed') {
        this._shouldKeepListening = false;
        this.isListening = false;
        if (this.onListeningChange) this.onListeningChange(false);
      }
    };

    rec.onend = () => {
      this.isListening = false;
      if (this._shouldKeepListening && !this.isPaused && !this.isMuted && (this.continuousConversation || this.wakeWordEnabled)) {
        setTimeout(() => {
          if (!this._shouldKeepListening || this.isPaused || this.isMuted) return;
          try {
            rec.lang = this.speechLocale;
            rec.start();
          } catch (_e) {}
        }, 200);
      } else {
        if (this.onListeningChange) this.onListeningChange(false);
      }
    };

    this.recognition = rec;
  }

  startListening() {
    if (!this.recognition) {
      if (this.onError) this.onError('Speech recognition is not supported in this browser.');
      return false;
    }
    this.isPaused = false;
    this.isMuted = false;
    this._shouldKeepListening = this.continuousConversation || this.wakeWordEnabled;
    if (this.isSpeaking) this.stopSpeaking();
    try {
      this.recognition.lang = this.speechLocale;
      this.recognition.start();
      this.isListening = true;
      if (this.onListeningChange) this.onListeningChange(true);
      if (this.onStateMeta) this.onStateMeta({ isPaused: false, isMuted: false });
      return true;
    } catch (_e) {
      return this.isListening;
    }
  }

  pauseListening() {
    this.isPaused = true;
    if (this.recognition) {
      try {
        this.recognition.stop();
      } catch (_e) {}
    }
    this.isListening = false;
    if (this.onListeningChange) this.onListeningChange(false);
    if (this.onStateMeta) this.onStateMeta({ isPaused: true, isMuted: this.isMuted });
  }

  resumeListening() {
    if (this.isMuted) return false;
    this.isPaused = false;
    return this.startListening();
  }

  setMuted(muted) {
    this.isMuted = Boolean(muted);
    if (this.isMuted) {
      this.pauseListening();
    } else if (this._shouldKeepListening) {
      this.resumeListening();
    }
    if (this.onStateMeta) this.onStateMeta({ isPaused: this.isPaused, isMuted: this.isMuted });
  }

  stopListening() {
    this._shouldKeepListening = false;
    this._awaitingCommandAfterWake = false;
    this.isPaused = false;
    if (this.recognition) {
      try {
        this.recognition.stop();
      } catch (_e) {}
    }
    this.isListening = false;
    if (this.onInterimTranscript) this.onInterimTranscript('');
    if (this.onListeningChange) this.onListeningChange(false);
    if (this.onStateMeta) this.onStateMeta({ isPaused: false, isMuted: this.isMuted });
  }

  toggleListening() {
    if (this.isListening || (this._shouldKeepListening && !this.isPaused)) {
      this.stopListening();
      return false;
    }
    return this.startListening();
  }

  speak(text, onDone = null) {
    if (!this.voiceEnabled || !this.synth) {
      if (onDone) onDone();
      return;
    }
    this.synth.cancel();
    const clean = String(text || '')
      .replace(/```[\s\S]*?```/g, 'Code is shown on screen.')
      .replace(/[*_#`~>]/g, '')
      .trim();
    if (!clean) {
      if (onDone) onDone();
      return;
    }

    this._lastSpokenText = clean;
    const utterance = new SpeechSynthesisUtterance(clean);
    const voice = this._pickVoice(clean);
    if (voice) utterance.voice = voice;
    utterance.rate = this.voiceRate;
    utterance.volume = this.voiceVolume;
    utterance.pitch = this.voicePitch;

    const finish = () => {
      this.isSpeaking = false;
      this._lastSpokenEndedAt = Date.now();
      if (this.onSpeakingChange) this.onSpeakingChange(false);
      if (onDone) onDone();
      if (this._shouldKeepListening && !this.isPaused && !this.isMuted && !this.isListening) {
        try {
          this.recognition?.start();
        } catch (_e) {}
      }
    };

    utterance.onstart = () => {
      this.isSpeaking = true;
      if (this.onSpeakingChange) this.onSpeakingChange(true);
    };
    utterance.onend = finish;
    utterance.onerror = finish;

    this.synth.speak(utterance);
  }

  stopSpeaking() {
    if (!this.synth) return;
    this.synth.cancel();
    if (this.isSpeaking) {
      this.isSpeaking = false;
      this._lastSpokenEndedAt = Date.now();
      if (this.onSpeakingChange) this.onSpeakingChange(false);
    }
  }
}

export const speechService = new SpeechService();
