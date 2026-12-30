// AURA Voice-First Speech Engine (STT, natural TTS, interruption, continuous loop, optional wake word)

const WAKE_RE = /^(?:hey\s+aura|hi\s+aura|ok\s+aura|okay\s+aura|aura)[,\s:]*(.*)$/i;

class SpeechService {
  constructor() {
    this.synth = typeof window !== 'undefined' ? window.speechSynthesis : null;
    this.recognition = null;
    this.isSupported = false;
    this.isListening = false;
    this.isSpeaking = false;

    // User-configurable settings
    this.voiceEnabled = true;
    this.wakeWordEnabled = false;
    this.continuousConversation = false;
    this.voiceRate = 1.0;
    this.voiceVolume = 1.0;
    this.voicePitch = 1.0;
    this.selectedVoiceName = '';
    this.availableVoices = [];

    // Internal state
    this._shouldKeepListening = false;
    this._awaitingCommandAfterWake = false;
    this._lastWakeAt = 0;

    // Callbacks
    this.onFinalTranscript = null;
    this.onInterimTranscript = null;
    this.onWakeWord = null;
    this.onSpeakingChange = null;
    this.onListeningChange = null;
    this.onError = null;

    this._initRecognition();
    this._loadVoices();
  }

  applyConfig(cfg = {}) {
    if (typeof cfg.voiceEnabled === 'boolean') this.voiceEnabled = cfg.voiceEnabled;
    if (typeof cfg.wakeWordEnabled === 'boolean') this.wakeWordEnabled = cfg.wakeWordEnabled;
    if (typeof cfg.continuousConversation === 'boolean') this.continuousConversation = cfg.continuousConversation;
    if (cfg.voiceRate !== undefined) this.voiceRate = Math.max(0.6, Math.min(1.6, Number(cfg.voiceRate) || 1.0));
    if (cfg.voiceVolume !== undefined) this.voiceVolume = Math.max(0, Math.min(1, Number(cfg.voiceVolume) ?? 1.0));
    if (cfg.voicePitch !== undefined) this.voicePitch = Math.max(0.7, Math.min(1.4, Number(cfg.voicePitch) || 1.0));
    if (typeof cfg.voiceName === 'string') this.selectedVoiceName = cfg.voiceName;
  }

  getVoices() {
    return this.availableVoices;
  }

  _pickVoice() {
    if (!this.availableVoices.length) return null;
    if (this.selectedVoiceName) {
      const exact = this.availableVoices.find((v) => v.name === this.selectedVoiceName);
      if (exact) return exact;
    }
    return (
      this.availableVoices.find(
        (v) =>
          v.lang.startsWith('en') &&
          /natural|aria|jenny|sonia|samantha|google uk english female|google us english|zira/i.test(v.name)
      ) ||
      this.availableVoices.find((v) => v.lang.startsWith('en')) ||
      this.availableVoices[0]
    );
  }

  _loadVoices() {
    if (!this.synth) return;
    const update = () => {
      this.availableVoices = this.synth.getVoices() || [];
    };
    update();
    if (this.synth.onvoiceschanged !== undefined) {
      this.synth.onvoiceschanged = update;
    }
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
    rec.lang = 'en-US';

    rec.onstart = () => {
      this.isListening = true;
      if (this.onListeningChange) this.onListeningChange(true);
    };

    rec.onresult = (event) => {
      let interim = '';
      let finalText = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const chunk = event.results[i][0].transcript;
        if (event.results[i].isFinal) finalText += chunk;
        else interim += chunk;
      }

      const display = (finalText || interim).trim();
      if (display && this.onInterimTranscript) {
        this.onInterimTranscript(display);
      }

      // Interruption: if user begins speaking while Aura is speaking, stop TTS immediately
      if (this.isSpeaking && display.length >= 2) {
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
      if (this._shouldKeepListening && (this.continuousConversation || this.wakeWordEnabled)) {
        setTimeout(() => {
          if (!this._shouldKeepListening || this.isSpeaking) return;
          try {
            rec.start();
          } catch (_e) {}
        }, 220);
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
    if (this.isSpeaking) {
      this.stopSpeaking();
    }
    this._shouldKeepListening = this.continuousConversation || this.wakeWordEnabled;
    try {
      this.recognition.start();
      this.isListening = true;
      if (this.onListeningChange) this.onListeningChange(true);
      return true;
    } catch (_e) {
      // May already be running
      return this.isListening;
    }
  }

  stopListening() {
    this._shouldKeepListening = false;
    this._awaitingCommandAfterWake = false;
    if (this.recognition) {
      try {
        this.recognition.stop();
      } catch (_e) {}
    }
    this.isListening = false;
    if (this.onInterimTranscript) this.onInterimTranscript('');
    if (this.onListeningChange) this.onListeningChange(false);
  }

  toggleListening() {
    if (this.isListening || this._shouldKeepListening) {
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

    const utterance = new SpeechSynthesisUtterance(clean);
    const voice = this._pickVoice();
    if (voice) utterance.voice = voice;
    utterance.rate = this.voiceRate;
    utterance.volume = this.voiceVolume;
    utterance.pitch = this.voicePitch;

    const resumeAfterSpeak = () => {
      this.isSpeaking = false;
      if (this.onSpeakingChange) this.onSpeakingChange(false);
      if (onDone) onDone();
      if (this._shouldKeepListening && (this.continuousConversation || this.wakeWordEnabled) && !this.isListening) {
        try {
          this.recognition?.start();
        } catch (_e) {}
      }
    };

    utterance.onstart = () => {
      this.isSpeaking = true;
      if (this.onSpeakingChange) this.onSpeakingChange(true);
    };
    utterance.onend = resumeAfterSpeak;
    utterance.onerror = resumeAfterSpeak;

    this.synth.speak(utterance);
  }

  stopSpeaking() {
    if (!this.synth) return;
    this.synth.cancel();
    if (this.isSpeaking) {
      this.isSpeaking = false;
      if (this.onSpeakingChange) this.onSpeakingChange(false);
    }
  }
}

export const speechService = new SpeechService();
