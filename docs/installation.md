# Installing & Building AURA for Windows

## Installing (End User)
1. Run `AURA-<version>-x64.exe` (NSIS per-user installer — **no administrator permission required**).
2. If Windows shows a **SmartScreen** warning ("Windows protected your PC"), click **More info → Run anyway**. This happens because personal/unsigned builds do not carry a paid Authenticode certificate (`AURA_SIGN=1` enables optional code signing at build time).
3. On first launch, review and acknowledge the **Onboarding & Permissions** screen.

## Data Locations (Packaged Mode)
AURA never writes next to the `.exe`. All user state lives under `%APPDATA%\AURA\`:
- **Database**: `%APPDATA%\AURA\aura.db` (SQLite WAL mode)
- **Logs**: `%APPDATA%\AURA\logs\aura.log`
- **Artifacts & screenshots**: `%APPDATA%\AURA\artifacts\`
- **Onboarding marker**: `%APPDATA%\AURA\.first-run-complete`
- **Window state**: `%APPDATA%\AURA\companion-state.json`

## Running as Administrator (Dual Start Menu Shortcuts & Windows UIPI)
The NSIS installer creates two Start Menu shortcuts while keeping the executable manifest `asInvoker`:
1. **AURA** — Normal, non-elevated launch (default, recommended).
2. **AURA (Administrator)** — Same executable with the Windows `runas` shell-link flag (`SLDF_RUNAS_USER`), prompting UAC each time it launches.

Windows **UIPI (User Interface Privilege Isolation)** blocks standard apps from sending input to or controlling elevated windows (e.g., an admin terminal or Task Manager). Use **AURA (Administrator)** only when you need that.

**Autostart caveat:** Start-with-Windows uses `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, which **always launches non-elevated** (Windows does not auto-elevate `HKCU Run` entries). To switch to elevated mode, quit AURA and reopen it via **AURA (Administrator)**.

ADMIN-tool confirmation dialogs stay **ON** even in elevated mode unless you explicitly enable `skipAdminConfirmationsInElevated` in Settings (behind a warning prompt). Every tool call records `elevated` (`0`/`1`) in `audit_logs`.

## Uninstall
Uninstall from **Windows Settings → Apps → Installed apps → AURA**. By default, `%APPDATA%\AURA\` is **kept** so your memories, tasks, and conversations are preserved; delete that folder manually if you want a full wipe.

## Windows Defender Exclusions (Optional Manual Step)
AURA **never** modifies Windows Defender exclusions or firewall rules automatically. If Defender flags or slows the local Python runtime and you trust the build, you may manually add an exclusion under **Windows Security → Virus & threat protection → Manage settings → Exclusions**.

## Building the Installer (Developer)
```powershell
# 1. Fetch relocatable Windows embeddable Python into resources/python/
.\scripts\fetch_python.ps1

# 2. Vendor minimal backend deps into resources/python/Lib/site-packages
.\scripts\install_deps.ps1

# 3. Verify bundled runtime
.\resources\python\python.exe -c "import fastapi,uvicorn,httpx,psutil; print('OK')"

# 4. Generate icon & build NSIS installer (+ optional portable)
npm run prebuild:icon
npm run dist
# or single portable exe:
npm run dist:portable
```

Code signing is opt-in: set `$env:AURA_SIGN="1"` with your signing certificate env vars before running `npm run dist`.

## Local Offline STT (Voice inside Packaged Electron)
Chrome uses the Web Speech API directly. Packaged Electron builds often lack Google speech recognition keys, so AURA supports an optional local offline STT adapter (`backend/stt.py`) using `faster-whisper` (int8 CPU) or `vosk`:
- Install optional dependency: `.\scripts\install_deps.ps1 -IncludeLocalStt`
- Fetch a multilingual model (`tiny`, `base`, or `small`) with explicit consent via **Settings → Voice → Fetch model** or `.\scripts\fetch_stt_model.ps1 -ModelSize base` (stored in `%APPDATA%\AURA\stt_models\faster-whisper-<size>`; auto-download is disabled by default).
- In **Settings → Voice**, set **Speech-to-text engine** to **Auto** or **Local Offline STT**.

## Packaging Smoke Check
```powershell
.\scripts\smoke_packaged.ps1
# Also boot the bundled Python runtime + uvicorn against a temp AURA_DATA_DIR and check /api/health:
.\scripts\smoke_packaged.ps1 -BootBackend
```
*(Verifies `dist/index.html`, `build/icon.ico`, `build/installer.nsh`, `electron-builder.yml`, `backend/eval_data.json`, bundled Python imports, optional live `/api/health` boot, and `release/AURA-*.exe`.)*

## Troubleshooting
- **`ERROR: Can not combine '--user' and '--target'`** when running `install_deps.ps1`: caused by `PIP_USER=1` or a user `pip.ini` containing `install.user=yes`. `scripts/install_deps.ps1` now clears `PIP_USER`, sets `PIP_CONFIG_FILE=NUL`, and passes `--isolated --no-user` to every `pip install --target` invocation.
- **Host Python ABI mismatch:** `scripts/install_deps.ps1` pins `--platform win_amd64 --python-version 3.12 --only-binary=:all:` so host Python versions (e.g., 3.9 or 3.14) do not vendor incompatible binary wheels into the bundled 3.12 runtime.

For local development, keep using `npm run desktop` (uses `backend\.venv\Scripts\python.exe` and `backend/data/` unchanged).
