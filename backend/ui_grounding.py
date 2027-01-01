"""v4.1 Deep Device Grounding & Safe UI Automation (built-in PowerShell/.NET/WinRT, zero new deps)."""

import base64
import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from device_control import ARTIFACTS_DIR, IS_WINDOWS, TOOL_REGISTRY, is_stopped, send_keyboard_keys
from device_extended import _validate_screen_coords, click_at, list_windows_detailed
from permissions import is_process_admin

INPUT_RATE_LIMIT_PER_MIN = 20
_RATE_LOCK = threading.RLock()
_INPUT_HITS: Dict[str, List[float]] = {}

_VISION_MODEL_HINTS = ("llava", "qwen2.5-vl", "qwen-vl", "moondream", "minicpm-v", "bakllava", "vision")


def reset_input_rate_limit() -> None:
    with _RATE_LOCK:
        _INPUT_HITS.clear()


def check_input_rate_limit(bucket: str = "global", limit: int = INPUT_RATE_LIMIT_PER_MIN) -> Tuple[bool, int]:
    """Sliding 60s window limiter preventing runaway GUI input loops."""
    now = time.monotonic()
    with _RATE_LOCK:
        hits = [t for t in _INPUT_HITS.get(bucket, []) if (now - t) < 60.0]
        if len(hits) >= limit:
            _INPUT_HITS[bucket] = hits
            return False, len(hits)
        hits.append(now)
        _INPUT_HITS[bucket] = hits
        return True, len(hits)


def _run_ps_env(script: str, env_vars: Optional[Dict[str, str]] = None, timeout: int = 12) -> Tuple[int, str, str]:
    """Execute a fixed PowerShell script passing parameters strictly via env vars (never interpolated)."""
    if not IS_WINDOWS:
        return -1, "", "Supported only on Windows."
    env = dict(os.environ)
    if env_vars:
        env.update({k: str(v) for k, v in env_vars.items()})
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode, (res.stdout or "").strip(), (res.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -2, "", "PowerShell command timed out."
    except Exception as exc:
        return -3, "", str(exc)


def _get_virtual_screen_bounds() -> Dict[str, int]:
    if IS_WINDOWS:
        try:
            u = ctypes.windll.user32
            return {
                "x": int(u.GetSystemMetrics(76)),
                "y": int(u.GetSystemMetrics(77)),
                "width": int(u.GetSystemMetrics(78)) or 1920,
                "height": int(u.GetSystemMetrics(79)) or 1080,
            }
        except Exception:
            pass
    return {"x": 0, "y": 0, "width": 1920, "height": 1080}


def is_window_elevated_best_effort(hwnd: int) -> bool:
    """Best-effort UIPI check: returns True if the target process cannot be opened or is elevated."""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
        if not pid.value:
            return False
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h_proc:
            # Access denied to query target PID typically indicates elevated/protected process
            return True
        try:
            h_tok = ctypes.c_void_p()
            TOKEN_QUERY = 0x0008
            if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
                return True
            try:
                elev = ctypes.c_ulong(0)
                ret_len = ctypes.c_ulong(0)
                TokenElevation = 20
                ok = advapi32.GetTokenInformation(h_tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len))
                return bool(ok and elev.value != 0)
            finally:
                kernel32.CloseHandle(h_tok)
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        return False


def _uipi_blocked(hwnd: Optional[int], elev_checker: Callable[[int], bool] = is_window_elevated_best_effort) -> Optional[Dict[str, Any]]:
    if not hwnd or is_process_admin():
        return None
    if elev_checker(int(hwnd)):
        return {
            "status": "UIPI_BLOCKED",
            "error": "Target window is running elevated (administrator). Restart AURA using the 'AURA (Administrator)' shortcut to interact with it (Windows UIPI).",
        }
    return None


def get_screen_info(ps_runner: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """Return virtual screen bounds, monitor list, DPI scale, and active window."""
    if ps_runner is not None:
        return ps_runner()
    bounds = _get_virtual_screen_bounds()
    active_hwnd = 0
    active_title = ""
    dpi = 96
    monitors: List[Dict[str, Any]] = []
    if IS_WINDOWS:
        try:
            u = ctypes.windll.user32
            active_hwnd = int(u.GetForegroundWindow() or 0)
            if active_hwnd:
                length = u.GetWindowTextLengthW(active_hwnd)
                buf = ctypes.create_unicode_buffer(length + 1)
                u.GetWindowTextW(active_hwnd, buf, length + 1)
                active_title = buf.value
            try:
                dpi = int(u.GetDpiForSystem())
            except Exception:
                dpi = 96
        except Exception:
            pass
        rc, out, _ = _run_ps_env(
            "Add-Type -AssemblyName System.Windows.Forms; "
            "@([System.Windows.Forms.Screen]::AllScreens | ForEach-Object { "
            "@{device=$_.DeviceName; primary=$_.Primary; x=$_.Bounds.X; y=$_.Bounds.Y; width=$_.Bounds.Width; height=$_.Bounds.Height} "
            "}) | ConvertTo-Json -Compress",
            timeout=6,
        )
        if rc == 0 and out:
            try:
                parsed = json.loads(out)
                monitors = parsed if isinstance(parsed, list) else [parsed]
            except Exception:
                monitors = []
    return {
        "status": "OK",
        "virtualScreen": bounds,
        "dpi": dpi,
        "scaleFactor": round(dpi / 96.0, 2),
        "monitors": monitors,
        "activeWindow": {"hwnd": active_hwnd, "title": active_title},
    }


def _validate_region(region: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, int]], Optional[str]]:
    if not region:
        return None, None
    try:
        x, y, w, h = int(region["x"]), int(region["y"]), int(region["w"]), int(region["h"])
    except Exception:
        return None, "Region must contain integer x, y, w, h."
    if w <= 0 or h <= 0 or w > 10000 or h > 10000:
        return None, "Region width/height must be positive and bounded."
    if not (_validate_screen_coords(x, y) and _validate_screen_coords(x + w - 1, y + h - 1)):
        return None, "Region lies outside virtual screen bounds."
    return {"x": x, "y": y, "w": w, "h": h}, None


def capture_screen(region: Optional[Dict[str, Any]] = None, save_to_artifacts: bool = True) -> Dict[str, Any]:
    """Capture full virtual screen or bounded region to PNG under ARTIFACTS_DIR."""
    if is_stopped():
        return {"status": "STOPPED", "error": "Emergency STOP is active."}
    reg, err = _validate_region(region)
    if err:
        return {"status": "OUT_OF_BOUNDS", "error": err}
    bounds = _get_virtual_screen_bounds()
    rx, ry, rw, rh = (reg["x"], reg["y"], reg["w"], reg["h"]) if reg else (bounds["x"], bounds["y"], bounds["width"], bounds["height"])

    if save_to_artifacts:
        ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path = ARTIFACTS_DIR / f"screen_{int(time.time() * 1000)}.png"
    else:
        out_path = Path(tempfile.gettempdir()) / f"aura_tmp_screen_{int(time.time() * 1000)}.png"

    script = (
        "Add-Type -AssemblyName System.Drawing; "
        "$x=[int]$env:AURA_RX; $y=[int]$env:AURA_RY; $w=[int]$env:AURA_RW; $h=[int]$env:AURA_RH; "
        "$bmp = New-Object System.Drawing.Bitmap $w, $h; "
        "$g = [System.Drawing.Graphics]::FromImage($bmp); "
        "$g.CopyFromScreen($x, $y, 0, 0, (New-Object System.Drawing.Size($w, $h))); "
        "$bmp.Save($env:AURA_OUT, [System.Drawing.Imaging.ImageFormat]::Png); "
        "$g.Dispose(); $bmp.Dispose();"
    )
    rc, _, stderr = _run_ps_env(
        script,
        {"AURA_RX": str(rx), "AURA_RY": str(ry), "AURA_RW": str(rw), "AURA_RH": str(rh), "AURA_OUT": str(out_path)},
        timeout=10,
    )
    if rc != 0 or not out_path.exists():
        return {"status": "FAILED", "error": stderr or "Screen capture failed."}
    return {"status": "OK", "path": str(out_path), "width": rw, "height": rh, "region": {"x": rx, "y": ry, "w": rw, "h": rh}}


def _normalize_uia_node(raw: Dict[str, Any]) -> Dict[str, Any]:
    r = raw.get("rect") or {}
    return {
        "controlType": str(raw.get("controlType", "")).replace("ControlType.", "")[:64],
        "name": str(raw.get("name", ""))[:160],
        "automationId": str(raw.get("automationId", ""))[:120],
        "rect": {
            "x": int(r.get("x", 0)),
            "y": int(r.get("y", 0)),
            "w": max(0, int(r.get("w", 0))),
            "h": max(0, int(r.get("h", 0))),
        },
        "enabled": bool(raw.get("enabled", True)),
        "patterns": [str(p)[:40] for p in (raw.get("patterns") or [])][:8],
    }


def read_window_ui_tree(
    hwnd: int,
    max_depth: int = 4,
    max_nodes: int = 200,
    raw_fetcher: Optional[Callable[[int, int, int], Any]] = None,
) -> Dict[str, Any]:
    """Read bounded, sanitized UI Automation nodes from a window handle."""
    try:
        h = int(hwnd)
    except Exception:
        return {"status": "INVALID", "error": "hwnd must be an integer."}
    if h <= 0:
        return {"status": "INVALID", "error": "Invalid hwnd."}
    depth = max(1, min(8, int(max_depth or 4)))
    cap = max(1, min(300, int(max_nodes or 200)))

    if raw_fetcher is not None:
        raw_nodes = raw_fetcher(h, depth, cap) or []
        norm = [_normalize_uia_node(n) for n in raw_nodes[:cap] if isinstance(n, dict)]
        return {"status": "OK", "hwnd": h, "count": len(norm), "truncated": len(raw_nodes) > cap, "nodes": norm}

    script = r"""
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes -ErrorAction Stop
$h = [IntPtr][int64]$env:AURA_HWND
$maxDepth = [int]$env:AURA_MAX_DEPTH
$maxNodes = [int]$env:AURA_MAX_NODES
$root = [System.Windows.Automation.AutomationElement]::FromHandle($h)
if (-not $root) { Write-Output '[]'; exit 0 }
$results = New-Object System.Collections.Generic.List[object]
$queue = New-Object System.Collections.Queue
$queue.Enqueue(@($root, 0))
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
while ($queue.Count -gt 0 -and $results.Count -lt $maxNodes) {
  $pair = $queue.Dequeue()
  $el = $pair[0]; $d = $pair[1]
  try {
    $c = $el.Current
    $b = $c.BoundingRectangle
    $rx = if ([double]::IsInfinity($b.X) -or [double]::IsNaN($b.X)) { 0 } else { [int]$b.X }
    $ry = if ([double]::IsInfinity($b.Y) -or [double]::IsNaN($b.Y)) { 0 } else { [int]$b.Y }
    $rw = if ([double]::IsInfinity($b.Width) -or [double]::IsNaN($b.Width) -or $b.Width -lt 0) { 0 } else { [int]$b.Width }
    $rh = if ([double]::IsInfinity($b.Height) -or [double]::IsNaN($b.Height) -or $b.Height -lt 0) { 0 } else { [int]$b.Height }
    $pats = @($el.GetSupportedPatterns() | ForEach-Object { $_.ProgrammaticName -replace 'Identifiers\.Pattern','' })
    $results.Add(@{
      controlType = [string]$c.ControlType.ProgrammaticName
      name = [string]$c.Name
      automationId = [string]$c.AutomationId
      rect = @{ x=$rx; y=$ry; w=$rw; h=$rh }
      enabled = [bool]$c.IsEnabled
      patterns = $pats
    })
    if ($d -lt $maxDepth) {
      $child = $walker.GetFirstChild($el)
      while ($child -and $results.Count + $queue.Count -lt ($maxNodes * 2)) {
        $queue.Enqueue(@($child, ($d + 1)))
        $child = $walker.GetNextSibling($child)
      }
    }
  } catch {}
}
$results | ConvertTo-Json -Depth 4 -Compress
"""
    rc, out, stderr = _run_ps_env(
        script,
        {"AURA_HWND": str(h), "AURA_MAX_DEPTH": str(depth), "AURA_MAX_NODES": str(cap)},
        timeout=12,
    )
    if rc != 0:
        if is_window_elevated_best_effort(h) and not is_process_admin():
            return {
                "status": "UIPI_BLOCKED",
                "error": "Target window appears elevated. Use the 'AURA (Administrator)' shortcut to inspect its UI tree.",
            }
        return {"status": "FAILED", "error": stderr or "Could not inspect window UI tree."}
    if not out:
        return {"status": "OK", "hwnd": h, "count": 0, "truncated": False, "nodes": []}
    try:
        parsed = json.loads(out)
        raw_list = parsed if isinstance(parsed, list) else [parsed]
        norm = [_normalize_uia_node(n) for n in raw_list[:cap] if isinstance(n, dict)]
        return {"status": "OK", "hwnd": h, "count": len(norm), "truncated": len(raw_list) > cap, "nodes": norm}
    except Exception as exc:
        return {"status": "FAILED", "error": f"Failed to parse UIA JSON: {exc}"}


def read_screen_text_ocr(
    region: Optional[Dict[str, Any]] = None,
    ocr_runner: Optional[Callable[[Path], Any]] = None,
) -> Dict[str, Any]:
    """Capture screen/region and run Windows built-in WinRT OCR (gracefully unsupported if unavailable)."""
    if is_stopped():
        return {"status": "STOPPED", "error": "Emergency STOP is active."}
    if ocr_runner is not None:
        return ocr_runner(Path("mock.png"))

    cap = capture_screen(region=region, save_to_artifacts=False)
    if cap.get("status") != "OK":
        return cap
    img_path = Path(cap["path"])
    script = r"""
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
  $null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
  $null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
  $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  function Await($op, $t) { $asTaskGeneric.MakeGenericMethod($t).Invoke($null, @($op)).GetAwaiter().GetResult() }
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
  if (-not $engine) { Write-Output '{"unsupported":true,"error":"No Windows OCR language pack available."}'; exit 0 }
  $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:AURA_IMG)) ([Windows.Storage.StorageFile])
  $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  $lines = @($result.Lines | ForEach-Object {
    $words = $_.Words
    $minX = ($words | ForEach-Object { $_.BoundingRect.X } | Measure-Object -Minimum).Minimum
    $minY = ($words | ForEach-Object { $_.BoundingRect.Y } | Measure-Object -Minimum).Minimum
    $maxX = ($words | ForEach-Object { $_.BoundingRect.X + $_.BoundingRect.Width } | Measure-Object -Maximum).Maximum
    $maxY = ($words | ForEach-Object { $_.BoundingRect.Y + $_.BoundingRect.Height } | Measure-Object -Maximum).Maximum
    @{ text = $_.Text; rect = @{ x=[int]$minX; y=[int]$minY; w=[int]($maxX-$minX); h=[int]($maxY-$minY) } }
  })
  @{ text = [string]$result.Text; lines = $lines } | ConvertTo-Json -Depth 4 -Compress
} catch {
  @{ unsupported = $true; error = $_.Exception.Message } | ConvertTo-Json -Compress
}
"""
    try:
        rc, out, stderr = _run_ps_env(script, {"AURA_IMG": str(img_path)}, timeout=15)
        if rc != 0 or not out:
            return {"status": "UNSUPPORTED", "error": stderr or "Windows OCR unavailable on this system."}
        parsed = json.loads(out)
        if parsed.get("unsupported"):
            return {"status": "UNSUPPORTED", "error": parsed.get("error", "Windows OCR unavailable.")}
        return {"status": "OK", "text": str(parsed.get("text", "")), "lines": parsed.get("lines") or []}
    except Exception as exc:
        return {"status": "UNSUPPORTED", "error": str(exc)}
    finally:
        try:
            img_path.unlink(missing_ok=True)
        except Exception:
            pass


def analyze_screenshot(question: str, region: Optional[Dict[str, Any]] = None, ollama_url: str = "http://127.0.0.1:11434") -> Dict[str, Any]:
    """Optional local Ollama vision model analysis (no cloud dependency)."""
    base = (ollama_url or "http://127.0.0.1:11434").rstrip("/")
    try:
        with httpx.Client(timeout=3.0) as client:
            tags = client.get(f"{base}/api/tags")
            if tags.status_code != 200:
                return {"status": "UNSUPPORTED", "error": "Local Ollama server is not reachable."}
            names = [m.get("name", "") for m in tags.json().get("models", []) if m.get("name")]
    except Exception:
        return {"status": "UNSUPPORTED", "error": "Local Ollama server is not reachable."}

    vision_model = next((n for n in names if any(h in n.lower() for h in _VISION_MODEL_HINTS)), None)
    if not vision_model:
        return {"status": "UNSUPPORTED", "error": "No local Ollama vision model installed (e.g. qwen2.5-vl, llava)."}

    cap = capture_screen(region=region, save_to_artifacts=True)
    if cap.get("status") != "OK":
        return cap
    img_b64 = base64.b64encode(Path(cap["path"]).read_bytes()).decode("ascii")
    try:
        with httpx.Client(timeout=60.0) as client:
            res = client.post(
                f"{base}/api/generate",
                json={"model": vision_model, "prompt": str(question or "Describe what is on screen."), "images": [img_b64], "stream": False},
            )
            res.raise_for_status()
            return {"status": "OK", "model": vision_model, "answer": res.json().get("response", "").strip(), "screenshotPath": cap["path"]}
    except Exception as exc:
        return {"status": "FAILED", "error": str(exc)}


def wait_for_window(title_substring: str, timeout_s: float = 10.0) -> Dict[str, Any]:
    """Poll visible windows until title_substring appears or timeout/STOP."""
    query = (title_substring or "").strip().lower()
    if not query:
        return {"status": "INVALID", "error": "title_substring is required."}
    deadline = time.monotonic() + max(0.5, min(30.0, float(timeout_s or 10.0)))
    while time.monotonic() < deadline:
        if is_stopped():
            return {"status": "STOPPED", "error": "Emergency STOP is active."}
        res = list_windows_detailed()
        for w in res.get("windows", []):
            if query in str(w.get("title", "")).lower():
                return {"status": "FOUND", "window": w}
        time.sleep(0.25)
    return {"status": "NOT_FOUND", "error": f"Window matching '{title_substring}' did not appear within {timeout_s}s."}


def focus_window_hwnd(hwnd: int) -> Dict[str, Any]:
    try:
        h = int(hwnd)
    except Exception:
        return {"status": "INVALID", "error": "hwnd must be an integer."}
    blocked = _uipi_blocked(h)
    if blocked:
        return blocked
    if IS_WINDOWS:
        try:
            ctypes.windll.user32.ShowWindow(h, 9)
            ok = bool(ctypes.windll.user32.SetForegroundWindow(h))
            return {"status": "FOCUSED" if ok else "FAILED", "hwnd": h}
        except Exception as exc:
            return {"status": "FAILED", "error": str(exc)}
    return {"status": "UNSUPPORTED", "error": "Windows only."}


def click_ui_element(
    hwnd: int,
    name_or_automation_id: str,
    control_type: Optional[str] = None,
    tree_fn: Optional[Callable[[int], Dict[str, Any]]] = None,
    click_fn: Optional[Callable[[int, int, str], Dict[str, Any]]] = None,
    elev_checker: Callable[[int], bool] = is_window_elevated_best_effort,
) -> Dict[str, Any]:
    """Grounded click: locate UIA element by name/automationId, validate bounds & UIPI, click center."""
    if is_stopped():
        return {"status": "STOPPED", "error": "Emergency STOP is active."}
    allowed, count = check_input_rate_limit("ui_input")
    if not allowed:
        return {"status": "RATE_LIMITED", "error": f"Input rate limit exceeded ({count}/{INPUT_RATE_LIMIT_PER_MIN} per minute)."}
    try:
        h = int(hwnd)
    except Exception:
        return {"status": "INVALID", "error": "hwnd must be an integer."}
    query = (name_or_automation_id or "").strip().lower()
    if not query:
        return {"status": "INVALID", "error": "name_or_automation_id is required."}

    blocked = _uipi_blocked(h, elev_checker=elev_checker)
    if blocked:
        return blocked

    tree = tree_fn(h) if tree_fn is not None else read_window_ui_tree(h)
    if tree.get("status") != "OK":
        return tree
    nodes = tree.get("nodes") or []
    ctype = (control_type or "").strip().lower()
    if ctype:
        nodes = [n for n in nodes if ctype in str(n.get("controlType", "")).lower()]

    exact = [n for n in nodes if str(n.get("name", "")).strip().lower() == query or str(n.get("automationId", "")).strip().lower() == query]
    matches = exact if exact else [n for n in nodes if query in str(n.get("name", "")).lower() or query in str(n.get("automationId", "")).lower()]
    if not matches:
        return {"status": "NOT_FOUND", "error": f"No UI element matching '{name_or_automation_id}' found."}
    if len(matches) > 1:
        return {
            "status": "AMBIGUOUS_MATCH",
            "error": f"Multiple UI elements ({len(matches)}) matched '{name_or_automation_id}'. Be more specific or provide control_type.",
            "candidates": [{"name": m.get("name"), "automationId": m.get("automationId"), "controlType": m.get("controlType")} for m in matches[:5]],
        }

    target = matches[0]
    rect = target.get("rect") or {}
    rw, rh = int(rect.get("w", 0)), int(rect.get("h", 0))
    if rw <= 0 or rh <= 0:
        return {"status": "OUT_OF_BOUNDS", "error": "Matched UI element has zero-size bounding rectangle."}
    cx = int(rect.get("x", 0)) + rw // 2
    cy = int(rect.get("y", 0)) + rh // 2
    if not _validate_screen_coords(cx, cy):
        return {"status": "OUT_OF_BOUNDS", "error": f"Element center ({cx}, {cy}) is outside virtual screen bounds."}

    if is_stopped():
        return {"status": "STOPPED", "error": "Emergency STOP is active."}
    do_click = click_fn or click_at
    res = do_click(cx, cy, "left")
    return {**res, "element": {"name": target.get("name"), "controlType": target.get("controlType"), "automationId": target.get("automationId"), "center": {"x": cx, "y": cy}}}


def type_text_safe(text: str, target_hwnd: Optional[int] = None) -> Dict[str, Any]:
    """Safe text entry via clipboard + Ctrl+V (no shell interpolation, length-bounded, UIPI & rate-limit checked)."""
    if is_stopped():
        return {"status": "STOPPED", "error": "Emergency STOP is active."}
    allowed, count = check_input_rate_limit("ui_input")
    if not allowed:
        return {"status": "RATE_LIMITED", "error": f"Input rate limit exceeded ({count}/{INPUT_RATE_LIMIT_PER_MIN} per minute)."}
    payload = str(text or "")
    if not payload or len(payload) > 2000:
        return {"status": "INVALID", "error": "Text must be 1..2000 characters."}
    if target_hwnd is not None:
        blocked = _uipi_blocked(int(target_hwnd))
        if blocked:
            return blocked
        focus_window_hwnd(int(target_hwnd))
        time.sleep(0.08)

    escaped = payload.replace("{", "{{}").replace("}", "{}}").replace("+", "{+}").replace("^", "{^}").replace("%", "{%}").replace("~", "{~}").replace("(", "{(}").replace(")", "{)}")
    return send_keyboard_keys(escaped)


# Register v4.1 Grounding & UI Automation tools in TOOL_REGISTRY
UI_GROUNDING_TOOLS: Dict[str, Dict[str, Any]] = {
    "get_screen_info": {"description": "Return virtual screen bounds, monitors, DPI scale, and active window.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {}, "risk_note": "Read-only display info."},
    "capture_screen": {"description": "Capture full screen or bounded region to PNG in ARTIFACTS_DIR.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"region": "dict?", "save_to_artifacts": "bool?"}, "risk_note": "Read-only screen capture."},
    "read_window_ui_tree": {"description": "Read bounded UI Automation (UIA) control tree for a window hwnd.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"hwnd": "int", "max_depth": "int?", "max_nodes": "int?"}, "risk_note": "Read-only UIA inspection."},
    "read_screen_text_ocr": {"description": "Extract text and bounding boxes from screen/region via Windows WinRT OCR.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"region": "dict?"}, "risk_note": "Read-only OCR."},
    "analyze_screenshot": {"description": "Analyze a screenshot using an installed local Ollama vision model.", "permission": "READ", "tier": 1, "requiresConfirmation": False, "params": {"question": "string", "region": "dict?"}, "risk_note": "Local vision model inference."},
    "wait_for_window": {"description": "Wait until a window containing title_substring appears.", "permission": "CONTROL", "tier": 2, "requiresConfirmation": False, "params": {"title_substring": "string", "timeout_s": "int?"}, "risk_note": "Read-only poll."},
    "click_ui_element": {"description": "Grounded click on a UI element by name or automationId within a window (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"hwnd": "int", "name_or_automation_id": "string", "control_type": "string?"}, "risk_note": "Clicks desktop UI element after bounds & UIPI check."},
    "type_text": {"description": "Safely type escaped text into optional target_hwnd (ADMIN).", "permission": "ADMIN", "tier": 3, "requiresConfirmation": True, "params": {"text": "string", "target_hwnd": "int?"}, "risk_note": "Injects text keystrokes."},
}

TOOL_REGISTRY.update(UI_GROUNDING_TOOLS)
