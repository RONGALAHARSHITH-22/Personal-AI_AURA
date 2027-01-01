// AURA 3.5 / 4.2 Always-Available Voice Engine
// Supports continuous listening, real-time barge-in, echo guard, pause/resume/mute,
// optional wake word ("Hey Aura"), English/Telugu locales, and local 16kHz WAV STT fallback.

import { auraApi } from './AuraApi';

const WAKE_RE = /^(?:hey\s+aura|hi\s+aura|ok\s+aura|okay\s+aura|aura|హే\s*ఆరా|ఆరా)[,\s:]*(.*)$/i;
const TELUGU_RE = /[\u0C00-\u0C7F]/;

function _encodeWav16kMono(chunks, sourceSampleRate) {
  const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
  const merged = new Float32Array(totalLen);
  let off = 0;
  for (const c of chunks) {
    merged.set(c, off);
    off += c.length;
  }
  const targetRate = 16000;
  const ratio = sourceSampleRate / targetRate;
  const outLen = Math.max(1, Math.round(merged.length / ratio));
  const buffer = new ArrayBuffer(44 + outLen * 2);
  const view = new DataView(buffer);
  const writeStr = (pos, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
  };
  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + outLen * 2, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, 'data');
  view.setUint32(40, outLen * 2, true);
  for (let i = 0; i < outLen; i++) {
    const srcIdx = Math.min(merged.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, merged[srcIdx]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  const bytes = new Uint8Array(buffer);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(bin);
}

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
    this.sttEngine = 'auto'; // 'auto' | 'webspeech' | 'local'
    this.sttModelSize = 'base';
    this._localRec = null;

    // Internal barge-in / echo suppression / streaming cancellation
    this._shouldKeepListening = false;
    this._awaitingCommandAfterWake = false;
    this._lastWakeAt = 0;
    this._lastSpokenText = '';
    this._lastSpokenEndedAt = 0;
    this._speakToken = 0;
    this._speakWatchdog = null;
    this._activeStreamController = null;
    this._speechQueue = [];
    this.prosodyQueue = [];
    this._vadCtx = null;
    this._vadStream = null;
    this._vadRaf = null;
    this.vadThreshold = 0.08;

    // Callbacks
    this.onFinalTranscript = null;
    this.onInterimTranscript = null;
    this.onWakeWord = null;
    this.onSpeakingChange = null;
    this.onListeningChange = null;
    this.onStateMeta = null;
    this.onError = null;
    this.onLocalSttStatus = null;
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
    if (typeof cfg.sttEngine === 'string') this.sttEngine = cfg.sttEngine;
    if (typeof cfg.sttModelSize === 'string') this.sttModelSize = cfg.sttModelSize;
  }

  _shouldUseLocalStt() {
    if (this.sttEngine === 'local') return true;
    if (this.sttEngine === 'webspeech') return false;
    const isDesktop = typeof window !== 'undefined' && Boolean(window.auraDesktop?.isDesktop);
    return isDesktop;
  }

  async _startLocalCapture() {
    if (typeof window === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      this.isListening = false;
      if (this.onListeningChange) this.onListeningChange(false);
      if (this.onError) this.onError('Microphone capture API unavailable.');
      return false;
    }

    // Check backend STT readiness BEFORE opening the mic or entering "Listening..." state
    try {
      const st = await auraApi.sttStatus(this.sttModelSize);
      if (this.onLocalSttStatus) this.onLocalSttStatus(st);
      if (!st.modelReady) {
        this._shouldKeepListening = false;
        this.isListening = false;
        this._stopLocalCapture();
        if (this.onListeningChange) this.onListeningChange(false);
        if (this.onError) this.onError(st.installHint || 'Local STT setup required.');
        return false;
      }
    } catch (err) {
      this._shouldKeepListening = false;
      this.isListening = false;
      if (this.onListeningChange) this.onListeningChange(false);
      if (this.onError) this.onError(err?.message || 'Cannot verify Local STT status (backend offline).');
      return false;
    }

    this._stopLocalCapture();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      const ctx = new AudioCtx();
      const source = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      const chunks = [];
      let speechStarted = false;
      let lastLoudAt = Date.now();
      let closed = false;

      const finishUtterance = async () => {
        if (closed || !chunks.length) return;
        const captured = chunks.splice(0, chunks.length);
        speechStarted = false;
        const b64 = _encodeWav16kMono(captured, ctx.sampleRate || 48000);
        try {
          if (this.onInterimTranscript) this.onInterimTranscript('Transcribing locally…');
          const res = await auraApi.sttTranscribe(b64, this.speechLocale, this.sttModelSize);
          if (this.onInterimTranscript) this.onInterimTranscript('');
          if (res.ok && res.text && this.onFinalTranscript) {
            this.onFinalTranscript(res.text);
          } else if (!res.ok) {
            if (res.status === 'UNSUPPORTED' || res.status === 'NEEDS_MODEL') {
              this.stopListening();
              auraApi.sttStatus(this.sttModelSize).then((st) => this.onLocalSttStatus?.(st)).catch(() => {});
            }
            if (res.error && this.onError) this.onError(res.error);
          }
        } catch (err) {
          if (this.onInterimTranscript) this.onInterimTranscript('');
          if (this.onError) this.onError(err?.message || 'Local STT failed.');
        }
      };

      proc.onaudioprocess = (evt) => {
        if (closed || this.isPaused || this.isMuted) return;
        const data = evt.inputBuffer.getChannelData(0);
        let sum = 0;
        for (let i = 0; i < data.length; i++) sum += data[i] * data[i];
        const rms = Math.sqrt(sum / data.length);
        if (rms >= 0.02) {
          if (this.isSpeaking || this._activeStreamController) this.abortBargeIn();
          speechStarted = true;
          lastLoudAt = Date.now();
          chunks.push(new Float32Array(data));
        } else if (speechStarted) {
          chunks.push(new Float32Array(data));
          if (Date.now() - lastLoudAt > 1100 || chunks.length > 80) {
            finishUtterance();
          }
        }
      };

      source.connect(proc);
      proc.connect(ctx.destination);
      this._localRec = {
        stop: () => {
          closed = true;
          try { proc.disconnect(); source.disconnect(); } catch (_e) {}
          stream.getTracks().forEach((t) => t.stop());
          ctx.close().catch(() => {});
        },
      };
      this.isListening = true;
      if (this.onError) this.onError('');
      if (this.onListeningChange) this.onListeningChange(true);
      if (this.onStateMeta) this.onStateMeta({ isPaused: false, isMuted: false });
      return true;
    } catch (err) {
      this.isListening = false;
      if (this.onListeningChange) this.onListeningChange(false);
      if (this.onError) this.onError(`Local mic capture failed: ${err?.message || 'permission denied'}`);
      return false;
    }
  }

  _stopLocalCapture() {
    if (this._localRec) {
      this._localRec.stop();
      this._localRec = null;
    }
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
    if (!this._lastSpokenText || !this.synth) return false;
    // Only suppress echo while speechSynthesis is genuinely active
    if (!this.synth.speaking && !this.synth.pending) return false;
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
      if (this.onError) this.onError('');
      if (this.onListeningChange) this.onListeningChange(true);
      if (this.onStateMeta) this.onStateMeta({ isPaused: this.isPaused, isMuted: this.isMuted });
    };

    rec.onresult = (event) => {
      if (this.isPaused || this.isMuted) return;

      // Recover from stuck Chrome speechSynthesis isSpeaking state if synth already ended
      if (this.isSpeaking && this.synth && !this.synth.speaking) {
        this.isSpeaking = false;
        this._lastSpokenEndedAt = Date.now();
        if (this.onSpeakingChange) this.onSpeakingChange(false);
      }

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

      // Real-time barge-in: abort active stream and stop TTS immediately on fresh user speech
      if ((this.isSpeaking || this._activeStreamController) && display.length >= 2) {
        this.abortBargeIn();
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
      const code = err?.error || 'unknown';
      if (code === 'aborted' || code === 'no-speech') return;
      const isDesktop = typeof window !== 'undefined' && Boolean(window.auraDesktop?.isDesktop);
      const friendly = {
        'not-allowed': 'Microphone permission denied. Allow mic access in browser/Windows settings.',
        'service-not-allowed': 'Speech recognition service blocked in this environment.',
        'audio-capture': 'No microphone detected or mic is busy with another app.',
        network: isDesktop
          ? 'Web Speech API unavailable inside Electron. Switch Settings → Voice → STT Engine to Local Offline STT, or use Chrome.'
          : 'Speech recognition network error (Web Speech API requires internet).',
      }[code] || `Speech recognition error: ${code}`;
      if (this.onError) this.onError(friendly);
      if (code === 'not-allowed' || code === 'service-not-allowed' || code === 'audio-capture') {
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
        }, 250);
      } else {
        if (this.onListeningChange) this.onListeningChange(false);
      }
    };

    this.recognition = rec;
  }

  startListening() {
    if (this._shouldUseLocalStt()) {
      this.isPaused = false;
      this.isMuted = false;
      this._shouldKeepListening = this.continuousConversation || this.wakeWordEnabled;
      if (this.isSpeaking) this.stopSpeaking();
      this._startLocalCapture();
      return true;
    }
    if (!this.recognition) {
      if (this.onError) this.onError('Speech recognition is not supported in this browser.');
      return false;
    }
    this.isPaused = false;
    this.isMuted = false;
    this._shouldKeepListening = this.continuousConversation || this.wakeWordEnabled;
    if (this.isSpeaking) this.stopSpeaking();
    // Do not open a concurrent getUserMedia VAD stream alongside SpeechRecognition:
    // on Windows audio drivers it can contend with the mic and drop transcripts.
    // Real-time barge-in runs directly inside rec.onresult above.
    try {
      if (this.onError) this.onError('');
      this.recognition.lang = this.speechLocale;
      this.recognition.start();
      this.isListening = true;
      if (this.onListeningChange) this.onListeningChange(true);
      if (this.onStateMeta) this.onStateMeta({ isPaused: false, isMuted: false });
      return true;
    } catch (err) {
      // InvalidStateError means recognition is already active
      if (err?.name === 'InvalidStateError') {
        this.isListening = true;
        if (this.onListeningChange) this.onListeningChange(true);
        return true;
      }
      this.isListening = false;
      if (this.onListeningChange) this.onListeningChange(false);
      if (this.onError) this.onError(`Could not start microphone: ${err?.message || 'unknown error'}`);
      return false;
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
    this.stopVadMonitor();
    this._stopLocalCapture();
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

  _clearSpeakWatchdog() {
    if (this._speakWatchdog) {
      clearTimeout(this._speakWatchdog);
      this._speakWatchdog = null;
    }
  }

  _armSpeakWatchdog(token, text) {
    this._clearSpeakWatchdog();
    const words = Math.max(1, String(text || '').trim().split(/\s+/).length);
    const ms = Math.max(1500, Math.min(25000, words * 900 + 2000));
    this._speakWatchdog = setTimeout(() => {
      if (token !== this._speakToken) return;
      if (!this.synth?.speaking && !this.synth?.pending) {
        this._setSpeaking(false, true);
      } else {
        this._armSpeakWatchdog(token, 'check');
      }
    }, ms);
  }

  _cleanForSpeech(text) {
    return String(text || '')
      .replace(/```[\s\S]*?```/g, 'Code is shown on screen.')
      .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '$1')
      .replace(/[*_#`~>]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  _enqueueSynthSpeak(token, utterance, cleanText) {
    // Avoid Chromium race where cancel() + synchronous speak() silently drops audio
    const run = () => {
      if (token !== this._speakToken || !this.synth) return;
      try {
        if (this.synth.paused && typeof this.synth.resume === 'function') this.synth.resume();
      } catch (_e) {}
      this._armSpeakWatchdog(token, cleanText);
      this.synth.speak(utterance);
    };
    setTimeout(run, 30);
  }

  _setSpeaking(active, clearEcho = false) {
    this.isSpeaking = Boolean(active);
    if (!this.isSpeaking) {
      this._clearSpeakWatchdog();
      if (clearEcho) {
        this._lastSpokenText = '';
        this._lastSpokenEndedAt = 0;
      } else {
        this._lastSpokenEndedAt = Date.now();
      }
    }
    if (this.onSpeakingChange) this.onSpeakingChange(this.isSpeaking);
  }

  toggleListening() {
    // Clicking mic while TTS is speaking or streaming cancels TTS (barge-in) and stays listening
    if (this.isSpeaking || this._activeStreamController) {
      this.abortBargeIn();
      if (!this.isListening) return this.startListening();
      return true;
    }
    if (this.isListening || (this._shouldKeepListening && !this.isPaused)) {
      this.stopListening();
      return false;
    }
    return this.startListening();
  }

  speak(text, onDone = null) {
    if (!this.voiceEnabled || !this.synth) {
      this._setSpeaking(false, true);
      if (onDone) onDone();
      return;
    }
    this.stopSpeaking();
    const clean = this._cleanForSpeech(text);
    if (!clean) {
      this._setSpeaking(false, true);
      if (onDone) onDone();
      return;
    }

    const token = ++this._speakToken;
    this._lastSpokenText = clean;
    const utterance = new SpeechSynthesisUtterance(clean);
    const voice = this._pickVoice(clean);
    if (voice) utterance.voice = voice;
    utterance.rate = this.voiceRate;
    utterance.volume = this.voiceVolume;
    utterance.pitch = this.voicePitch;

    const finish = () => {
      if (token !== this._speakToken) return;
      this._setSpeaking(false, false);
      if (onDone) onDone();
      if (this._shouldKeepListening && !this.isPaused && !this.isMuted && !this.isListening) {
        setTimeout(() => {
          if (!this._shouldKeepListening || this.isPaused || this.isMuted || this.isListening) return;
          try {
            this.recognition?.start();
          } catch (_e) {}
        }, 250);
      }
    };

    utterance.onstart = () => {
      if (token !== this._speakToken) return;
      this._setSpeaking(true, false);
      this._armSpeakWatchdog(token, clean);
    };
    utterance.onend = finish;
    utterance.onerror = finish;

    this._enqueueSynthSpeak(token, utterance, clean);
  }

  stopSpeaking() {
    this._speakToken += 1;
    this._speechQueue = [];
    this.prosodyQueue = [];
    this._clearSpeakWatchdog();
    if (this.synth) {
      try {
        this.synth.cancel();
      } catch (_e) {}
    }
    // Always reset speaking flag and immediately release echo guard
    this._setSpeaking(false, true);
  }

  /** Expressive sentence-level speech applying {rate, pitch, emphasis} prosody directives. */
  speakWithProsody(text, prosody = null, onDone = null) {
    if (!this.voiceEnabled || !this.synth) {
      this._setSpeaking(false, true);
      if (onDone) onDone();
      return;
    }
    this.stopSpeaking();
    const clean = this._cleanForSpeech(text);
    if (!clean) {
      this._setSpeaking(false, true);
      if (onDone) onDone();
      return;
    }
    const token = ++this._speakToken;
    const baseRate = Math.max(0.8, Math.min(1.3, (prosody?.rate ?? this.voiceRate)));
    const pitchDelta = Number(prosody?.pitch || 0);
    const basePitch = Math.max(0.8, Math.min(1.2, this.voicePitch + pitchDelta));
    const emphasisWords = Array.isArray(prosody?.emphasis) ? prosody.emphasis.map((w) => String(w).toLowerCase()) : [];

    const sentences = clean.match(/[^.!?]+[.!?]*/g) || [clean];
    this.prosodyQueue = sentences.map((s) => {
      const sl = s.toLowerCase();
      const hasEmphasis = emphasisWords.some((w) => w && sl.includes(w));
      return {
        text: s.trim(),
        rate: hasEmphasis ? Math.max(0.8, baseRate - 0.08) : baseRate,
        pitch: hasEmphasis ? Math.min(1.2, basePitch + 0.08) : basePitch,
        volume: Math.max(0.8, Math.min(1.0, this.voiceVolume)),
      };
    }).filter((item) => item.text);

    const nextChunk = () => {
      if (token !== this._speakToken) return;
      if (this.prosodyQueue.length === 0) {
        this._setSpeaking(false, false);
        if (onDone) onDone();
        if (this._shouldKeepListening && !this.isPaused && !this.isMuted && !this.isListening) {
          try {
            this.recognition?.start();
          } catch (_e) {}
        }
        return;
      }
      const item = this.prosodyQueue.shift();
      this._lastSpokenText = item.text;
      const u = new SpeechSynthesisUtterance(item.text);
      const voice = this._pickVoice(item.text);
      if (voice) u.voice = voice;
      u.rate = item.rate;
      u.pitch = item.pitch;
      u.volume = item.volume;
      u.onstart = () => {
        if (token !== this._speakToken) return;
        this._setSpeaking(true, false);
        this._armSpeakWatchdog(token, item.text);
      };
      u.onend = nextChunk;
      u.onerror = nextChunk;
      this._enqueueSynthSpeak(token, u, item.text);
    };
    nextChunk();
  }

  /** True barge-in: abort active SSE fetch stream, cancel TTS, and clear pending sentence queue. */
  abortBargeIn() {
    if (this._activeStreamController) {
      try {
        this._activeStreamController.abort();
      } catch (_e) {}
      this._activeStreamController = null;
    }
    this.stopSpeaking();
    if (this._shouldKeepListening && !this.isPaused && !this.isMuted && !this.isListening) {
      try {
        this.recognition?.start();
      } catch (_e) {}
    }
  }

  /** Lightweight AudioContext + AnalyserNode VAD monitor for fast barge-in (no external npm package). */
  async startVadMonitor(threshold = 0.08) {
    if (typeof window === 'undefined' || !navigator.mediaDevices?.getUserMedia || this._vadCtx) return false;
    this.vadThreshold = threshold;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      const ctx = new AudioCtx();
      const source = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser);
      const bins = new Uint8Array(analyser.frequencyBinCount);

      this._vadStream = stream;
      this._vadCtx = ctx;

      const tick = () => {
        if (!this._vadCtx) return;
        analyser.getByteTimeDomainData(bins);
        let sum = 0;
        for (let i = 0; i < bins.length; i++) {
          const v = (bins[i] - 128) / 128;
          sum += v * v;
        }
        const rms = Math.sqrt(sum / bins.length);
        if (rms >= this.vadThreshold && (this.isSpeaking || this._activeStreamController)) {
          this.abortBargeIn();
        }
        this._vadRaf = requestAnimationFrame(tick);
      };
      this._vadRaf = requestAnimationFrame(tick);
      return true;
    } catch (_e) {
      return false;
    }
  }

  stopVadMonitor() {
    if (this._vadRaf) cancelAnimationFrame(this._vadRaf);
    this._vadRaf = null;
    if (this._vadStream) {
      this._vadStream.getTracks().forEach((t) => t.stop());
      this._vadStream = null;
    }
    if (this._vadCtx) {
      this._vadCtx.close().catch(() => {});
      this._vadCtx = null;
    }
  }

  /**
   * Consume an SSE token stream via AbortController and speak completed sentences incrementally.
   * Aborting via abortBargeIn() immediately stops both token streaming and TTS playback.
   */
  async streamWithBargeIn(startStreamFn, onEvent) {
    this.abortBargeIn();
    const controller = new AbortController();
    this._activeStreamController = controller;
    let sentenceBuf = '';

    const pumpQueue = () => {
      if (this.isSpeaking || this._speechQueue.length === 0) return;
      const next = this._speechQueue.shift();
      this.speak(next, () => pumpQueue());
    };

    try {
      await startStreamFn((evt) => {
        if (controller.signal.aborted) return;
        if (onEvent) onEvent(evt);
        if (evt.type === 'token' && evt.text && this.voiceEnabled) {
          sentenceBuf += evt.text;
          if (/[.!?]\s+$/.test(sentenceBuf) || sentenceBuf.length > 180) {
            const phrase = sentenceBuf.trim();
            sentenceBuf = '';
            if (phrase) {
              this._speechQueue.push(phrase);
              pumpQueue();
            }
          }
        } else if (evt.type === 'done' && sentenceBuf.trim() && this.voiceEnabled) {
          this._speechQueue.push(sentenceBuf.trim());
          sentenceBuf = '';
          pumpQueue();
        }
      }, controller.signal);
    } catch (err) {
      if (err?.name !== 'AbortError') throw err;
    } finally {
      if (this._activeStreamController === controller) {
        this._activeStreamController = null;
      }
    }
  }
}

export const speechService = new SpeechService();
