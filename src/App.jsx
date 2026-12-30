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
} from 'lucide-react';
import { auraApi } from './services/AuraApi';
import { speechService } from './services/SpeechService';
import { taskRunner } from './services/TaskRunner';

import HomePage from './pages/HomePage';
import ConversationsPage from './pages/ConversationsPage';
import TasksPage from './pages/TasksPage';
import DeviceControlPage from './pages/DeviceControlPage';
import MemoryPage from './pages/MemoryPage';
import SettingsPage from './pages/SettingsPage';
import ApprovalDialog from './components/ApprovalDialog';

const DEFAULT_SETTINGS = {
  theme: 'dark',
  voiceEnabled: true,
  voiceName: '',
  voiceRate: 1.0,
  voiceVolume: 1.0,
  voicePitch: 1.0,
  continuousConversation: true,
  wakeWordEnabled: false,
  memoryEnabled: true,
  provider: 'builtin',
  model: 'aura-local',
  fallbackProvider: 'builtin',
  fallbackModel: 'aura-local',
  ollamaUrl: 'http://localhost:11434',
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
  const [page, setPage] = useState('home');
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [apiKey, setApiKey] = useState(() => {
    try {
      return localStorage.getItem('aura_api_key') || '';
    } catch (_e) {
      return '';
    }
  });

  const [conversationId, setConversationId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [backendOnline, setBackendOnline] = useState(true);

  const [isListening, setIsListening] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [isThinking, setIsThinking] = useState(false);
  const [isExecuting, setIsExecuting] = useState(false);
  const [interimTranscript, setInterimTranscript] = useState('');

  const [activeTask, setActiveTask] = useState(null);
  const [approvalRequest, setApprovalRequest] = useState(null);

  const messagesRef = useRef(messages);
  const convIdRef = useRef(conversationId);
  const settingsRef = useRef(settings);
  const apiKeyRef = useRef(apiKey);

  messagesRef.current = messages;
  convIdRef.current = conversationId;
  settingsRef.current = settings;
  apiKeyRef.current = apiKey;

  const isDesktop = typeof window !== 'undefined' && Boolean(window.auraDesktop?.isDesktop);

  // Derived assistant status
  const assistantState = isExecuting
    ? 'executing'
    : isThinking
    ? 'thinking'
    : isSpeaking
    ? 'speaking'
    : isListening
    ? 'listening'
    : 'idle';

  // Apply theme
  useEffect(() => {
    document.documentElement.setAttribute('data-theme', settings.theme || 'dark');
  }, [settings.theme]);

  // Apply speech settings
  useEffect(() => {
    speechService.applyConfig(settings);
  }, [settings]);

  // Load persisted settings from backend + periodic health check
  useEffect(() => {
    auraApi
      .getSettings()
      .then((d) => {
        if (d.settings) setSettings((prev) => ({ ...prev, ...d.settings }));
        setBackendOnline(true);
      })
      .catch(() => setBackendOnline(false));

    const timer = setInterval(() => {
      auraApi
        .health()
        .then(() => setBackendOnline(true))
        .catch(() => setBackendOnline(false));
    }, 10000);

    return () => clearInterval(timer);
  }, []);

  // Wire voice engine & task runner callbacks
  useEffect(() => {
    speechService.onListeningChange = (val) => setIsListening(val);
    speechService.onSpeakingChange = (val) => setIsSpeaking(val);
    speechService.onInterimTranscript = (txt) => setInterimTranscript(txt);
    speechService.onWakeWord = () => {
      speechService.speak("Yes? I'm listening.");
    };
    speechService.onFinalTranscript = (text) => {
      setInterimTranscript('');
      handleSendMessage(text);
    };

    taskRunner.onTaskUpdate = (task) => {
      setActiveTask(task);
      setIsExecuting(task.status === 'running' || task.status === 'waiting_approval');
    };
    taskRunner.onRequireApproval = (req) => setApprovalRequest(req);

    return () => {
      speechService.stopListening();
      speechService.stopSpeaking();
    };
  }, []);

  const appendAssistantReply = (text) => {
    setMessages((prev) => [...prev, { id: `a_${Date.now()}`, role: 'assistant', content: text }]);
    speechService.speak(text);
  };

  const handleSendMessage = async (text) => {
    const clean = text.trim();
    if (!clean) return;

    const userMsg = { id: `u_${Date.now()}`, role: 'user', content: clean };
    const nextHistory = [...messagesRef.current, userMsg];
    setMessages(nextHistory);
    setIsThinking(true);

    try {
      const s = settingsRef.current;
      const res = await auraApi.chat({
        conversationId: convIdRef.current,
        messages: nextHistory.slice(-12).map((m) => ({ role: m.role, content: m.content })),
        provider: s.provider,
        apiKey: apiKeyRef.current || undefined,
        model: s.model,
        fallbackProvider: s.fallbackProvider,
        fallbackModel: s.fallbackModel,
        ollamaUrl: s.ollamaUrl,
      });

      setBackendOnline(true);
      if (res.conversationId) setConversationId(res.conversationId);
      setIsThinking(false);

      if ((res.mode === 'tool' || res.mode === 'task') && Array.isArray(res.steps) && res.steps.length > 0) {
        const outcome = await taskRunner.runSteps(clean, res.steps, 'router');
        appendAssistantReply(outcome.spoken || res.content);
      } else {
        appendAssistantReply(res.content);
      }
    } catch (_err) {
      setBackendOnline(false);
      setIsThinking(false);
      appendAssistantReply("I can't reach my backend service right now. Check Device Control health diagnostics.");
    }
  };

  const handleRunGoal = async (goalText) => {
    setIsThinking(true);
    try {
      const s = settingsRef.current;
      const plan = await auraApi.planTask({
        task: goalText,
        provider: s.provider,
        apiKey: apiKeyRef.current || undefined,
        model: s.model,
        ollamaUrl: s.ollamaUrl,
      });
      setIsThinking(false);
      const outcome = await taskRunner.runSteps(goalText, plan.steps || [], plan.planner || 'router');
      appendAssistantReply(outcome.spoken);
      return outcome;
    } catch (err) {
      setIsThinking(false);
      const msg = `Could not run task: ${err.message}`;
      appendAssistantReply(msg);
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
    speechService.speak(outcome.spoken);
    return outcome;
  };

  const handleStopAll = async () => {
    speechService.stopSpeaking();
    await taskRunner.stopAll();
    setIsThinking(false);
    setIsExecuting(false);
    setApprovalRequest(null);
  };

  const handleSaveSettings = async (nextSettings, nextApiKey) => {
    setSettings(nextSettings);
    setApiKey(nextApiKey);
    try {
      localStorage.setItem('aura_api_key', nextApiKey || '');
    } catch (_e) {}
    try {
      const saved = await auraApi.updateSettings(nextSettings);
      if (saved.settings) setSettings((prev) => ({ ...prev, ...saved.settings }));
    } catch (_e) {}
  };

  const handleToggleTheme = async () => {
    const nextTheme = settings.theme === 'dark' ? 'light' : 'dark';
    const next = { ...settings, theme: nextTheme };
    setSettings(next);
    await auraApi.updateSettings({ theme: nextTheme }).catch(() => {});
  };

  const handleToggleMemory = async () => {
    const nextVal = !settings.memoryEnabled;
    const next = { ...settings, memoryEnabled: nextVal };
    setSettings(next);
    await auraApi.updateSettings({ memoryEnabled: nextVal }).catch(() => {});
  };

  const handleNewConversation = () => {
    setConversationId(null);
    setMessages([]);
    setPage('home');
  };

  const handleOpenConversation = (id, msgs) => {
    setConversationId(id);
    setMessages(
      (msgs || []).map((m) => ({
        id: m.id,
        role: m.role,
        content: m.content,
      }))
    );
    setPage('home');
  };

  const handleApprove = () => {
    if (approvalRequest?.onApprove) approvalRequest.onApprove();
    setApprovalRequest(null);
  };

  const handleDeny = () => {
    if (approvalRequest?.onDeny) approvalRequest.onDeny();
    setApprovalRequest(null);
  };

  return (
    <div className="app-shell">
      {/* Simple Sidebar */}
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
          <div className="row" style={{ padding: '0 8px' }}>
            <span className={`status-dot ${backendOnline ? 'online' : 'error'}`} />
            <span className="muted sidebar-footer-text">
              {backendOnline ? 'Service connected' : 'Service offline'}
            </span>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="main-area">
        <header className="topbar">
          <div className="row">
            <span style={{ fontWeight: 600 }}>
              {NAV_ITEMS.find((n) => n.id === page)?.label || 'Home'}
            </span>
          </div>
          <div className="topbar-controls">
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
              assistantState={assistantState}
              isListening={isListening}
              interimTranscript={interimTranscript}
              onToggleMic={() => speechService.toggleListening()}
              onSendMessage={handleSendMessage}
              onStopAll={handleStopAll}
              onClearChat={handleNewConversation}
            />
          )}
          {page === 'conversations' && (
            <ConversationsPage
              activeConversationId={conversationId}
              onOpenConversation={handleOpenConversation}
              onNewConversation={handleNewConversation}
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
            <SettingsPage settings={settings} apiKey={apiKey} onSave={handleSaveSettings} />
          )}
        </main>
      </div>

      <ApprovalDialog request={approvalRequest} />
    </div>
  );
}
