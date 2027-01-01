import ast
import asyncio
import base64
import json
import operator
import os
import platform
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from ai_brain import _call_single_provider, generate_chat_turn, stream_chat_tokens, synthesize_llm_plan
import auth as aura_auth
from db import (
    add_message,
    clear_all_conversations,
    create_conversation,
    create_queued_task,
    delete_conversation,
    delete_memory,
    delete_queued_task,
    ensure_conversation,
    get_all_settings,
    get_conversation_messages,
    get_queued_task,
    list_audit_logs,
    list_conversations,
    list_incidents,
    list_memories,
    list_queued_tasks,
    list_tasks,
    record_audit,
    record_incident,
    save_memory,
    save_task,
    update_memory,
    update_queued_task,
    update_settings,
)
from device_control import (
    ARTIFACTS_DIR,
    TOOL_REGISTRY,
    capture_screenshot,
    control_media_or_volume,
    create_folder_safe,
    execute_desktop_organization,
    execute_shell_command,
    find_files_in_folder,
    focus_window_by_title,
    get_battery_status,
    get_system_telemetry,
    get_top_processes,
    is_stopped,
    launch_application,
    list_directory_entries,
    list_visible_windows,
    lock_workstation,
    minimize_window_by_title,
    open_authorized_url,
    open_local_path,
    perform_mouse_action,
    plan_desktop_organization,
    read_clipboard_text,
    reset_emergency_stop,
    send_keyboard_keys,
    terminate_application,
    trigger_emergency_stop,
    write_clipboard_text,
)
from device_extended import (
    AUTONOMOUS_COMMAND_ALLOWLIST,
    click_at,
    delete_to_recycle_bin,
    drag_between,
    get_event_log_errors,
    get_file_info,
    get_network_adapters,
    get_service_status,
    get_wifi_networks,
    is_autonomous_command_allowed,
    list_services,
    list_startup_programs,
    list_windows_detailed,
    move_resize_window,
    ping_host,
    read_window_text,
    search_filesystem,
    watch_path,
)
import system_scanner
import doc_tools
import recipes as aura_recipes
import stt as aura_stt
import ui_grounding
from device_manifest import CAPABILITIES
import emotion
from eval_suite import run_eval
from multilingual import SUPPORTED_LANGUAGES, parse_verbal_approval
from ollama_runtime import get_ollama_status, list_ollama_models, stream_pull_model
from onedrive_sync import onedrive_service
from orchestrator import TaskOrchestrator
from permissions import is_process_admin, permission_manager, request_uac_command
import personality
from self_healing import (
    analyze_recent_errors,
    classify_severity,
    collect_full_health,
    get_recent_logs,
    log_event,
    safe_recover_component,
)
from task_executor import BackgroundTaskExecutor, compute_next_fire_at
from task_scheduler import TaskQueueWorker, is_valid_schedule

SESSION_TOKEN = os.environ.get("AURA_SESSION_TOKEN", "").strip()
IS_PACKAGED = os.environ.get("AURA_PACKAGED", "") == "1"
DEFAULT_ALLOWED_ORIGINS = (
    ["app://."]
    if IS_PACKAGED
    else [
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    ]
)
_extra_origins = [
    o.strip() for o in os.environ.get("AURA_ALLOWED_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"
]
ALLOWED_ORIGINS = list(dict.fromkeys(DEFAULT_ALLOWED_ORIGINS + _extra_origins))

app = FastAPI(
    title="AURA 3.6.1 — Ambient AI Companion",
    description="Desktop-native voice-first AI companion with English/Telugu support, OneDrive sync, dynamic Windows permissions/UAC, and self-healing diagnostics.",
    version="3.6.1",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-AURA-Token", "X-AURA-User-Token"],
)


@app.middleware("http")
async def _no_cache_html(request, call_next):
    response = await call_next(request)
    if "text/html" in response.headers.get("content-type", ""):
        response.headers["Cache-Control"] = "no-cache"
    return response


def verify_session_token(
    x_aura_token: Optional[str] = Header(default=None),
    x_aura_user_token: Optional[str] = Header(default=None),
):
    electron_ok = bool(SESSION_TOKEN) and x_aura_token == SESSION_TOKEN
    if SESSION_TOKEN and not electron_ok:
        raise HTTPException(status_code=401, detail="Invalid or missing AURA session token.")
    # Layer local user login when enabled without breaking Electron internal AURA_SESSION_TOKEN calls
    if aura_auth.is_auth_enabled() and not electron_ok:
        if not aura_auth.validate_session(x_aura_user_token):
            raise HTTPException(status_code=401, detail="User authentication required.")


def _require_user_session(x_aura_user_token: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    user = aura_auth.validate_session(x_aura_user_token)
    if not user:
        raise HTTPException(status_code=401, detail="Valid user session required.")
    return user


# Safe AST-based arithmetic evaluator (replaces eval)
_ALLOWED_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_ALLOWED_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_MAX_CALC_DEPTH = 12
_MAX_CALC_ABS = 1e12
_MAX_CALC_EXP = 1000
_MAX_CALC_RESULT = 1e15


def safe_eval_math(expr: str) -> float:
    cleaned = (expr or "").strip()
    if not cleaned or len(cleaned) > 120:
        raise ValueError("Expression must be between 1 and 120 characters.")
    paren_depth = 0
    max_paren = 0
    for ch in cleaned:
        if ch == "(":
            paren_depth += 1
            max_paren = max(max_paren, paren_depth)
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                raise ValueError("Unbalanced parentheses.")
    if paren_depth != 0 or max_paren > _MAX_CALC_DEPTH:
        raise ValueError("Expression nesting depth exceeded.")
    tree = ast.parse(cleaned, mode="eval")

    def _eval(node: ast.AST, depth: int) -> float:
        if depth > _MAX_CALC_DEPTH:
            raise ValueError("Expression nesting depth exceeded.")
        if isinstance(node, ast.Expression):
            return _eval(node.body, depth + 1)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            if abs(node.value) > _MAX_CALC_ABS:
                raise ValueError("Numeric operand exceeds allowed magnitude.")
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARY_OPS:
            return _ALLOWED_UNARY_OPS[type(node.op)](_eval(node.operand, depth + 1))
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BIN_OPS:
            left = _eval(node.left, depth + 1)
            right = _eval(node.right, depth + 1)
            if isinstance(node.op, ast.Pow) and abs(right) > _MAX_CALC_EXP:
                raise ValueError("Exponent exceeds allowed magnitude.")
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                raise ValueError("Division by zero.")
            result = _ALLOWED_BIN_OPS[type(node.op)](left, right)
            if not isinstance(result, (int, float)) or abs(result) > _MAX_CALC_RESULT:
                raise ValueError("Result exceeds allowed magnitude.")
            return result
        raise ValueError("Disallowed expression syntax.")

    return _eval(tree, 0)


@app.exception_handler(Exception)
async def global_exception_handler(_request, exc: Exception):
    log_event("ERROR", f"Unhandled exception: {exc}", "api")
    record_incident(
        component="api",
        severity=classify_severity(str(exc)),
        message=f"Unhandled API exception: {exc}",
        recovery_action="logged_and_contained",
        recovered=False,
        details=str(exc),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal error recorded in self-healing log."})


# -----------------------------------------------------------------------------
# Request Models
# -----------------------------------------------------------------------------
class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[ChatMessage]
    conversationId: Optional[str] = None
    provider: Optional[str] = None
    apiKey: Optional[str] = None
    model: Optional[str] = None
    fallbackProvider: Optional[str] = None
    fallbackModel: Optional[str] = None
    fallbackApiKey: Optional[str] = None
    ollamaUrl: Optional[str] = None
    interrupt_of: Optional[int] = None


class EmotionSetRequest(BaseModel):
    label: Optional[str] = None
    valence: Optional[float] = None
    arousal: Optional[float] = None
    dominance: Optional[float] = None


class PersonalityPresetRequest(BaseModel):
    preset: str


class AgentStep(BaseModel):
    id: str
    tool: str
    description: str
    params: Dict[str, Any] = Field(default_factory=dict)
    permission: str = "READ"
    tier: int = 1
    requiresConfirmation: bool = False
    status: str = "pending"


class AgentPlanRequest(BaseModel):
    task: str
    provider: Optional[str] = None
    apiKey: Optional[str] = None
    model: Optional[str] = None
    ollamaUrl: Optional[str] = None
    fallbackProvider: Optional[str] = None
    fallbackModel: Optional[str] = None
    fallbackApiKey: Optional[str] = None


class OllamaPullRequest(BaseModel):
    model: str
    ollamaUrl: Optional[str] = None


class ProviderTestRequest(BaseModel):
    provider: str
    apiKey: Optional[str] = None
    model: Optional[str] = None


class EvalRunRequest(BaseModel):
    provider: str = "builtin"
    model: str = ""
    apiKey: Optional[str] = None
    forceLlm: bool = False


class AuthSetupRequest(BaseModel):
    username: str
    password: str


class AuthLoginRequest(BaseModel):
    username: str
    password: str


class AuthChangePasswordRequest(BaseModel):
    currentPassword: str
    newPassword: str


class DeviceScanRequest(BaseModel):
    categories: Optional[List[str]] = None


class FindingDismissRequest(BaseModel):
    snooze_hours: float = 24.0
    reason: str = ""


class FindingFixRequest(BaseModel):
    confirm: bool = False
    recipe_id: Optional[str] = None


class SttTranscribeRequest(BaseModel):
    audioBase64: str
    language: Optional[str] = None
    modelSize: Optional[str] = None


class SttFetchModelRequest(BaseModel):
    modelSize: Optional[str] = None
    size: Optional[str] = None
    confirm: bool = False


class SttInstallEngineRequest(BaseModel):
    confirm: bool = False


class AssignRecipeRequest(BaseModel):
    recipe_id: str
    inputs: Optional[Dict[str, Any]] = None
    schedule: Optional[str] = None
    autonomy_level: int = Field(default=1, ge=1, le=4)
    budget: Optional[Dict[str, Any]] = None
    armed: bool = False


_CLOUD_PROVIDERS = ("gemini", "openai", "anthropic", "openrouter")
_LOCAL_MODEL_PREFIXES = ("qwen", "llama")


def _is_local_only_model(model: str) -> bool:
    m = (model or "").strip().lower()
    if not m or "/" in m:
        return False
    return m == "aura-local" or any(m.startswith(pref) for pref in _LOCAL_MODEL_PREFIXES)


_PROVIDER_TEST_HITS: Dict[str, List[float]] = {}
_PROVIDER_TEST_LIMIT = 5
_PROVIDER_TEST_WINDOW_S = 60.0
_KEY_SCRUB_RE = re.compile(r"(AIza[0-9A-Za-z\-_]{10,}|sk-(?:ant-|or-)?[0-9A-Za-z\-_]{10,}|Bearer\s+\S+|[?&]key=[^&\s]+)", re.IGNORECASE)


def _check_provider_test_rate_limit(bucket: str) -> None:
    now = time.monotonic()
    hits = [t for t in _PROVIDER_TEST_HITS.get(bucket, []) if (now - t) < _PROVIDER_TEST_WINDOW_S]
    if len(hits) >= _PROVIDER_TEST_LIMIT:
        _PROVIDER_TEST_HITS[bucket] = hits
        raise HTTPException(status_code=429, detail="Too many connection test attempts. Wait a minute and try again.")
    hits.append(now)
    _PROVIDER_TEST_HITS[bucket] = hits


def _sanitize_provider_error(exc: Exception, raw_key: Optional[str] = None) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code if exc.response is not None else 0
        body_lower = (exc.response.text or "").lower() if exc.response is not None else ""
        if code in (400, 401, 403) or "api_key_invalid" in body_lower or "invalid api key" in body_lower:
            return "authentication or request rejected by provider"
        if code == 429:
            return "rate limited by provider"
        if code == 404:
            return "model not found — check model name for this provider"
        return f"provider returned HTTP {code}" if code else "connection failed"
    if isinstance(exc, httpx.TimeoutException):
        return "connection timed out"
    if isinstance(exc, httpx.ConnectError):
        return "could not reach provider"
    msg = str(exc) or "connection failed"
    if raw_key and raw_key in msg:
        msg = msg.replace(raw_key, "[REDACTED]")
    msg = _KEY_SCRUB_RE.sub("[REDACTED]", msg)
    low = msg.lower()
    if "key is missing" in low:
        return "API key is missing"
    if "401" in low or "403" in low or "unauthorized" in low or "invalid api key" in low:
        return "authentication failed"
    if "timed out" in low:
        return "connection timed out"
    if "connection refused" in low:
        return "could not reach provider"
    return msg[:120].strip() or "connection failed"


class QueueTaskCreateRequest(BaseModel):
    title: str
    instruction: str
    schedule: Optional[str] = None
    autonomy_level: int = Field(default=1, ge=1, le=4)
    budget: Optional[Dict[str, Any]] = None
    armed: bool = False
    plan: Optional[List[Dict[str, Any]]] = None


class QueueArmRequest(BaseModel):
    armed: bool = True


class QueueConfirmRequest(BaseModel):
    approved: bool
    step_id: Optional[int] = None
    note: str = ""


class ExecuteStepRequest(BaseModel):
    step: AgentStep
    confirmed: bool = False
    taskId: Optional[str] = None


class SaveTaskRequest(BaseModel):
    id: Optional[str] = None
    title: str
    status: str = "queued"
    planner: str = "router"
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    result_summary: str = ""
    error: str = ""
    retries: int = 0


class MemoryCreateRequest(BaseModel):
    key: str
    value: str
    category: str = "general"
    source: str = "user"


class MemoryUpdateRequest(BaseModel):
    key: Optional[str] = None
    value: str
    category: Optional[str] = None


class ConversationCreateRequest(BaseModel):
    title: str = "New conversation"


class RecoverRequest(BaseModel):
    component: str = "database"


class OneDriveConfigRequest(BaseModel):
    clientId: str
    tenantId: str = "common"
    rootFolder: str = "Aura"
    autoSync: bool = True


class PermissionGrantRequest(BaseModel):
    tool: str
    level: int = 2
    durationSeconds: int = 300
    reason: str = ""
    scope: str = "temporary"
    resource: str = ""


class UacExecuteRequest(BaseModel):
    command: str
    reason: str = ""
    confirmed: bool = False


class VerbalApprovalRequest(BaseModel):
    text: str


# -----------------------------------------------------------------------------
# Spoken Summary Helper
# -----------------------------------------------------------------------------
def summarize_tool_result(tool: str, result: Dict[str, Any]) -> str:
    if not isinstance(result, dict):
        return "Done."
    status = str(result.get("status", "")).upper()
    if status == "STOPPED":
        return "Stopped immediately."
    if result.get("error"):
        return f"Couldn't finish that: {result['error']}"
    if tool == "get_battery":
        pct = result.get("percent")
        if pct is None:
            return "I couldn't detect a battery on this device."
        plug = " and plugged in" if result.get("pluggedIn") else ""
        return f"Your battery is currently at {pct} percent{plug}."
    if tool == "system_diagnostics":
        cpu = result.get("cpuPercent", 0)
        mem = (result.get("memory") or {}).get("percentUsed", 0)
        bat = result.get("battery") or {}
        bat_part = f" Battery is at {bat['percent']}%." if bat.get("percent") is not None else ""
        return f"CPU is at {cpu}% and memory usage is {mem}%.{bat_part}"
    if tool == "open_application":
        return f"Opening {result.get('app', 'the app')}."
    if tool == "open_website":
        return f"Opening {result.get('urlOpened', 'the website')}."
    if tool == "create_folder":
        return f"Created folder {result.get('name', '')}."
    if tool == "take_screenshot":
        return "Screenshot saved."
    if tool == "find_files":
        count = result.get("count", 0)
        if count == 0:
            return f"I didn't find any matching files in {result.get('folder', 'that folder')}."
        first = result["matches"][0]["name"]
        return f"Found {count} file{'s' if count != 1 else ''}. First match is {first}."
    if tool == "list_windows":
        return f"You have {result.get('count', 0)} open windows."
    if tool == "organize_desktop_preview":
        return f"{result.get('count', 0)} loose files on Desktop can be organized."
    if tool == "organize_desktop":
        return f"Organized {result.get('movedCount', 0)} files on your Desktop."
    if tool == "media_control":
        return f"Done — {result.get('action', '').replace('_', ' ')}."
    if tool == "lock_screen":
        return "Locking your screen."
    if tool == "calculate":
        return f"That equals {result.get('result')}."
    if tool == "close_application":
        return f"Closed {result.get('processName', 'the app')}."
    if tool == "get_clipboard":
        txt = (result.get("text") or "").strip()
        return f"Your clipboard says: {txt[:120]}." if txt else "Your clipboard is empty."
    if tool == "set_clipboard":
        return "Copied to your clipboard."
    if tool == "focus_window":
        win = (result.get("window") or {}).get("title", "the window")
        return f"Switched to {win}."
    if tool == "minimize_window":
        return "Window minimized."
    if tool == "create_file":
        return "File created in your workspace."
    if tool == "run_command":
        return "Command finished." if result.get("exitCode") == 0 else f"Command exited with code {result.get('exitCode')}."
    return "Done."


# -----------------------------------------------------------------------------
# Health & Self-Healing Endpoints
# -----------------------------------------------------------------------------
@app.get("/api/health")
def get_health():
    return {
        "status": "online",
        "agent": "AURA",
        "version": "3.6.1",
        "timestamp": time.time(),
        "pythonVersion": platform.python_version(),
        "platform": platform.platform(),
        "stopped": is_stopped(),
        "isAdmin": is_process_admin(),
    }


_OLLAMA_STARTUP_STATUS: Dict[str, Any] = {"connected": False, "checkedAt": None}


def _dispatch_tool(tool: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Single source of truth executing validated tools from TOOL_REGISTRY."""
    if tool == "system_diagnostics":
        return get_system_telemetry()
    if tool == "get_battery":
        bat = get_battery_status() or {"percent": None, "pluggedIn": False}
        return {"status": "OK", **bat}
    if tool == "get_processes":
        return get_top_processes(int(params.get("limit", 10)))
    if tool == "list_windows":
        wins = list_visible_windows()
        return {"status": "OK", "count": len(wins), "windows": wins[:25]}
    if tool == "focus_window":
        return focus_window_by_title(str(params.get("title", "")))
    if tool == "minimize_window":
        return minimize_window_by_title(str(params.get("title", "")))
    if tool == "media_control":
        return control_media_or_volume(
            str(params.get("action", "play_pause")),
            int(params.get("steps", 2)),
        )
    if tool == "open_application":
        return launch_application(str(params.get("app", "")), params.get("args"))
    if tool == "open_website" or tool == "browser_open":
        return open_authorized_url(str(params.get("url", "http://127.0.0.1:8000/docs")))
    if tool == "close_application":
        return terminate_application(str(params.get("processName", "")))
    if tool == "list_directory":
        return list_directory_entries(params.get("path"))
    if tool == "find_files":
        return find_files_in_folder(str(params.get("query", "")), str(params.get("folder", "downloads")))
    if tool == "create_folder":
        return create_folder_safe(str(params.get("name", "AURA Folder")), str(params.get("location", "desktop")))
    if tool == "organize_desktop_preview":
        return plan_desktop_organization()
    if tool == "organize_desktop":
        return execute_desktop_organization()
    if tool == "open_path":
        return open_local_path(str(params.get("path", "")))
    if tool == "get_clipboard":
        return read_clipboard_text()
    if tool == "set_clipboard":
        return write_clipboard_text(str(params.get("text", "")))
    if tool == "take_screenshot":
        return capture_screenshot(params.get("filename"))
    if tool == "keyboard_action":
        return send_keyboard_keys(str(params.get("keys", "")))
    if tool == "mouse_action":
        return perform_mouse_action(
            str(params.get("action", "move")),
            int(params.get("x", 0)),
            int(params.get("y", 0)),
        )
    if tool == "lock_screen":
        return lock_workstation()
    if tool == "run_command":
        return execute_shell_command(str(params.get("command", "")))
    if tool == "calculate":
        expr = str(params.get("expr", "2 + 2"))
        val = safe_eval_math(expr)
        return {"status": "OK", "expression": expr.strip(), "result": val}
    if tool == "create_file":
        filename = str(params.get("filename", "aura_note.txt"))
        content = str(params.get("content", "# AURA Note\nCreated by AURA.\n"))
        safe_path = ARTIFACTS_DIR / os.path.basename(filename)
        safe_path.parent.mkdir(parents=True, exist_ok=True)
        safe_path.write_text(content, encoding="utf-8")
        return {"status": "CREATED", "fileCreated": str(safe_path), "sizeBytes": len(content)}
    # Module A extended tools
    if tool == "search_filesystem":
        return search_filesystem(str(params.get("root", ".")), str(params.get("pattern", "*")), int(params.get("max_results", 50)))
    if tool == "get_file_info":
        return get_file_info(str(params.get("path", "")))
    if tool == "watch_path":
        return watch_path(str(params.get("path", ".")), params.get("events"), int(params.get("duration", 3)))
    if tool == "kill_process":
        return terminate_application(str(params.get("pid_or_name", "")))
    if tool == "list_startup_programs":
        return list_startup_programs()
    if tool == "list_services":
        return list_services()
    if tool == "get_service_status":
        return get_service_status(str(params.get("name", "")))
    if tool == "start_service":
        svc = str(params.get("name", "")).strip()
        if not __import__("re").match(r"^[a-zA-Z0-9_.\- ]{1,120}$", svc):
            return {"status": "INVALID", "error": "Invalid Windows service name."}
        return request_uac_command(f"Start-Service -Name '{svc}'", "Start Windows service")
    if tool == "stop_service":
        svc = str(params.get("name", "")).strip()
        if not __import__("re").match(r"^[a-zA-Z0-9_.\- ]{1,120}$", svc):
            return {"status": "INVALID", "error": "Invalid Windows service name."}
        return request_uac_command(f"Stop-Service -Name '{svc}'", "Stop Windows service")
    if tool == "enable_disable_startup":
        return {"status": "UNSUPPORTED", "error": "Startup registry modification requires explicit UAC script review."}
    if tool == "list_windows_detailed":
        return list_windows_detailed()
    if tool == "move_resize_window":
        return move_resize_window(int(params.get("hwnd", 0)), int(params.get("x", 0)), int(params.get("y", 0)), int(params.get("w", 800)), int(params.get("h", 600)))
    if tool == "send_keys":
        target_hwnd = params.get("target_hwnd")
        if target_hwnd and platform.system().lower() == "windows":
            try:
                __import__("ctypes").windll.user32.SetForegroundWindow(int(target_hwnd))
            except Exception:
                pass
        return send_keyboard_keys(str(params.get("keys", "")))
    if tool == "click_at":
        return click_at(int(params.get("x", 0)), int(params.get("y", 0)), str(params.get("button", "left")))
    if tool == "drag":
        return drag_between(int(params.get("from_x", 0)), int(params.get("from_y", 0)), int(params.get("to_x", 0)), int(params.get("to_y", 0)))
    if tool == "read_window_text":
        return read_window_text(int(params.get("hwnd", 0)))
    if tool == "ping_host":
        return ping_host(str(params.get("host", "127.0.0.1")), int(params.get("count", 2)))
    if tool == "get_network_adapters":
        return get_network_adapters()
    if tool == "get_wifi_networks":
        return get_wifi_networks()
    if tool == "get_system_info":
        return get_system_telemetry()
    if tool == "get_event_log_errors":
        return get_event_log_errors(int(params.get("hours", 24)))
    if tool == "delete_to_recycle_bin":
        return delete_to_recycle_bin(str(params.get("path", "")))
    if tool == "scan_system_health":
        return {"status": "OK", "findings": system_scanner.scan_system_health()}
    if tool == "scan_security_posture":
        return {"status": "OK", "findings": system_scanner.scan_security_posture()}
    if tool == "scan_drivers":
        return {"status": "OK", "findings": system_scanner.scan_drivers()}
    if tool == "scan_system_problems":
        return {"status": "OK", "findings": system_scanner.scan_system_problems()}
    if tool == "run_full_device_scan":
        return {"status": "OK", **system_scanner.run_full_scan()}
    if tool == "get_screen_info":
        return ui_grounding.get_screen_info()
    if tool == "capture_screen":
        return ui_grounding.capture_screen(params.get("region"), bool(params.get("save_to_artifacts", True)))
    if tool == "read_window_ui_tree":
        return ui_grounding.read_window_ui_tree(int(params.get("hwnd", 0)), int(params.get("max_depth", 4)), int(params.get("max_nodes", 200)))
    if tool == "read_screen_text_ocr":
        return ui_grounding.read_screen_text_ocr(params.get("region"))
    if tool == "analyze_screenshot":
        settings = get_all_settings()
        return ui_grounding.analyze_screenshot(str(params.get("question", "")), params.get("region"), settings.get("ollamaUrl", "http://127.0.0.1:11434"))
    if tool == "wait_for_window":
        return ui_grounding.wait_for_window(str(params.get("title_substring", "")), float(params.get("timeout_s", 10)))
    if tool == "click_ui_element":
        return ui_grounding.click_ui_element(int(params.get("hwnd", 0)), str(params.get("name_or_automation_id", "")), params.get("control_type"))
    if tool == "type_text":
        target = int(params["target_hwnd"]) if params.get("target_hwnd") is not None else None
        return ui_grounding.type_text_safe(str(params.get("text", "")), target)
    if tool == "extract_text_from_file":
        return doc_tools.extract_text_from_file(str(params.get("path", "")), int(params.get("max_chars", 20000)))
    if tool == "summarize_or_query_file":
        return doc_tools.summarize_or_query_file(str(params.get("path", "")), str(params.get("question", "Summarize key points.")))
    if tool == "read_table_data":
        return doc_tools.read_table_data(str(params.get("path", "")), params.get("sheet"), int(params.get("max_rows", 200)))
    if tool == "ocr_image":
        return doc_tools.ocr_image(str(params.get("path", "")))
    if tool == "extract_archive_listing":
        return doc_tools.extract_archive_listing(str(params.get("path", "")), int(params.get("max_entries", 200)))
    if tool == "search_files_content":
        return doc_tools.search_files_content(str(params.get("root", "")), str(params.get("query", "")), params.get("extensions"), int(params.get("max_results", 30)))
    if tool == "create_report_file":
        return doc_tools.create_report_file(str(params.get("title", "report")), str(params.get("content", "")), str(params.get("format", "md")), params.get("dir"))
    return {"status": "UNKNOWN_TOOL", "error": f"Unknown tool '{tool}'."}


task_queue_worker = TaskQueueWorker(_dispatch_tool)
orchestrator = TaskOrchestrator(_dispatch_tool)
bg_task_executor = BackgroundTaskExecutor(orchestrator, poll_seconds=5.0)


@app.on_event("startup")
async def _detect_ollama_on_startup():
    global _OLLAMA_STARTUP_STATUS
    try:
        settings = get_all_settings()
        _OLLAMA_STARTUP_STATUS = await get_ollama_status(settings.get("ollamaUrl"))
        if _OLLAMA_STARTUP_STATUS.get("connected"):
            log_event("INFO", f"Detected local Ollama {_OLLAMA_STARTUP_STATUS.get('version')} ({_OLLAMA_STARTUP_STATUS.get('modelCount', 0)} models).", "ollama_runtime")
    except Exception:
        pass
    if os.environ.get("AURA_DISABLE_QUEUE_WORKER") != "1":
        await bg_task_executor.start()


@app.on_event("shutdown")
async def _stop_queue_worker():
    task_queue_worker.stop()
    await bg_task_executor.stop()


@app.get("/api/health/full", dependencies=[Depends(verify_session_token)])
def get_full_health():
    settings = get_all_settings()
    telemetry = get_system_telemetry()
    return collect_full_health(telemetry, settings.get("provider", "builtin"), settings.get("ollamaUrl", ""))


@app.get("/api/runtime/ollama/status", dependencies=[Depends(verify_session_token)])
async def api_ollama_status(ollamaUrl: Optional[str] = None):
    settings = get_all_settings()
    return await get_ollama_status(ollamaUrl or settings.get("ollamaUrl"))


@app.get("/api/runtime/ollama/models", dependencies=[Depends(verify_session_token)])
async def api_ollama_models(ollamaUrl: Optional[str] = None):
    settings = get_all_settings()
    return await list_ollama_models(ollamaUrl or settings.get("ollamaUrl"))


@app.get("/api/stt/status", dependencies=[Depends(verify_session_token)])
def api_stt_status(modelSize: Optional[str] = None):
    settings = get_all_settings()
    return aura_stt.get_stt_status(
        modelSize or settings.get("sttModelSize", "base"),
        selected_engine=settings.get("sttEngine", "auto"),
    )


@app.post("/api/stt/install-engine", dependencies=[Depends(verify_session_token)])
async def api_stt_install_engine(req: SttInstallEngineRequest):
    if not req.confirm:
        raise HTTPException(status_code=403, detail="Explicit confirmation (confirm=true) is required to install the Local STT engine.")
    try:
        res = await asyncio.to_thread(aura_stt.install_stt_engine, True)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    record_audit("stt_install_engine", "CONTROL", {"ok": bool(res.get("ok"))}, True, str(res.get("status", "failed")).lower(), {"ok": bool(res.get("ok")), "status": res.get("status", "")})
    return res


@app.post("/api/stt/fetch-model", dependencies=[Depends(verify_session_token)])
async def api_stt_fetch_model(req: SttFetchModelRequest):
    if not req.confirm:
        raise HTTPException(status_code=403, detail="Explicit confirmation (confirm=true) is required to download an STT model.")
    chosen_size = (req.size or req.modelSize or "base").strip()
    try:
        res = await asyncio.to_thread(aura_stt.fetch_stt_model, chosen_size, True)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    record_audit("stt_fetch_model", "CONTROL", {"modelSize": chosen_size}, True, str(res.get("status", "failed")).lower(), {"ok": bool(res.get("ok"))})
    return res


@app.post("/api/stt/transcribe", dependencies=[Depends(verify_session_token)])
async def api_stt_transcribe(req: SttTranscribeRequest):
    settings = get_all_settings()
    raw_b64 = (req.audioBase64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        audio_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 audio payload.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Audio payload is empty.")
    res = await aura_stt.transcribe_wav_async(
        audio_bytes,
        language=req.language or settings.get("speechLocale", "en-IN"),
        model_size=req.modelSize or settings.get("sttModelSize", "base"),
    )
    if res.get("status") == "INVALID":
        raise HTTPException(status_code=400, detail=res.get("error", "Invalid WAV audio."))
    record_audit(
        "stt_transcribe",
        "READ",
        {"bytes": len(audio_bytes), "engine": res.get("engine", "none")},
        True,
        "ok" if res.get("ok") else "failed",
        {"ok": bool(res.get("ok")), "engine": res.get("engine", "none"), "status": res.get("status", "")},
        duration_ms=res.get("duration_ms"),
    )
    return res


@app.post("/api/runtime/ollama/pull", dependencies=[Depends(verify_session_token)])
async def api_ollama_pull(req: OllamaPullRequest):
    settings = get_all_settings()
    target_url = req.ollamaUrl or settings.get("ollamaUrl")

    async def event_stream():
        async for evt in stream_pull_model(req.model, target_url):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/providers/test", dependencies=[Depends(verify_session_token)])
async def api_providers_test(req: ProviderTestRequest, x_aura_token: Optional[str] = Header(default=None)):
    """Ephemerally verify provider connectivity; never persists, logs, or returns API keys."""
    provider = (req.provider or "").strip().lower()
    allowed = ("gemini", "openai", "anthropic", "openrouter", "ollama", "builtin")
    if provider not in allowed:
        raise HTTPException(status_code=400, detail=f"Unsupported provider '{provider}'.")

    bucket = (x_aura_token or "local")[:32]
    _check_provider_test_rate_limit(bucket)

    settings = get_all_settings()
    t0 = time.monotonic()

    if provider == "builtin":
        record_audit("provider_test", "READ", {"provider": provider}, True, "ok", {"provider": provider, "ok": True, "latency_ms": 0.0, "error_summary": ""}, duration_ms=0.0)
        return {"ok": True, "latency_ms": 0.0}

    if provider == "ollama":
        try:
            st = await get_ollama_status(settings.get("ollamaUrl"))
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            ok = bool(st.get("connected"))
            err = "" if ok else _sanitize_provider_error(RuntimeError(st.get("error") or "could not reach provider"))
            record_audit("provider_test", "READ", {"provider": provider}, True, "ok" if ok else "failed", {"provider": provider, "ok": ok, "latency_ms": latency_ms, "error_summary": err}, duration_ms=latency_ms)
            out: Dict[str, Any] = {"ok": ok, "latency_ms": latency_ms, "models": int(st.get("modelCount", 0))}
            if err:
                out["error"] = err
            return out
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            err = _sanitize_provider_error(exc)
            record_audit("provider_test", "READ", {"provider": provider}, True, "failed", {"provider": provider, "ok": False, "latency_ms": latency_ms, "error_summary": err}, duration_ms=latency_ms)
            return {"ok": False, "latency_ms": latency_ms, "models": 0, "error": err}

    # Cloud providers: reject incompatible local-only model IDs before calling remote API
    req_model = (req.model or "").strip()
    if not req_model and (settings.get("provider") or "").lower() == provider:
        req_model = str(settings.get("model") or "").strip()
    if provider in _CLOUD_PROVIDERS and _is_local_only_model(req_model):
        raise HTTPException(
            status_code=400,
            detail=f"Select a valid {provider} model ('{req_model}' is a local-only model).",
        )

    api_key = (req.apiKey or "").strip()
    if not api_key:
        record_audit("provider_test", "READ", {"provider": provider}, True, "failed", {"provider": provider, "ok": False, "latency_ms": 0.0, "error_summary": "API key is missing"}, duration_ms=0.0)
        return {"ok": False, "latency_ms": 0.0, "error": "API key is missing"}

    model = req_model
    try:
        await _call_single_provider(
            provider=provider,
            model=model,
            api_key=api_key,
            ollama_url="",
            messages=[{"role": "user", "content": "OK"}],
            system_prompt="Reply with OK only.",
        )
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        record_audit("provider_test", "READ", {"provider": provider}, True, "ok", {"provider": provider, "ok": True, "latency_ms": latency_ms, "error_summary": ""}, duration_ms=latency_ms)
        return {"ok": True, "latency_ms": latency_ms}
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        err = _sanitize_provider_error(exc, raw_key=api_key)
        record_audit("provider_test", "READ", {"provider": provider}, True, "failed", {"provider": provider, "ok": False, "latency_ms": latency_ms, "error_summary": err}, duration_ms=latency_ms)
        return {"ok": False, "latency_ms": latency_ms, "error": err}


@app.post("/api/eval/run", dependencies=[Depends(verify_session_token)])
async def api_eval_run(req: EvalRunRequest):
    """Run the repeatable AI-behavior eval harness (key is ephemeral and never persisted)."""
    provider = (req.provider or "builtin").strip().lower()
    if provider not in ("builtin", "ollama", "gemini", "openai", "anthropic", "openrouter"):
        raise HTTPException(status_code=400, detail=f"Unsupported provider '{provider}'.")
    settings = get_all_settings()
    report = await run_eval(
        provider=provider,
        api_key=(req.apiKey or "").strip() or None,
        model=(req.model or "").strip(),
        ollama_url=settings.get("ollamaUrl", "http://127.0.0.1:11434"),
        force_llm=bool(req.forceLlm),
    )
    return {
        "provider": report["provider"],
        "model": report["model"],
        "mode": report.get("mode", "router"),
        "overall": report["overall"],
        "byCategory": report["byCategory"],
        "reportPath": report["reportPath"],
    }


# -----------------------------------------------------------------------------
# Local Offline Authentication (v4.0)
# -----------------------------------------------------------------------------
@app.get("/api/auth/status")
def api_auth_status(x_aura_user_token: Optional[str] = Header(default=None)):
    return aura_auth.get_auth_status(x_aura_user_token)


@app.post("/api/auth/setup")
def api_auth_setup(req: AuthSetupRequest):
    try:
        user = aura_auth.create_user(req.username, req.password, setup_only=True)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    sess = aura_auth.create_session(user["id"])
    return {"user": user, "token": sess["token"], "expires_at": sess["expires_at"]}


@app.post("/api/auth/login")
def api_auth_login(req: AuthLoginRequest):
    try:
        user = aura_auth.verify_user(req.username, req.password)
    except PermissionError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    sess = aura_auth.create_session(user["id"])
    return {"user": user, "token": sess["token"], "expires_at": sess["expires_at"]}


@app.post("/api/auth/logout")
def api_auth_logout(x_aura_user_token: Optional[str] = Header(default=None)):
    ok = aura_auth.revoke_session(x_aura_user_token)
    return {"logged_out": ok}


@app.get("/api/auth/me")
def api_auth_me(user: Dict[str, Any] = Depends(_require_user_session)):
    return {"user": user}


@app.post("/api/auth/change-password")
def api_auth_change_password(req: AuthChangePasswordRequest, user: Dict[str, Any] = Depends(_require_user_session)):
    try:
        aura_auth.change_password(user["id"], req.currentPassword, req.newPassword)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    sess = aura_auth.create_session(user["id"])
    return {"changed": True, "token": sess["token"], "expires_at": sess["expires_at"]}


# -----------------------------------------------------------------------------
# Read-Only Device Health / Security / Driver Scanner (v4.0)
# -----------------------------------------------------------------------------
@app.post("/api/device/scan", dependencies=[Depends(verify_session_token)])
def api_device_scan(req: Optional[DeviceScanRequest] = None):
    cats = req.categories if req else None
    return system_scanner.run_full_scan(categories=cats)


@app.get("/api/device/scan/latest", dependencies=[Depends(verify_session_token)])
def api_device_scan_latest():
    return {"scan": system_scanner.get_latest_scan()}


@app.post("/api/device/findings/{finding_id}/dismiss", dependencies=[Depends(verify_session_token)])
def api_device_finding_dismiss(finding_id: str, req: FindingDismissRequest):
    return system_scanner.dismiss_finding(finding_id, snooze_hours=req.snooze_hours, reason=req.reason)


@app.post("/api/device/findings/{finding_id}/fix", dependencies=[Depends(verify_session_token)])
def api_device_finding_fix(finding_id: str, req: FindingFixRequest):
    recipe_id = (req.recipe_id or "").strip()
    if not recipe_id:
        latest = system_scanner.get_latest_scan()
        found = next((f for f in (latest or {}).get("findings", []) if f["id"] == finding_id), None)
        recipe_id = str(((found or {}).get("proposed_action") or {}).get("recipe_id") or "")
    if not recipe_id:
        raise HTTPException(status_code=400, detail="No fix recipe associated with this finding.")
    try:
        return system_scanner.execute_fix_recipe(recipe_id, finding_id, confirmed=bool(req.confirm))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@app.get("/api/incidents", dependencies=[Depends(verify_session_token)])
def api_list_incidents(limit: int = Query(default=40, ge=1, le=200)):
    return {"incidents": list_incidents(limit)}


@app.get("/api/incidents/analyze", dependencies=[Depends(verify_session_token)])
def api_analyze_incidents():
    return analyze_recent_errors()


@app.post("/api/incidents/recover", dependencies=[Depends(verify_session_token)])
def api_recover_component(req: RecoverRequest):
    return safe_recover_component(req.component)


@app.get("/api/logs", dependencies=[Depends(verify_session_token)])
def api_get_logs(limit: int = Query(default=80, ge=1, le=250)):
    return {"logs": get_recent_logs(limit)}


# -----------------------------------------------------------------------------
# System Telemetry & Emergency Stop
# -----------------------------------------------------------------------------
@app.get("/api/system/info", dependencies=[Depends(verify_session_token)])
def get_system_info():
    return get_system_telemetry()


@app.get("/api/system/processes", dependencies=[Depends(verify_session_token)])
def api_get_processes(limit: int = Query(default=12, ge=1, le=30)):
    return get_top_processes(limit)


@app.post("/api/control/stop", dependencies=[Depends(verify_session_token)])
def api_emergency_stop():
    log_event("WARNING", "Emergency STOP triggered by user.", "device_control")
    record_audit("emergency_stop", "CONTROL", {}, True, "stopped", {"stopped": True})
    task_queue_worker.abort_active()
    orchestrator.abort_all()
    return trigger_emergency_stop()


@app.post("/api/control/reset-stop", dependencies=[Depends(verify_session_token)])
def api_reset_emergency_stop():
    return reset_emergency_stop()


# -----------------------------------------------------------------------------
# Settings
# -----------------------------------------------------------------------------
@app.get("/api/settings", dependencies=[Depends(verify_session_token)])
def api_get_settings():
    return {"settings": get_all_settings()}


@app.put("/api/settings", dependencies=[Depends(verify_session_token)])
def api_update_settings(payload: Dict[str, Any]):
    return {"settings": update_settings(payload)}


# -----------------------------------------------------------------------------
# Conversations
# -----------------------------------------------------------------------------
@app.get("/api/conversations", dependencies=[Depends(verify_session_token)])
def api_list_conversations(limit: int = Query(default=50, ge=1, le=200)):
    return {"conversations": list_conversations(limit)}


@app.post("/api/conversations", dependencies=[Depends(verify_session_token)])
def api_create_conversation(req: ConversationCreateRequest):
    return {"conversation": create_conversation(req.title)}


@app.get("/api/conversations/{conversation_id}", dependencies=[Depends(verify_session_token)])
def api_get_conversation(conversation_id: str):
    return {"conversationId": conversation_id, "messages": get_conversation_messages(conversation_id)}


@app.delete("/api/conversations/{conversation_id}", dependencies=[Depends(verify_session_token)])
def api_delete_conversation(conversation_id: str):
    return {"deleted": delete_conversation(conversation_id)}


@app.delete("/api/conversations", dependencies=[Depends(verify_session_token)])
def api_clear_conversations():
    return {"deletedCount": clear_all_conversations()}


# -----------------------------------------------------------------------------
# Memory
# -----------------------------------------------------------------------------
@app.get("/api/memories", dependencies=[Depends(verify_session_token)])
def api_list_memories(category: Optional[str] = None, query: Optional[str] = None):
    return {"memories": list_memories(category=category, query=query)}


@app.get("/api/languages")
def api_languages():
    return {"languages": SUPPORTED_LANGUAGES}


@app.post("/api/permissions/parse-verbal")
def api_parse_verbal(req: VerbalApprovalRequest):
    return {"decision": parse_verbal_approval(req.text)}


@app.get("/api/permissions/active", dependencies=[Depends(verify_session_token)])
def api_permissions_active():
    return {"grants": permission_manager.list_active(), "isAdmin": is_process_admin()}


@app.get("/api/permissions/history", dependencies=[Depends(verify_session_token)])
def api_permissions_history(limit: int = Query(default=50, ge=1, le=200)):
    return {"history": permission_manager.list_history(limit)}


@app.post("/api/permissions/grant", dependencies=[Depends(verify_session_token)])
def api_permissions_grant(req: PermissionGrantRequest):
    if req.level >= 3:
        raise HTTPException(status_code=400, detail="Level 3 administrator access cannot be pre-granted; use Windows UAC per action.")
    grant = permission_manager.grant(
        tool=req.tool,
        level=req.level,
        duration_seconds=req.durationSeconds,
        reason=req.reason,
        scope=req.scope,
        resource=req.resource,
    )
    record_audit("permission_grant", "CONTROL", req.model_dump(), True, "granted", grant)
    return {"grant": grant}


@app.delete("/api/permissions/revoke/{grant_id}", dependencies=[Depends(verify_session_token)])
def api_permissions_revoke(grant_id: str):
    return {"revoked": permission_manager.revoke(grant_id)}


@app.post("/api/permissions/revoke-all", dependencies=[Depends(verify_session_token)])
def api_permissions_revoke_all():
    count = permission_manager.revoke_all()
    record_audit("permission_revoke_all", "CONTROL", {}, True, "revoked_all", {"count": count})
    return {"revokedCount": count}


@app.post("/api/permissions/uac-execute", dependencies=[Depends(verify_session_token)])
def api_uac_execute(req: UacExecuteRequest):
    if not req.confirmed:
        record_audit("uac_execute", "ADMIN", {"command": req.command, "reason": req.reason}, False, "denied_unconfirmed", {})
        raise HTTPException(status_code=403, detail="Explicit user approval is required before requesting Windows UAC elevation.")
    result = request_uac_command(req.command, req.reason)
    record_audit("uac_execute", "ADMIN", {"command": req.command, "reason": req.reason}, True, result.get("status", "done"), result)
    return result


# -----------------------------------------------------------------------------
# Microsoft OneDrive Integration
# -----------------------------------------------------------------------------
@app.get("/api/onedrive/status", dependencies=[Depends(verify_session_token)])
def api_onedrive_status():
    return onedrive_service.get_status()


@app.put("/api/onedrive/config", dependencies=[Depends(verify_session_token)])
def api_onedrive_config(req: OneDriveConfigRequest):
    return {"config": onedrive_service.save_config(req.clientId, req.tenantId, req.rootFolder, req.autoSync)}


@app.post("/api/onedrive/auth/start", dependencies=[Depends(verify_session_token)])
async def api_onedrive_auth_start():
    return await onedrive_service.start_device_auth()


@app.post("/api/onedrive/auth/poll", dependencies=[Depends(verify_session_token)])
async def api_onedrive_auth_poll():
    return await onedrive_service.poll_device_auth()


@app.post("/api/onedrive/disconnect", dependencies=[Depends(verify_session_token)])
def api_onedrive_disconnect():
    return onedrive_service.disconnect()


@app.post("/api/onedrive/sync", dependencies=[Depends(verify_session_token)])
async def api_onedrive_sync():
    return await onedrive_service.flush_queue()


@app.get("/api/onedrive/export-memory", dependencies=[Depends(verify_session_token)])
def api_onedrive_export_memory():
    return {"memories": list_memories(), "exportedAt": time.time()}


# -----------------------------------------------------------------------------
# Proactive Intelligence (quiet, non-intrusive alerts)
# -----------------------------------------------------------------------------
@app.get("/api/proactive/check", dependencies=[Depends(verify_session_token)])
def api_proactive_check():
    settings = get_all_settings()
    if not settings.get("proactiveNotifications", True):
        return {"notices": []}
    notices = []
    recent_tasks = list_tasks(limit=10)
    failed = [t for t in recent_tasks if t["status"] == "failed"]
    if failed:
        notices.append({"type": "task_failed", "message": f"{len(failed)} recent task(s) failed."})
    incidents = list_incidents(limit=10)
    unresolved = [i for i in incidents if not i["recovered"] and i["severity"] in ("error", "critical")]
    if unresolved:
        notices.append({"type": "incident", "message": f"{len(unresolved)} unresolved system issue(s)."})
    od_status = onedrive_service.get_status()
    if od_status["queuedCount"] > 0 and not od_status["connected"]:
        notices.append({"type": "onedrive_queue", "message": f"{od_status['queuedCount']} item(s) waiting for OneDrive sync."})
    return {"notices": notices}


def _memory_folder(category: str) -> str:
    return "UserPreferences" if category == "preference" else ("ProjectMemory" if category == "project" else "Memory")


@app.post("/api/memories", dependencies=[Depends(verify_session_token)])
def api_save_memory(req: MemoryCreateRequest):
    settings = get_all_settings()
    if not settings.get("memoryEnabled", True):
        raise HTTPException(status_code=400, detail="Memory is currently disabled in Settings.")
    mem = save_memory(req.key, req.value, req.category, req.source)
    if settings.get("autoSyncOneDrive", True):
        onedrive_service.enqueue_change(_memory_folder(req.category), f"{mem['id']}.json", mem, source="memory", op="upsert")
    return {"memory": mem}


@app.put("/api/memories/{memory_id}", dependencies=[Depends(verify_session_token)])
def api_update_memory(memory_id: str, req: MemoryUpdateRequest):
    updated = update_memory(memory_id, req.value, key=req.key, category=req.category)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory not found.")
    settings = get_all_settings()
    if settings.get("autoSyncOneDrive", True):
        onedrive_service.enqueue_change(_memory_folder(updated["category"]), f"{updated['id']}.json", updated, source="memory", op="upsert")
    return {"memory": updated}


@app.delete("/api/memories/{memory_id}", dependencies=[Depends(verify_session_token)])
def api_delete_memory(memory_id: str):
    existing = next((m for m in list_memories() if m["id"] == memory_id), None)
    deleted = delete_memory(memory_id)
    if deleted and existing:
        settings = get_all_settings()
        if settings.get("autoSyncOneDrive", True):
            onedrive_service.enqueue_change(_memory_folder(existing["category"]), f"{memory_id}.json", {"id": memory_id, "deleted": True}, source="memory", op="delete")
    return {"deleted": deleted}


# -----------------------------------------------------------------------------
# Chat (Voice-First Conversational AI)
# -----------------------------------------------------------------------------
@app.post("/api/chat", dependencies=[Depends(verify_session_token)])
async def chat_handler(req: ChatRequest):
    settings = get_all_settings()
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")

    conv_id = ensure_conversation(req.conversationId, title_hint=last_user[:60] or "New conversation")
    if last_user:
        add_message(conv_id, "user", last_user, mode="chat")

    memories = list_memories() if settings.get("memoryEnabled", True) else []
    provider = req.provider or settings.get("provider", "builtin")
    model = req.model or settings.get("model", "")
    fallback_provider = req.fallbackProvider or settings.get("fallbackProvider", "builtin")
    fallback_model = req.fallbackModel or settings.get("fallbackModel", "")
    ollama_url = req.ollamaUrl or settings.get("ollamaUrl", "http://localhost:11434")

    turn = await generate_chat_turn(
        messages=messages,
        memories=memories,
        provider=provider,
        api_key=req.apiKey,
        model=model,
        fallback_provider=fallback_provider,
        fallback_model=fallback_model,
        fallback_api_key=req.fallbackApiKey,
        ollama_url=ollama_url,
        preferred_language=settings.get("language", "auto"),
    )

    saved_memory = None
    if turn.get("memoryHint") and settings.get("memoryEnabled", True):
        mh = turn["memoryHint"]
        saved_memory = save_memory(mh["key"], mh["value"], mh.get("category", "general"), source="conversation")
        if settings.get("autoSyncOneDrive", True):
            onedrive_service.enqueue_change("Memory", f"{saved_memory['id']}.json", saved_memory, source="conversation")

    add_message(
        conv_id,
        "assistant",
        turn["content"],
        mode=turn.get("mode", "chat"),
        metadata={"provider": turn.get("provider"), "fallbackUsed": turn.get("fallbackUsed", False), "language": turn.get("language", "en")},
    )

    return {
        "role": "assistant",
        "conversationId": conv_id,
        "content": turn["content"],
        "mode": turn.get("mode", "chat"),
        "steps": turn.get("steps", []),
        "language": turn.get("language", "en"),
        "mixedLanguage": turn.get("mixedLanguage", False),
        "memorySaved": saved_memory,
        "provider": turn.get("provider", provider),
        "fallbackUsed": turn.get("fallbackUsed", False),
        "prosody": turn.get("prosody"),
        "emotion": turn.get("emotion"),
        "timestamp": time.time(),
    }


# -----------------------------------------------------------------------------
# Agent Tools, Tasks, Audit & Execution
# -----------------------------------------------------------------------------
@app.get("/api/agent/tools")
def get_agent_tools():
    return {"tools": TOOL_REGISTRY}


@app.get("/api/agent/tasks", dependencies=[Depends(verify_session_token)])
def api_list_tasks(limit: int = Query(default=50, ge=1, le=200)):
    return {"tasks": list_tasks(limit)}


@app.post("/api/agent/tasks", dependencies=[Depends(verify_session_token)])
def api_save_task(req: SaveTaskRequest):
    return {"task": save_task(req.model_dump())}


@app.get("/api/agent/audit", dependencies=[Depends(verify_session_token)])
def api_list_audit(limit: int = Query(default=80, ge=1, le=200)):
    return {"logs": list_audit_logs(limit)}


@app.post("/api/chat/stream", dependencies=[Depends(verify_session_token)])
async def chat_stream_handler(req: ChatRequest):
    if req.interrupt_of is not None:
        orchestrator.pause_task(req.interrupt_of)
    settings = get_all_settings()
    messages = [{"role": m.role, "content": m.content} for m in req.messages]
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    conv_id = ensure_conversation(req.conversationId, title_hint=last_user[:60] or "New conversation")
    if last_user:
        add_message(conv_id, "user", last_user, mode="chat")

    memories = list_memories() if settings.get("memoryEnabled", True) else []
    provider = req.provider or settings.get("provider", "builtin")
    model = req.model or settings.get("model", "")
    fallback_provider = req.fallbackProvider or settings.get("fallbackProvider", "builtin")
    fallback_model = req.fallbackModel or settings.get("fallbackModel", "")
    ollama_url = req.ollamaUrl or settings.get("ollamaUrl", "http://127.0.0.1:11434")

    async def sse_gen():
        async for evt in stream_chat_tokens(
            messages=messages,
            memories=memories,
            provider=provider,
            api_key=req.apiKey,
            model=model,
            fallback_provider=fallback_provider,
            fallback_model=fallback_model,
            fallback_api_key=req.fallbackApiKey,
            ollama_url=ollama_url,
            preferred_language=settings.get("language", "auto"),
        ):
            evt["conversationId"] = conv_id
            if evt.get("type") == "done":
                add_message(
                    conv_id,
                    "assistant",
                    evt.get("content", ""),
                    mode="chat",
                    metadata={"provider": evt.get("provider"), "fallbackUsed": evt.get("fallbackUsed", False), "streamed": True},
                )
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(sse_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/agent/plan", dependencies=[Depends(verify_session_token)])
async def plan_task(req: AgentPlanRequest):
    settings = get_all_settings()
    plan = await synthesize_llm_plan(
        task=req.task,
        provider=req.provider or settings.get("provider", "builtin"),
        api_key=req.apiKey,
        model=req.model or settings.get("model", ""),
        ollama_url=req.ollamaUrl or settings.get("ollamaUrl", "http://localhost:11434"),
        fallback_provider=req.fallbackProvider or settings.get("fallbackProvider", "builtin"),
        fallback_model=req.fallbackModel or settings.get("fallbackModel", ""),
        fallback_api_key=req.fallbackApiKey,
    )
    saved = save_task({
        "title": req.task,
        "status": "queued",
        "planner": plan["planner"],
        "steps": plan["steps"],
    })
    return {
        "task": req.task,
        "planId": saved["id"],
        "planner": plan["planner"],
        "steps": plan["steps"],
    }


# -----------------------------------------------------------------------------
# Persistent Task Assignment Queue (v3.8)
# -----------------------------------------------------------------------------
# -----------------------------------------------------------------------------
# v4.0 Module A5, B3, C, D Additive Endpoints
# -----------------------------------------------------------------------------
@app.get("/api/device/capabilities")
def api_device_capabilities():
    """Public-safe capability manifest (no secrets)."""
    return {"capabilities": CAPABILITIES, "count": len(CAPABILITIES)}


@app.get("/api/emotion/state", dependencies=[Depends(verify_session_token)])
def api_emotion_state():
    return {"emotion": emotion.get_state(apply_decay=True)}


@app.post("/api/emotion/set", dependencies=[Depends(verify_session_token)])
def api_emotion_set(req: EmotionSetRequest):
    return {"emotion": emotion.set_emotion_manual(req.label, req.valence, req.arousal, req.dominance)}


@app.get("/api/personality", dependencies=[Depends(verify_session_token)])
def api_personality_get():
    return {"traits": personality.get_personality(), "presets": personality.VOICE_STYLE_PRESETS}


@app.put("/api/personality", dependencies=[Depends(verify_session_token)])
def api_personality_put(payload: Dict[str, Any]):
    return {"traits": personality.set_personality(payload)}


@app.post("/api/personality/preset", dependencies=[Depends(verify_session_token)])
def api_personality_preset(req: PersonalityPresetRequest):
    try:
        res = personality.apply_preset(req.preset)
        emotion.set_emotion_manual(label=res["emotion"])
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/orchestrator/status", dependencies=[Depends(verify_session_token)])
def api_orchestrator_status():
    return orchestrator.get_status()


@app.post("/api/tasks/assign", dependencies=[Depends(verify_session_token)])
async def api_tasks_assign(req: QueueTaskCreateRequest):
    return await api_queue_create(req)


@app.get("/api/recipes", dependencies=[Depends(verify_session_token)])
def api_recipes_list():
    return {"recipes": aura_recipes.list_recipes()}


@app.get("/api/recipes/{recipe_id}", dependencies=[Depends(verify_session_token)])
def api_recipes_get(recipe_id: str):
    rec = aura_recipes.get_recipe(recipe_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Recipe not found.")
    return {"recipe": rec}


@app.post("/api/tasks/assign-recipe", dependencies=[Depends(verify_session_token)])
def api_tasks_assign_recipe(req: AssignRecipeRequest):
    if req.schedule and not is_valid_schedule(req.schedule):
        raise HTTPException(status_code=400, detail="Schedule must be a 5-field cron expression.")
    rec = aura_recipes.get_recipe(req.recipe_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Recipe '{req.recipe_id}' not found.")
    plan_steps = aura_recipes.render_recipe_plan(req.recipe_id, req.inputs)
    next_fire = compute_next_fire_at(req.schedule) if (req.schedule and req.armed) else None
    task = create_queued_task(
        title=rec["title"],
        instruction=f"Recipe: {rec['id']}",
        schedule=req.schedule,
        autonomy_level=req.autonomy_level,
        budget=req.budget,
        plan=plan_steps,
        armed=bool(req.armed),
        state="pending",
        next_fire_at=next_fire,
    )
    return {"task": task, "recipe": rec["id"]}


@app.post("/api/tasks/{task_id}/arm", dependencies=[Depends(verify_session_token)])
def api_tasks_arm(task_id: int, req: QueueArmRequest):
    return api_queue_arm(task_id, req)


@app.post("/api/tasks/{task_id}/run-now", dependencies=[Depends(verify_session_token)])
def api_tasks_run_now(task_id: int):
    task = get_queued_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    reset_emergency_stop()
    return orchestrator.submit_task(task_id, priority="normal", async_run=True)


@app.get("/api/tasks/queue", dependencies=[Depends(verify_session_token)])
def api_tasks_queue(limit: int = Query(default=50, ge=1, le=200)):
    return {"tasks": list_queued_tasks(limit)}


@app.get("/api/tasks/{task_id}/steps", dependencies=[Depends(verify_session_token)])
def api_tasks_steps(task_id: int):
    task = get_queued_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return {"taskId": task_id, "steps": task.get("steps", [])}


@app.post("/api/tasks/{task_id}/abort", dependencies=[Depends(verify_session_token)])
def api_tasks_abort(task_id: int):
    ok = orchestrator.abort_task(task_id)
    task_queue_worker.abort_active(task_id)
    return {"aborted": ok, "taskId": task_id}


@app.post("/api/tasks/{task_id}/pause", dependencies=[Depends(verify_session_token)])
def api_tasks_pause(task_id: int):
    ok = orchestrator.pause_task(task_id)
    return {"paused": ok, "taskId": task_id}


@app.post("/api/tasks/{task_id}/resume", dependencies=[Depends(verify_session_token)])
def api_tasks_resume(task_id: int):
    task = orchestrator.resume_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found.")
    return {"task": task}


@app.post("/api/tasks/{task_id}/confirm", dependencies=[Depends(verify_session_token)])
def api_tasks_confirm(task_id: int, req: QueueConfirmRequest):
    res = orchestrator.confirm_task_step(task_id, approved=req.approved, step_id=req.step_id, note=req.note, async_run=True)
    if res is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("reason", "Cannot confirm task step."))
    return res


@app.get("/api/queue", dependencies=[Depends(verify_session_token)])
def api_queue_list(limit: int = Query(default=50, ge=1, le=200)):
    return {"tasks": list_queued_tasks(limit)}


@app.post("/api/queue", dependencies=[Depends(verify_session_token)])
async def api_queue_create(req: QueueTaskCreateRequest):
    if req.schedule and not is_valid_schedule(req.schedule):
        raise HTTPException(status_code=400, detail="Schedule must be a 5-field cron expression or 'on_wifi_connect'.")
    plan_steps = req.plan
    if plan_steps is None:
        settings = get_all_settings()
        synthesized = await synthesize_llm_plan(
            task=req.instruction,
            provider=settings.get("provider", "builtin"),
            model=settings.get("model", ""),
            ollama_url=settings.get("ollamaUrl", "http://127.0.0.1:11434"),
        )
        plan_steps = synthesized.get("steps", [])
    # Keep only valid tools from TOOL_REGISTRY
    validated = [s for s in (plan_steps or []) if str(s.get("tool", "")) in TOOL_REGISTRY]
    next_fire = compute_next_fire_at(req.schedule) if (req.schedule and req.armed) else None
    task = create_queued_task(
        title=req.title,
        instruction=req.instruction,
        schedule=req.schedule,
        autonomy_level=req.autonomy_level,
        budget=req.budget,
        plan=validated,
        armed=req.armed,
        state="pending",
        next_fire_at=next_fire,
    )
    return {"task": task}


@app.get("/api/queue/{task_id}", dependencies=[Depends(verify_session_token)])
def api_queue_get(task_id: int):
    task = get_queued_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Queued task not found.")
    return {"task": task}


@app.post("/api/queue/{task_id}/arm", dependencies=[Depends(verify_session_token)])
def api_queue_arm(task_id: int, req: QueueArmRequest):
    existing = get_queued_task(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Queued task not found.")
    next_fire = compute_next_fire_at(existing.get("schedule")) if (req.armed and existing.get("schedule")) else None
    orchestrator.clear_task_confirmations(task_id)
    task = update_queued_task(task_id, armed=1 if req.armed else 0, next_fire_at=next_fire)
    return {"task": task}


@app.post("/api/queue/{task_id}/pause", dependencies=[Depends(verify_session_token)])
def api_queue_pause(task_id: int):
    task_queue_worker.abort_active(task_id)
    task = update_queued_task(task_id, state="paused")
    if not task:
        raise HTTPException(status_code=404, detail="Queued task not found.")
    return {"task": task}


@app.post("/api/queue/{task_id}/abort", dependencies=[Depends(verify_session_token)])
def api_queue_abort(task_id: int):
    task_queue_worker.abort_active(task_id)
    task = update_queued_task(task_id, state="aborted")
    if not task:
        raise HTTPException(status_code=404, detail="Queued task not found.")
    return {"task": task}


@app.post("/api/queue/{task_id}/run", dependencies=[Depends(verify_session_token)])
def api_queue_run(task_id: int):
    task = get_queued_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Queued task not found.")
    reset_emergency_stop()
    updated = update_queued_task(task_id, state="pending", armed=1)
    return {"task": updated}


@app.delete("/api/queue/{task_id}", dependencies=[Depends(verify_session_token)])
def api_queue_delete(task_id: int):
    task_queue_worker.abort_active(task_id)
    return {"deleted": delete_queued_task(task_id)}


@app.post("/api/agent/execute-step", dependencies=[Depends(verify_session_token)])
async def execute_step(req: ExecuteStepRequest):
    step = req.step
    tool_meta = TOOL_REGISTRY.get(step.tool)
    permission = tool_meta["permission"] if tool_meta else step.permission
    level = int(tool_meta["tier"]) if tool_meta else int(step.tier or 1)
    requires_conf = bool((tool_meta or {}).get("requiresConfirmation", step.requiresConfirmation)) or permission == "ADMIN"

    if is_stopped():
        record_audit(step.tool, permission, step.params, req.confirmed, "stopped", {"reason": "Emergency STOP active"})
        return {
            "stepId": step.id,
            "status": "cancelled",
            "spokenSummary": "Stopped immediately.",
            "result": {"status": "STOPPED"},
            "timestamp": time.time(),
        }

    # Check active scoped permission grants for Level 1/2 actions against requested resource
    resource = str(
        step.params.get("app")
        or step.params.get("path")
        or step.params.get("filename")
        or step.params.get("url")
        or step.params.get("folder")
        or ""
    )
    active_grant = None
    if requires_conf and not req.confirmed and permission != "ADMIN":
        active_grant = permission_manager.check_grant(step.tool, level, resource=resource)

    effective_confirmed = bool(req.confirmed or active_grant is not None)

    # ADMIN confirmation stays ON even in elevated mode unless explicitly unlocked in Settings
    if permission == "ADMIN" and not effective_confirmed and os.environ.get("AURA_ELEVATED") == "1":
        if get_all_settings().get("skipAdminConfirmationsInElevated", False):
            effective_confirmed = True

    if requires_conf and not effective_confirmed:
        record_audit(step.tool, permission, step.params, False, "denied_unconfirmed", {"reason": "Confirmation required"})
        raise HTTPException(
            status_code=403,
            detail=f"Permission guard ({permission}): Action '{step.description}' requires explicit user approval.",
        )

    step_t0 = time.monotonic()
    try:
        result = _dispatch_tool(step.tool, step.params)
        dur_ms = round((time.monotonic() - step_t0) * 1000, 2)

        ok = str(result.get("status", "")).upper() not in ("FAILED", "INVALID", "INVALID_ACTION", "NOT_FOUND", "BLOCKED", "UNKNOWN_TOOL", "UNSUPPORTED")
        record_audit(step.tool, permission, step.params, req.confirmed, "completed" if ok else "failed", result, task_id=req.taskId, duration_ms=dur_ms)
        spoken = summarize_tool_result(step.tool, result)

        return {
            "stepId": step.id,
            "status": "completed" if ok else "failed",
            "permission": permission,
            "spokenSummary": spoken,
            "result": result,
            "error": result.get("error") if not ok else None,
            "timestamp": time.time(),
        }
    except Exception as exc:
        dur_ms = round((time.monotonic() - step_t0) * 1000, 2)
        log_event("ERROR", f"Tool '{step.tool}' failed: {exc}", "device_control")
        record_audit(step.tool, permission, step.params, req.confirmed, "error", {"error": str(exc)}, task_id=req.taskId, duration_ms=dur_ms)
        record_incident(
            component="device_control",
            severity=classify_severity(str(exc)),
            message=f"Tool '{step.tool}' raised exception: {exc}",
            recovery_action="isolated_failure",
            recovered=False,
            details=str(exc),
        )
        return {
            "stepId": step.id,
            "status": "failed",
            "permission": permission,
            "spokenSummary": f"Something went wrong running {step.tool}.",
            "error": str(exc),
            "timestamp": time.time(),
        }


dist_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dist"))
if os.path.exists(dist_dir) and os.path.isdir(dist_dir):
    app.mount("/", StaticFiles(directory=dist_dir, html=True), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
