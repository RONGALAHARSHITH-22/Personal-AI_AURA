import ast
import operator
import os
import platform
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ai_brain import generate_chat_turn, synthesize_llm_plan
from db import (
    add_message,
    clear_all_conversations,
    create_conversation,
    delete_conversation,
    delete_memory,
    ensure_conversation,
    get_all_settings,
    get_conversation_messages,
    list_audit_logs,
    list_conversations,
    list_incidents,
    list_memories,
    list_tasks,
    record_audit,
    record_incident,
    save_memory,
    save_task,
    update_memory,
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
from multilingual import SUPPORTED_LANGUAGES, parse_verbal_approval
from onedrive_sync import onedrive_service
from permissions import is_process_admin, permission_manager, request_uac_command
from self_healing import (
    analyze_recent_errors,
    classify_severity,
    collect_full_health,
    get_recent_logs,
    log_event,
    safe_recover_component,
)

SESSION_TOKEN = os.environ.get("AURA_SESSION_TOKEN", "").strip()
DEFAULT_ALLOWED_ORIGINS = [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:3000",
    "http://localhost:3000",
]
_extra_origins = [
    o.strip() for o in os.environ.get("AURA_ALLOWED_ORIGINS", "").split(",") if o.strip()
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
    allow_headers=["Content-Type", "X-AURA-Token"],
)


def verify_session_token(x_aura_token: Optional[str] = Header(default=None)):
    if SESSION_TOKEN and x_aura_token != SESSION_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid or missing AURA session token.")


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


@app.get("/api/health/full", dependencies=[Depends(verify_session_token)])
def get_full_health():
    settings = get_all_settings()
    telemetry = get_system_telemetry()
    return collect_full_health(telemetry, settings.get("provider", "builtin"))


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
@app.get("/api/proactive/check")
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


@app.post("/api/agent/plan", dependencies=[Depends(verify_session_token)])
async def plan_task(req: AgentPlanRequest):
    settings = get_all_settings()
    plan = await synthesize_llm_plan(
        task=req.task,
        provider=req.provider or settings.get("provider", "builtin"),
        api_key=req.apiKey,
        model=req.model or settings.get("model", ""),
        ollama_url=req.ollamaUrl or settings.get("ollamaUrl", "http://localhost:11434"),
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

    if requires_conf and not effective_confirmed:
        record_audit(step.tool, permission, step.params, False, "denied_unconfirmed", {"reason": "Confirmation required"})
        raise HTTPException(
            status_code=403,
            detail=f"Permission guard ({permission}): Action '{step.description}' requires explicit user approval.",
        )

    try:
        if step.tool == "system_diagnostics":
            result = get_system_telemetry()
        elif step.tool == "get_battery":
            bat = get_battery_status() or {"percent": None, "pluggedIn": False}
            result = {"status": "OK", **bat}
        elif step.tool == "get_processes":
            result = get_top_processes(int(step.params.get("limit", 10)))
        elif step.tool == "list_windows":
            wins = list_visible_windows()
            result = {"status": "OK", "count": len(wins), "windows": wins[:25]}
        elif step.tool == "focus_window":
            result = focus_window_by_title(str(step.params.get("title", "")))
        elif step.tool == "minimize_window":
            result = minimize_window_by_title(str(step.params.get("title", "")))
        elif step.tool == "media_control":
            result = control_media_or_volume(
                str(step.params.get("action", "play_pause")),
                int(step.params.get("steps", 2)),
            )
        elif step.tool == "open_application":
            result = launch_application(str(step.params.get("app", "")), step.params.get("args"))
        elif step.tool == "open_website" or step.tool == "browser_open":
            result = open_authorized_url(str(step.params.get("url", "http://127.0.0.1:8000/docs")))
        elif step.tool == "close_application":
            result = terminate_application(str(step.params.get("processName", "")))
        elif step.tool == "list_directory":
            result = list_directory_entries(step.params.get("path"))
        elif step.tool == "find_files":
            result = find_files_in_folder(str(step.params.get("query", "")), str(step.params.get("folder", "downloads")))
        elif step.tool == "create_folder":
            result = create_folder_safe(str(step.params.get("name", "AURA Folder")), str(step.params.get("location", "desktop")))
        elif step.tool == "organize_desktop_preview":
            result = plan_desktop_organization()
        elif step.tool == "organize_desktop":
            result = execute_desktop_organization()
        elif step.tool == "open_path":
            result = open_local_path(str(step.params.get("path", "")))
        elif step.tool == "get_clipboard":
            result = read_clipboard_text()
        elif step.tool == "set_clipboard":
            result = write_clipboard_text(str(step.params.get("text", "")))
        elif step.tool == "take_screenshot":
            result = capture_screenshot(step.params.get("filename"))
        elif step.tool == "keyboard_action":
            result = send_keyboard_keys(str(step.params.get("keys", "")))
        elif step.tool == "mouse_action":
            result = perform_mouse_action(
                str(step.params.get("action", "move")),
                int(step.params.get("x", 0)),
                int(step.params.get("y", 0)),
            )
        elif step.tool == "lock_screen":
            result = lock_workstation()
        elif step.tool == "run_command":
            result = execute_shell_command(str(step.params.get("command", "")))
        elif step.tool == "calculate":
            expr = str(step.params.get("expr", "2 + 2"))
            val = safe_eval_math(expr)
            result = {"status": "OK", "expression": expr.strip(), "result": val}
        elif step.tool == "create_file":
            filename = str(step.params.get("filename", "aura_note.txt"))
            content = str(step.params.get("content", "# AURA Note\nCreated by AURA.\n"))
            safe_path = ARTIFACTS_DIR / os.path.basename(filename)
            safe_path.parent.mkdir(parents=True, exist_ok=True)
            safe_path.write_text(content, encoding="utf-8")
            result = {"status": "CREATED", "fileCreated": str(safe_path), "sizeBytes": len(content)}
        else:
            result = {"status": "UNKNOWN_TOOL", "error": f"Unknown tool '{step.tool}'."}

        ok = str(result.get("status", "")).upper() not in ("FAILED", "INVALID", "INVALID_ACTION", "NOT_FOUND", "BLOCKED", "UNKNOWN_TOOL", "UNSUPPORTED")
        record_audit(step.tool, permission, step.params, req.confirmed, "completed" if ok else "failed", result)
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
        log_event("ERROR", f"Tool '{step.tool}' failed: {exc}", "device_control")
        record_audit(step.tool, permission, step.params, req.confirmed, "error", {"error": str(exc)})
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
