# AURA 3.5 — Ambient AI Companion

A lightweight, monochrome, desktop-native voice-first AI companion for Windows with continuous voice conversation, English & Telugu support, Microsoft OneDrive sync, dynamic permissions with legitimate Windows UAC elevation, multi-step task execution, and self-healing diagnostics.

---

## Core Features

1. **Floating Monochrome Desktop Companion** (`src/components/AmbientCompanion.jsx`, `src/components/AuraCharacter.jsx`)
   - Pure near-black minimal 2D aesthetic with live OS-locale weekday, date, and local time clock.
   - Lightweight 2D SVG character with 8 expressive states: `IDLE`, `LISTENING`, `THINKING`, `SPEAKING`, `EXECUTING`, `WAITING`, `ERROR`, `SUCCESS`.
   - Always-on-top floating Electron window with drag positioning, multi-monitor bounds restoration, resize, optional click-through mode, Start with Windows, and System Tray integration.
   - Global shortcuts:
     - `Ctrl+Shift+A` — Activate & listen
     - `Ctrl+Shift+H` — Hide / show companion
     - `Ctrl+Shift+X` — Independent Emergency STOP

2. **Always-Available Voice Engine** (`src/services/SpeechService.js`)
   - Continuous listening, real-time barge-in (stops speaking when you talk), echo guard, pause/resume, mute, and optional `"Hey Aura"` wake word.
   - Supports English (`en-US`), Indian English (`en-IN`), Telugu (`te-IN`), and auto-detect voice switching.

3. **Multilingual Engine (English + Telugu)** (`backend/multilingual.py`)
   - Understands Telugu script, romanized Telugu cues, and mixed-language commands such as `"Aura, open Chrome. Tarvatha naa project open cheyyi."`
   - Supports verbal approvals/denials/cancellations in English and Telugu (`yes`/`avunu`, `no`/`vaddu`, `cancel`/`aapu`).

4. **Microsoft OneDrive Cloud Memory** (`backend/onedrive_sync.py`)
   - OAuth 2.0 Device Code authentication (no passwords requested, minimum delegated scope `Files.ReadWrite.AppFolder offline_access User.Read`).
   - Local tokens encrypted with Windows DPAPI (`CryptProtectData`).
   - Provisions `OneDrive/Aura/` folders (`Memory/`, `ImportantInformation/`, `UserPreferences/`, `ProjectMemory/`, `Conversations/`, `Tasks/`, `Documents/`, `Backups/`, `Logs/`, `Configuration/`).
   - Offline change queue automatically syncs when connected.

5. **Dynamic Permissions & Windows UAC** (`backend/permissions.py`, `backend/device_control.py`)
   - `LEVEL 1: BASIC` (`READ`), `LEVEL 2: CONTROL`, `LEVEL 3: ELEVATED` (`ADMIN`).
   - Temporary scoped grants for Level 1/2; Level 3 administrator actions **never** pre-grant and always require explicit confirmation + legitimate Windows UAC (`Start-Process -Verb RunAs`).
   - Independent Emergency STOP works directly against `/api/control/stop`.

6. **Self-Healing & Diagnostics** (`backend/self_healing.py`, `electron/main.cjs`)
   - Independent Electron watchdog restarts the backend with exponential backoff if it exits unexpectedly.
   - Rotating redacted logs (`backend/data/aura.log`), SQLite reconnection, incident history, Git checkpoint status, and read-only error analysis.

---

## Quick Start

### Windows Desktop Installer (`.exe`)
See [docs/installation.md](docs/installation.md) for end-user install steps, data locations (`%APPDATA%\AURA\`), SmartScreen/UIPI notes, and building the NSIS/portable installer:
```powershell
.\scripts\fetch_python.ps1
.\scripts\install_deps.ps1
npm run dist
```

### Desktop App (Development)
```powershell
npm install
npm run desktop
```

### Web Development Mode
```powershell
backend\.venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
npm run dev
```

---

## Verification

```powershell
# Backend suite (16 tests)
backend\.venv\Scripts\python.exe backend\tests\test_api.py

# Production build
npm run build
```

---

## Architecture

```text
├── backend/
│   ├── ai_brain.py        # Multi-provider AI adapter, fallback, bilingual router
│   ├── db.py              # SQLite persistence (WAL mode)
│   ├── device_control.py  # 26 Windows tools + Emergency STOP
│   ├── main.py            # FastAPI v3.5.0 server
│   ├── multilingual.py    # English / Telugu / mixed-language parser
│   ├── onedrive_sync.py   # OAuth 2.0 Device Code + Graph sync + DPAPI tokens
│   ├── permissions.py     # Dynamic scoped grants + Windows UAC launcher
│   ├── self_healing.py    # Health checks, redacted logging, recovery, analyzer
│   └── tests/test_api.py  # 16 automated verification tests
├── electron/
│   ├── main.cjs           # Floating companion shell, tray, shortcuts, watchdog
│   └── preload.cjs        # Context-isolated IPC bridge
└── src/
    ├── components/
    │   ├── AmbientCompanion.jsx
    │   ├── ApprovalDialog.jsx
    │   └── AuraCharacter.jsx
    ├── pages/             # Home, Conversations, Tasks, Device Control, Memory, Settings
    └── services/          # AuraApi.js, SpeechService.js, TaskRunner.js
```
