"""Module D: Multi-tasking Orchestrator with priority preemption, resource locks, and task-scoped isolation."""

import datetime
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import psutil
except ImportError:
    psutil = None

from db import (
    create_conversation,
    get_all_settings,
    get_queued_task,
    record_audit,
    update_queued_task,
    update_task_step,
)
from device_control import TOOL_REGISTRY, is_stopped
from device_extended import is_autonomous_command_allowed
import emotion

PRIORITY_ORDER = {"low": 1, "normal": 2, "urgent": 3}

TOOL_RESOURCES = {
    "take_screenshot": "screen",
    "click_at": "screen",
    "drag": "screen",
    "get_clipboard": "clipboard",
    "set_clipboard": "clipboard",
    "media_control": "audio",
}


def resolve_resource_key(tool: str, args: Dict[str, Any]) -> Optional[str]:
    if tool in TOOL_RESOURCES:
        return TOOL_RESOURCES[tool]
    hwnd = args.get("hwnd") or args.get("target_hwnd")
    if hwnd is not None and tool in ("move_resize_window", "read_window_text", "send_keys"):
        return f"window:{hwnd}"
    return None


def _now_iso() -> str:
    return datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def verify_step_outcome(verify_spec: Optional[Dict[str, Any]], result: Dict[str, Any]) -> Tuple[bool, str]:
    """Observe-Act-Verify check run after step execution to confirm actual system state."""
    if not verify_spec:
        return True, ""
    vtype = str(verify_spec.get("type") or "").strip().lower()
    if vtype == "file_exists":
        target = str((result or {}).get("path") if verify_spec.get("use_result_path") else verify_spec.get("path", "")).strip()
        if not target:
            return False, "Verify file_exists: missing target path."
        ok = Path(target).exists()
        return ok, ("" if ok else f"Verify failed: file '{target}' does not exist.")
    if vtype == "file_contains":
        target = str((result or {}).get("path") if verify_spec.get("use_result_path") else verify_spec.get("path", "")).strip()
        sub = str(verify_spec.get("substring", ""))
        p = Path(target)
        if not target or not p.exists():
            return False, f"Verify failed: file '{target}' does not exist."
        ok = sub in p.read_text(encoding="utf-8", errors="ignore")
        return ok, ("" if ok else f"Verify failed: file '{p.name}' missing expected content.")
    if vtype == "directory_has_files":
        p = Path(str(verify_spec.get("path", "")))
        ok = p.is_dir() and any(p.iterdir())
        return ok, ("" if ok else f"Verify failed: directory '{p}' is empty or missing.")
    if vtype == "process_running":
        name = str(verify_spec.get("name", "")).strip().lower()
        if not psutil or not name:
            return True, ""
        found = any(name in str(pr.info.get("name") or "").lower() for pr in psutil.process_iter(["name"]))
        return found, ("" if found else f"Verify failed: process '{name}' is not running.")
    if vtype == "window_exists":
        title_q = str(verify_spec.get("title_substring", "")).strip().lower()
        try:
            import device_extended

            wins = device_extended.list_windows_detailed().get("windows", [])
            found = any(title_q in str(w.get("title", "")).lower() for w in wins)
            return found, ("" if found else f"Verify failed: window matching '{title_q}' not found.")
        except Exception as exc:
            return False, f"Verify failed: could not list windows ({exc})."
    if vtype == "value_match":
        k = verify_spec.get("key")
        expected = verify_spec.get("expected")
        actual = (result or {}).get(k)
        ok = actual == expected
        return ok, ("" if ok else f"Verify failed: expected {k}={expected!r}, got {actual!r}.")
    if vtype == "ui_element_present":
        try:
            import ui_grounding

            hwnd = int(verify_spec.get("hwnd") or (result or {}).get("hwnd") or 0)
            q = str(verify_spec.get("name", "")).strip().lower()
            tree = ui_grounding.read_window_ui_tree(hwnd)
            found = any(q in str(n.get("name", "")).lower() for n in tree.get("nodes", []))
            return found, ("" if found else f"Verify failed: UI element '{q}' not found.")
        except Exception as exc:
            return False, f"Verify failed: UIA check error ({exc})."
    return True, ""


class TaskOrchestrator:
    def __init__(self, executor: Callable[[str, Dict[str, Any]], Dict[str, Any]]) -> None:
        self._executor = executor
        self._state_lock = threading.RLock()
        self._resource_locks: Dict[str, threading.Lock] = {}
        self._resource_owners: Dict[str, int] = {}
        self._active: Dict[int, Dict[str, Any]] = {}
        self._pause_flags: Dict[int, threading.Event] = {}
        self._abort_flags: Dict[int, threading.Event] = {}
        self._confirmed_tools: set = set()  # (task_id, tool_name) for L2 per-tool approval
        self._confirmed_steps: set = set()  # step_id for L1 / single-step approval
        self.lock_timeout_seconds = 30.0

    def clear_task_confirmations(self, task_id: int) -> None:
        with self._state_lock:
            self._confirmed_tools = {entry for entry in self._confirmed_tools if entry[0] != task_id}
            task = get_queued_task(task_id)
            if task:
                for s in task.get("steps") or []:
                    self._confirmed_steps.discard(s["id"])

    def get_concurrency_limit(self) -> int:
        try:
            return max(1, min(8, int(get_all_settings().get("maxConcurrentTasks", 3))))
        except Exception:
            return 3

    def _get_resource_lock(self, key: str) -> threading.Lock:
        with self._state_lock:
            if key not in self._resource_locks:
                self._resource_locks[key] = threading.Lock()
            return self._resource_locks[key]

    def acquire_resource(self, key: str, task_id: int, timeout: Optional[float] = None) -> bool:
        lk = self._get_resource_lock(key)
        wait = self.lock_timeout_seconds if timeout is None else float(timeout)
        acquired = lk.acquire(timeout=wait)
        if acquired:
            with self._state_lock:
                self._resource_owners[key] = task_id
        return acquired

    def release_resource(self, key: str) -> None:
        with self._state_lock:
            self._resource_owners.pop(key, None)
            lk = self._resource_locks.get(key)
        if lk and lk.locked():
            try:
                lk.release()
            except RuntimeError:
                pass

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            return {
                "maxConcurrent": self.get_concurrency_limit(),
                "activeCount": len(self._active),
                "activeTasks": list(self._active.values()),
                "locks": dict(self._resource_owners),
            }

    def pause_task(self, task_id: int) -> bool:
        """Idempotent pause signal (applied cleanly between steps)."""
        with self._state_lock:
            ev = self._pause_flags.get(task_id)
            if ev:
                ev.set()
        task = get_queued_task(task_id)
        if task and task["state"] in ("running", "pending"):
            update_queued_task(task_id, state="paused")
            return True
        return bool(task)

    def resume_task(self, task_id: int) -> Optional[Dict[str, Any]]:
        with self._state_lock:
            ev = self._pause_flags.get(task_id)
            if ev:
                ev.clear()
        return update_queued_task(task_id, state="pending", armed=1)

    def abort_task(self, task_id: int) -> bool:
        with self._state_lock:
            ev = self._abort_flags.get(task_id)
            if ev:
                ev.set()
        task = get_queued_task(task_id)
        if task:
            update_queued_task(task_id, state="aborted", finished_at=_now_iso())
            return True
        return False

    def abort_all(self) -> int:
        with self._state_lock:
            count = len(self._abort_flags)
            for ev in self._abort_flags.values():
                ev.set()
        return count

    def confirm_task_step(
        self,
        task_id: int,
        approved: bool,
        step_id: Optional[int] = None,
        note: str = "",
        async_run: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Approve or deny a single step awaiting confirmation (one-time token, never reused)."""
        task = get_queued_task(task_id)
        if not task:
            return None
        if task["state"] not in ("waiting_confirmation", "paused"):
            return {"ok": False, "reason": f"Task is '{task['state']}', not awaiting confirmation.", "task": task}
        steps = task.get("steps") or []
        target = None
        if step_id is not None:
            target = next((s for s in steps if s["id"] == step_id), None)
        else:
            target = next((s for s in steps if s["state"] == "waiting_confirmation"), None) or next(
                (s for s in steps if s["state"] == "pending"), None
            )
        if not target:
            return {"ok": False, "reason": "No pending step found to confirm.", "task": task}

        tool = target["tool"]
        meta = TOOL_REGISTRY.get(tool)
        perm = meta["permission"] if meta else "ADMIN"
        level = int(task.get("autonomy_level") or 1)

        if not approved:
            update_task_step(target["id"], state="skipped", result_json=json.dumps({"reason": "admin_denied", "note": note}), finished_at=_now_iso())
            report = {"status": "failed", "reason": "admin_denied", "note": note, "finishedAt": _now_iso()}
            updated = update_queued_task(task_id, state="failed", report_json=json.dumps(report), finished_at=_now_iso())
            self.clear_task_confirmations(task_id)
            record_audit(tool, perm, target.get("args") or {}, False, "denied_confirmation", {"reason": "admin_denied", "note": note}, task_id=task_id, autonomy_level=level)
            return {"ok": True, "approved": False, "task": updated}

        with self._state_lock:
            if level == 2:
                # L2 remembers approval per tool name for the duration of this task
                self._confirmed_tools.add((task_id, tool))
            else:
                # L1 (and non-L2 allowlist/L4-locked overrides) confirm one step at a time
                self._confirmed_steps.add(target["id"])
        update_task_step(target["id"], state="pending")
        update_queued_task(task_id, state="pending")
        record_audit(tool, perm, target.get("args") or {}, True, "confirmed_step", {"note": note, "stepId": target["id"]}, task_id=task_id, autonomy_level=level)
        dispatch = self.submit_task(task_id, priority="normal", async_run=async_run)
        return {"ok": True, "approved": True, "dispatch": dispatch, "task": get_queued_task(task_id)}

    def _preempt_if_needed(self, incoming_priority: str) -> Optional[int]:
        """Pause a running low-priority task between steps if an urgent task needs a slot."""
        in_rank = PRIORITY_ORDER.get(incoming_priority, 2)
        if in_rank < PRIORITY_ORDER["urgent"]:
            return None
        with self._state_lock:
            if len(self._active) < self.get_concurrency_limit():
                return None
            low_candidates = [
                tid for tid, info in self._active.items()
                if PRIORITY_ORDER.get(info.get("priority", "normal"), 2) == PRIORITY_ORDER["low"]
            ]
            if not low_candidates:
                return None
            victim = low_candidates[0]
            ev = self._pause_flags.get(victim)
            if ev:
                ev.set()
            return victim

    def submit_task(self, task_id: int, priority: str = "normal", async_run: bool = True) -> Dict[str, Any]:
        self._preempt_if_needed(priority)
        with self._state_lock:
            if task_id in self._active:
                return {"accepted": False, "reason": "already_running"}
            if len(self._active) >= self.get_concurrency_limit():
                return {"accepted": False, "reason": "at_capacity"}
            self._pause_flags[task_id] = threading.Event()
            self._abort_flags[task_id] = threading.Event()
            self._active[task_id] = {
                "taskId": task_id,
                "priority": priority,
                "currentStep": 0,
                "totalSteps": 0,
                "lockedResource": None,
                "title": "",
            }

        if async_run:
            th = threading.Thread(target=self._run_task, args=(task_id, priority), name=f"aura-task-{task_id}", daemon=True)
            th.start()
            return {"accepted": True, "taskId": task_id, "priority": priority}
        res = self._run_task(task_id, priority)
        return {"accepted": True, "taskId": task_id, "task": res}

    def _run_task(self, task_id: int, priority: str) -> Optional[Dict[str, Any]]:
        task = get_queued_task(task_id)
        if not task:
            self._cleanup(task_id)
            return None

        settings = get_all_settings()
        level = int(task.get("autonomy_level") or 1)
        budget = task.get("budget") or {}
        max_seconds = float(budget.get("max_seconds") or 600)
        max_admin_calls = int(budget.get("max_admin_calls") or 0)
        admin_calls_used = 0

        steps = task.get("steps") or []
        admin_calls_used = sum(
            1
            for s in steps
            if s.get("state") == "ok" and (TOOL_REGISTRY.get(s.get("tool", "")) or {}).get("permission") == "ADMIN"
        )
        conv = create_conversation(title=f"[Task #{task_id}] {task['title']}", task_id=task_id)
        with self._state_lock:
            self._active.setdefault(task_id, {
                "taskId": task_id,
                "priority": priority,
                "currentStep": 0,
                "totalSteps": len(steps),
                "lockedResource": None,
                "title": task["title"],
            }).update({"title": task["title"], "totalSteps": len(steps)})

        update_queued_task(task_id, state="running", started_at=_now_iso())
        started_mono = time.monotonic()

        pause_ev = self._pause_flags.get(task_id) or threading.Event()
        abort_ev = self._abort_flags.get(task_id) or threading.Event()

        completed = 0
        failed = 0
        skipped = 0
        final_state = "done"
        reason = ""
        budget_kind: Optional[str] = None

        try:
            for idx, step in enumerate(steps):
                if step["state"] == "ok":
                    completed += 1
                    continue

                if abort_ev.is_set() or is_stopped():
                    final_state = "aborted"
                    reason = "Aborted by EMERGENCY_STOP or user."
                    update_task_step(step["id"], state="skipped", finished_at=_now_iso())
                    skipped += 1
                    continue

                if pause_ev.is_set():
                    final_state = "paused"
                    reason = "Paused between steps (preempted or user interrupt)."
                    break

                if (time.monotonic() - started_mono) > max_seconds:
                    final_state = "failed"
                    reason = "budget_exceeded"
                    budget_kind = "seconds"
                    payload = {"reason": "budget_exceeded", "kind": "seconds", "max_seconds": max_seconds}
                    update_task_step(step["id"], state="skipped", result_json=json.dumps(payload), finished_at=_now_iso())
                    skipped += 1
                    step_perm = (TOOL_REGISTRY.get(step["tool"]) or {}).get("permission", "ADMIN")
                    record_audit(step["tool"], step_perm, step.get("args") or {}, False, "budget_exceeded_seconds", payload, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                    break

                tool = step["tool"]
                args = step.get("args") or {}
                meta = TOOL_REGISTRY.get(tool)
                perm = meta["permission"] if meta else "ADMIN"

                # Autonomy policy (L1–L4) preserving security invariants
                with self._state_lock:
                    if level == 2:
                        step_confirmed = (task_id, tool) in self._confirmed_tools
                    else:
                        step_confirmed = step["id"] in self._confirmed_steps
                        if step_confirmed:
                            self._confirmed_steps.discard(step["id"])

                if perm == "ADMIN":
                    if not step_confirmed and level == 1:
                        final_state = "waiting_confirmation"
                        reason = f"L1 awaiting confirmation for ADMIN tool '{tool}'."
                        update_task_step(step["id"], state="waiting_confirmation", result_json=json.dumps({"reason": reason}))
                        record_audit(tool, perm, args, False, "waiting_confirmation_l1_admin", {"reason": reason}, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                        break
                    if not step_confirmed and level == 2:
                        final_state = "waiting_confirmation"
                        reason = f"L2 awaiting confirmation for ADMIN tool '{tool}'."
                        update_task_step(step["id"], state="waiting_confirmation", result_json=json.dumps({"reason": reason}))
                        record_audit(tool, perm, args, False, "waiting_confirmation_l2_admin", {"reason": reason}, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                        break
                    if not step_confirmed and level == 4 and not settings.get("autonomyL4Unlocked", False):
                        final_state = "waiting_confirmation"
                        reason = "L4 requires explicit Settings unlock or per-step confirmation for ADMIN execution."
                        update_task_step(step["id"], state="waiting_confirmation", result_json=json.dumps({"reason": reason}))
                        record_audit(tool, perm, args, False, "waiting_confirmation_l4_locked", {"reason": reason}, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                        break
                    if not step_confirmed and tool == "run_command" and not is_autonomous_command_allowed(str(args.get("command", ""))):
                        final_state = "waiting_confirmation"
                        reason = "Command outside AUTONOMOUS_COMMAND_ALLOWLIST."
                        update_task_step(step["id"], state="waiting_confirmation", result_json=json.dumps({"reason": reason}))
                        record_audit(tool, perm, args, False, "waiting_confirmation_allowlist", {"reason": reason}, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                        break
                    if max_admin_calls > 0 and admin_calls_used >= max_admin_calls:
                        final_state = "failed"
                        reason = "budget_exceeded"
                        budget_kind = "admin_calls"
                        payload = {"reason": "budget_exceeded", "kind": "admin_calls", "max_admin_calls": max_admin_calls}
                        update_task_step(step["id"], state="skipped", result_json=json.dumps(payload), finished_at=_now_iso())
                        skipped += 1
                        record_audit(tool, perm, args, False, "budget_exceeded_admin_calls", payload, task_id=task_id, autonomy_level=level, duration_ms=0.0)
                        break
                    admin_calls_used += 1

                # Resource locking (screen, clipboard, audio, window:{hwnd})
                res_key = resolve_resource_key(tool, args)
                if res_key:
                    if not self.acquire_resource(res_key, task_id, timeout=self.lock_timeout_seconds):
                        final_state = "failed"
                        reason = f"Resource lock timeout on '{res_key}'."
                        update_task_step(step["id"], state="error", result_json=json.dumps({"error": reason}), finished_at=_now_iso())
                        failed += 1
                        break
                    with self._state_lock:
                        self._active[task_id]["lockedResource"] = res_key

                with self._state_lock:
                    self._active[task_id]["currentStep"] = idx + 1

                update_task_step(step["id"], state="running", started_at=_now_iso())
                plan_list = task.get("plan") or []
                plan_meta = plan_list[idx] if idx < len(plan_list) and isinstance(plan_list[idx], dict) else {}
                verify_spec = plan_meta.get("verify")
                on_fail = str(plan_meta.get("on_fail") or "abort").lower()
                max_attempts = 2 if on_fail == "retry_once" else 1
                step_t0 = time.monotonic()
                try:
                    result = None
                    ok = False
                    v_err = ""
                    for attempt in range(max_attempts):
                        if abort_ev.is_set() or is_stopped():
                            final_state = "aborted"
                            reason = "Aborted by EMERGENCY_STOP or user."
                            break
                        result = self._executor(tool, args)
                        ok = str((result or {}).get("status", "")).upper() not in ("FAILED", "INVALID", "NOT_FOUND", "BLOCKED", "UNKNOWN_TOOL", "UNSUPPORTED", "UIPI_BLOCKED", "RATE_LIMITED", "AMBIGUOUS_MATCH", "OUT_OF_BOUNDS")
                        if ok and verify_spec:
                            v_ok, v_err = verify_step_outcome(verify_spec, result or {})
                            if not v_ok:
                                ok = False
                                result = {**(result or {}), "verifyError": v_err}
                        if ok:
                            break
                    dur_ms = round((time.monotonic() - step_t0) * 1000, 2)
                    if final_state == "aborted":
                        update_task_step(step["id"], state="skipped", finished_at=_now_iso())
                        skipped += 1
                        continue
                    update_task_step(
                        step["id"],
                        state="ok" if ok else ("skipped" if on_fail == "continue_with_note" else "error"),
                        result_json=json.dumps(result, default=str)[:4000],
                        finished_at=_now_iso(),
                    )
                    record_audit(tool, perm, args, True if (step_confirmed or perm != "ADMIN" or level >= 3) else False, "completed" if ok else ("verify_failed" if v_err else "failed"), result, task_id=task_id, autonomy_level=level, duration_ms=dur_ms)
                    if ok:
                        completed += 1
                    elif on_fail == "continue_with_note":
                        skipped += 1
                    else:
                        failed += 1
                        final_state = "failed"
                        reason = v_err or str((result or {}).get("error") or f"Tool '{tool}' failed.")
                        break
                except Exception as exc:
                    dur_ms = round((time.monotonic() - step_t0) * 1000, 2)
                    update_task_step(step["id"], state="error", result_json=json.dumps({"error": str(exc)}), finished_at=_now_iso())
                    record_audit(tool, perm, args, True, "error", {"error": str(exc)}, task_id=task_id, autonomy_level=level, duration_ms=dur_ms)
                    failed += 1
                    final_state = "failed"
                    reason = str(exc)
                    break
                finally:
                    if res_key:
                        self.release_resource(res_key)
                        with self._state_lock:
                            if task_id in self._active:
                                self._active[task_id]["lockedResource"] = None

            report = {
                "status": final_state,
                "reason": reason,
                "completedSteps": completed,
                "failedSteps": failed,
                "skippedSteps": skipped,
                "conversationId": conv["id"],
                "elapsedSeconds": round(time.monotonic() - started_mono, 2),
                "finishedAt": _now_iso(),
            }
            if budget_kind:
                report["kind"] = budget_kind
            update_queued_task(
                task_id,
                state=final_state,
                report_json=json.dumps(report),
                finished_at=_now_iso() if final_state in ("done", "failed", "aborted") else None,
            )
            if final_state in ("done", "failed", "aborted"):
                self.clear_task_confirmations(task_id)
            if final_state == "done":
                emotion.update_from_task_outcome(True)
            elif final_state == "failed":
                emotion.update_from_task_outcome(False)
            return get_queued_task(task_id)
        finally:
            self._cleanup(task_id)

    def _cleanup(self, task_id: int) -> None:
        with self._state_lock:
            self._active.pop(task_id, None)
            self._pause_flags.pop(task_id, None)
            self._abort_flags.pop(task_id, None)
