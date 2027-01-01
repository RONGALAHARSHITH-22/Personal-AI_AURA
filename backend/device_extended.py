"""Module A extended Windows device access tools (registered into TOOL_REGISTRY cleanly)."""

import fnmatch
import hashlib
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import psutil
except ImportError:
    psutil = None

from device_control import ARTIFACTS_DIR, IS_WINDOWS, TOOL_REGISTRY, is_stopped

IGNORE_DIRS = {"node_modules", ".git", "__pycache__", "AppData\\Local\\Temp"}

AUTONOMOUS_COMMAND_ALLOWLIST = (
    "Get-ChildItem",
    "Get-Process",
    "Start-Sleep",
    "Get-Date",
    "Get-Location",
    "Test-Connection",
    "Get-Service",
)

EXTENDED_TOOLS: Dict[str, Dict[str, Any]] = {
    # A1 Filesystem
    "search_filesystem": {"description": "Bounded glob search skipping node_modules, .git, and Temp.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"root": "string", "pattern": "string", "max_results": "int"}, "risk_note": "Read-only bounded scan."},
    "get_file_info": {"description": "Read size, mtime, and streamed SHA-256 hash (capped at 50 MB).", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"path": "string"}, "risk_note": "Read-only metadata."},
    "watch_path": {"description": "Short-lived path watcher saving observed events to ARTIFACTS_DIR.", "permission": "SYSTEM", "tier": 2, "requiresConfirmation": False, "params": {"path": "string", "events": "list", "duration": "int"}, "risk_note": "Polls directory snapshot for up to 15s."},
    # A2 Processes & Services
    "kill_process": {"description": "Terminate a process by PID or name (ADMIN/UAC).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"pid_or_name": "string|int"}, "risk_note": "Can lose unsaved work."},
    "list_startup_programs": {"description": "List Registry Run keys and Startup folder items.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only inspection."},
    "enable_disable_startup": {"description": "Enable or disable a startup registry entry (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"name": "string", "enabled": "bool"}, "risk_note": "Modifies login behavior."},
    "list_services": {"description": "List Windows services and their state.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only."},
    "get_service_status": {"description": "Query status of a named Windows service.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"name": "string"}, "risk_note": "Read-only."},
    "start_service": {"description": "Start a Windows service (ADMIN/UAC).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"name": "string"}, "risk_note": "System service control."},
    "stop_service": {"description": "Stop a Windows service (ADMIN/UAC).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"name": "string"}, "risk_note": "May interrupt dependent apps."},
    # A3 Window & Input
    "list_windows_detailed": {"description": "List visible windows with class, PID, rect, visibility.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only."},
    "move_resize_window": {"description": "Move and resize a window by hwnd.", "permission": "CONTROL", "tier": 2, "requiresConfirmation": False, "params": {"hwnd": "int", "x": "int", "y": "int", "w": "int", "h": "int"}, "risk_note": "Reversible window layout change."},
    "send_keys": {"description": "Send keyboard input via stdin to optional target hwnd (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"keys": "string", "target_hwnd": "int?"}, "risk_note": "Injects keystrokes."},
    "click_at": {"description": "Click mouse at validated virtual-screen coordinates (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"x": "int", "y": "int", "button": "left|right"}, "risk_note": "Clicks active desktop."},
    "drag": {"description": "Drag mouse between validated virtual-screen coordinates (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"from_x": "int", "from_y": "int", "to_x": "int", "to_y": "int"}, "risk_note": "Moves/drags UI elements."},
    "read_window_text": {"description": "Best-effort window text read via Win32/UIAutomation.", "permission": "CONTROL", "tier": 2, "requiresConfirmation": False, "params": {"hwnd": "int"}, "risk_note": "Reads active control text."},
    # A4 Network & System
    "ping_host": {"description": "Bounded ICMP ping to a host.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"host": "string", "count": "int"}, "risk_note": "Read-only network probe."},
    "get_network_adapters": {"description": "List network adapters and IP addresses.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only."},
    "get_wifi_networks": {"description": "Scan visible Wi-Fi networks via netsh.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only."},
    "get_system_info": {"description": "Return OS build, uptime, CPU, RAM, disks, and GPU hint.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only."},
    "get_event_log_errors": {"description": "Read recent Windows Event Log errors (bounded).", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"hours": "int"}, "risk_note": "Read-only diagnostics."},
    # B4 Reversible delete
    "delete_to_recycle_bin": {"description": "Move a file to the Windows Recycle Bin (reversible).", "permission": "CONTROL", "tier": 2, "requiresConfirmation": True, "params": {"path": "string"}, "risk_note": "Reversible via Recycle Bin."},
}

TOOL_REGISTRY.update(EXTENDED_TOOLS)


def is_autonomous_command_allowed(command: str) -> bool:
    cmd = (command or "").strip()
    if not cmd or any(tok in cmd for tok in (";", "|", "&&", "`", "$(")):
        return False
    first = cmd.split()[0]
    return any(first.lower() == allowed.lower() for allowed in AUTONOMOUS_COMMAND_ALLOWLIST)


def search_filesystem(root: str, pattern: str = "*", max_results: int = 50) -> Dict[str, Any]:
    base = Path(root).expanduser()
    if not base.exists() or not base.is_dir():
        return {"status": "NOT_FOUND", "error": f"Root directory '{base}' not found."}
    cap = max(1, min(200, int(max_results)))
    matches: List[str] = []
    for cur_root, dirs, files in os.walk(base):
        if is_stopped():
            return {"status": "STOPPED", "matches": matches}
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and "AppData\\Local\\Temp" not in str(Path(cur_root) / d)]
        for fn in files:
            if fnmatch.fnmatch(fn.lower(), pattern.lower()):
                matches.append(str(Path(cur_root) / fn))
                if len(matches) >= cap:
                    return {"status": "OK", "count": len(matches), "matches": matches, "truncated": True}
    return {"status": "OK", "count": len(matches), "matches": matches, "truncated": False}


def get_file_info(path_str: str) -> Dict[str, Any]:
    p = Path(path_str).expanduser()
    if not p.exists() or not p.is_file():
        return {"status": "NOT_FOUND", "error": f"File '{p}' not found."}
    st = p.stat()
    sha = None
    if st.st_size <= 50 * 1024 * 1024:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        sha = h.hexdigest()
    return {"status": "OK", "path": str(p), "sizeBytes": st.st_size, "mtime": st.st_mtime, "sha256": sha}


def watch_path(path_str: str, events: Optional[List[str]] = None, duration: int = 3) -> Dict[str, Any]:
    target = Path(path_str).expanduser()
    if not target.exists():
        return {"status": "NOT_FOUND", "error": f"Path '{target}' not found."}
    dur = max(1, min(15, int(duration)))

    def snap() -> Dict[str, float]:
        if target.is_file():
            return {str(target): target.stat().st_mtime}
        return {str(p): p.stat().st_mtime for p in target.iterdir() if p.exists()}

    before = snap()
    end = time.monotonic() + dur
    while time.monotonic() < end and not is_stopped():
        time.sleep(0.25)
    after = snap()
    changes = []
    for k in set(before) | set(after):
        if k not in before:
            changes.append({"event": "created", "path": k})
        elif k not in after:
            changes.append({"event": "deleted", "path": k})
        elif before[k] != after[k]:
            changes.append({"event": "modified", "path": k})
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    out = ARTIFACTS_DIR / f"watch_{int(time.time())}.json"
    out.write_text(json.dumps({"path": str(target), "duration": dur, "changes": changes}, indent=2), encoding="utf-8")
    return {"status": "OK", "changeCount": len(changes), "changes": changes[:50], "reportPath": str(out)}


def _validate_screen_coords(x: int, y: int) -> bool:
    if not IS_WINDOWS:
        return 0 <= x <= 7680 and 0 <= y <= 4320
    import ctypes
    u32 = ctypes.windll.user32
    vx, vy = u32.GetSystemMetrics(76), u32.GetSystemMetrics(77)
    vw, vh = u32.GetSystemMetrics(78), u32.GetSystemMetrics(79)
    return vx <= x <= vx + vw and vy <= y <= vy + vh


def list_startup_programs() -> Dict[str, Any]:
    items = []
    if IS_WINDOWS:
        import winreg
        for hive, hname in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):
            try:
                with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                    i = 0
                    while True:
                        try:
                            name, val, _ = winreg.EnumValue(key, i)
                            items.append({"name": name, "command": str(val), "source": hname})
                            i += 1
                        except OSError:
                            break
            except OSError:
                pass
    startup_dir = Path.home() / r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup"
    if startup_dir.exists():
        for p in startup_dir.iterdir():
            items.append({"name": p.name, "command": str(p), "source": "StartupFolder"})
    return {"status": "OK", "count": len(items), "items": items}


def list_services() -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "services": []}
    ps = "Get-Service | Select-Object -First 80 Name,@{Name='Status';Expression={$_.Status.ToString()}},DisplayName | ConvertTo-Json"
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=10,
    )
    if res.returncode != 0:
        return {"status": "FAILED", "error": res.stderr.strip()}
    try:
        data = json.loads(res.stdout or "[]")
        if isinstance(data, dict):
            data = [data]
        return {"status": "OK", "count": len(data), "services": data}
    except Exception as exc:
        return {"status": "FAILED", "error": str(exc)}


def get_service_status(name: str) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED"}
    env = {**os.environ, "AURA_SVC_NAME": name.strip()}
    ps = "Get-Service -Name $env:AURA_SVC_NAME | Select-Object Name,@{Name='Status';Expression={$_.Status.ToString()}},DisplayName | ConvertTo-Json"
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        env=env, capture_output=True, text=True, timeout=5,
    )
    if res.returncode != 0:
        return {"status": "NOT_FOUND", "error": res.stderr.strip()}
    return {"status": "OK", "service": json.loads(res.stdout)}


def ping_host(host: str, count: int = 2) -> Dict[str, Any]:
    clean = (host or "").strip()
    if not re.match(r"^[a-zA-Z0-9.\-:]{1,120}$", clean):
        return {"status": "INVALID", "error": "Invalid hostname or IP."}
    n = max(1, min(4, int(count)))
    flag = "-n" if IS_WINDOWS else "-c"
    res = subprocess.run(["ping", flag, str(n), clean], capture_output=True, text=True, timeout=12)
    return {"status": "OK" if res.returncode == 0 else "UNREACHABLE", "host": clean, "output": res.stdout[:1200]}


def get_network_adapters() -> Dict[str, Any]:
    if not psutil:
        return {"status": "UNAVAILABLE", "adapters": []}
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    out = []
    for name, lst in addrs.items():
        st = stats.get(name)
        out.append({
            "name": name,
            "isUp": bool(st.isup) if st else False,
            "speedMbps": int(st.speed) if st else 0,
            "addresses": [a.address for a in lst if a.address],
        })
    return {"status": "OK", "count": len(out), "adapters": out}


def get_wifi_networks() -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "networks": []}
    res = subprocess.run(["netsh", "wlan", "show", "networks"], capture_output=True, text=True, timeout=8)
    ssids = [line.split(":", 1)[1].strip() for line in res.stdout.splitlines() if re.match(r"^\s*SSID\s+\d+\s*:", line)]
    return {"status": "OK" if res.returncode == 0 else "FAILED", "count": len(ssids), "networks": ssids}


def get_event_log_errors(hours: int = 24) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "events": []}
    h = max(1, min(168, int(hours)))
    ps = f"Get-WinEvent -FilterHashtable @{{LogName='Application';Level=2;StartTime=(Get-Date).AddHours(-{h})}} -MaxEvents 20 -ErrorAction SilentlyContinue | Select-Object TimeCreated,ProviderName,Message | ConvertTo-Json"
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=10)
    try:
        raw = json.loads(res.stdout) if res.stdout.strip() else []
        if isinstance(raw, dict):
            raw = [raw]
        events = [{"time": str(e.get("TimeCreated", "")), "source": str(e.get("ProviderName", "")), "message": str(e.get("Message", ""))[:300]} for e in raw]
        return {"status": "OK", "hours": h, "count": len(events), "events": events}
    except Exception:
        return {"status": "OK", "hours": h, "count": 0, "events": []}


def delete_to_recycle_bin(path_str: str) -> Dict[str, Any]:
    p = Path(path_str).expanduser()
    if not p.exists():
        return {"status": "NOT_FOUND", "error": f"Path '{p}' not found."}
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "error": "Recycle Bin move only supported on Windows."}
    env = {**os.environ, "AURA_DEL_PATH": str(p)}
    ps = (
        "Add-Type -AssemblyName Microsoft.VisualBasic; "
        "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($env:AURA_DEL_PATH,'OnlyErrorDialogs','SendToRecycleBin')"
        if p.is_file()
        else "Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($env:AURA_DEL_PATH,'OnlyErrorDialogs','SendToRecycleBin')"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True, text=True, timeout=10)
    return {"status": "RECYCLED" if res.returncode == 0 else "FAILED", "path": str(p), "error": res.stderr.strip()}


def list_windows_detailed() -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED", "windows": []}
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    fg_hwnd = int(u32.GetForegroundWindow() or 0)
    k32 = ctypes.windll.kernel32
    adv = ctypes.windll.advapi32
    items = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _elevated(pid_val: int) -> bool:
        try:
            h_proc = k32.OpenProcess(0x1000, False, pid_val)
            if not h_proc:
                return True
            try:
                h_tok = ctypes.c_void_p()
                if not adv.OpenProcessToken(h_proc, 0x0008, ctypes.byref(h_tok)):
                    return True
                try:
                    elev = ctypes.c_ulong(0)
                    ret_len = ctypes.c_ulong(0)
                    ok = adv.GetTokenInformation(h_tok, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len))
                    return bool(ok and elev.value != 0)
                finally:
                    k32.CloseHandle(h_tok)
            finally:
                k32.CloseHandle(h_proc)
        except Exception:
            return False

    def cb(hwnd, _lp):
        if not u32.IsWindowVisible(hwnd):
            return True
        ln = u32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return True
        buf = ctypes.create_unicode_buffer(ln + 1)
        u32.GetWindowTextW(hwnd, buf, ln + 1)
        cbuf = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, cbuf, 256)
        rect = wintypes.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        items.append({
            "hwnd": int(hwnd),
            "pid": int(pid.value),
            "title": buf.value.strip(),
            "class": cbuf.value,
            "rect": {"x": rect.left, "y": rect.top, "w": rect.right - rect.left, "h": rect.bottom - rect.top},
            "visible": True,
            "minimized": bool(u32.IsIconic(hwnd)),
            "focused": int(hwnd) == fg_hwnd,
            "elevated_best_effort": _elevated(int(pid.value)),
        })
        return True

    u32.EnumWindows(proc(cb), 0)
    return {"status": "OK", "count": len(items), "windows": items[:40]}


def move_resize_window(hwnd: int, x: int, y: int, w: int, h: int) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED"}
    import ctypes
    ok = bool(ctypes.windll.user32.MoveWindow(int(hwnd), int(x), int(y), max(100, int(w)), max(100, int(h)), True))
    return {"status": "MOVED" if ok else "FAILED", "hwnd": int(hwnd)}


def click_at(x: int, y: int, button: str = "left") -> Dict[str, Any]:
    if not _validate_screen_coords(int(x), int(y)):
        return {"status": "INVALID", "error": "Coordinates outside virtual screen bounds."}
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED"}
    import ctypes
    u32 = ctypes.windll.user32
    u32.SetCursorPos(int(x), int(y))
    if (button or "left").lower() == "right":
        u32.mouse_event(0x0008, 0, 0, 0, 0)
        u32.mouse_event(0x0010, 0, 0, 0, 0)
    else:
        u32.mouse_event(0x0002, 0, 0, 0, 0)
        u32.mouse_event(0x0004, 0, 0, 0, 0)
    return {"status": "CLICKED", "x": int(x), "y": int(y), "button": button}


def drag_between(from_x: int, from_y: int, to_x: int, to_y: int) -> Dict[str, Any]:
    if not (_validate_screen_coords(int(from_x), int(from_y)) and _validate_screen_coords(int(to_x), int(to_y))):
        return {"status": "INVALID", "error": "Drag coordinates outside virtual screen bounds."}
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED"}
    import ctypes
    u32 = ctypes.windll.user32
    u32.SetCursorPos(int(from_x), int(from_y))
    u32.mouse_event(0x0002, 0, 0, 0, 0)
    u32.SetCursorPos(int(to_x), int(to_y))
    u32.mouse_event(0x0004, 0, 0, 0, 0)
    return {"status": "DRAGGED", "from": [int(from_x), int(from_y)], "to": [int(to_x), int(to_y)]}


def read_window_text(hwnd: int) -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {"status": "UNSUPPORTED"}
    import ctypes
    u32 = ctypes.windll.user32
    buf = ctypes.create_unicode_buffer(1024)
    u32.GetWindowTextW(int(hwnd), buf, 1024)
    return {"status": "OK", "hwnd": int(hwnd), "text": buf.value, "note": "Best-effort Win32 title text read."}
