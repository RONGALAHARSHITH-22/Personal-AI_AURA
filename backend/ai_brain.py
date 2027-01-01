"""Modular multi-provider AI brain with fallback, structured tool planning, and natural voice personality."""

import json
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from db import record_audit, record_incident
from device_control import TOOL_REGISTRY, WEBSITE_SHORTCUTS, get_battery_status, get_system_telemetry
from device_manifest import get_capabilities_summary
import emotion
from multilingual import (
    detect_language,
    get_phrase,
    is_mixed_language,
    normalize_command_clause,
    split_clauses,
)
from ollama_runtime import stream_ollama_chat
import personality
from self_healing import classify_severity, log_event

_PROSODY_BLOCK_RE = re.compile(r"```json\s*(\{.*?\})\s*```\s*$", re.DOTALL | re.IGNORECASE)


def build_character_system_prompt() -> str:
    st = emotion.get_state(apply_decay=True)
    tr = personality.get_personality()
    caps = get_capabilities_summary()
    verbosity_word = "very brief" if tr["verbosity"] < 0.35 else ("concise" if tr["verbosity"] < 0.7 else "detailed")
    return (
        f"You are AURA. Current mood: {st['label']} (v={st['valence']:.2f}, a={st['arousal']:.2f}, d={st['dominance']:.2f}). "
        f"Personality: warmth={tr['warmth']}, formality={tr['formality']}, humour={tr['humour']}, energy={tr['energy']}, verbosity={tr['verbosity']}. "
        f"Speak with prosody appropriate to mood. Keep replies {verbosity_word}. "
        f"Your local device tools (TOOL_REGISTRY) are: {caps}.\n"
        "Voice I/O note: the AURA desktop app already captures the user's microphone, transcribes their speech, and speaks your reply aloud. "
        "Never say you cannot access the microphone or local device.\n"
        "Tool-calling rule: if the user requests a local device action (e.g. open an app, check battery, close a program, take a screenshot, list windows), "
        "respond ONLY with a fenced json block containing {\"tool_call\":{\"tool\":\"<exact_name_from_TOOL_REGISTRY>\",\"params\":{...},\"description\":\"<short summary>\"}}.\n"
        "Otherwise you may append a fenced json block {\"emotion\":\"...\",\"prosody\":{\"rate\":1.0,\"pitch\":0.0,\"emphasis\":[]}} at the end.\n"
        + SYSTEM_PROMPT
    )


_GEMINI_TYPE_MAP = {
    "string": "STRING",
    "str": "STRING",
    "int": "INTEGER",
    "integer": "INTEGER",
    "float": "NUMBER",
    "number": "NUMBER",
    "bool": "BOOLEAN",
    "boolean": "BOOLEAN",
    "list": "ARRAY",
    "array": "ARRAY",
    "dict": "OBJECT",
    "object": "OBJECT",
}


def build_gemini_tool_declarations() -> List[Dict[str, Any]]:
    """Generate Gemini-compatible functionDeclarations strictly from TOOL_REGISTRY."""
    decls: List[Dict[str, Any]] = []
    for name, meta in TOOL_REGISTRY.items():
        props: Dict[str, Any] = {}
        required: List[str] = []
        raw_params = meta.get("params") or {}
        if isinstance(raw_params, dict):
            for p_name, p_type in raw_params.items():
                type_str = str(p_type or "string").strip()
                is_opt = type_str.endswith("?") or "|" in type_str
                base = type_str.rstrip("?").split("|")[0].strip().lower()
                g_type = _GEMINI_TYPE_MAP.get(base, "STRING")
                schema: Dict[str, Any] = {"type": g_type}
                if g_type == "ARRAY":
                    schema["items"] = {"type": "STRING"}
                props[str(p_name)] = schema
                if not is_opt:
                    required.append(str(p_name))
        param_schema: Dict[str, Any] = {"type": "OBJECT", "properties": props}
        if required:
            param_schema["required"] = required
        decls.append({
            "name": name,
            "description": f"[{meta.get('permission', 'READ')}] {meta.get('description', name)}",
            "parameters": param_schema,
        })
    return decls


def _extract_validated_tool_calls(reply_text: str) -> List[Dict[str, Any]]:
    """Extract and validate one or more structured tool calls against TOOL_REGISTRY."""
    raw = (reply_text or "").strip()
    m = _PROSODY_BLOCK_RE.search(raw)
    if not m:
        return []
    try:
        payload = json.loads(m.group(1))
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    raw_calls: List[Any] = []
    if isinstance(payload.get("tool_calls"), list):
        raw_calls = payload["tool_calls"]
    elif isinstance(payload.get("tool_call"), dict):
        raw_calls = [payload["tool_call"]]
    steps: List[Dict[str, Any]] = []
    for item in raw_calls[:6]:
        if not isinstance(item, dict):
            continue
        tool_name = str(item.get("tool") or "").strip()
        if tool_name not in TOOL_REGISTRY:
            continue
        steps.append(
            _normalize_step(
                {
                    "tool": tool_name,
                    "description": str(item.get("description") or f"Run {tool_name}"),
                    "params": item.get("params") if isinstance(item.get("params"), dict) else {},
                },
                len(steps) + 1,
            )
        )
    return steps


def _extract_validated_tool_call(reply_text: str) -> Optional[Dict[str, Any]]:
    calls = _extract_validated_tool_calls(reply_text)
    return calls[0] if calls else None


def parse_and_strip_prosody(reply_text: str) -> Dict[str, Any]:
    """Parse trailing fenced JSON emotion/prosody block, strip it from reply, and update emotion state."""
    raw = (reply_text or "").strip()
    m = _PROSODY_BLOCK_RE.search(raw)
    if not m:
        return {"text": raw, "prosody": None, "emotion": emotion.get_state(apply_decay=False)}
    try:
        meta = json.loads(m.group(1))
        clean_text = raw[:m.start()].strip()
        em_label = meta.get("emotion")
        if em_label in emotion.EMOTION_LABELS:
            new_state = emotion.set_emotion_manual(label=em_label)
        else:
            new_state = emotion.get_state(apply_decay=False)
        prosody = meta.get("prosody") if isinstance(meta.get("prosody"), dict) else None
        return {"text": clean_text, "prosody": prosody, "emotion": new_state}
    except Exception:
        return {"text": raw, "prosody": None, "emotion": emotion.get_state(apply_decay=False)}

SYSTEM_PROMPT = (
    "You are AURA, a calm, intelligent, friendly personal desktop AI assistant. "
    "Respond concisely and naturally as if speaking aloud—avoid robotic phrasing, excessive formality, or long paragraphs. "
    "Do not claim you executed a device action unless a tool actually ran and verified it. "
    "Protect user privacy and never expose secrets."
)


def _strip_wake_word(text: str) -> str:
    return re.sub(r"^(hey\s+aura|hi\s+aura|ok\s+aura|okay\s+aura|aura)[,\s:]+", "", text.strip(), flags=re.IGNORECASE).strip()


def _format_memories_context(memories: List[Dict[str, Any]]) -> str:
    if not memories:
        return ""
    lines = [f"- [{m['category']}] {m['key']}: {m['value']}" for m in memories[:12]]
    return "\nKnown user context (from memory):\n" + "\n".join(lines)


def _normalize_step(step: Dict[str, Any], idx: int) -> Dict[str, Any]:
    tool = str(step.get("tool", "")).strip()
    meta = TOOL_REGISTRY.get(tool, {"permission": "READ", "tier": 1, "requiresConfirmation": False})
    return {
        "id": str(step.get("id") or f"step_{idx}"),
        "tool": tool,
        "description": str(step.get("description") or f"Run {tool}"),
        "params": step.get("params") if isinstance(step.get("params"), dict) else {},
        "permission": meta["permission"],
        "tier": meta["tier"],
        "requiresConfirmation": bool(meta["requiresConfirmation"]),
        "status": "pending",
    }


def plan_from_text(task_text: str) -> List[Dict[str, Any]]:
    """Deterministic, safe intent router covering single and multi-clause English/Telugu commands."""
    raw_stripped = _strip_wake_word(task_text)
    low_full = raw_stripped.lower().strip()
    # Keep holistic multi-step dev-env goals intact instead of splitting on "and check"
    if (
        "prepare my development environment" in low_full
        or "prepare dev environment" in low_full
        or ("antigravity" in low_full and "backend" in low_full)
    ):
        return _plan_single_clause(raw_stripped)

    clauses = split_clauses(task_text)
    if len(clauses) > 1:
        combined_steps: List[Dict[str, Any]] = []
        for clause in clauses:
            normalized = normalize_command_clause(clause)
            sub_steps = _plan_single_clause(normalized)
            for s in sub_steps:
                s["id"] = f"step_{len(combined_steps) + 1}"
                combined_steps.append(s)
        if combined_steps:
            return combined_steps

    return _plan_single_clause(normalize_command_clause(_strip_wake_word(task_text)))


def _plan_single_clause(task_text: str) -> List[Dict[str, Any]]:
    raw = _strip_wake_word(task_text)
    t = raw.lower().strip()
    steps: List[Dict[str, Any]] = []

    # Block obvious path-traversal attempts from routing to file tools
    if "..\\" in raw or "../" in raw:
        return []

    # Explicit shell commands take precedence over keyword matches (e.g. "PowerShell Get-Process")
    if t.startswith("run command ") or t.startswith("powershell ") or t.startswith("exec "):
        cmd = re.sub(r"^(run command|powershell|exec)\s+", "", raw, flags=re.IGNORECASE).strip()
        return [_normalize_step({"tool": "run_command", "description": f"Run command: {cmd}", "params": {"command": cmd}}, 1)]

    # Compound goal example: prepare dev environment / open antigravity + check backend
    if "prepare my development environment" in t or "prepare dev environment" in t or ("antigravity" in t and "backend" in t):
        steps = [
            {"tool": "open_application", "description": "Open Antigravity editor", "params": {"app": "antigravity"}},
            {"tool": "system_diagnostics", "description": "Check CPU, RAM, disk, and system health"},
            {"tool": "list_windows", "description": "Verify active desktop windows"},
        ]
        return [_normalize_step(s, i) for i, s in enumerate(steps, 1)]

    if any(k in t for k in ("battery", "charge", "power level")):
        return [_normalize_step({"tool": "get_battery", "description": "Check battery percentage and charging status"}, 1)]

    if any(k in t for k in ("diagnos", "system health", "system status", "cpu", "ram", "memory usage", "performance")):
        return [_normalize_step({"tool": "system_diagnostics", "description": "Inspect CPU, RAM, disk, and battery"}, 1)]

    if "process" in t or "what's using" in t:
        return [_normalize_step({"tool": "get_processes", "description": "List top running processes", "params": {"limit": 10}}, 1)]

    if "screenshot" in t or "capture screen" in t:
        return [_normalize_step({"tool": "take_screenshot", "description": "Capture a screenshot of the screen"}, 1)]

    if any(stem in t for stem in ("organize", "organizing", "organise", "organising")) and "desktop" in t:
        if "preview" in t or "show" in t or "check" in t:
            return [_normalize_step({"tool": "organize_desktop_preview", "description": "Preview how Desktop files will be grouped"}, 1)]
        return [
            _normalize_step({"tool": "organize_desktop_preview", "description": "Preview Desktop file moves"}, 1),
            _normalize_step({"tool": "organize_desktop", "description": "Move loose Desktop files into category folders"}, 2),
        ]

    if "create a folder" in t or "create folder" in t or "make a folder" in t:
        m = re.search(r"folder(?:\s+called|\s+named)?\s+['\"]?([a-zA-Z0-9_\- ]+?)['\"]?(?:\s+on\s+(desktop|documents|downloads))?$", raw, re.IGNORECASE)
        name = m.group(1).strip() if m else "AURA Folder"
        loc = (m.group(2) or "desktop").lower() if m else "desktop"
        if name.lower().startswith("on "):
            name = "AURA Folder"
        return [_normalize_step({"tool": "create_folder", "description": f"Create folder '{name}' on {loc.title()}", "params": {"name": name, "location": loc}}, 1)]

    if "find" in t and any(w in t for w in ("file", "in downloads", "in desktop", "in documents")):
        loc = "downloads" if "download" in t else ("desktop" if "desktop" in t else "documents")
        q_match = re.search(r"find(?:\s+a)?(?:\s+file)?(?:\s+called|\s+named)?\s+(.+?)(?:\s+in\s+(?:downloads|desktop|documents))?$", raw, re.IGNORECASE)
        query = q_match.group(1).strip() if q_match else ""
        if query.lower() in ("file", "a file", ""):
            query = ""
        return [_normalize_step({"tool": "find_files", "description": f"Search {loc.title()} for '{query or 'recent files'}'", "params": {"query": query, "folder": loc}}, 1)]

    if any(k in t for k in ("list window", "open windows", "running windows", "active windows")):
        return [_normalize_step({"tool": "list_windows", "description": "List open desktop windows"}, 1)]

    if t.startswith("focus ") or t.startswith("switch to "):
        target = re.sub(r"^(focus|switch to)\s+", "", raw, flags=re.IGNORECASE).strip()
        return [_normalize_step({"tool": "focus_window", "description": f"Switch to '{target}' window", "params": {"title": target}}, 1)]

    if t.startswith("minimize "):
        target = re.sub(r"^minimize\s+", "", raw, flags=re.IGNORECASE).strip()
        return [_normalize_step({"tool": "minimize_window", "description": f"Minimize '{target}' window", "params": {"title": target}}, 1)]

    if any(k in t for k in ("volume up", "louder", "increase volume", "turn up")):
        return [_normalize_step({"tool": "media_control", "description": "Increase system volume", "params": {"action": "volume_up", "steps": 3}}, 1)]

    if any(k in t for k in ("volume down", "quieter", "decrease volume", "lower volume", "turn down")):
        return [_normalize_step({"tool": "media_control", "description": "Decrease system volume", "params": {"action": "volume_down", "steps": 3}}, 1)]

    if "mute" in t or "unmute" in t:
        return [_normalize_step({"tool": "media_control", "description": "Toggle system audio mute", "params": {"action": "mute"}}, 1)]

    if any(k in t for k in ("play pause", "pause music", "resume music", "next track", "skip song", "previous track")):
        act = "next" if ("next" in t or "skip" in t) else ("prev" if "prev" in t else "play_pause")
        return [_normalize_step({"tool": "media_control", "description": f"Media control: {act}", "params": {"action": act}}, 1)]

    if "clipboard" in t:
        if "copy " in t or "set clipboard" in t:
            payload = re.sub(r".*(copy|set clipboard to)\s+", "", raw, flags=re.IGNORECASE).strip()
            return [_normalize_step({"tool": "set_clipboard", "description": "Copy text to clipboard", "params": {"text": payload}}, 1)]
        return [_normalize_step({"tool": "get_clipboard", "description": "Read clipboard contents"}, 1)]

    if "lock screen" in t or "lock pc" in t or "lock computer" in t or "lock workstation" in t:
        return [_normalize_step({"tool": "lock_screen", "description": "Lock the Windows workstation"}, 1)]

    if t.startswith("close ") or t.startswith("kill "):
        proc = re.sub(r"^(close|kill)\s+", "", raw, flags=re.IGNORECASE).strip().rstrip(".!?")
        return [_normalize_step({"tool": "close_application", "description": f"Close application '{proc}'", "params": {"processName": proc}}, 1)]

    if t.startswith("open ") or t.startswith("launch "):
        target = re.sub(r"^(open|launch)\s+", "", raw, flags=re.IGNORECASE).strip().rstrip(".!?")
        target_lower = target.lower()
        if target_lower.startswith(("http://", "https://")) or target_lower in WEBSITE_SHORTCUTS:
            url = WEBSITE_SHORTCUTS.get(target_lower, target)
            return [_normalize_step({"tool": "open_website", "description": f"Open {target}", "params": {"url": url}}, 1)]
        if "my project" in target_lower and "antigravity" in target_lower:
            return [_normalize_step({"tool": "open_application", "description": "Open Antigravity", "params": {"app": "antigravity"}}, 1)]
        return [_normalize_step({"tool": "open_application", "description": f"Open {target}", "params": {"app": target}}, 1)]

    if "list files" in t or "show files" in t:
        return [_normalize_step({"tool": "list_directory", "description": "List files in home folder", "params": {}}, 1)]

    if "calculate " in t or re.match(r"^[\d\s+\-*/().]+$", t):
        expr = re.sub(r"^calculate\s+", "", raw, flags=re.IGNORECASE).strip()
        return [_normalize_step({"tool": "calculate", "description": f"Calculate {expr}", "params": {"expr": expr}}, 1)]

    return []


async def _call_single_provider(
    provider: str,
    model: str,
    api_key: Optional[str],
    ollama_url: str,
    messages: List[Dict[str, str]],
    system_prompt: str,
) -> str:
    p = (provider or "builtin").lower()
    if p == "gemini":
        if not api_key:
            raise ValueError("Gemini API key is missing.")
        mdl = model or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={api_key}"
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in messages[-8:])
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": transcript}]}],
            "tools": [{"functionDeclarations": build_gemini_tool_declarations()}],
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(url, json=payload)
            res.raise_for_status()
            parts = res.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
            fn_calls = [
                {
                    "tool": pt["functionCall"].get("name", ""),
                    "params": pt["functionCall"].get("args") if isinstance(pt["functionCall"].get("args"), dict) else {},
                    "description": f"Run {pt['functionCall'].get('name', '')}",
                }
                for pt in parts
                if isinstance(pt, dict) and isinstance(pt.get("functionCall"), dict)
            ]
            if fn_calls:
                return f"```json\n{json.dumps({'tool_calls': fn_calls})}\n```"
            return " ".join(str(pt.get("text", "")).strip() for pt in parts if isinstance(pt, dict) and pt.get("text")).strip()

    if p in ("openai", "openrouter"):
        if not api_key:
            raise ValueError(f"{p.title()} API key is missing.")
        endpoint = "https://api.openai.com/v1/chat/completions" if p == "openai" else "https://openrouter.ai/api/v1/chat/completions"
        mdl = model or ("gpt-4o-mini" if p == "openai" else "deepseek/deepseek-r1:free")
        payload_msgs = [{"role": "system", "content": system_prompt}] + messages[-10:]
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": mdl, "messages": payload_msgs},
            )
            res.raise_for_status()
            return res.json()["choices"][0]["message"]["content"].strip()

    if p == "anthropic":
        if not api_key:
            raise ValueError("Anthropic API key is missing.")
        mdl = model or "claude-3-5-sonnet-20240620"
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={"model": mdl, "max_tokens": 600, "system": system_prompt, "messages": messages[-8:]},
            )
            res.raise_for_status()
            return res.json()["content"][0]["text"].strip()

    if p == "ollama":
        mdl = model or "llama3:latest"
        base = (ollama_url or "http://localhost:11434").rstrip("/")
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in messages[-8:])
        async with httpx.AsyncClient(timeout=25.0) as client:
            res = await client.post(
                f"{base}/api/generate",
                json={"model": mdl, "prompt": f"{system_prompt}\n\n{transcript}\nassistant:", "stream": False},
            )
            res.raise_for_status()
            return res.json().get("response", "").strip()

    return _builtin_reply(messages[-1]["content"] if messages else "")


def _builtin_reply(user_text: str, lang: str = "en") -> str:
    clean = _strip_wake_word(user_text)
    lower = clean.lower()

    if any(k in lower for k in ("how are you", "how's it going", "how are things", "ela unnav", "ela unnaru")) or "ఎలా ఉన్నారు" in clean or "ఎలా ఉన్నావ్" in clean:
        return get_phrase("greeting", lang)
    if lower in ("hi", "hello", "hey", "good morning", "good afternoon", "good evening", "namaste", "నమస్కారం"):
        return get_phrase("ready", lang)
    if "who are you" in lower or "what is your name" in lower:
        return "I'm Aura, your desktop AI companion. I stay ready for voice conversations, manage approved apps and files, keep memories synced with OneDrive, and monitor system health."
    if "what can you do" in lower or lower == "help":
        return "I can chat in English or Telugu, open apps and websites, check battery or system health, find files, create folders, take screenshots, sync memories to OneDrive, and run multi-step tasks."
    if ("time" in lower and "date" not in lower) or "samayam" in lower or "సమయం" in clean:
        now_str = time.strftime("%I:%M %p").lstrip("0")
        return f"ఇప్పుడు సమయం {now_str}." if lang == "te" else f"It's {now_str}."
    if "date" in lower or "today" in lower:
        date_str = time.strftime("%A, %B %d, %Y")
        return f"ఈరోజు {date_str}." if lang == "te" else f"Today is {date_str}."
    if "battery" in lower or "బ్యాటరీ" in clean:
        bat = get_battery_status()
        if bat and bat.get("percent") is not None:
            plugged = " and plugged in" if bat.get("pluggedIn") else ""
            if lang == "te":
                return f"మీ బ్యాటరీ {bat['percent']} శాతం ఉంది."
            return f"Your battery is currently at {bat['percent']} percent{plugged}."
        return "I couldn't read a battery sensor on this device."
    if "thank" in lower or "dhanyavada" in lower or "ధన్యవాదాలు" in clean:
        return get_phrase("thanks", lang)
    if "why isn't" in lower or "not working" in lower or "error" in lower:
        return "I can check the health logs and diagnostics for you. Open Settings → Self-Healing to review incidents."
    if lang == "te":
        return f"మీరు \"{clean}\" అని చెప్పారు. నేను యాప్స్ ఓపెన్ చేయగలను, బ్యాటరీ చెక్ చేయగలను, లేదా సెట్టింగ్స్‌లో AI ప్రొవైడర్ కనెక్ట్ చేయండి."
    return f"Got it. I heard \"{clean}\". Connect a cloud LLM or Ollama in Settings for open-ended reasoning, or ask me to open apps, check battery, find files, or run diagnostics."


def detect_memory_hint(user_text: str) -> Optional[Dict[str, str]]:
    """Detect explicit 'remember that ...' instructions."""
    m = re.match(r"^(?:hey\s+aura[,\s]+)?remember(?:\s+that)?\s+(.+)$", user_text.strip(), re.IGNORECASE)
    if not m:
        return None
    fact = m.group(1).strip().rstrip(".")
    if len(fact) < 3:
        return None
    if "=" in fact:
        k, v = fact.split("=", 1)
        return {"key": k.strip(), "value": v.strip(), "category": "preference"}
    if " is " in fact:
        k, v = fact.split(" is ", 1)
        return {"key": k.strip()[:60], "value": v.strip(), "category": "preference"}
    return {"key": f"Note ({time.strftime('%b %d')})", "value": fact, "category": "instruction"}


async def generate_chat_turn(
    messages: List[Dict[str, str]],
    memories: List[Dict[str, Any]],
    provider: str = "builtin",
    api_key: Optional[str] = None,
    model: str = "",
    fallback_provider: str = "builtin",
    fallback_model: str = "",
    fallback_api_key: Optional[str] = None,
    ollama_url: str = "http://localhost:11434",
    preferred_language: str = "auto",
    force_llm: bool = False,
) -> Dict[str, Any]:
    last_user = ""
    for m in reversed(messages):
        if m["role"] == "user":
            last_user = m["content"]
            break

    lang = detect_language(last_user, preferred=preferred_language)
    mixed = is_mixed_language(last_user)
    emotion.update_from_user_text(last_user)

    # Check if this is an actionable desktop command or multi-step task (skipped when force_llm=True)
    steps = [] if force_llm else plan_from_text(last_user)
    if steps:
        if len(steps) == 1:
            spoken = (
                f"సరే — {steps[0]['description']}."
                if lang == "te" and not mixed
                else f"Got it — {steps[0]['description'].lower()}."
            )
            mode = "tool"
        else:
            spoken = (
                f"{len(steps)} దశల ప్లాన్ సిద్ధం చేశాను."
                if lang == "te" and not mixed
                else f"I've put together a {len(steps)}-step plan for that."
            )
            mode = "task"
        return {
            "content": spoken,
            "mode": mode,
            "steps": steps,
            "language": lang,
            "mixedLanguage": mixed,
            "provider": "router",
            "fallbackUsed": False,
        }

    # Memory hint ("remember that ...")
    mem_hint = None if force_llm else detect_memory_hint(last_user)
    if mem_hint:
        return {
            "content": f"I'll remember that: {mem_hint['key']} — {mem_hint['value']}.",
            "mode": "memory",
            "steps": [],
            "language": lang,
            "memoryHint": mem_hint,
            "provider": "router",
            "fallbackUsed": False,
        }

    lang_instruction = (
        "\nRespond concisely in natural Telugu (తెలుగు) unless the user uses English."
        if lang == "te" and not mixed
        else ("\nThe user mixes English and Telugu; respond naturally and concisely." if mixed else "")
    )
    sys_prompt = build_character_system_prompt() + lang_instruction + _format_memories_context(memories)
    primary = (provider or "builtin").lower()
    fallback = (fallback_provider or "builtin").lower()

    if primary != "builtin":
        try:
            raw_reply = await _call_single_provider(primary, model, api_key, ollama_url, messages, sys_prompt)
            tc_steps = _extract_validated_tool_calls(raw_reply)
            if tc_steps:
                if len(tc_steps) == 1:
                    spoken = (
                        f"సరే — {tc_steps[0]['description']}."
                        if lang == "te" and not mixed
                        else f"Got it — {tc_steps[0]['description'].lower()}."
                    )
                    mode = "tool"
                else:
                    spoken = (
                        f"{len(tc_steps)} దశల ప్లాన్ సిద్ధం చేశాను."
                        if lang == "te" and not mixed
                        else f"I've put together a {len(tc_steps)}-step plan for that."
                    )
                    mode = "task"
                return {
                    "content": spoken,
                    "mode": mode,
                    "steps": tc_steps,
                    "language": lang,
                    "mixedLanguage": mixed,
                    "provider": primary,
                    "fallbackUsed": False,
                }
            parsed = parse_and_strip_prosody(raw_reply)
            return {"content": parsed["text"], "prosody": parsed["prosody"], "emotion": parsed["emotion"], "mode": "chat", "steps": [], "language": lang, "mixedLanguage": mixed, "provider": primary, "fallbackUsed": False}
        except Exception as exc:
            log_event("WARNING", f"Primary AI provider '{primary}' failed: {exc}", "ai_brain")
            record_incident(
                component="ai_provider",
                severity=classify_severity(str(exc)),
                message=f"Provider '{primary}' failed; falling back to '{fallback}'.",
                recovery_action="provider_fallback",
                recovered=True,
                details=str(exc),
            )
            if fallback != "builtin" and fallback != primary:
                # Never reuse primary cloud provider's API key for fallback
                fb_requires_key = fallback in ("gemini", "openai", "openrouter", "anthropic")
                if fb_requires_key and api_key and fallback_api_key and fallback_api_key.strip() == api_key.strip():
                    record_audit(
                        "provider_fallback",
                        "READ",
                        {"primary": primary, "fallback": fallback},
                        False,
                        "fallback_key_reused",
                        {"warning": "Fallback API key matches primary API key; fallback disabled."},
                    )
                    log_event("WARNING", f"Skipping fallback provider '{fallback}': fallback key matches primary key.", "ai_brain")
                elif not fb_requires_key or fallback_api_key:
                    try:
                        reply = await _call_single_provider(
                            fallback,
                            fallback_model,
                            fallback_api_key if fb_requires_key else None,
                            ollama_url,
                            messages,
                            sys_prompt,
                        )
                        return {"content": reply, "mode": "chat", "steps": [], "language": lang, "mixedLanguage": mixed, "provider": fallback, "fallbackUsed": True}
                    except Exception as exc2:
                        log_event("ERROR", f"Fallback AI provider '{fallback}' failed: {exc2}", "ai_brain")
                else:
                    log_event("WARNING", f"Skipping fallback provider '{fallback}': no dedicated fallback API key supplied.", "ai_brain")
            return {
                "content": _builtin_reply(last_user, lang=lang),
                "mode": "chat",
                "steps": [],
                "language": lang,
                "mixedLanguage": mixed,
                "provider": "builtin",
                "fallbackUsed": True,
            }

    return {
        "content": _builtin_reply(last_user, lang=lang),
        "mode": "chat",
        "steps": [],
        "language": lang,
        "mixedLanguage": mixed,
        "provider": "builtin",
        "fallbackUsed": False,
    }


async def stream_chat_tokens(
    messages: List[Dict[str, str]],
    memories: List[Dict[str, Any]],
    provider: str = "ollama",
    api_key: Optional[str] = None,
    model: str = "",
    fallback_provider: str = "builtin",
    fallback_model: str = "",
    fallback_api_key: Optional[str] = None,
    ollama_url: str = "http://127.0.0.1:11434",
    preferred_language: str = "auto",
) -> AsyncIterator[Dict[str, Any]]:
    """Stream SSE token events from local Ollama, falling back gracefully on error or non-streaming providers."""
    last_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    lang = detect_language(last_user, preferred=preferred_language)
    mixed = is_mixed_language(last_user)
    emotion.update_from_user_text(last_user)

    # Actionable desktop commands return immediately as a single meta+done turn
    steps = plan_from_text(last_user)
    if steps:
        mode = "tool" if len(steps) == 1 else "task"
        spoken = f"Got it — {steps[0]['description'].lower()}." if len(steps) == 1 else f"I've put together a {len(steps)}-step plan for that."
        yield {"type": "meta", "mode": mode, "steps": steps, "provider": "router", "fallbackUsed": False, "language": lang}
        yield {"type": "token", "text": spoken}
        yield {"type": "done", "content": spoken, "provider": "router", "fallbackUsed": False}
        return

    lang_instruction = (
        "\nRespond concisely in natural Telugu (తెలుగు) unless the user uses English."
        if lang == "te" and not mixed
        else ("\nThe user mixes English and Telugu; respond naturally and concisely." if mixed else "")
    )
    sys_prompt = build_character_system_prompt() + lang_instruction + _format_memories_context(memories)
    primary = (provider or "ollama").lower()

    if primary == "ollama":
        yield {"type": "meta", "mode": "chat", "steps": [], "provider": "ollama", "fallbackUsed": False, "language": lang}
        collected: List[str] = []
        try:
            async for token in stream_ollama_chat(messages, model, sys_prompt, ollama_url):
                collected.append(token)
                yield {"type": "token", "text": token}
            parsed = parse_and_strip_prosody("".join(collected))
            yield {
                "type": "done",
                "content": parsed["text"],
                "prosody": parsed["prosody"],
                "emotion": parsed["emotion"],
                "provider": "ollama",
                "fallbackUsed": False,
            }
            return
        except Exception as exc:
            log_event("WARNING", f"Ollama stream failed: {exc}", "ai_brain")
            record_incident(
                component="ai_provider",
                severity=classify_severity(str(exc)),
                message=f"Ollama stream failed; falling back to '{fallback_provider}'.",
                recovery_action="stream_fallback",
                recovered=True,
                details=str(exc),
            )

    turn = await generate_chat_turn(
        messages=messages,
        memories=memories,
        provider=fallback_provider if primary == "ollama" else primary,
        api_key=fallback_api_key if primary == "ollama" else api_key,
        model=fallback_model if primary == "ollama" else model,
        fallback_provider="builtin",
        fallback_model="",
        fallback_api_key=None,
        ollama_url=ollama_url,
        preferred_language=preferred_language,
    )
    text = turn.get("content", "")
    fb_used = True if primary == "ollama" else bool(turn.get("fallbackUsed", False))
    yield {"type": "meta", "mode": turn.get("mode", "chat"), "steps": turn.get("steps", []), "provider": turn.get("provider", "builtin"), "fallbackUsed": fb_used, "language": lang}
    if text:
        for chunk in re.findall(r"\S+\s*", text):
            yield {"type": "token", "text": chunk}
    yield {"type": "done", "content": text, "provider": turn.get("provider", "builtin"), "fallbackUsed": fb_used}


async def synthesize_llm_plan(
    task: str,
    provider: str = "builtin",
    api_key: Optional[str] = None,
    model: str = "",
    ollama_url: str = "http://localhost:11434",
    fallback_provider: str = "builtin",
    fallback_model: str = "",
    fallback_api_key: Optional[str] = None,
) -> Dict[str, Any]:
    direct = plan_from_text(task)
    if direct:
        return {"planner": "router", "steps": direct}

    p = (provider or "builtin").lower()
    if p == "builtin" or (p in ("gemini", "openai", "openrouter", "anthropic") and not api_key):
        return {
            "planner": "heuristic",
            "steps": [
                _normalize_step({"tool": "system_diagnostics", "description": "Check system readiness before handling task"}, 1),
            ],
        }

    tool_list = "\n".join(
        f"- {name} ({meta['permission']}): {meta['description']} params={meta['params']}"
        for name, meta in TOOL_REGISTRY.items()
    )
    prompt = (
        "Break this user request into 1 to 4 structured steps using ONLY these tools.\n"
        f"{tool_list}\n"
        "Return ONLY a JSON array of objects with keys: tool, description, params."
    )

    def _parse_steps(raw_text: str) -> List[Dict[str, Any]]:
        match = re.search(r"\[.*\]", raw_text or "", re.DOTALL)
        if not match:
            return []
        arr = json.loads(match.group(0))
        return [_normalize_step(x, i) for i, x in enumerate(arr[:4], 1) if isinstance(x, dict) and x.get("tool") in TOOL_REGISTRY]

    try:
        raw = await _call_single_provider(p, model, api_key, ollama_url, [{"role": "user", "content": task}], prompt)
        valid = _parse_steps(raw)
        if valid:
            return {"planner": "ollama" if p == "ollama" else "llm", "steps": valid}
    except Exception as exc:
        log_event("WARNING", f"LLM planner failed ({p}): {exc}", "ai_brain")
        fb = (fallback_provider or "builtin").lower()
        # Only fall back from local Ollama to cloud when explicitly configured with its own key
        if p == "ollama" and fb != "builtin" and fb != "ollama" and fallback_api_key:
            try:
                raw_fb = await _call_single_provider(fb, fallback_model, fallback_api_key, ollama_url, [{"role": "user", "content": task}], prompt)
                valid_fb = _parse_steps(raw_fb)
                if valid_fb:
                    return {"planner": f"fallback:{fb}", "steps": valid_fb}
            except Exception as exc2:
                log_event("ERROR", f"Fallback planner failed ({fb}): {exc2}", "ai_brain")

    return {"planner": "heuristic", "steps": [_normalize_step({"tool": "system_diagnostics", "description": "Check system status"}, 1)]}
