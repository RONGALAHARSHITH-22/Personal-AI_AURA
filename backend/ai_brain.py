"""Modular multi-provider AI brain with fallback, structured tool planning, and natural voice personality."""

import json
import re
import time
from typing import Any, Dict, List, Optional

import httpx

from db import record_incident
from device_control import TOOL_REGISTRY, WEBSITE_SHORTCUTS, get_battery_status, get_system_telemetry
from multilingual import (
    detect_language,
    get_phrase,
    is_mixed_language,
    normalize_command_clause,
    split_clauses,
)
from self_healing import classify_severity, log_event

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

    if "organize" in t and "desktop" in t:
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

    if t.startswith("run command ") or t.startswith("powershell ") or t.startswith("exec "):
        cmd = re.sub(r"^(run command|powershell|exec)\s+", "", raw, flags=re.IGNORECASE).strip()
        return [_normalize_step({"tool": "run_command", "description": f"Run command: {cmd}", "params": {"command": cmd}}, 1)]

    if t.startswith("close ") or t.startswith("kill "):
        proc = re.sub(r"^(close|kill)\s+", "", raw, flags=re.IGNORECASE).strip()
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
        mdl = model or "gemini-2.0-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={api_key}"
        transcript = "\n".join(f"{m['role']}: {m['content']}" for m in messages[-8:])
        async with httpx.AsyncClient(timeout=20.0) as client:
            res = await client.post(url, json={"contents": [{"role": "user", "parts": [{"text": f"{system_prompt}\n\n{transcript}"}]}]})
            res.raise_for_status()
            return res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()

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
) -> Dict[str, Any]:
    last_user = ""
    for m in reversed(messages):
        if m["role"] == "user":
            last_user = m["content"]
            break

    lang = detect_language(last_user, preferred=preferred_language)
    mixed = is_mixed_language(last_user)

    # Check if this is an actionable desktop command or multi-step task
    steps = plan_from_text(last_user)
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
    mem_hint = detect_memory_hint(last_user)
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
    sys_prompt = SYSTEM_PROMPT + lang_instruction + _format_memories_context(memories)
    primary = (provider or "builtin").lower()
    fallback = (fallback_provider or "builtin").lower()

    if primary != "builtin":
        try:
            reply = await _call_single_provider(primary, model, api_key, ollama_url, messages, sys_prompt)
            return {"content": reply, "mode": "chat", "steps": [], "language": lang, "mixedLanguage": mixed, "provider": primary, "fallbackUsed": False}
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
                # Never reuse primary cloud provider's API key for a different cloud provider
                fb_requires_key = fallback in ("gemini", "openai", "openrouter", "anthropic")
                if not fb_requires_key or fallback_api_key:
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


async def synthesize_llm_plan(
    task: str,
    provider: str = "builtin",
    api_key: Optional[str] = None,
    model: str = "",
    ollama_url: str = "http://localhost:11434",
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
    try:
        raw = await _call_single_provider(p, model, api_key, ollama_url, [{"role": "user", "content": task}], prompt)
        match = re.search(r"\[.*\]", raw, re.DOTALL)
        if match:
            arr = json.loads(match.group(0))
            valid = [_normalize_step(x, i) for i, x in enumerate(arr[:4], 1) if isinstance(x, dict) and x.get("tool") in TOOL_REGISTRY]
            if valid:
                return {"planner": "llm", "steps": valid}
    except Exception as exc:
        log_event("WARNING", f"LLM planner failed ({p}): {exc}", "ai_brain")

    return {"planner": "heuristic", "steps": [_normalize_step({"tool": "system_diagnostics", "description": "Check system status"}, 1)]}
