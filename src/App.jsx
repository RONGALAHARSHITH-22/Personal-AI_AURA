import React, { useEffect, useRef, useState } from 'react';
import {
  Home,
  MessageSquare,
  CheckSquare,
  Monitor,
  Brain,
  Settings,
  Sun,
  Moon,
  Minus,
  Square,
  X,
  Minimize2,
} from 'lucide-react';
import { auraApi, setUserAuthToken } from './services/AuraApi';
import { speechService } from './services/SpeechService';
import { taskRunner } from './services/TaskRunner';

import AmbientCompanion from './components/AmbientCompanion';
import HomePage from './pages/HomePage';
import ConversationsPage from './pages/ConversationsPage';
import TasksPage from './pages/TasksPage';
import DeviceControlPage from './pages/DeviceControlPage';
import MemoryPage from './pages/MemoryPage';
import OnboardingPage from './pages/OnboardingPage';
import LoginPage from './pages/LoginPage';
import SettingsPage from './pages/SettingsPage';
import ApprovalDialog from './components/ApprovalDialog';

const DEFAULT_SETTINGS = {
  theme: 'dark',
  uiMode: 'workspace',
  voiceEnabled: true,
  voiceName: '',
  voiceRate: 1.0,
  voiceVolume: 1.0,
  voicePitch: 1.0,
  continuousConversation: true,
  wakeWordEnabled: false,
  memoryEnabled: true,
  language: 'auto',
  speechLocale: 'en-IN',
  autoDetectLanguage: true,
  provider: 'builtin',
  model: 'aura-local',
  fallbackProvider: 'builtin',
  fallbackModel: 'aura-local',
  ollamaUrl: 'http://localhost:11434',
  companionSize: 1.0,
  alwaysOnTop: true,
  clickThrough: false,
  startWithWindows: false,
  proactiveNotifications: true,
  autoSyncOneDrive: true,
};

const NAV_ITEMS = [
  { id: 'home', label: 'Home', icon: Home },
  { id: 'conversations', label: 'Conversations', icon: MessageSquare },
  { id: 'tasks', label: 'Tasks', icon: CheckSquare },
  { id: 'device', label: 'Device Control', icon: Monitor },
  { id: 'memory', label: 'Memory', icon: Brain },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export default function App() {
  const isDesktop = typeof window !== 'undefined' && Boolean(window.auraDesktop?.isDesktop);
  const isElevated = typeof window !== 'undefined' && Boolean(window.auraConfig?.isElevated);
  const [elevatedBannerDismissed, setElevatedBannerDismissed] = useState(false);
  const [showOnboarding, setShowOnboarding] = useState(() => {
    if (typeof window === 'undefined') return false;
    if (window.auraConfig?.isPackaged) return !window.auraConfig.firstRunComplete;
    return false;
  });
  // Default to Version 3.0 Workspace; 3.5 Floating Companion is opt-in
  const [viewMode, setViewMode] = useState('workspace'); // 'workspace' | 'companion'
  const [page, setPage] = useState('home');
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [apiKey, setApiKey] = useState(() => {
    try {
      return localStorage.getItem('aura_api_key') || '';
    } catch (_e) {
      return '';
    }
  });
  const [fallbackApiKey, setFallbackApiKey] = useState(() => {
    try {
      return localStorage.getItem('aura_fallback_api_key') || '';
    } catch (_e) {
      return '';
    }
  });

  const [conversationId, setConversationId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [lastReply, setLastReply] = useState('');
  const [backendOnline, setBackendOnline] = useState(true);
  const [proactiveCount, setProactiveCount] = useState(0);

  const [isListening, setIsListening] = useState(false);
  const [isPaused, setIsPaused] = useState(false);
  const [isMuted, setIsMuted] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [isThinking, setIsThinking] = useState(false);
  const [isExecuting, setIsExecuting] = useState(false);
  const [flashState, setFlashState] = useState(''); // 'success' | 'error' | ''
  const [interimTranscript, setInterimTranscript] = useState('');
  const [speechError, setSpeechError] = useState('');
  const [localSttStatus, setLocalSttStatus] = useState(null);

  const [activeTask, setActiveTask] = useState(null);
  const [approvalRequest, setApprovalRequest] = useState(null);
  const [emotionLabel, setEmotionLabel] = useState('neutral');
  const [authState, setAuthState] = useState({ checked: false, auth_enabled: false, setup_required: true, authenticated: true, user: null });
  const [showAuthSetup, setShowAuthSetup] = useState(false);

  useEffect(() => {
    auraApi
      .authStatus()
      .then((st) => setAuthState({ checked: true, ...st }))
      .catch(() => setAuthState((prev) => ({ ...prev, checked: true })));
  }, []);

  const messagesRef = useRef(messages);
  const convIdRef = useRef(conversationId);
  const settingsRef = useRef(settings);
  const apiKeyRef = useRef(apiKey);
  const fallbackApiKeyRef = useRef(fallbackApiKey);
  const approvalRef = useRef(approvalRequest);
  const pendingResumeRef = useRef(null);

  messagesRef.current = messages;
  convIdRef.current = conversationId;
  settingsRef.current = settings;
  apiKeyRef.current = apiKey;
  fallbackApiKeyRef.current = fallbackApiKey;
  approvalRef.current = approvalRequest;

  const triggerFlash = (kind) => {
    setFlashState(kind);
    setTimeout(() => setFlashState(''), 1400);
  };

  // Derive one of the 8 expressive character states
  // Only show "speaking" when speechSynthesis actually reports speaking/pending
  const synthActive = typeof window !== 'undefined' && Boolean(window.speechSynthesis?.speaking || window.speechSynthesis?.pending);
  const effectiveSpeaking = isSpeaking && synthActive;

  const characterState = flashState
    ? flashState
    : approvalRequest
    ? 'waiting'
    : isExecuting
    ? 'executing'
    : isThinking
    ? 'thinking'
    : effectiveSpeaking
    ? 'speaking'
    : isListening
    ? 'listening'
    : 'idle';

  const needsLocalStt =
    (isDesktop && settings.sttEngine !== 'webspeech') || settings.sttEngine === 'local';
  const voiceSetupRequired = Boolean(
    needsLocalStt && localSttStatus && !localSttStatus.modelReady
  );

  const homeState = isExecuting
    ? 'executing'
    : isThinking
    ? 'thinking'
    : effectiveSpeaking
    ? 'speaking'
    : voiceSetupRequired
    ? 'idle'
    : isListening
    ? 'listening'
    : 'idle';

  // Apply theme & companion transparency class
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', settings.theme || 'dark');
  }, [settings.theme]);

  useEffect(() => {
    const isComp = viewMode === 'companion';
    document.documentElement.classList.toggle('aura-companion-window', isComp);
    document.body.classList.toggle('aura-companion-window', isComp);
    if (isDesktop && window.auraDesktop?.setViewMode) {
      window.auraDesktop.setViewMode(viewMode);
    }
  }, [viewMode, isDesktop]);

  useEffect(() => {
    speechService.applyConfig(settings);
  }, [settings]);

  // Refresh Local STT status whenever desktop/local STT is active or model size changes
  useEffect(() => {
    if (!needsLocalStt || !backendOnline) {
      if (!needsLocalStt) setLocalSttStatus(null);
      return;
    }
    auraApi
      .sttStatus(settings.sttModelSize || 'base')
      .then((st) => setLocalSttStatus(st))
      .catch(() => {});
  }, [needsLocalStt, backendOnline, settings.sttModelSize, page]);

  // Load persisted settings, periodic health & quiet proactive checks
  useEffect(() => {
    auraApi
      .getSettings()
      .then((d) => {
        if (d.settings) {
          setSettings((prev) => ({ ...prev, ...d.settings }));
          if (d.settings.uiMode === 'companion' || d.settings.uiMode === 'workspace') {
            setViewMode(d.settings.uiMode);
          }
        }
        setBackendOnline(true);
      })
      .catch(() => setBackendOnline(false));

    const timer = setInterval(() => {
      auraApi
        .health()
        .then(() => setBackendOnline(true))
        .catch(() => setBackendOnline(false));
      auraApi
        .proactiveCheck()
        .then((d) => setProactiveCount((d.notices || []).length))
        .catch(() => {});
    }, 15000);

    return () => clearInterval(timer);
  }, []);

  // Wire Electron global shortcuts (activate/listen, emergency stop, open workspace)
  useEffect(() => {
    if (!isDesktop || !window.auraDesktop?.onEvent) return;
    return window.auraDesktop.onEvent((evt) => {
      if (evt === 'activate-voice') {
        speechService.startListening();
      } else if (evt === 'emergency-stop') {
        handleStopAll();
      } else if (evt === 'open-settings') {
        setPage('settings');
        setViewMode('workspace');
      }
    });
  }, [isDesktop]);

  // Wire voice engine & task runner
  useEffect(() => {
    speechService.onListeningChange = (val) => setIsListening(val);
    speechService.onSpeakingChange = (val) => setIsSpeaking(val);
    speechService.onStateMeta = (meta) => {
      setIsPaused(Boolean(meta.isPaused));
      setIsMuted(Boolean(meta.isMuted));
    };
    speechService.onInterimTranscript = (txt) => setInterimTranscript(txt);
    speechService.onError = (msg) => setSpeechError(msg || '');
    speechService.onLocalSttStatus = (st) => setLocalSttStatus(st);
    speechService.onWakeWord = () => {
      speechService.speak(settingsRef.current.language === 'te-IN' ? 'చెప్పండి, నేను వింటున్నాను.' : "Yes? I'm listening.");
    };
    speechService.onFinalTranscript = async (text) => {
      setInterimTranscript('');
      // Support verbal approval/denial/cancellation when a permission dialog is open
      if (approvalRef.current) {
        const res = await auraApi.parseVerbalApproval(text).catch(() => ({ decision: '' }));
        if (res.decision === 'approve') {
          approvalRef.current.onApprove();
          setApprovalRequest(null);
          return;
        }
        if (res.decision === 'deny' || res.decision === 'cancel') {
          approvalRef.current.onDeny();
          setApprovalRequest(null);
          return;
        }
      }
      handleSendMessage(text);
    };

    taskRunner.onTaskUpdate = (task) => {
      setActiveTask(task);
      setIsExecuting(task.status === 'running' || task.status === 'waiting_approval');
    };
    taskRunner.onRequireApproval = (req) => {
      setApprovalRequest({
        ...req,
        onApprove: () => {
          try {
            req.onApprove();
          } finally {
            setApprovalRequest(null);
          }
        },
        onDeny: () => {
          try {
            req.onDeny();
          } finally {
            setApprovalRequest(null);
          }
        },
        onClose: () => {
          req.onClose?.();
          setApprovalRequest(null);
        },
      });
    };

    return () => {
      speechService.stopListening();
      speechService.stopSpeaking();
    };
  }, []);

  const appendAssistantReply = (text, kind = '', prosody = null) => {
    setLastReply(text);
    setMessages((prev) => [...prev, { id: `a_${Date.now()}`, role: 'assistant', content: text }]);
    if (kind) triggerFlash(kind);
    if (prosody) {
      speechService.speakWithProsody(text, prosody);
    } else {
      speechService.speak(text);
    }
  };

  const handleSendMessage = async (text) => {
    const clean = text.trim();
    if (!clean) return;
    if (clean.toLowerCase() === 'stop') {
      handleStopAll();
      return;
    }

    // Handle verbal/text response to "Resume <task>?" after an interrupt
    if (pendingResumeRef.current) {
      const pending = pendingResumeRef.current;
      const decisionRes = await auraApi.parseVerbalApproval(clean).catch(() => ({ decision: '' }));
      if (decisionRes.decision === 'approve') {
        pendingResumeRef.current = null;
        await auraApi.tasksResume(pending.taskId).catch(() => {});
        appendAssistantReply(`Resuming ${pending.title}.`, 'success');
        return;
      }
      if (decisionRes.decision === 'deny' || decisionRes.decision === 'cancel') {
        pendingResumeRef.current = null;
        appendAssistantReply(`Okay, keeping ${pending.title} paused.`);
        return;
      }
      pendingResumeRef.current = null;
    }

    // If a background task is actively running, pause cleanly between steps before answering
    let pausedTask = null;
    try {
      const os = await auraApi.orchestratorStatus();
      const active = (os.activeTasks || [])[0];
      if (active) {
        await auraApi.tasksPause(active.taskId);
        pausedTask = { taskId: active.taskId, title: active.title || `Task #${active.taskId}` };
      }
    } catch (_e) {}

    const userMsg = { id: `u_${Date.now()}`, role: 'user', content: clean };
    const nextHistory = [...messagesRef.current, userMsg];
    setMessages(nextHistory);
    setIsThinking(true);

    try {
      const s = settingsRef.current;
      const chatPayload = {
        conversationId: convIdRef.current,
        messages: nextHistory.slice(-12).map((m) => ({ role: m.role, content: m.content })),
        provider: s.provider,
        apiKey: apiKeyRef.current || undefined,
        model: s.model,
        fallbackProvider: s.fallbackProvider,
        fallbackModel: s.fallbackModel,
        fallbackApiKey: fallbackApiKeyRef.current || undefined,
        ollamaUrl: s.ollamaUrl,
      };

      // Use SSE streaming + sentence-buffered barge-in TTS when local Ollama is selected
      if (s.provider === 'ollama') {
        const streamMsgId = `a_${Date.now()}`;
        let streamedText = '';
        let meta = null;

        await speechService.streamWithBargeIn(
          (onEvt, signal) => auraApi.chatStream(chatPayload, onEvt, signal),
          (evt) => {
            if (evt.conversationId) setConversationId(evt.conversationId);
            if (evt.type === 'meta') {
              meta = evt;
              setBackendOnline(true);
              setIsThinking(false);
            } else if (evt.type === 'token' && evt.text) {
              streamedText += evt.text;
              setLastReply(streamedText);
              setMessages((prev) => {
                const idx = prev.findIndex((m) => m.id === streamMsgId);
                if (idx >= 0) {
                  const next = [...prev];
                  next[idx] = { ...next[idx], content: streamedText };
                  return next;
                }
                return [...prev, { id: streamMsgId, role: 'assistant', content: streamedText }];
              });
            } else if (evt.type === 'done' && evt.emotion?.label) {
              setEmotionLabel(evt.emotion.label);
            }
          }
        );

        setIsThinking(false);
        if (meta && (meta.mode === 'tool' || meta.mode === 'task') && Array.isArray(meta.steps) && meta.steps.length > 0) {
          const outcome = await taskRunner.runSteps(clean, meta.steps, 'router');
          appendAssistantReply(outcome.spoken || streamedText, outcome.ok ? 'success' : 'error');
        }
        return;
      }

      const res = await auraApi.chat(chatPayload);

      setBackendOnline(true);
      if (res.conversationId) setConversationId(res.conversationId);
      if (res.emotion?.label) setEmotionLabel(res.emotion.label);
      setIsThinking(false);

      if ((res.mode === 'tool' || res.mode === 'task') && Array.isArray(res.steps) && res.steps.length > 0) {
        const outcome = await taskRunner.runSteps(clean, res.steps, 'router');
        const resumeSuffix = pausedTask ? ` Resume ${pausedTask.title}?` : '';
        if (pausedTask) pendingResumeRef.current = pausedTask;
        appendAssistantReply((outcome.spoken || res.content) + resumeSuffix, outcome.ok ? 'success' : 'error', res.prosody);
      } else {
        const resumeSuffix = pausedTask ? ` Resume ${pausedTask.title}?` : '';
        if (pausedTask) pendingResumeRef.current = pausedTask;
        appendAssistantReply(res.content + resumeSuffix, '', res.prosody);
      }
    } catch (_err) {
      setBackendOnline(false);
      setIsThinking(false);
      appendAssistantReply("I can't reach my backend service right now.", 'error');
    }
  };

  const handleRunGoal = async (goalText) => {
    setIsThinking(true);
    try {
      const s = settingsRef.current;
      const outcome = await taskRunner.planAndRun(
        goalText,
        {
          provider: s.provider,
          apiKey: apiKeyRef.current || undefined,
          model: s.model,
          ollamaUrl: s.ollamaUrl,
          fallbackProvider: s.fallbackProvider,
          fallbackModel: s.fallbackModel,
          fallbackApiKey: fallbackApiKeyRef.current || undefined,
        },
        () => setIsThinking(false)
      );
      setIsThinking(false);
      appendAssistantReply(outcome.spoken, outcome.ok ? 'success' : 'error');
      return outcome;
    } catch (err) {
      setIsThinking(false);
      const msg = `Could not run task: ${err.message}`;
      appendAssistantReply(msg, 'error');
      return { ok: false, spoken: msg };
    }
  };

  const handleRunTool = async (step) => {
    const normalized = {
      id: `step_${Date.now()}`,
      tool: step.tool,
      description: step.description,
      permission: step.permission || 'READ',
      params: step.params || {},
      requiresConfirmation: Boolean(step.requiresConfirmation || step.permission === 'ADMIN'),
    };
    const outcome = await taskRunner.runSteps(step.description, [normalized], 'manual');
    triggerFlash(outcome.ok ? 'success' : 'error');
    speechService.speak(outcome.spoken);
    return outcome;
  };

  const handleStopAll = async () => {
    speechService.abortBargeIn();
    setIsSpeaking(false);
    await taskRunner.stopAll();
    setIsThinking(false);
    setIsExecuting(false);
    setApprovalRequest(null);
  };

  const handleSaveSettings = async (nextSettings, nextApiKey, nextFallbackApiKey = fallbackApiKey) => {
    setSettings(nextSettings);
    setApiKey(nextApiKey);
    setFallbackApiKey(nextFallbackApiKey);
    try {
      localStorage.setItem('aura_api_key', nextApiKey || '');
      localStorage.setItem('aura_fallback_api_key', nextFallbackApiKey || '');
    } catch (_e) {}
    try {
      const saved = await auraApi.updateSettings(nextSettings);
      if (saved.settings) setSettings((prev) => ({ ...prev, ...saved.settings }));
    } catch (_e) {}
  };

  const handleToggleTheme = async () => {
    const nextTheme = settings.theme === 'dark' ? 'light' : 'dark';
    setSettings((prev) => ({ ...prev, theme: nextTheme }));
    await auraApi.updateSettings({ theme: nextTheme }).catch(() => {});
  };

  const handleToggleClickThrough = async () => {
    const next = !settings.clickThrough;
    setSettings((prev) => ({ ...prev, clickThrough: next }));
    if (isDesktop && window.auraDesktop?.setSystemOption) {
      window.auraDesktop.setSystemOption('clickThrough', next);
    }
    await auraApi.updateSettings({ clickThrough: next }).catch(() => {});
  };

  const handleToggleMemory = async () => {
    const nextVal = !settings.memoryEnabled;
    setSettings((prev) => ({ ...prev, memoryEnabled: nextVal }));
    await auraApi.updateSettings({ memoryEnabled: nextVal }).catch(() => {});
  };

  const handleSwitchViewMode = async (nextMode) => {
    setViewMode(nextMode);
    setSettings((prev) => ({ ...prev, uiMode: nextMode }));
    await auraApi.updateSettings({ uiMode: nextMode }).catch(() => {});
  };

  const handleOpenPanel = (targetPage = 'home') => {
    setPage(targetPage);
    handleSwitchViewMode('workspace');
  };

  const handleHideCompanion = () => {
    if (isDesktop && window.auraDesktop?.windowControl) {
      window.auraDesktop.windowControl('hide');
    } else {
      handleSwitchViewMode('workspace');
    }
  };

  const lastUserMsg = [...messages].reverse().find((m) => m.role === 'user')?.content || '';

  if (showAuthSetup || (authState.checked && authState.auth_enabled && !authState.authenticated)) {
    return (
      <LoginPage
        setupRequired={showAuthSetup || authState.setup_required}
        onCancel={showAuthSetup ? () => setShowAuthSetup(false) : undefined}
        onAuthenticated={(user) => {
          setShowAuthSetup(false);
          setAuthState({ checked: true, auth_enabled: true, setup_required: false, authenticated: true, user });
        }}
      />
    );
  }

  if (showOnboarding) {
    return (
      <OnboardingPage
        onComplete={(prefs) => {
          setSettings((prev) => ({ ...prev, ...prefs }));
          setShowOnboarding(false);
        }}
      />
    );
  }

  if (viewMode === 'companion') {
    return (
      <>
        <AmbientCompanion
          state={characterState}
          emotionLabel={emotionLabel}
          characterScale={settings.companionSize || 0.85}
          locale={settings.speechLocale || settings.language || 'en-IN'}
          isListening={isListening}
          isPaused={isPaused}
          isMuted={isMuted}
          clickThrough={settings.clickThrough}
          transcript={interimTranscript}
          lastUserMsg={lastUserMsg}
          lastReply={lastReply}
          proactiveCount={proactiveCount}
          onToggleMic={() => speechService.toggleListening()}
          onPauseResume={() => (isPaused ? speechService.resumeListening() : speechService.pauseListening())}
          onToggleMute={() => speechService.setMuted(!isMuted)}
          onToggleClickThrough={handleToggleClickThrough}
          onStopAll={handleStopAll}
          onOpenPanel={handleOpenPanel}
          onHide={handleHideCompanion}
          onQuickSend={handleSendMessage}
        />
        <ApprovalDialog request={approvalRequest} />
      </>
    );
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-left">
            <span className={`status-dot ${backendOnline ? 'online' : 'error'}`} />
            <span className="brand-name">AURA</span>
          </div>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                className={`nav-item ${page === item.id ? 'active' : ''}`}
                onClick={() => setPage(item.id)}
              >
                <Icon size={17} />
                <span className="nav-label">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <button className="btn" onClick={() => handleSwitchViewMode('companion')}>
            <Minimize2 size={14} /> <span className="sidebar-footer-text">Float 3.5</span>
          </button>
          <div className="row" style={{ padding: '0 8px' }}>
            <span className={`status-dot ${backendOnline ? 'online' : 'error'}`} />
            <span className="muted sidebar-footer-text">
              {backendOnline ? 'Service connected' : 'Service offline'}
            </span>
          </div>
        </div>
      </aside>

      <div className="main-area">
        {isElevated && !elevatedBannerDismissed && (
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              padding: '7px 16px',
              background: 'var(--danger-soft)',
              borderBottom: '1px solid var(--danger)',
              color: 'var(--danger)',
              fontSize: 12,
              fontWeight: 500,
            }}
          >
            <span>
              AURA is running as administrator — any mistake has full system impact. Emergency STOP (Ctrl+Shift+X) still works.
            </span>
            <button
              className="btn"
              style={{ padding: '2px 8px', fontSize: 11 }}
              onClick={() => setElevatedBannerDismissed(true)}
            >
              Dismiss
            </button>
          </div>
        )}
        <header className="topbar">
          <span style={{ fontWeight: 600 }}>
            {NAV_ITEMS.find((n) => n.id === page)?.label || 'Home'}
          </span>
          <div className="topbar-controls">
            <button
              className="btn"
              style={{ padding: '5px 10px', fontSize: 12 }}
              onClick={() => handleSwitchViewMode('companion')}
              title="Switch to optional AURA 3.5 floating iPhone-message-style companion"
            >
              <Minimize2 size={13} /> Float 3.5
            </button>
            <button className="btn btn-icon" onClick={handleToggleTheme} title="Toggle light / dark theme">
              {settings.theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
            </button>
            <button className="btn btn-icon" onClick={() => setPage('settings')} title="Settings">
              <Settings size={15} />
            </button>
            {isDesktop && (
              <>
                <button className="btn btn-icon" onClick={() => window.auraDesktop.windowControl('minimize')} title="Minimize">
                  <Minus size={14} />
                </button>
                <button className="btn btn-icon" onClick={() => window.auraDesktop.windowControl('maximize')} title="Maximize">
                  <Square size={12} />
                </button>
                <button className="btn btn-icon" onClick={() => window.auraDesktop.windowControl('close')} title="Close">
                  <X size={14} />
                </button>
              </>
            )}
          </div>
        </header>

        <main className="page-scroll">
          {page === 'home' && (
            <HomePage
              messages={messages}
              assistantState={homeState}
              isListening={isListening}
              isMuted={isMuted}
              wakeWordEnabled={Boolean(settings.wakeWordEnabled)}
              speechError={speechError}
              isDesktop={isDesktop}
              sttSupported={speechService.isSupported}
              voiceSetupRequired={voiceSetupRequired}
              localSttStatus={localSttStatus}
              interimTranscript={interimTranscript}
              onToggleMic={() => speechService.toggleListening()}
              onOpenVoiceSetup={() => setPage('settings')}
              onSendMessage={handleSendMessage}
              onStopAll={handleStopAll}
              onClearChat={() => {
                setConversationId(null);
                setMessages([]);
              }}
            />
          )}
          {page === 'conversations' && (
            <ConversationsPage
              activeConversationId={conversationId}
              onOpenConversation={(id, msgs) => {
                setConversationId(id);
                setMessages((msgs || []).map((m) => ({ id: m.id, role: m.role, content: m.content })));
                setPage('home');
              }}
              onNewConversation={() => {
                setConversationId(null);
                setMessages([]);
                setPage('home');
              }}
            />
          )}
          {page === 'tasks' && (
            <TasksPage activeTask={activeTask} onRunGoal={handleRunGoal} onStopAll={handleStopAll} />
          )}
          {page === 'device' && (
            <DeviceControlPage onRunTool={handleRunTool} onStopAll={handleStopAll} />
          )}
          {page === 'memory' && (
            <MemoryPage memoryEnabled={settings.memoryEnabled} onToggleMemory={handleToggleMemory} />
          )}
          {page === 'settings' && (
            <SettingsPage
              settings={settings}
              apiKey={apiKey}
              fallbackApiKey={fallbackApiKey}
              authUser={authState.user}
              authEnabled={authState.auth_enabled}
              onSetupAuth={() => setShowAuthSetup(true)}
              onLogout={async () => {
                await auraApi.authLogout().catch(() => {});
                setUserAuthToken('');
                setAuthState((prev) => ({ ...prev, authenticated: false, user: null }));
              }}
              onSave={handleSaveSettings}
              onSttStatusChange={(st) => setLocalSttStatus(st)}
              onSwitchToCompanion={() => handleSwitchViewMode('companion')}
              onRerunOnboarding={() => setShowOnboarding(true)}
            />
          )}
        </main>
      </div>

      <ApprovalDialog request={approvalRequest} />
    </div>
  );
}
