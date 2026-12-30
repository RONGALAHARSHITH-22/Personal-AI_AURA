# AURA — Autonomous Voice-First Personal AI Desktop Assistant

A lightweight, flat 2D, voice-first personal AI desktop assistant with permission-gated Windows device control, multi-step task planning, SQLite-backed memory, and self-healing diagnostics.

---

## Core Features

1. **Clean Flat 2D Interface**
   - Light and dark themes, subtle borders, minimal motion, zero 3D overhead.
   - Six-section sidebar: **Home**, **Conversations**, **Tasks**, **Device Control**, **Memory**, **Settings**.
   - Voice-first Home screen with central microphone ring, live status indicator, transcript, text input, and quick Stop control.

2. **Voice-First Conversation Engine** (`src/services/SpeechService.js`)
   - Speech-to-text and natural text-to-speech with automatic spoken replies.
   - Instant voice interruption when you start speaking while Aura talks.
   - Optional continuous conversation loop and configurable `"Hey Aura"` wake word (never listens silently when turned off).
   - Configurable voice, speaking speed, and volume.

3. **Permission-Gated Windows Device Control** (`backend/device_control.py`)
   - **READ**: System diagnostics, battery status, open windows, top processes, file search, Desktop cleanup preview, clipboard read.
   - **CONTROL**: Launch apps (Chrome, Spotify, Antigravity, VS Code, Task Manager, Notepad, etc.), open websites (YouTube, GitHub, Gmail), focus/minimize windows, volume/media keys, create Desktop folders, take screenshots, clipboard write.
   - **ADMIN** (always requires explicit user approval): Force-close apps, organize Desktop files, keyboard/mouse automation, lock screen, PowerShell command execution.
   - **Emergency STOP** (`POST /api/control/stop`) immediately halts active automation.

4. **Autonomous Multi-Step Task Execution** (`src/services/TaskRunner.js`, `backend/ai_brain.py`)
   - Structured routing and optional LLM planning (Gemini, OpenAI, Anthropic, OpenRouter, Ollama) with automatic provider fallback.
   - Step-by-step tracking, approval pauses for ADMIN actions, execution history persisted in SQLite, and spoken completion summaries.

5. **Self-Healing & Diagnostics** (`backend/self_healing.py`, `electron/main.cjs`)
   - Periodic health checks for backend, SQLite database, CPU/RAM resources, and configured AI provider.
   - Automatic SQLite reconnection, rotating redacted logs (`backend/data/aura.log`), and persistent incident history.
   - Read-only error analyzer summarizing recurring issues and safe fix suggestions with Git checkpoint reporting (never auto-rewrites production code).
   - Electron desktop watchdog automatically restarts the backend if it exits unexpectedly.

6. **Persistent Memory** (`backend/db.py`)
   - SQLite storage (`backend/data/aura.db`) for conversations, messages, memories, tasks, audit logs, incidents, and non-secret settings.
   - View, search, add, edit, delete, or disable memory anytime. API keys are kept strictly in local browser storage and never logged or echoed back by the backend.

---

## Quick Start

### Desktop App (Electron)
```powershell
npm install
npm run desktop
```
- Global shortcut: `Ctrl+Shift+A` to show or hide AURA.
- The desktop shell automatically starts the FastAPI backend on `127.0.0.1:8000` with a per-launch session token (`X-AURA-Token`).

### Web Development Mode
Backend:
```powershell
backend\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```
Frontend:
```powershell
npm run dev
```

---

## Testing & Verification

### Backend Tests
```powershell
backend\.venv\Scripts\python.exe backend\tests\test_api.py
```

### Frontend Production Build
```powershell
npm run build
```

---

## Architecture

```text
├── backend/
│   ├── ai_brain.py        # Multi-provider AI adapter, fallback, and intent router
│   ├── db.py              # SQLite persistence (conversations, memory, tasks, audit, incidents, settings)
│   ├── device_control.py  # READ / CONTROL / ADMIN Windows automation + emergency STOP
│   ├── main.py            # FastAPI v3.0.0 server
│   ├── self_healing.py    # Health checks, redacted logging, recovery, error analyzer
│   └── tests/test_api.py  # Automated backend verification suite
├── electron/
│   ├── main.cjs           # Desktop shell, tray, global shortcut, backend watchdog
│   └── preload.cjs        # Context-isolated IPC bridge
├── src/
│   ├── components/
│   │   └── ApprovalDialog.jsx
│   ├── pages/
│   │   ├── ConversationsPage.jsx
│   │   ├── DeviceControlPage.jsx
│   │   ├── HomePage.jsx
│   │   ├── MemoryPage.jsx
│   │   ├── SettingsPage.jsx
│   │   └── TasksPage.jsx
│   ├── services/
│   │   ├── AuraApi.js
│   │   ├── SpeechService.js
│   │   └── TaskRunner.js
│   ├── App.jsx
│   ├── index.css
│   └── main.jsx
└── package.json
```
