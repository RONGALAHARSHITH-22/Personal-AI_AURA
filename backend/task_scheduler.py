"""Persistent background task queue scheduler & unattended executor (pure stdlib cron + Wi-Fi trigger)."""

import datetime
import json
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None

from db import (
    get_queued_task,
    list_queued_tasks,
    record_audit,
    record_incident,
    recover_interrupted_tasks,
    update_queued_task,
    update_task_step,
)
from device_control import TOOL_REGISTRY, is_stopped
from permissions import permission_manager
from self_healing import log_event


def _match_cron_field(field: str, value: int, min_v: int, max_v: int) -> bool:
    f = field.strip()
    if f == "*":
        return True
    for part in f.split(","):
        p = part.strip()
        if not p:
            continue
        if "/" in p:
            base, step_s = p.split("/", 1)
            try:
                step = int(step_s)
            except ValueError:
                return False
            if step <= 0:
                return False
            if base == "*":
                if (value - min_v) % step == 0:
                    return True
            elif "-" in base:
                lo_s, hi_s = base.split("-", 1)
                lo, hi = int(lo_s), int(hi_s)
                if lo <= value <= hi and (value - lo) % step == 0:
                    return True
            else:
                lo = int(base)
                if value >= lo and (value - lo) % step == 0:
                    return True
        elif "-" in p:
            lo_s, hi_s = p.split("-", 1)
            if int(lo_s) <= value <= int(hi_s):
                return True
        else:
            if int(p) == value:
                return True
    return False


def cron_dom_dow_matches(dom_field: str, dow_field: str, day: int, cron_dow: int) -> bool:
    """Standard cron semantics: OR when both DOM and DOW are restricted (not * or ?), else AND."""
    dom_wild = dom_field.strip() in ("*", "?")
    dow_wild = dow_field.strip() in ("*", "?")
    dom_ok = True if dom_wild else _match_cron_field(dom_field, day, 1, 31)
    dow_ok = True if dow_wild else _match_cron_field(dow_field, cron_dow, 0, 6)
    if not dom_wild and not dow_wild:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def cron_matches(expr: str, dt: datetime.datetime) -> bool:
    """Validate a standard 5-field cron expression (min hour dom month dow) against dt."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        return False
    # Python weekday(): Mon=0..Sun=6 -> cron dow: Sun=0, Mon=1..Sat=6
    cron_dow = (dt.weekday() + 1) % 7
    try:
        return (
            _match_cron_field(parts[0], dt.minute, 0, 59)
            and _match_cron_field(parts[1], dt.hour, 0, 23)
            and cron_dom_dow_matches(parts[2], parts[4], dt.day, cron_dow)
            and _match_cron_field(parts[3], dt.month, 1, 12)
        )
    except ValueError:
        return False


def is_valid_schedule(schedule: Optional[str]) -> bool:
    if not schedule or not schedule.strip():
        return True
    s = schedule.strip().lower()
    if s == "on_wifi_connect":
        return True
    parts = s.split()
    return len(parts) == 5


def _wifi_connected() -> bool:
    if not psutil:
        return False
    try:
        stats = psutil.net_if_stats()
        for name, st in stats.items():
            nl = name.lower()
            if st.isup and any(k in nl for k in ("wi-fi", "wifi", "wlan", "wireless")):
                return True
    except Exception:
        pass
    return False


def _now_iso() -> str:
    return datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _step_allowed(tool: str, args: Dict[str, Any], autonomy_level: int) -> Tuple[bool, str]:
    """Enforce READ/CONTROL/ADMIN trust model against task autonomy level (1..4)."""
    meta = TOOL_REGISTRY.get(tool)
    if not meta:
        return False, f"Unknown tool '{tool}' not in TOOL_REGISTRY."

    permission = meta["permission"]
    tier = int(meta["tier"])
    requires_conf = bool(meta.get("requiresConfirmation", False))

    if permission == "READ":
        return True, "READ allowed"

    if permission == "CONTROL":
        if autonomy_level < 2:
            return False, f"Autonomy level {autonomy_level} pauses on CONTROL tool '{tool}'."
        if requires_conf:
            resource = str(args.get("app") or args.get("path") or args.get("filename") or args.get("url") or args.get("folder") or "")
            if autonomy_level >= 3 and permission_manager.check_grant(tool, tier, resource=resource):
                return True, "CONTROL allowed by active grant"
            if autonomy_level < 4:
                return False, f"Tool '{tool}' requires confirmation or scoped grant at level {autonomy_level}."
            return False, f"Tool '{tool}' requires explicit confirmation before unattended execution."
        return True, "CONTROL allowed"

    # ADMIN tools NEVER bypass interactive confirmation/UAC silently in unattended mode
    return False, f"ADMIN tool '{tool}' requires explicit interactive approval/UAC."


class TaskQueueWorker:
    def __init__(self, tool_executor: Callable[[str, Dict[str, Any]], Dict[str, Any]]) -> None:
        self._executor = tool_executor
        self._stop_worker = threading.Event()
        self._abort_task = threading.Event()
        self._active_task_id: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._last_cron_minute: Dict[int, str] = {}
        self._last_wifi_up: bool = _wifi_connected()

    def start(self) -> None:
        recover_interrupted_tasks()
        if self._thread and self._thread.is_alive():
            return
        self._stop_worker.clear()
        self._thread = threading.Thread(target=self._loop, name="aura-task-queue", daemon=True)
        self._thread.start()
        log_event("INFO", "Persistent TaskQueueWorker started.", "task_scheduler")

    def stop(self) -> None:
        self._stop_worker.set()
        self._abort_task.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def abort_active(self, task_id: Optional[int] = None) -> bool:
        """Abort currently running task within <= 1 second."""
        if task_id is None or self._active_task_id == task_id:
            self._abort_task.set()
            return True
        return False

    def _loop(self) -> None:
        while not self._stop_worker.is_set():
            try:
                self._check_schedules()
                next_task = self._pick_next_pending()
                if next_task and not is_stopped():
                    self.run_task_now(next_task["id"])
            except Exception as exc:
                log_event("ERROR", f"TaskQueueWorker loop error: {exc}", "task_scheduler")
                record_incident("task_scheduler", "error", str(exc), "loop_continue", True)
            self._stop_worker.wait(0.5)

    def _check_schedules(self) -> None:
        now = datetime.datetime.now()
        minute_key = now.strftime("%Y-%m-%d %H:%M")
        wifi_up = _wifi_connected()
        wifi_just_connected = wifi_up and not self._last_wifi_up
        self._last_wifi_up = wifi_up

        for t in list_queued_tasks(limit=100):
            if not t.get("armed") or not t.get("schedule"):
                continue
            if t.get("state") in ("running", "pending"):
                continue
            sched = t["schedule"].strip()
            if sched.lower() == "on_wifi_connect":
                if wifi_just_connected:
                    self._rearm_as_pending(t["id"])
            elif cron_matches(sched, now):
                if self._last_cron_minute.get(t["id"]) != minute_key:
                    self._last_cron_minute[t["id"]] = minute_key
                    self._rearm_as_pending(t["id"])

    def _rearm_as_pending(self, task_id: int) -> None:
        task = get_queued_task(task_id)
        if not task:
            return
        for s in task.get("steps", []):
            update_task_step(s["id"], state="pending", result_json=None, started_at=None, finished_at=None)
        update_queued_task(task_id, state="pending", started_at=None, finished_at=None, report_json=None)

    def _pick_next_pending(self) -> Optional[Dict[str, Any]]:
        tasks = list_queued_tasks(limit=50)
        # Only auto-run unscheduled pending tasks or armed scheduled pending tasks (FIFO by id)
        candidates = [
            t for t in tasks
            if t["state"] == "pending" and (not t.get("schedule") or t.get("armed"))
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda x: x["id"])
        return candidates[0]

    def run_task_now(self, task_id: int) -> Optional[Dict[str, Any]]:
        """Execute a single queued task synchronously with budget, autonomy, and <=1s abort checks."""
        task = get_queued_task(task_id)
        if not task:
            return None

        self._active_task_id = task_id
        self._abort_task.clear()
        started_mono = time.monotonic()
        budget = task.get("budget") or {}
        max_seconds = float(budget.get("max_seconds") or 600)
        autonomy_level = int(task.get("autonomy_level") or 1)

        update_queued_task(task_id, state="running", started_at=_now_iso())

        completed = 0
        failed = 0
        skipped = 0
        final_state = "done"
        reason = ""

        try:
            for step in task.get("steps", []):
                if step["state"] == "ok":
                    completed += 1
                    continue

                if self._abort_task.is_set() or is_stopped() or self._stop_worker.is_set():
                    final_state = "aborted"
                    reason = "Aborted by Emergency STOP or user request."
                    update_task_step(step["id"], state="skipped", finished_at=_now_iso())
                    skipped += 1
                    continue

                if (time.monotonic() - started_mono) > max_seconds:
                    final_state = "aborted"
                    reason = f"Exceeded max_seconds budget ({int(max_seconds)}s)."
                    update_task_step(step["id"], state="skipped", finished_at=_now_iso())
                    skipped += 1
                    continue

                tool = step["tool"]
                args = step.get("args") or {}
                allowed, why = _step_allowed(tool, args, autonomy_level)
                if not allowed:
                    final_state = "paused"
                    reason = why
                    record_audit(tool, (TOOL_REGISTRY.get(tool) or {}).get("permission", "ADMIN"), args, False, "paused_autonomy", {"reason": why, "taskId": task_id})
                    break

                update_task_step(step["id"], state="running", started_at=_now_iso())
                try:
                    result = self._executor(tool, args)
                    status_str = str((result or {}).get("status", "")).upper()
                    ok = status_str not in ("FAILED", "INVALID", "INVALID_ACTION", "NOT_FOUND", "BLOCKED", "UNKNOWN_TOOL", "UNSUPPORTED")
                    update_task_step(
                        step["id"],
                        state="ok" if ok else "error",
                        result_json=json.dumps(result, default=str)[:4000],
                        finished_at=_now_iso(),
                    )
                    record_audit(tool, TOOL_REGISTRY[tool]["permission"], args, True, "completed" if ok else "failed", result)
                    if ok:
                        completed += 1
                    else:
                        failed += 1
                        final_state = "failed"
                        reason = str((result or {}).get("error") or f"Step '{tool}' failed.")
                        break
                except Exception as exc:
                    update_task_step(
                        step["id"],
                        state="error",
                        result_json=json.dumps({"error": str(exc)}),
                        finished_at=_now_iso(),
                    )
                    failed += 1
                    final_state = "failed"
                    reason = str(exc)
                    break

            report = {
                "status": final_state,
                "reason": reason,
                "completedSteps": completed,
                "failedSteps": failed,
                "skippedSteps": skipped,
                "elapsedSeconds": round(time.monotonic() - started_mono, 2),
                "finishedAt": _now_iso(),
            }
            update_queued_task(
                task_id,
                state=final_state,
                report_json=json.dumps(report),
                finished_at=_now_iso() if final_state in ("done", "failed", "aborted") else None,
            )
            return get_queued_task(task_id)
        finally:
            self._active_task_id = None
            self._abort_task.clear()
