"""Local Ollama runtime detection, model listing, pull streaming, and chat SSE proxy."""

import json
import os
import shutil
import time
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

DEFAULT_OLLAMA_URL = os.environ.get("AURA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def normalize_ollama_url(url: Optional[str] = None) -> str:
    base = (url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    return base if base.startswith(("http://", "https://")) else DEFAULT_OLLAMA_URL


def check_ollama_sync(base_url: Optional[str] = None, timeout: float = 1.5) -> Dict[str, Any]:
    """Quick synchronous probe used by self-healing health checks."""
    target = normalize_ollama_url(base_url)
    try:
        with httpx.Client(timeout=timeout) as client:
            ver_res = client.get(f"{target}/api/version")
            if ver_res.status_code != 200:
                return {"connected": False, "url": target, "error": f"HTTP {ver_res.status_code}"}
            version = ver_res.json().get("version", "unknown")
            tags_res = client.get(f"{target}/api/tags")
            models = tags_res.json().get("models", []) if tags_res.status_code == 200 else []
            return {
                "connected": True,
                "url": target,
                "version": version,
                "modelCount": len(models),
            }
    except Exception as exc:
        return {"connected": False, "url": target, "error": str(exc)}


async def get_ollama_status(base_url: Optional[str] = None, timeout: float = 2.0) -> Dict[str, Any]:
    target = normalize_ollama_url(base_url)
    bin_avail = shutil.which("ollama") is not None
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            ver_res = await client.get(f"{target}/api/version")
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            if ver_res.status_code != 200:
                return {"connected": False, "url": target, "version": None, "models": [], "binaryAvailable": bin_avail, "latencyMs": latency_ms, "error": f"HTTP {ver_res.status_code}", "checkedAt": time.time()}
            version = ver_res.json().get("version", "unknown")
            tags_res = await client.get(f"{target}/api/tags")
            raw_models = tags_res.json().get("models", []) if tags_res.status_code == 200 else []
            models = [m.get("name", "") for m in raw_models if m.get("name")]
            return {
                "connected": True,
                "url": target,
                "version": version,
                "modelCount": len(models),
                "models": models,
                "binaryAvailable": bin_avail,
                "latencyMs": latency_ms,
                "checkedAt": time.time(),
            }
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "connected": False,
            "url": target,
            "version": None,
            "modelCount": 0,
            "models": [],
            "binaryAvailable": bin_avail,
            "latencyMs": latency_ms,
            "error": str(exc),
            "checkedAt": time.time(),
        }


async def list_ollama_models(base_url: Optional[str] = None, timeout: float = 3.0) -> Dict[str, Any]:
    target = normalize_ollama_url(base_url)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            res = await client.get(f"{target}/api/tags")
            res.raise_for_status()
            raw = res.json().get("models", [])
            models = [
                {
                    "name": m.get("name", ""),
                    "size": m.get("size", 0),
                    "modifiedAt": m.get("modified_at", ""),
                    "digest": str(m.get("digest", ""))[:12],
                }
                for m in raw
                if m.get("name")
            ]
            return {"connected": True, "url": target, "models": models}
    except Exception as exc:
        return {"connected": False, "url": target, "models": [], "error": str(exc)}


async def stream_pull_model(model: str, base_url: Optional[str] = None) -> AsyncIterator[Dict[str, Any]]:
    """Yield progress dicts from Ollama's POST /api/pull streaming endpoint."""
    clean_model = (model or "").strip()
    if not clean_model:
        yield {"type": "error", "error": "Model name is required."}
        return
    target = normalize_ollama_url(base_url)
    try:
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("POST", f"{target}/api/pull", json={"name": clean_model, "stream": True}) as res:
                if res.status_code != 200:
                    yield {"type": "error", "error": f"Ollama returned HTTP {res.status_code}."}
                    return
                async for line in res.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = json.loads(line)
                    except Exception:
                        continue
                    if chunk.get("error"):
                        yield {"type": "error", "error": str(chunk["error"])}
                        return
                    total = chunk.get("total") or 0
                    completed = chunk.get("completed") or 0
                    pct = round((completed / total) * 100, 1) if total > 0 else None
                    yield {
                        "type": "progress",
                        "model": clean_model,
                        "status": chunk.get("status", "pulling"),
                        "completed": completed,
                        "total": total,
                        "percent": pct,
                    }
        yield {"type": "done", "model": clean_model, "status": "success"}
    except Exception as exc:
        yield {"type": "error", "error": str(exc)}


async def stream_ollama_chat(
    messages: List[Dict[str, str]],
    model: str,
    system_prompt: str,
    base_url: Optional[str] = None,
) -> AsyncIterator[str]:
    """Stream text tokens from Ollama's /api/chat endpoint."""
    target = normalize_ollama_url(base_url)
    mdl = (model or "llama3:latest").strip()
    payload = {
        "model": mdl,
        "messages": [{"role": "system", "content": system_prompt}] + messages[-10:],
        "stream": True,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=120.0, write=10.0, pool=5.0)) as client:
        async with client.stream("POST", f"{target}/api/chat", json=payload) as res:
            res.raise_for_status()
            async for line in res.aiter_lines():
                if not line.strip():
                    continue
                try:
                    chunk = json.loads(line)
                except Exception:
                    continue
                token = ((chunk.get("message") or {}).get("content")) or chunk.get("response") or ""
                if token:
                    yield token
                if chunk.get("done"):
                    break
