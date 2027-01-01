"""SQLite persistence layer for AURA conversations, memories, tasks, audit logs, incidents, and settings."""

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(os.environ.get("AURA_DATA_DIR", Path(__file__).resolve().parent / "data"))
DB_PATH = Path(os.environ.get("AURA_DB_PATH", DATA_DIR / "aura.db"))

_LOCK = threading.RLock()
_CONN: Optional[sqlite3.Connection] = None

DEFAULT_SETTINGS: Dict[str, Any] = {
    "theme": "dark",
    "uiMode": "workspace",
    "voiceEnabled": True,
    "voiceName": "",
    "voiceRate": 1.0,
    "voiceVolume": 1.0,
    "voicePitch": 1.0,
    "continuousConversation": True,
    "wakeWordEnabled": False,
    "wakeWordPhrase": "hey aura",
    "memoryEnabled": True,
    "language": "auto",
    "speechLocale": "en-IN",
    "autoDetectLanguage": True,
    "provider": "builtin",
    "model": "aura-local",
    "fallbackProvider": "builtin",
    "fallbackModel": "aura-local",
    "ollamaUrl": "http://localhost:11434",
    "autoStartOllama": False,
    "autoConfirmControl": False,
    "maxConcurrentTasks": 3,
    "autonomyL4Unlocked": False,
    "skipAdminConfirmationsInElevated": False,
    "personality": {
        "warmth": 0.7,
        "formality": 0.4,
        "humour": 0.3,
        "energy": 0.6,
        "verbosity": 0.5,
    },
    "companionSize": 1.0,
    "alwaysOnTop": True,
    "clickThrough": False,
    "startWithWindows": False,
    "proactiveNotifications": True,
    "autoSyncOneDrive": True,
    "auth_enabled": False,
    "dailyDeviceScan": False,
    "scanAlertMinSeverity": "medium",
    "sttEngine": "auto",
    "sttModelSize": "base",
}


def get_conn() -> sqlite3.Connection:
    global _CONN
    with _LOCK:
        if _CONN is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _CONN = sqlite3.connect(str(DB_PATH), check_same_thread=False)
            _CONN.row_factory = sqlite3.Row
            _CONN.execute("PRAGMA journal_mode=WAL;")
            _CONN.execute("PRAGMA busy_timeout=5000;")
            _CONN.execute("PRAGMA foreign_keys=ON;")
            _init_schema(_CONN)
        return _CONN


def reconnect_db() -> bool:
    """Close and reopen the SQLite connection (used by self-healing)."""
    global _CONN
    with _LOCK:
        try:
            if _CONN is not None:
                _CONN.close()
        except Exception:
            pass
        _CONN = None
        conn = get_conn()
        conn.execute("SELECT 1").fetchone()
        return True


def check_db_health() -> Dict[str, Any]:
    try:
        with _LOCK:
            conn = get_conn()
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "path": str(DB_PATH)}
    except Exception as exc:
        return {"status": "error", "error": str(exc), "path": str(DB_PATH)}


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            mode TEXT DEFAULT 'chat',
            metadata TEXT DEFAULT '{}',
            created_at REAL NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS memories (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL DEFAULT 'general',
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT DEFAULT 'user',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            planner TEXT DEFAULT 'heuristic',
            steps_json TEXT NOT NULL DEFAULT '[]',
            result_summary TEXT DEFAULT '',
            error TEXT DEFAULT '',
            retries INTEGER DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            tool TEXT NOT NULL,
            permission TEXT NOT NULL,
            params_json TEXT NOT NULL DEFAULT '{}',
            confirmed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS incidents (
            id TEXT PRIMARY KEY,
            component TEXT NOT NULL,
            severity TEXT NOT NULL,
            message TEXT NOT NULL,
            recovery_action TEXT DEFAULT '',
            recovered INTEGER NOT NULL DEFAULT 0,
            details TEXT DEFAULT '',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS task_queue (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            instruction TEXT NOT NULL,
            schedule TEXT,
            autonomy_level INTEGER NOT NULL DEFAULT 1 CHECK (autonomy_level BETWEEN 1 AND 4),
            budget_json TEXT NOT NULL DEFAULT '{}',
            state TEXT NOT NULL DEFAULT 'pending',
            plan_json TEXT,
            report_json TEXT,
            next_fire_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            started_at DATETIME,
            finished_at DATETIME,
            armed INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS task_steps (
            id INTEGER PRIMARY KEY,
            task_id INTEGER REFERENCES task_queue(id) ON DELETE CASCADE,
            step_index INTEGER,
            tool TEXT,
            args_json TEXT,
            state TEXT,
            result_json TEXT,
            started_at DATETIME,
            finished_at DATETIME
        );
        CREATE INDEX IF NOT EXISTS idx_task_steps_task ON task_steps(task_id, step_index);

        CREATE TABLE IF NOT EXISTS emotion_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            valence REAL NOT NULL DEFAULT 0.0,
            arousal REAL NOT NULL DEFAULT 0.35,
            dominance REAL NOT NULL DEFAULT 0.55,
            label TEXT NOT NULL DEFAULT 'neutral',
            updated_at REAL NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            kdf_iterations INTEGER NOT NULL DEFAULT 200000,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_login_at DATETIME
        );

        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS system_scans (
            id TEXT PRIMARY KEY,
            categories_json TEXT NOT NULL DEFAULT '[]',
            findings_json TEXT NOT NULL DEFAULT '[]',
            summary_json TEXT NOT NULL DEFAULT '{}',
            created_at REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS finding_dismissals (
            finding_id TEXT PRIMARY KEY,
            snooze_until REAL NOT NULL,
            reason TEXT DEFAULT '',
            dismissed_at REAL NOT NULL
        );
        """
    )
    # Safe additive migrations for existing databases
    conv_cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
    if "task_id" not in conv_cols:
        conn.execute("ALTER TABLE conversations ADD COLUMN task_id INTEGER")
    mem_cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    if "task_id" not in mem_cols:
        conn.execute("ALTER TABLE memories ADD COLUMN task_id INTEGER")
    aud_cols = {r["name"] for r in conn.execute("PRAGMA table_info(audit_logs)").fetchall()}
    if "task_id" not in aud_cols:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN task_id TEXT")
    if "autonomy_level" not in aud_cols:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN autonomy_level INTEGER")
    if "elevated" not in aud_cols:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN elevated INTEGER NOT NULL DEFAULT 0")
    if "duration_ms" not in aud_cols:
        conn.execute("ALTER TABLE audit_logs ADD COLUMN duration_ms REAL")
    tq_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_queue)").fetchall()}
    if "next_fire_at" not in tq_cols:
        conn.execute("ALTER TABLE task_queue ADD COLUMN next_fire_at DATETIME")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_task_steps_task ON task_steps(task_id, step_index)")
    conn.execute(
        "INSERT OR IGNORE INTO emotion_state (id, valence, arousal, dominance, label, updated_at) VALUES (1, 0.0, 0.35, 0.55, 'neutral', ?)",
        (time.time(),),
    )
    conn.commit()


# -----------------------------------------------------------------------------
# Settings
# -----------------------------------------------------------------------------
def get_all_settings() -> Dict[str, Any]:
    with _LOCK:
        conn = get_conn()
        rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
    merged = dict(DEFAULT_SETTINGS)
    for row in rows:
        try:
            merged[row["key"]] = json.loads(row["value_json"])
        except Exception:
            pass
    # Never expose stored secrets directly
    merged.pop("apiKey", None)
    return merged


def update_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    with _LOCK:
        conn = get_conn()
        for k, v in updates.items():
            if k == "apiKey":
                # Client stores provider keys securely in browser localStorage or env vars,
                # never echoed back in settings responses or logs.
                continue
            conn.execute(
                "INSERT INTO settings (key, value_json) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                (str(k), json.dumps(v)),
            )
        conn.commit()
    return get_all_settings()


# -----------------------------------------------------------------------------
# Conversations & Messages
# -----------------------------------------------------------------------------
def create_conversation(title: str = "New conversation", task_id: Optional[int] = None) -> Dict[str, Any]:
    cid = f"conv_{uuid.uuid4().hex[:10]}"
    now = time.time()
    clean_title = (title or "New conversation").strip()[:80]
    with _LOCK:
        conn = get_conn()
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at, task_id) VALUES (?, ?, ?, ?, ?)",
            (cid, clean_title, now, now, task_id),
        )
        conn.commit()
    return {"id": cid, "title": clean_title, "task_id": task_id, "created_at": now, "updated_at": now}


def list_conversations(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        conn = get_conn()
        rows = conn.execute(
            """
            SELECT c.id, c.title, c.created_at, c.updated_at,
                   COUNT(m.id) AS message_count
            FROM conversations c
            LEFT JOIN messages m ON m.conversation_id = c.id
            GROUP BY c.id
            ORDER BY c.updated_at DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_conversation_messages(conversation_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    with _LOCK:
        conn = get_conn()
        rows = conn.execute(
            """
            SELECT id, conversation_id, role, content, mode, metadata, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (conversation_id, int(limit)),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["metadata"] = json.loads(item["metadata"] or "{}")
        except Exception:
            item["metadata"] = {}
        out.append(item)
    return out


def ensure_conversation(conversation_id: Optional[str], title_hint: str = "New conversation") -> str:
    if conversation_id:
        with _LOCK:
            row = get_conn().execute(
                "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
        if row:
            return conversation_id
    return create_conversation(title_hint)["id"]


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    mode: str = "chat",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    mid = f"msg_{uuid.uuid4().hex[:10]}"
    now = time.time()
    meta_json = json.dumps(metadata or {})
    with _LOCK:
        conn = get_conn()
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, mode, metadata, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (mid, conversation_id, role, content, mode, meta_json, now),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        conn.commit()
    return {
        "id": mid,
        "conversation_id": conversation_id,
        "role": role,
        "content": content,
        "mode": mode,
        "metadata": metadata or {},
        "created_at": now,
    }


def delete_conversation(conversation_id: str) -> bool:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        conn.commit()
        return cur.rowcount > 0


def clear_all_conversations() -> int:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM conversations")
        conn.commit()
        return cur.rowcount


# -----------------------------------------------------------------------------
# Memories
# -----------------------------------------------------------------------------
def list_memories(category: Optional[str] = None, query: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT id, category, key, value, source, task_id, created_at, updated_at FROM memories WHERE 1=1"
    params: List[Any] = []
    if category:
        sql += " AND category = ?"
        params.append(category)
    if query:
        sql += " AND (LOWER(key) LIKE ? OR LOWER(value) LIKE ?)"
        q = f"%{query.lower()}%"
        params.extend([q, q])
    sql += " ORDER BY updated_at DESC"
    with _LOCK:
        rows = get_conn().execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def save_memory(key: str, value: str, category: str = "general", source: str = "user") -> Dict[str, Any]:
    now = time.time()
    clean_key = key.strip()[:120]
    clean_val = value.strip()[:2000]
    clean_cat = (category or "general").strip().lower()[:40]
    with _LOCK:
        conn = get_conn()
        existing = conn.execute(
            "SELECT id FROM memories WHERE LOWER(key) = LOWER(?) AND category = ?",
            (clean_key, clean_cat),
        ).fetchone()
        if existing:
            mid = existing["id"]
            conn.execute(
                "UPDATE memories SET value = ?, source = ?, updated_at = ? WHERE id = ?",
                (clean_val, source, now, mid),
            )
        else:
            mid = f"mem_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO memories (id, category, key, value, source, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, clean_cat, clean_key, clean_val, source, now, now),
            )
        conn.commit()
    return {
        "id": mid,
        "category": clean_cat,
        "key": clean_key,
        "value": clean_val,
        "source": source,
        "updated_at": now,
    }


def update_memory(memory_id: str, value: str, key: Optional[str] = None, category: Optional[str] = None) -> Optional[Dict[str, Any]]:
    now = time.time()
    with _LOCK:
        conn = get_conn()
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            return None
        new_key = key.strip()[:120] if key is not None else row["key"]
        new_cat = category.strip().lower()[:40] if category is not None else row["category"]
        new_val = value.strip()[:2000]
        conn.execute(
            "UPDATE memories SET key = ?, category = ?, value = ?, updated_at = ? WHERE id = ?",
            (new_key, new_cat, new_val, now, memory_id),
        )
        conn.commit()
    return {"id": memory_id, "category": new_cat, "key": new_key, "value": new_val, "source": row["source"], "updated_at": now}


def delete_memory(memory_id: str) -> bool:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        conn.commit()
        return cur.rowcount > 0


# -----------------------------------------------------------------------------
# Tasks & Execution History
# -----------------------------------------------------------------------------
def save_task(task: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    tid = task.get("id") or f"task_{uuid.uuid4().hex[:10]}"
    title = str(task.get("title") or "Untitled task")[:200]
    status = str(task.get("status") or "queued")
    planner = str(task.get("planner") or "heuristic")
    steps_json = json.dumps(task.get("steps") or [])
    result_summary = str(task.get("result_summary") or "")[:2000]
    error = str(task.get("error") or "")[:1000]
    retries = int(task.get("retries") or 0)
    with _LOCK:
        conn = get_conn()
        existing = conn.execute("SELECT id, created_at FROM tasks WHERE id = ?", (tid,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE tasks
                SET title=?, status=?, planner=?, steps_json=?, result_summary=?, error=?, retries=?, updated_at=?
                WHERE id=?
                """,
                (title, status, planner, steps_json, result_summary, error, retries, now, tid),
            )
            created_at = existing["created_at"]
        else:
            created_at = now
            conn.execute(
                """
                INSERT INTO tasks (id, title, status, planner, steps_json, result_summary, error, retries, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tid, title, status, planner, steps_json, result_summary, error, retries, created_at, now),
            )
        conn.commit()
    return {
        "id": tid,
        "title": title,
        "status": status,
        "planner": planner,
        "steps": json.loads(steps_json),
        "result_summary": result_summary,
        "error": error,
        "retries": retries,
        "created_at": created_at,
        "updated_at": now,
    }


def list_tasks(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        rows = get_conn().execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?", (int(limit),)
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["steps"] = json.loads(item.pop("steps_json", "[]"))
        except Exception:
            item["steps"] = []
        out.append(item)
    return out


# -----------------------------------------------------------------------------
# Audit Logs
# -----------------------------------------------------------------------------
_SECRET_KEY_TOKENS = ("apikey", "api_key", "token", "password", "secret", "authorization", "bearer", "cookie")
_SECRET_VALUE_RE = re.compile(
    r"(?:AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{16,}|Bearer\s+[A-Za-z0-9._\-]{8,}|ghp_[0-9A-Za-z]{20,})",
    re.IGNORECASE,
)


def _redact_sensitive(obj: Any) -> Any:
    if isinstance(obj, dict):
        redacted = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in _SECRET_KEY_TOKENS):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = _redact_sensitive(v)
        return redacted
    if isinstance(obj, list):
        return [_redact_sensitive(x) for x in obj]
    if isinstance(obj, str) and _SECRET_VALUE_RE.search(obj):
        return _SECRET_VALUE_RE.sub("[REDACTED]", obj)
    return obj


def record_audit(
    tool: str,
    permission: str,
    params: Dict[str, Any],
    confirmed: bool,
    status: str,
    result: Any,
    task_id: Optional[Any] = None,
    autonomy_level: Optional[int] = None,
    duration_ms: Optional[float] = None,
) -> Dict[str, Any]:
    aid = f"aud_{uuid.uuid4().hex[:10]}"
    now = time.time()
    p_json = json.dumps(_redact_sensitive(params))[:2000]
    r_json = json.dumps(_redact_sensitive(result), default=str)[:4000]
    tid_str = str(task_id) if task_id is not None else None
    elevated = 1 if os.environ.get("AURA_ELEVATED") == "1" else 0
    dur = round(float(duration_ms), 2) if duration_ms is not None else None
    with _LOCK:
        conn = get_conn()
        conn.execute(
            "INSERT INTO audit_logs (id, tool, permission, params_json, confirmed, status, result_json, created_at, task_id, autonomy_level, elevated, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (aid, tool, permission, p_json, 1 if confirmed else 0, status, r_json, now, tid_str, autonomy_level, elevated, dur),
        )
        conn.commit()
    return {"id": aid, "tool": tool, "permission": permission, "status": status, "task_id": tid_str, "autonomy_level": autonomy_level, "elevated": elevated, "duration_ms": dur, "created_at": now}


def list_audit_logs(limit: int = 80) -> List[Dict[str, Any]]:
    with _LOCK:
        rows = get_conn().execute(
            "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (int(limit),)
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["confirmed"] = bool(item["confirmed"])
        try:
            item["params"] = json.loads(item.pop("params_json", "{}"))
        except Exception:
            item["params"] = {}
        try:
            item["result"] = json.loads(item.pop("result_json", "{}"))
        except Exception:
            item["result"] = {}
        out.append(item)
    return out


# -----------------------------------------------------------------------------
# Incidents (Self-Healing History)
# -----------------------------------------------------------------------------
def record_incident(
    component: str,
    severity: str,
    message: str,
    recovery_action: str = "",
    recovered: bool = False,
    details: str = "",
) -> Dict[str, Any]:
    iid = f"inc_{uuid.uuid4().hex[:10]}"
    now = time.time()
    with _LOCK:
        conn = get_conn()
        conn.execute(
            "INSERT INTO incidents (id, component, severity, message, recovery_action, recovered, details, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (iid, component, severity, message[:1000], recovery_action[:500], 1 if recovered else 0, details[:2000], now),
        )
        conn.commit()
    return {
        "id": iid,
        "component": component,
        "severity": severity,
        "message": message,
        "recovery_action": recovery_action,
        "recovered": recovered,
        "details": details,
        "created_at": now,
    }


def list_incidents(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        rows = get_conn().execute(
            "SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?", (int(limit),)
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["recovered"] = bool(item["recovered"])
        out.append(item)
    return out


# -----------------------------------------------------------------------------
# Persistent Task Assignment Queue (v3.8)
# -----------------------------------------------------------------------------
def _decode_queue_row(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["armed"] = bool(item.get("armed"))
    for field, target, default in (
        ("budget_json", "budget", {}),
        ("plan_json", "plan", []),
        ("report_json", "report", None),
    ):
        raw = item.get(field)
        try:
            item[target] = json.loads(raw) if raw else default
        except Exception:
            item[target] = default
    return item


def _decode_step_row(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    try:
        item["args"] = json.loads(item["args_json"]) if item.get("args_json") else {}
    except Exception:
        item["args"] = {}
    try:
        item["result"] = json.loads(item["result_json"]) if item.get("result_json") else None
    except Exception:
        item["result"] = None
    return item


def create_queued_task(
    title: str,
    instruction: str,
    schedule: Optional[str] = None,
    autonomy_level: int = 1,
    budget: Optional[Dict[str, Any]] = None,
    plan: Optional[List[Dict[str, Any]]] = None,
    armed: bool = False,
    state: str = "pending",
    next_fire_at: Optional[str] = None,
) -> Dict[str, Any]:
    level = max(1, min(4, int(autonomy_level)))
    clean_budget = budget or {"max_seconds": 600, "max_admin_calls": 0}
    clean_plan = plan or []
    with _LOCK:
        conn = get_conn()
        cur = conn.execute(
            """
            INSERT INTO task_queue (title, instruction, schedule, autonomy_level, budget_json, state, plan_json, armed, next_fire_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title.strip()[:200],
                instruction.strip()[:2000],
                schedule.strip() if schedule else None,
                level,
                json.dumps(clean_budget),
                state,
                json.dumps(clean_plan),
                1 if armed else 0,
                next_fire_at,
            ),
        )
        task_id = cur.lastrowid
        for idx, step in enumerate(clean_plan):
            conn.execute(
                """
                INSERT INTO task_steps (task_id, step_index, tool, args_json, state)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    idx,
                    str(step.get("tool", "")),
                    json.dumps(step.get("params") or step.get("args") or {}),
                    "pending",
                ),
            )
        conn.commit()
    return get_queued_task(int(task_id))  # type: ignore[return-value]


def get_queued_task(task_id: int) -> Optional[Dict[str, Any]]:
    with _LOCK:
        conn = get_conn()
        row = conn.execute("SELECT * FROM task_queue WHERE id = ?", (int(task_id),)).fetchone()
        if not row:
            return None
        task = _decode_queue_row(row)
        steps = conn.execute(
            "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_index ASC, id ASC",
            (int(task_id),),
        ).fetchall()
        task["steps"] = [_decode_step_row(s) for s in steps]
        return task


def list_queued_tasks(limit: int = 50) -> List[Dict[str, Any]]:
    with _LOCK:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM task_queue ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
        out = []
        for r in rows:
            t = _decode_queue_row(r)
            steps = conn.execute(
                "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_index ASC, id ASC",
                (t["id"],),
            ).fetchall()
            t["steps"] = [_decode_step_row(s) for s in steps]
            out.append(t)
        return out


def update_queued_task(task_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {"title", "instruction", "schedule", "autonomy_level", "budget_json", "state", "plan_json", "report_json", "started_at", "finished_at", "armed", "next_fire_at"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_queued_task(task_id)
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [int(task_id)]
    with _LOCK:
        conn = get_conn()
        conn.execute(f"UPDATE task_queue SET {set_clause} WHERE id = ?", vals)
        conn.commit()
    return get_queued_task(task_id)


def update_task_step(step_id: int, **fields: Any) -> None:
    allowed = {"state", "result_json", "started_at", "finished_at"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [int(step_id)]
    with _LOCK:
        conn = get_conn()
        conn.execute(f"UPDATE task_steps SET {set_clause} WHERE id = ?", vals)
        conn.commit()


def delete_queued_task(task_id: int) -> bool:
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM task_queue WHERE id = ?", (int(task_id),))
        conn.commit()
        return cur.rowcount > 0


def recover_interrupted_tasks() -> int:
    """Pause any tasks left in 'running' state after an unclean shutdown/restart.

    Tasks in 'waiting_confirmation' remain awaiting explicit user approval/denial so
    no side effects execute silently across restarts.
    """
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("UPDATE task_queue SET state = 'paused' WHERE state = 'running'")
        conn.execute("UPDATE task_steps SET state = 'pending' WHERE state = 'running'")
        conn.commit()
        return cur.rowcount


# -----------------------------------------------------------------------------
# Emotion State Persistence (v4.0 Module C)
# -----------------------------------------------------------------------------
def get_emotion_row() -> Dict[str, Any]:
    with _LOCK:
        row = get_conn().execute("SELECT * FROM emotion_state WHERE id = 1").fetchone()
    if not row:
        return {"id": 1, "valence": 0.0, "arousal": 0.35, "dominance": 0.55, "label": "neutral", "updated_at": time.time()}
    return dict(row)


def save_emotion_row(valence: float, arousal: float, dominance: float, label: str) -> Dict[str, Any]:
    now = time.time()
    with _LOCK:
        conn = get_conn()
        conn.execute(
            """
            INSERT INTO emotion_state (id, valence, arousal, dominance, label, updated_at)
            VALUES (1, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                valence=excluded.valence,
                arousal=excluded.arousal,
                dominance=excluded.dominance,
                label=excluded.label,
                updated_at=excluded.updated_at
            """,
            (float(valence), float(arousal), float(dominance), str(label), now),
        )
        conn.commit()
    return {"id": 1, "valence": float(valence), "arousal": float(arousal), "dominance": float(dominance), "label": str(label), "updated_at": now}
