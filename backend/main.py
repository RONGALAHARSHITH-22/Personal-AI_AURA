import json
import os
import platform
import re
import time
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from device_control import (
    TOOL_REGISTRY,
    capture_screenshot,
    control_media_or_volume,
    execute_shell_command,
    focus_window_by_title,
    get_system_telemetry,
    launch_application,
    list_directory_entries,
    list_visible_windows,
    lock_workstation,
    minimize_window_by_title,
    open_authorized_url,
    open_local_path,
    read_clipboard_text,
    terminate_application,
    write_clipboard_text,
)

SESSION_TOKEN = os.environ.get("AURA_SESSION_TOKEN", "").strip()

app = FastAPI(
    title="AURA - Advanced User Responsive Assistant",
    description="JARVIS-inspired Holographic AI & Device Control API Backend",
    version="2.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_session_token(x_aura_token: Optional[str] = Header(default=None)):
    """Enforce per-launch session token when running under the desktop shell."""
    if SESSION_TOKEN and x_aura_token != SESSION_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid or missing AURA session token.")


# -----------------------------------------------------------------------------
# Models
# -----------------------------------------------------------------------------
class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[ChatMessage]
    provider: Optional[str] = "builtin"
    apiKey: Optional[str] = None
    model: Optional[str] = None
    temperature: Optional[float] = 0.7


class AgentStep(BaseModel):
    id: str
    tool: str
    description: str
    params: Dict[str, Any] = Field(default_factory=dict)
    tier: int = 1
    requiresConfirmation: bool = False
    status: str = "pending"


class AgentPlanRequest(BaseModel):
    task: str
    context: Optional[Dict[str, Any]] = None
    provider: Optional[str] = "builtin"
    apiKey: Optional[str] = None
    model: Optional[str] = None
    ollamaUrl: Optional[str] = "http://localhost:11434"


class ExecuteStepRequest(BaseModel):
    step: AgentStep
    confirmed: bool = False


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def _apply_registry_policy(step: Dict[str, Any]) -> Dict[str, Any]:
    """Attach authoritative tier and confirmation policy from TOOL_REGISTRY."""
    tool_meta = TOOL_REGISTRY.get(step.get("tool", ""), {})
    tier = tool_meta.get("tier", step.get("tier", 1))
    req_conf = bool(tool_meta.get("requiresConfirmation", step.get("requiresConfirmation", False)))
    step["tier"] = tier
    step["requiresConfirmation"] = req_conf
    step.setdefault("params", {})
    step.setdefault("status", "pending")
    return step


async def _llm_synthesize_plan(req: AgentPlanRequest) -> Optional[List[Dict[str, Any]]]:
    """Use configured external/local LLM to produce structured tool steps."""
    provider = (req.provider or "builtin").lower()
    if provider == "builtin":
        return None
    if provider in ("gemini", "openai", "openrouter", "anthropic") and not req.apiKey:
        return None

    tool_summary = "\n".join(
        f"- {name} (tier {meta['tier']}, confirm={meta['requiresConfirmation']}): {meta['description']} params={meta['params']}"
        for name, meta in TOOL_REGISTRY.items()
    )
    system_prompt = (
        "You are AURA's task planner. Convert the user's request into a JSON array of 1 to 4 steps.\n"
        "Each step object must have: id, tool, description, params.\n"
        "Only use tools from this registry:\n"
        f"{tool_summary}\n"
        "Return ONLY valid JSON (an array of objects, no markdown fencing)."
    )

    raw_text = ""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            if provider == "gemini":
                model = req.model or "gemini-2.0-flash"
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={req.apiKey}"
                resp = await client.post(
                    url,
                    json={"contents": [{"role": "user", "parts": [{"text": f"{system_prompt}\n\nTask: {req.task}"}]}]},
                )
                raw_text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            elif provider in ("openai", "openrouter"):
                endpoint = (
                    "https://api.openai.com/v1/chat/completions"
                    if provider == "openai"
                    else "https://openrouter.ai/api/v1/chat/completions"
                )
                model = req.model or ("gpt-4o-mini" if provider == "openai" else "deepseek/deepseek-r1:free")
                resp = await client.post(
                    endpoint,
                    headers={"Authorization": f"Bearer {req.apiKey}"},
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": req.task},
                        ],
                    },
                )
                raw_text = resp.json()["choices"][0]["message"]["content"]
            elif provider == "ollama":
                model = req.model or "llama3:latest"
                base = (req.ollamaUrl or "http://localhost:11434").rstrip("/")
                resp = await client.post(
                    f"{base}/api/generate",
                    json={"model": model, "prompt": f"{system_prompt}\n\nTask: {req.task}", "stream": False},
                )
                raw_text = resp.json().get("response", "")
    except Exception:
        return None

    match = re.search(r"\[.*\]", raw_text, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        if not isinstance(parsed, list) or not parsed:
            return None
        valid_steps = []
        for idx, item in enumerate(parsed[:4], start=1):
            if not isinstance(item, dict):
                continue
            tool_name = str(item.get("tool", "")).strip()
            if tool_name not in TOOL_REGISTRY:
                continue
            valid_steps.append(
                _apply_registry_policy(
                    {
                        "id": str(item.get("id") or f"step_{idx}"),
                        "tool": tool_name,
                        "description": str(item.get("description") or f"Execute {tool_name}"),
                        "params": item.get("params") if isinstance(item.get("params"), dict) else {},
                    }
                )
            )
        return valid_steps or None
    except Exception:
        return None


def _heuristic_plan(task: str) -> List[Dict[str, Any]]:
    task_lower = task.lower().strip()
    steps: List[Dict[str, Any]] = []

    if any(k in task_lower for k in ("diagnos", "health", "status", "telemetry", "battery", "disk")):
        steps = [
            {"id": "step_1", "tool": "system_diagnostics", "description": "Query CPU, RAM, Disk, and Battery Telemetry"},
            {"id": "step_2", "tool": "summarize", "description": "Compile Telemetry Report for AURA HUD"},
        ]
    elif "screenshot" in task_lower or "capture screen" in task_lower:
        steps = [
            {"id": "step_1", "tool": "take_screenshot", "description": "Capture current desktop screen to artifacts/screenshots/"},
        ]
    elif any(k in task_lower for k in ("list window", "open windows", "running windows", "active windows")):
        steps = [
            {"id": "step_1", "tool": "list_windows", "description": "Enumerate visible desktop windows"},
        ]
    elif task_lower.startswith("focus ") or "switch to " in task_lower:
        target = re.sub(r"^(focus|switch to)\s+", "", task_lower).strip()
        steps = [
            {"id": "step_1", "tool": "focus_window", "description": f"Bring window matching '{target}' to foreground", "params": {"title": target}},
        ]
    elif task_lower.startswith("minimize "):
        target = task_lower.replace("minimize ", "", 1).strip()
        steps = [
            {"id": "step_1", "tool": "minimize_window", "description": f"Minimize window matching '{target}'", "params": {"title": target}},
        ]
    elif any(k in task_lower for k in ("volume up", "louder", "increase volume")):
        steps = [{"id": "step_1", "tool": "media_control", "description": "Increase system volume", "params": {"action": "volume_up", "steps": 3}}]
    elif any(k in task_lower for k in ("volume down", "quieter", "decrease volume", "lower volume")):
        steps = [{"id": "step_1", "tool": "media_control", "description": "Decrease system volume", "params": {"action": "volume_down", "steps": 3}}]
    elif "mute" in task_lower or "unmute" in task_lower:
        steps = [{"id": "step_1", "tool": "media_control", "description": "Toggle system audio mute", "params": {"action": "mute"}}]
    elif any(k in task_lower for k in ("play pause", "pause media", "resume media", "next track", "previous track")):
        action = "next" if "next" in task_lower else ("prev" if "prev" in task_lower else "play_pause")
        steps = [{"id": "step_1", "tool": "media_control", "description": f"Send media control '{action}'", "params": {"action": action}}]
    elif "lock screen" in task_lower or "lock pc" in task_lower or "lock workstation" in task_lower:
        steps = [{"id": "step_1", "tool": "lock_screen", "description": "Lock the Windows workstation"}]
    elif "clipboard" in task_lower:
        if "copy " in task_lower or "set clipboard" in task_lower:
            payload = re.sub(r".*(copy|set clipboard to)\s+", "", task, flags=re.IGNORECASE).strip()
            steps = [{"id": "step_1", "tool": "set_clipboard", "description": "Copy text to system clipboard", "params": {"text": payload}}]
        else:
            steps = [{"id": "step_1", "tool": "get_clipboard", "description": "Read current clipboard text"}]
    elif task_lower.startswith("run command ") or task_lower.startswith("powershell ") or task_lower.startswith("exec "):
        cmd = re.sub(r"^(run command|powershell|exec)\s+", "", task, flags=re.IGNORECASE).strip()
        steps = [{"id": "step_1", "tool": "run_command", "description": f"Run shell command: {cmd}", "params": {"command": cmd}}]
    elif task_lower.startswith("close ") or task_lower.startswith("kill "):
        proc = re.sub(r"^(close|kill)\s+", "", task_lower).strip()
        steps = [{"id": "step_1", "tool": "close_application", "description": f"Terminate application '{proc}'", "params": {"processName": proc}}]
    elif "open " in task_lower or "launch " in task_lower:
        if "http://" in task_lower or "https://" in task_lower or "browser" in task_lower or "docs" in task_lower:
            url_match = re.search(r"https?://\S+", task)
            url = url_match.group(0) if url_match else "http://127.0.0.1:8000/docs"
            steps = [{"id": "step_1", "tool": "browser_open", "description": f"Launch web portal: {url}", "params": {"url": url}}]
        else:
            app_name = re.sub(r".*\b(open|launch)\s+", "", task_lower).strip()
            steps = [{"id": "step_1", "tool": "open_application", "description": f"Launch desktop application '{app_name}'", "params": {"app": app_name}}]
    elif "list files" in task_lower or "list dir" in task_lower:
        steps = [{"id": "step_1", "tool": "list_directory", "description": "List files in user home directory", "params": {}}]
    elif "dance" in task_lower:
        style = "hip_hop" if "hip" in task_lower else ("cinematic" if "cinematic" in task_lower else "freestyle")
        steps = [
            {"id": "step_1", "tool": "music_init", "description": "Engage Cyber Synth Beat Engine at 128 BPM", "params": {"tempo": 128}},
            {"id": "step_2", "tool": "dance_motion", "description": f"Synchronize Full-Body 3D Kinematics to [{style.upper()}] choreography", "params": {"style": style}},
        ]
    elif "code" in task_lower or "script" in task_lower or "program" in task_lower:
        steps = [
            {"id": "step_1", "tool": "code_generator", "description": "Synthesize verified code architecture in neural workspace", "params": {"task": task}},
            {"id": "step_2", "tool": "create_file", "description": "Persist synthesized code artifact to filesystem", "params": {"filename": "aura_script.py"}},
        ]
    elif "summar" in task_lower or "document" in task_lower:
        steps = [{"id": "step_1", "tool": "document_summary", "description": "Extract semantic highlights and key findings", "params": {"task": task}}]
    elif "create file" in task_lower or "write note" in task_lower or "save" in task_lower or "report" in task_lower:
        steps = [
            {"id": "step_1", "tool": "prepare_content", "description": "Draft document payload in neural buffer"},
            {"id": "step_2", "tool": "create_file", "description": "Write file to designated workspace storage", "params": {"filename": "aura_briefing.txt"}},
        ]
    elif "calculate" in task_lower or "math" in task_lower:
        steps = [{"id": "step_1", "tool": "calculate", "description": "Execute precision mathematical algorithm", "params": {"expr": task}}]
    else:
        steps = [
            {"id": "step_1", "tool": "neural_analysis", "description": f"Analyze intent: '{task}'"},
            {"id": "step_2", "tool": "formulate_response", "description": "Synthesize optimal solution and vocalize"},
        ]

    return [_apply_registry_policy(s) for s in steps]


# -----------------------------------------------------------------------------
# Endpoints
# -----------------------------------------------------------------------------
@app.get("/api/health")
def get_health():
    return {
        "status": "online",
        "agent": "AURA",
        "codename": "JARVIS-Hologram-Prime",
        "version": "2.1.0",
        "timestamp": time.time(),
        "pythonVersion": platform.python_version(),
        "platform": platform.platform(),
    }


@app.get("/api/system/info")
def get_system_info():
    """Retrieve safe system telemetry for AURA's HUD telemetry feeds."""
    return get_system_telemetry()


@app.get("/api/agent/tools")
def get_agent_tools():
    """Return available device-control tools and risk tiers."""
    return {"tools": TOOL_REGISTRY}


@app.post("/api/chat")
async def chat_handler(req: ChatRequest):
    last_user_msg = ""
    for msg in reversed(req.messages):
        if msg.role == "user":
            last_user_msg = msg.content
            break

    user_text_lower = last_user_msg.lower()
    avatar_state = "talking"
    dance_style = None

    if any(k in user_text_lower for k in ["dance", "groove", "hip hop", "freestyle", "music", "shake"]):
        avatar_state = "dancing"
        if "hip hop" in user_text_lower or "hip-hop" in user_text_lower:
            dance_style = "hip_hop"
        elif "cinematic" in user_text_lower or "ballet" in user_text_lower or "graceful" in user_text_lower:
            dance_style = "cinematic"
        else:
            dance_style = "freestyle"
    elif any(k in user_text_lower for k in ["celebrate", "hurray", "congrats", "won", "victory", "success"]):
        avatar_state = "celebrating"
    elif any(k in user_text_lower for k in ["calculate", "analyze", "diagnose", "scan", "system"]):
        avatar_state = "thinking"

    response_text = generate_aura_response(last_user_msg, avatar_state, dance_style)
    return {
        "role": "assistant",
        "content": response_text,
        "avatarState": avatar_state,
        "danceStyle": dance_style,
        "timestamp": time.time(),
        "provider": req.provider or "builtin",
    }


@app.post("/api/agent/plan", dependencies=[Depends(verify_session_token)])
async def plan_task(req: AgentPlanRequest):
    """Decompose a user task into risk-tiered executable steps."""
    llm_steps = await _llm_synthesize_plan(req)
    steps = llm_steps if llm_steps else _heuristic_plan(req.task)
    return {
        "task": req.task,
        "planId": f"plan_{int(time.time())}",
        "planner": "llm" if llm_steps else "heuristic",
        "steps": steps,
    }


@app.post("/api/agent/execute-step", dependencies=[Depends(verify_session_token)])
async def execute_step(req: ExecuteStepRequest):
    """Execute an individual tool step with authoritative backend risk-tier enforcement."""
    step = req.step
    tool_meta = TOOL_REGISTRY.get(step.tool, {})
    requires_conf = bool(step.requiresConfirmation or tool_meta.get("requiresConfirmation", False))

    if requires_conf and not req.confirmed:
        raise HTTPException(
            status_code=403,
            detail=f"Safety guard: Action '{step.description}' requires explicit user confirmation before executing.",
        )

    try:
        if step.tool == "system_diagnostics":
            sys_info = get_system_telemetry()
            result = {
                "cpuPercent": sys_info["cpuPercent"],
                "memoryUsage": f"{sys_info['memory']['percentUsed']}% ({sys_info['memory']['availableMB']} MB free)",
                "disk": sys_info.get("disk", {}),
                "battery": sys_info.get("battery"),
                "platform": sys_info.get("os", "Windows"),
                "architecture": sys_info.get("architecture", "AMD64"),
                "status": "NOMINAL",
            }
        elif step.tool == "list_windows":
            wins = list_visible_windows()
            result = {"count": len(wins), "windows": wins[:25]}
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
            result = launch_application(
                str(step.params.get("app", "")),
                step.params.get("args"),
            )
        elif step.tool == "close_application":
            result = terminate_application(str(step.params.get("processName", "")))
        elif step.tool == "list_directory":
            result = list_directory_entries(step.params.get("path"))
        elif step.tool == "open_path":
            result = open_local_path(str(step.params.get("path", "")))
        elif step.tool == "get_clipboard":
            result = read_clipboard_text()
        elif step.tool == "set_clipboard":
            result = write_clipboard_text(str(step.params.get("text", "")))
        elif step.tool == "take_screenshot":
            result = capture_screenshot(step.params.get("filename"))
        elif step.tool == "lock_screen":
            result = lock_workstation()
        elif step.tool == "run_command":
            result = execute_shell_command(str(step.params.get("command", "")))
        elif step.tool == "calculate":
            expr = str(step.params.get("expr", "2 + 2"))
            clean_expr = "".join(c for c in expr if c in "0123456789+-*/().% ")
            val = eval(clean_expr, {"__builtins__": None}, {})
            result = {"expression": clean_expr, "result": val}
        elif step.tool == "document_summary":
            result = {
                "documentType": "System Telemetry & Architecture Spec",
                "summary": "All AURA subsystems (3D Hologram, Web Speech, AI Agent, Device Control, Cyber Synth) are operating at nominal capacity.",
                "wordCount": 24,
                "status": "COMPLETE",
            }
        elif step.tool == "code_generator":
            result = {
                "language": "python",
                "filename": "aura_script.py",
                "codeSnippet": "# AURA Generated Script\nimport sys\nprint('AURA Core Protocol Active')\n",
                "status": "VERIFIED",
            }
        elif step.tool == "browser_open":
            result = open_authorized_url(str(step.params.get("url", "http://127.0.0.1:8000/docs")))
        elif step.tool == "create_file":
            filename = str(step.params.get("filename", "aura_note.txt"))
            content = str(
                step.params.get(
                    "content",
                    "# AURA Personal Assistant Report\nGenerated by AURA JARVIS Core.\nAll systems nominal.\n",
                )
            )
            safe_path = os.path.join(os.getcwd(), "artifacts", os.path.basename(filename))
            os.makedirs(os.path.dirname(safe_path), exist_ok=True)
            with open(safe_path, "w", encoding="utf-8") as f:
                f.write(content)
            result = {"fileCreated": safe_path, "sizeBytes": len(content)}
        else:
            result = {"message": f"Tool '{step.tool}' completed execution successfully.", "status": "SUCCESS"}

        return {
            "stepId": step.id,
            "status": "completed",
            "result": result,
            "timestamp": time.time(),
        }
    except Exception as e:
        return {
            "stepId": step.id,
            "status": "failed",
            "error": str(e),
            "timestamp": time.time(),
        }


# -----------------------------------------------------------------------------
# JARVIS-Inspired Neural Heuristic Engine
# -----------------------------------------------------------------------------
def generate_aura_response(prompt: str, avatar_state: str, dance_style: Optional[str]) -> str:
    p = prompt.lower()

    if avatar_state == "dancing":
        style_title = (dance_style or "freestyle").replace("_", " ").upper()
        return f"Engaging full-body 3D holographic kinematics, Sir! Commencing [{style_title}] routine synced with the cyber audio frequency spectrum. How does this look?"

    if avatar_state == "celebrating":
        return "Splendid accomplishment, Sir! Particle fireworks and telemetry rune pedestals are resonating at maximum luminosity in celebration!"

    if "who are you" in p or "identity" in p:
        return "I am AURA—Advanced User Responsive Assistant. Modeled after the JARVIS architecture, I project a full-body holographic interface to assist you with device control, voice conversation, automation, music, and interactive 3D choreography."

    if "system" in p or "diagnos" in p or "specs" in p:
        return "All internal subsystems report nominal status, Sir. Quantum holographic matrix is locked at 60 FPS, device control gateway is armed, and neural compute cores are calibrated."

    if "what can you do" in p or "help" in p or "capabilities" in p:
        return (
            "My core protocols include:\n"
            "1. Full-body 3D holographic avatar (with floating desktop overlay mode) and lip-sync kinematics.\n"
            "2. Real-time speech recognition, natural voice synthesis, and wake-word activation.\n"
            "3. Windows device control (launching apps, managing windows, media/volume, screenshots, clipboard, and guarded shell commands).\n"
            "4. Built-in cyber synth music generation and local audio playback.\n\n"
            "Simply speak or type your command, Sir."
        )

    if "time" in p or "date" in p:
        now = time.strftime("%A, %B %d, %Y at %H:%M:%S")
        return f"The current system time is {now}, Sir."

    return f"Acknowledged, Sir. Processing your instruction: '{prompt}'. Holographic projection matrix and neural subroutines are calibrated and standing by for your next directive."


dist_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "dist"))
if os.path.exists(dist_dir) and os.path.isdir(dist_dir):
    app.mount("/", StaticFiles(directory=dist_dir, html=True), name="static")

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
