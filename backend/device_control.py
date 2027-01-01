"""Windows device-control service with READ / CONTROL / ADMIN permission levels and emergency stop."""

import ctypes
from ctypes import wintypes
import os
import platform
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import psutil
except ImportError:
    psutil = None

IS_WINDOWS = platform.system().lower() == "windows"
_ENV_DATA_DIR = os.environ.get("AURA_DATA_DIR", "").strip()
ARTIFACTS_DIR = Path(
    os.environ.get(
        "AURA_ARTIFACTS_DIR",
        (Path(_ENV_DATA_DIR) / "artifacts") if _ENV_DATA_DIR else (Path(__file__).resolve().parent.parent / "artifacts"),
    )
).resolve()

# Emergency STOP event checked before every operation and multi-step stage
EMERGENCY_STOP = threading.Event()


def trigger_emergency_stop() -> Dict[str, Any]:
    EMERGENCY_STOP.set()
    return {"stopped": True, "timestamp": time.time()}


def reset_emergency_stop() -> Dict[str, Any]:
    EMERGENCY_STOP.clear()
    return {"stopped": False, "timestamp": time.time()}


def is_stopped() -> bool:
    return EMERGENCY_STOP.is_set()


# Three-level permission model: READ | CONTROL | ADMIN
# requiresConfirmation governs backend enforcement unless user explicitly approves.
TOOL_REGISTRY: Dict[str, Dict[str, Any]] = {
    # READ
    "system_diagnostics": {
        "description": "Read CPU, memory, disk, battery, and OS telemetry.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {},
    },
    "get_battery": {
        "description": "Read current battery percentage and charging status.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {},
    },
    "list_windows": {
        "description": "List visible desktop windows with titles and PIDs.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {},
    },
    "get_processes": {
        "description": "List top running processes by CPU/memory usage.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {"limit": "int"},
    },
    "list_directory": {
        "description": "List files and folders inside a directory.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {"path": "string"},
    },
    "find_files": {
        "description": "Search for files by name inside Downloads, Desktop, Documents, or a specified folder.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {"query": "string", "folder": "downloads|desktop|documents|path"},
    },
    "get_clipboard": {
        "description": "Read plain-text content from the clipboard.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {},
    },
    "organize_desktop_preview": {
        "description": "Preview how Desktop files would be grouped into category folders without moving anything.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {},
    },
    "calculate": {
        "description": "Evaluate a safe arithmetic expression.",
        "permission": "READ",
        "tier": 1,
        "requiresConfirmation": False,
        "params": {"expr": "string"},
    },
    # CONTROL
    "open_application": {
        "description": "Launch an installed desktop app (Chrome, Spotify, Antigravity, VS Code, Task Manager, Notepad, etc.).",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"app": "string", "args": "list[string]"},
    },
    "open_website": {
        "description": "Open a known site name (YouTube, GitHub, Gmail) or safe HTTP/HTTPS URL in the browser.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"url": "string"},
    },
    "focus_window": {
        "description": "Switch focus to a visible window matching title text.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"title": "string"},
    },
    "minimize_window": {
        "description": "Minimize a visible window matching title text.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"title": "string"},
    },
    "media_control": {
        "description": "Control volume or media playback: volume_up, volume_down, mute, play_pause, next, prev.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"action": "string", "steps": "int"},
    },
    "create_folder": {
        "description": "Create a new folder on Desktop or inside an allowed user directory.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"name": "string", "location": "desktop|documents|downloads|path"},
    },
    "create_file": {
        "description": "Create a text file inside the AURA artifacts workspace.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": True,
        "params": {"filename": "string", "content": "string"},
    },
    "open_path": {
        "description": "Open a local file or folder in File Explorer.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"path": "string"},
    },
    "set_clipboard": {
        "description": "Copy text to the clipboard.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"text": "string"},
    },
    "take_screenshot": {
        "description": "Capture the current screen to artifacts/screenshots/.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"filename": "string"},
    },
    "browser_open": {
        "description": "Open an HTTP/HTTPS URL in the default browser.",
        "permission": "CONTROL",
        "tier": 2,
        "requiresConfirmation": False,
        "params": {"url": "string"},
    },
    # ADMIN (always requires explicit confirmation)
    "close_application": {
        "description": "Force-close a running application process by name.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {"processName": "string"},
    },
    "organize_desktop": {
        "description": "Move loose Desktop files into Images, Documents, Archives, Audio, Video, Code, and Other folders.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {},
    },
    "keyboard_action": {
        "description": "Send keyboard text or hotkey input to the active window.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {"keys": "string"},
    },
    "mouse_action": {
        "description": "Move or click the mouse at screen coordinates.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {"action": "move|click|double_click|right_click", "x": "int", "y": "int"},
    },
    "lock_screen": {
        "description": "Lock the Windows workstation.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {},
    },
    "run_command": {
        "description": "Run a PowerShell command after explicit user approval.",
        "permission": "ADMIN",
        "tier": 3,
        "requiresConfirmation": True,
        "params": {"command": "string"},
    },
}

WEBSITE_SHORTCUTS: Dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "spotify web": "https://open.spotify.com",
    "docs": "http://127.0.0.1:8000/docs",
}

APP_ALIASES: Dict[str, List[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["wt.exe", "powershell.exe"],
    "windows terminal": ["wt.exe", "powershell.exe"],
    "paint": ["mspaint.exe"],
    "task manager": ["taskmgr.exe"],
    "settings": ["ms-settings:"],
    "chrome": [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "google chrome": [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        "msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "vscode": [
        "code.cmd",
        "code",
        str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
    ],
    "vs code": [
        "code.cmd",
        "code",
        str(Path.home() / r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
    ],
    "antigravity": [
        "antigravity.cmd",
        "antigravity",
        "agy.cmd",
        "agy",
        str(Path.home() / r"AppData\Local\Programs\Antigravity\Antigravity.exe"),
    ],
    "spotify": [
        "spotify.exe",
        str(Path.home() / r"AppData\Roaming\Spotify\Spotify.exe"),
    ],
    "discord": [
        str(Path.home() / r"AppData\Local\Discord\Update.exe"),
    ],
}

VK_MEDIA_CODES = {
    "volume_mute": 0xAD,
    "mute": 0xAD,
    "unmute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "next": 0xB0,
    "prev": 0xB1,
    "stop": 0xB2,
    "play_pause": 0xB3,
}

CATEGORY_MAP = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".csv", ".xlsx", ".pptx"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
    "Video": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
    "Code": {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".json", ".yaml", ".yml"},
    "Installers": {".exe", ".msi"},
}


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def get_battery_status() -> Optional[Dict[str, Any]]:
    if not IS_WINDOWS:
        return None
    try:
        status = _SystemPowerStatus()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            pct = None if status.BatteryLifePercent == 255 else int(status.BatteryLifePercent)
            return {
                "percent": pct,
                "pluggedIn": status.ACLineStatus == 1,
            }
    except Exception:
        return None
    return None


def get_system_telemetry() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "os": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "processor": platform.processor(),
        "uptime": int(time.time()),
        "cpuPercent": 0,
        "memory": {"totalMB": 0, "availableMB": 0, "percentUsed": 0},
        "disk": {},
        "battery": get_battery_status(),
    }

    if psutil:
        try:
            info["cpuPercent"] = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory()
            info["memory"] = {
                "totalMB": round(mem.total / (1024 * 1024)),
                "availableMB": round(mem.available / (1024 * 1024)),
                "percentUsed": mem.percent,
            }
            du = psutil.disk_usage("C:\\" if IS_WINDOWS else "/")
            info["disk"] = {
                "totalGB": round(du.total / (1024 ** 3), 1),
                "freeGB": round(du.free / (1024 ** 3), 1),
                "percentUsed": du.percent,
            }
        except Exception as e:
            info["telemetryError"] = str(e)
    else:
        try:
            usage = shutil.disk_usage("C:\\" if IS_WINDOWS else "/")
            info["disk"] = {
                "totalGB": round(usage.total / (1024 ** 3), 1),
                "freeGB": round(usage.free / (1024 ** 3), 1),
                "percentUsed": round((usage.used / usage.total) * 100, 1),
            }
        except Exception:
            pass
    return info


def get_top_processes(limit: int = 12) -> Dict[str, Any]:
    if not psutil:
        return {"status": "UNAVAILABLE", "processes": []}
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        try:
            info = p.info
            procs.append({
                "pid": info["pid"],
                "name": info["name"] or "unknown",
                "cpuPercent": round(float(info["cpu_percent"] or 0), 1),
                "memoryPercent": round(float(info["memory_percent"] or 0), 2),
            })
        except Exception:
            continue
    procs.sort(key=lambda x: (x["memoryPercent"], x["cpuPercent"]), reverse=True)
    return {"status": "OK", "count": len(procs), "processes": procs[:max(1, min(30, int(limit)))]}


def list_visible_windows() -> List[Dict[str, Any]]:
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    windows: List[Dict[str, Any]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value.strip()
        if title:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            windows.append({"hwnd": int(hwnd), "pid": int(pid.value), "title": title})
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return windows


def _find_window_by_title(title_query: str) -> Optional[Dict[str, Any]]:
    q = title_query.strip().lower()
    if not q:
        return None
    for win in list_visible_windows():
        if q in win["title"].lower():
            return win
    return None


def focus_window_by_title(title_query: str) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Window focus is only supported on Windows."}
    win = _find_window_by_title(title_query)
    if not win:
        return {"status": "NOT_FOUND", "error": f"No visible window matching '{title_query}'."}
    user32 = ctypes.windll.user32
    hwnd = win["hwnd"]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return {"status": "FOCUSED", "window": win}


def minimize_window_by_title(title_query: str) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Window minimize is only supported on Windows."}
    win = _find_window_by_title(title_query)
    if not win:
        return {"status": "NOT_FOUND", "error": f"No visible window matching '{title_query}'."}
    ctypes.windll.user32.ShowWindow(win["hwnd"], 6)  # SW_MINIMIZE
    return {"status": "MINIMIZED", "window": win}


def control_media_or_volume(action: str, steps: int = 2) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Media key simulation is only supported on Windows."}
    act = action.strip().lower().replace("-", "_").replace(" ", "_")
    vk = VK_MEDIA_CODES.get(act)
    if vk is None:
        return {"status": "INVALID_ACTION", "error": f"Unknown media action '{action}'."}
    repeat = max(1, min(10, int(steps))) if act in ("volume_up", "volume_down") else 1
    user32 = ctypes.windll.user32
    for _ in range(repeat):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 0x0002, 0)
    return {"status": "EXECUTED", "action": act, "steps": repeat}


def _resolve_app_target(app_name: str) -> Optional[str]:
    key = app_name.strip().lower()
    candidates = APP_ALIASES.get(key, [app_name.strip()])
    for cand in candidates:
        if cand.startswith("ms-"):
            return cand
        if os.path.isabs(cand) and os.path.exists(cand):
            return cand
        found = shutil.which(cand)
        if found:
            return found

    if IS_WINDOWS:
        start_dirs = [
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
            Path.home() / r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs",
        ]
        for root in start_dirs:
            if not root.exists():
                continue
            for item in root.rglob("*.lnk"):
                if key in item.stem.lower():
                    return str(item)
    return None


def launch_application(app_name: str, args: Optional[List[str]] = None) -> Dict[str, Any]:
    target = _resolve_app_target(app_name)
    if not target:
        return {"status": "NOT_FOUND", "error": f"Could not find application '{app_name}'."}
    if target.startswith("ms-") or target.lower().endswith(".lnk"):
        if IS_WINDOWS:
            os.startfile(target)  # type: ignore[attr-defined]
            return {"status": "LAUNCHED", "app": app_name, "target": target}
    proc = subprocess.Popen([target] + (args or []), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"status": "LAUNCHED", "app": app_name, "target": target, "pid": proc.pid}


def terminate_application(process_name: str) -> Dict[str, Any]:
    name = str(process_name).strip()
    if not name:
        return {"status": "INVALID", "error": "Process name or PID is required."}
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Process termination only implemented for Windows."}
    if name.isdigit():
        res = subprocess.run(["taskkill", "/PID", name, "/F"], capture_output=True, text=True, timeout=10)
        return {
            "status": "TERMINATED" if res.returncode == 0 else "FAILED",
            "pid": int(name),
            "stdout": res.stdout.strip(),
            "stderr": res.stderr.strip(),
        }
    if not name.lower().endswith(".exe"):
        name = f"{name}.exe"
    res = subprocess.run(["taskkill", "/IM", name, "/F"], capture_output=True, text=True, timeout=10)
    return {
        "status": "TERMINATED" if res.returncode == 0 else "FAILED",
        "processName": name,
        "stdout": res.stdout.strip(),
        "stderr": res.stderr.strip(),
    }


def _resolve_folder(location: Optional[str]) -> Path:
    loc = (location or "desktop").strip().lower()
    if loc == "desktop":
        return Path.home() / "Desktop"
    if loc == "downloads":
        return Path.home() / "Downloads"
    if loc == "documents":
        return Path.home() / "Documents"
    return Path(location).expanduser()


def list_directory_entries(path_str: Optional[str] = None) -> Dict[str, Any]:
    target = _resolve_folder(path_str) if path_str else Path.home()
    if not target.exists():
        return {"status": "NOT_FOUND", "error": f"Directory '{target}' does not exist."}
    if not target.is_dir():
        return {"status": "NOT_DIR", "error": f"'{target}' is not a directory."}
    entries = []
    for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:60]:
        entries.append({
            "name": item.name,
            "type": "dir" if item.is_dir() else "file",
            "sizeBytes": item.stat().st_size if item.is_file() else None,
        })
    return {"status": "OK", "path": str(target), "count": len(entries), "entries": entries}


def find_files_in_folder(query: str, folder: str = "downloads") -> Dict[str, Any]:
    q = query.strip().lower()
    base = _resolve_folder(folder)
    if not base.exists():
        return {"status": "NOT_FOUND", "error": f"Folder '{base}' does not exist."}
    matches = []
    for root, dirs, files in os.walk(base):
        if is_stopped():
            return {"status": "STOPPED", "matches": matches}
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for fname in files:
            if not q or q in fname.lower():
                fpath = Path(root) / fname
                try:
                    size = fpath.stat().st_size
                except OSError:
                    size = None
                matches.append({"name": fname, "path": str(fpath), "sizeBytes": size})
                if len(matches) >= 30:
                    return {"status": "OK", "folder": str(base), "query": query, "count": len(matches), "matches": matches}
    return {"status": "OK", "folder": str(base), "query": query, "count": len(matches), "matches": matches}


def create_folder_safe(name: str, location: str = "desktop") -> Dict[str, Any]:
    clean_name = "".join(c for c in name.strip() if c not in '<>:"/\\|?*').strip()
    if not clean_name:
        return {"status": "INVALID", "error": "A valid folder name is required."}
    base = _resolve_folder(location)
    base.mkdir(parents=True, exist_ok=True)
    target = base / clean_name
    target.mkdir(parents=True, exist_ok=True)
    return {"status": "CREATED", "path": str(target), "name": clean_name}


def _classify_extension(ext: str) -> str:
    ext = ext.lower()
    for category, exts in CATEGORY_MAP.items():
        if ext in exts:
            return category
    return "Other"


def plan_desktop_organization() -> Dict[str, Any]:
    desktop = Path.home() / "Desktop"
    if not desktop.exists():
        return {"status": "NOT_FOUND", "error": "Desktop folder not found.", "moves": []}
    moves = []
    for item in desktop.iterdir():
        if item.is_file() and item.suffix.lower() != ".lnk" and item.name.lower() != "desktop.ini":
            cat = _classify_extension(item.suffix)
            moves.append({"file": item.name, "from": str(item), "category": cat, "to": str(desktop / cat / item.name)})
    return {"status": "PREVIEW", "desktop": str(desktop), "count": len(moves), "moves": moves[:50]}


def execute_desktop_organization() -> Dict[str, Any]:
    preview = plan_desktop_organization()
    if preview["status"] != "PREVIEW":
        return preview
    desktop = Path(preview["desktop"])
    moved = []
    skipped = []
    for m in preview["moves"]:
        if is_stopped():
            return {"status": "STOPPED", "moved": moved, "skipped": skipped}
        src = Path(m["from"])
        dest_dir = desktop / m["category"]
        dest_dir.mkdir(exist_ok=True)
        dest = dest_dir / src.name
        if dest.exists():
            skipped.append({"file": src.name, "reason": "target already exists"})
            continue
        shutil.move(str(src), str(dest))
        moved.append({"file": src.name, "to": str(dest)})
    return {"status": "ORGANIZED", "movedCount": len(moved), "skippedCount": len(skipped), "moved": moved[:40], "skipped": skipped[:20]}


def open_local_path(path_str: str) -> Dict[str, Any]:
    target = Path(path_str).expanduser()
    if not target.exists():
        return {"status": "NOT_FOUND", "error": f"Path '{target}' does not exist."}
    if IS_WINDOWS:
        os.startfile(str(target))  # type: ignore[attr-defined]
        return {"status": "OPENED", "path": str(target)}
    return {"status": "UNSUPPORTED", "error": "open_path is only implemented for Windows."}


def read_clipboard_text() -> Dict[str, Any]:
    if IS_WINDOWS:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {"status": "OK", "text": res.stdout}
    return {"status": "UNSUPPORTED", "error": "Clipboard access only implemented for Windows."}


def write_clipboard_text(text: str) -> Dict[str, Any]:
    if IS_WINDOWS:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $input"],
            input=text,
            text=True,
            capture_output=True,
            timeout=5,
        )
        return {"status": "COPIED", "length": len(text)}
    return {"status": "UNSUPPORTED", "error": "Clipboard access only implemented for Windows."}


def capture_screenshot(filename: Optional[str] = None) -> Dict[str, Any]:
    out_dir = ARTIFACTS_DIR / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(filename) if filename else f"aura_screen_{int(time.time())}.png"
    if not safe_name.lower().endswith(".png"):
        safe_name += ".png"
    out_path = out_dir / safe_name

    if IS_WINDOWS:
        # Pass output path via environment variable to avoid PowerShell string interpolation
        env = {**os.environ, "AURA_SCREENSHOT_PATH": str(out_path)}
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height; "
            "$graphics = [System.Drawing.Graphics]::FromImage($bmp); "
            "$graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size); "
            "$bmp.Save($env:AURA_SCREENSHOT_PATH, [System.Drawing.Imaging.ImageFormat]::Png); "
            "$graphics.Dispose(); $bmp.Dispose();"
        )
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], env=env, capture_output=True, text=True, timeout=10)
        if res.returncode == 0 and out_path.exists():
            return {"status": "CAPTURED", "filePath": str(out_path), "sizeBytes": out_path.stat().st_size}
        return {"status": "FAILED", "error": res.stderr.strip() or "Screenshot capture failed."}
    return {"status": "UNSUPPORTED", "error": "Screenshot capture only implemented for Windows."}


def send_keyboard_keys(keys: str) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Keyboard automation only implemented for Windows."}
    if not keys:
        return {"status": "INVALID", "error": "Keys input is required."}
    # Read keys from stdin so arbitrary quotes/characters are never interpolated into PowerShell code
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$k = [Console]::In.ReadToEnd(); "
        "[System.Windows.Forms.SendKeys]::SendWait($k)"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        input=keys,
        capture_output=True,
        text=True,
        timeout=5,
    )
    return {"status": "SENT" if res.returncode == 0 else "FAILED", "error": res.stderr.strip()}


def perform_mouse_action(action: str, x: int = 0, y: int = 0) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Mouse automation only implemented for Windows."}
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    act = action.strip().lower()
    if act == "click":
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
    elif act == "double_click":
        for _ in range(2):
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
    elif act == "right_click":
        user32.mouse_event(0x0008, 0, 0, 0, 0)
        user32.mouse_event(0x0010, 0, 0, 0, 0)
    return {"status": "EXECUTED", "action": act, "x": int(x), "y": int(y)}


def lock_workstation() -> Dict[str, Any]:
    if IS_WINDOWS:
        ok = bool(ctypes.windll.user32.LockWorkStation())
        return {"status": "LOCKED" if ok else "FAILED"}
    return {"status": "UNSUPPORTED", "error": "Lock workstation only implemented for Windows."}


def execute_shell_command(command: str) -> Dict[str, Any]:
    cmd = command.strip()
    if not cmd:
        return {"status": "INVALID", "error": "Empty command."}
    shell_exe = ["powershell", "-NoProfile", "-Command", cmd] if IS_WINDOWS else ["sh", "-c", cmd]
    res = subprocess.run(shell_exe, capture_output=True, text=True, timeout=30)
    return {
        "status": "COMPLETED" if res.returncode == 0 else "NON_ZERO_EXIT",
        "exitCode": res.returncode,
        "stdout": res.stdout[:4000],
        "stderr": res.stderr[:2000],
    }


def open_authorized_url(target_url: str) -> Dict[str, Any]:
    cleaned = target_url.strip()
    shortcut = WEBSITE_SHORTCUTS.get(cleaned.lower())
    url = shortcut or cleaned
    if any(url.startswith(p) for p in ("http://localhost", "http://127.0.0.1", "https://")):
        webbrowser.open(url)
        return {"urlOpened": url, "status": "LAUNCHED"}
    return {"error": "Target URL outside permitted http/https scheme", "status": "BLOCKED"}
