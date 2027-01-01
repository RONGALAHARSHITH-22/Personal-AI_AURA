"""Self-healing health monitoring, structured logging, recovery, and error analysis for AURA."""

import collections
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

from db import check_db_health, list_incidents, reconnect_db, record_incident
from ollama_runtime import check_ollama_sync

_ENV_DATA_DIR = os.environ.get("AURA_DATA_DIR", "").strip()
LOG_DIR = (Path(_ENV_DATA_DIR) / "logs") if _ENV_DATA_DIR else (Path(__file__).resolve().parent / "data")
LOG_PATH = LOG_DIR / "aura.log"
_SECRET_RE = re.compile(r"(api[_-]?key|token|password|authorization|secret)\s*[:=]\s*['\"]?[^\s'\",}&]+", re.IGNORECASE)

_RECENT_LOGS: "collections.deque[Dict[str, Any]]" = collections.deque(maxlen=250)


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = _SECRET_RE.sub(r"\1=[REDACTED]", msg)
            _RECENT_LOGS.append(
                {
                    "timestamp": time.time(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": redacted[:1000],
                }
            )
            record.msg = redacted
            record.args = ()
        except Exception:
            pass
        return True


def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("aura")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = RotatingFileHandler(str(LOG_PATH), maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(_RedactingFilter())
    logger.addHandler(fh)
    return logger


logger = setup_logging()


def log_event(level: str, message: str, component: str = "backend") -> None:
    msg = f"[{component}] {message}"
    lvl = level.upper()
    if lvl == "ERROR":
        logger.error(msg)
    elif lvl == "WARNING":
        logger.warning(msg)
    else:
        logger.info(msg)


def get_recent_logs(limit: int = 80) -> List[Dict[str, Any]]:
    items = list(_RECENT_LOGS)
    return items[-int(limit):][::-1]


def classify_severity(error_text: str) -> str:
    t = error_text.lower()
    if any(k in t for k in ("database", "sqlite", "crash", "fatal", "out of memory", "permission denied")):
        return "critical"
    if any(k in t for k in ("timeout", "connection", "503", "500", "traceback", "exception")):
        return "error"
    if any(k in t for k in ("fallback", "retry", "slow", "unavailable")):
        return "warning"
    return "info"


def safe_recover_component(component: str) -> Dict[str, Any]:
    """Attempt safe automatic recovery for known non-destructive components."""
    comp = component.strip().lower()
    if comp in ("database", "db", "sqlite"):
        try:
            reconnect_db()
            inc = record_incident(
                component="database",
                severity="warning",
                message="Database reconnection requested.",
                recovery_action="Closed and reopened SQLite connection in WAL mode.",
                recovered=True,
            )
            log_event("INFO", "Database reconnected successfully.", "self_healing")
            return {"status": "recovered", "component": "database", "incident": inc}
        except Exception as exc:
            inc = record_incident(
                component="database",
                severity="critical",
                message=f"Database recovery failed: {exc}",
                recovery_action="reconnect_db",
                recovered=False,
                details=str(exc),
            )
            log_event("ERROR", f"Database recovery failed: {exc}", "self_healing")
            return {"status": "failed", "component": "database", "error": str(exc), "incident": inc}

    if comp in ("logging", "logs"):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        setup_logging()
        return {"status": "recovered", "component": "logging"}

    return {"status": "no_auto_action", "component": comp, "message": "Manual inspection recommended for this component."}


def with_backoff_retry(
    fn: Callable[[], Any],
    component: str,
    retries: int = 2,
    base_delay: float = 0.25,
) -> Any:
    """Execute a callable with exponential backoff and record incidents on failure."""
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            result = fn()
            if attempt > 0:
                record_incident(
                    component=component,
                    severity="warning",
                    message=f"Recovered after {attempt} retry attempt(s).",
                    recovery_action="exponential_backoff_retry",
                    recovered=True,
                )
            return result
        except Exception as exc:
            last_exc = exc
            log_event("WARNING", f"Attempt {attempt + 1} failed: {exc}", component)
            if attempt < retries:
                time.sleep(base_delay * (2 ** attempt))
    record_incident(
        component=component,
        severity=classify_severity(str(last_exc)),
        message=f"Operation failed after {retries + 1} attempts: {last_exc}",
        recovery_action="exponential_backoff_retry",
        recovered=False,
        details=str(last_exc),
    )
    raise last_exc  # type: ignore[misc]


def get_git_checkpoint() -> Dict[str, Any]:
    root = Path(__file__).resolve().parent.parent
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        branch = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {
            "branch": branch.stdout.strip() or "unknown",
            "commit": commit.stdout.strip() or "unknown",
            "clean": dirty.stdout.strip() == "",
        }
    except Exception as exc:
        return {"branch": "unknown", "commit": "unknown", "clean": False, "error": str(exc)}


def collect_full_health(telemetry: Dict[str, Any], active_provider: str, ollama_url: str = "") -> Dict[str, Any]:
    db_status = check_db_health()
    if db_status["status"] != "ok":
        safe_recover_component("database")
        db_status = check_db_health()

    cpu = float(telemetry.get("cpuPercent") or 0)
    mem_pct = float((telemetry.get("memory") or {}).get("percentUsed") or 0)

    ollama_info = check_ollama_sync(ollama_url or None, timeout=1.0)
    if (active_provider or "").lower() == "ollama" and not ollama_info.get("connected"):
        ai_health = {
            "status": "degraded",
            "provider": active_provider,
            "message": "Local Ollama server unreachable; fallback enabled.",
            "ollama": ollama_info,
        }
    else:
        ai_health = {
            "status": "ok",
            "provider": active_provider,
            "ollama": ollama_info,
        }

    components = {
        "backend": {"status": "ok", "message": "FastAPI service responding"},
        "database": db_status,
        "device_control": {"status": "ok", "platform": telemetry.get("os", "unknown")},
        "ai_provider": ai_health,
        "resources": {
            "status": "warning" if (cpu > 90 or mem_pct > 92) else "ok",
            "cpuPercent": cpu,
            "memoryPercent": mem_pct,
        },
        "voice": {"status": "client_managed", "message": "Managed by Web Speech API in browser/desktop shell"},
    }

    overall = "ok"
    if any(c["status"] in ("error", "degraded") for c in components.values()):
        overall = "degraded"
    elif any(c["status"] == "warning" for c in components.values()):
        overall = "warning"

    incidents = list_incidents(limit=10)
    unresolved = sum(1 for i in incidents if not i["recovered"] and i["severity"] in ("error", "critical"))

    return {
        "status": overall,
        "timestamp": time.time(),
        "components": components,
        "unresolvedIncidents": unresolved,
        "gitCheckpoint": get_git_checkpoint(),
    }


def analyze_recent_errors() -> Dict[str, Any]:
    """Read recent logs and incidents, group recurring issues, and propose safe fixes (read-only)."""
    incidents = list_incidents(limit=40)
    logs = get_recent_logs(limit=120)
    error_logs = [l for l in logs if l["level"] in ("ERROR", "WARNING")]

    counts: Dict[str, int] = collections.Counter()
    for inc in incidents:
        counts[f"{inc['component']}: {inc['message'][:80]}"] += 1
    for log in error_logs:
        counts[f"{log['logger']}: {log['message'][:80]}"] += 1

    recurring = [{"pattern": k, "count": v} for k, v in counts.most_common(6)]

    suggestions: List[str] = []
    combined = " ".join(i["message"].lower() for i in incidents) + " " + " ".join(l["message"].lower() for l in error_logs)
    if "sqlite" in combined or "database" in combined:
        suggestions.append("Run Database recovery from Device Control -> System Health or inspect backend/data/aura.db permissions.")
    if "timeout" in combined or "connection" in combined or "ollama" in combined:
        suggestions.append("Verify the external AI provider or Ollama server is reachable; AURA automatically falls back to the built-in model.")
    if "403" in combined or "permission" in combined:
        suggestions.append("Confirm ADMIN/CONTROL actions explicitly in the approval prompt before executing.")
    if not suggestions:
        suggestions.append("No recurring software faults detected. Keep Git checkpoints clean before applying future patches.")

    return {
        "status": "ok",
        "analyzedIncidents": len(incidents),
        "analyzedErrorLogs": len(error_logs),
        "recurringIssues": recurring,
        "suggestions": suggestions,
        "gitCheckpoint": get_git_checkpoint(),
        "note": "Read-only analysis. AURA never automatically rewrites production source code.",
    }
