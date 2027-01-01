"""Module B2: Background executor polling armed due tasks every 5s and dispatching via TaskOrchestrator."""

import asyncio
import datetime
from typing import Any, Dict, Optional

from db import list_queued_tasks, recover_interrupted_tasks, update_queued_task, update_task_step
from orchestrator import TaskOrchestrator
from self_healing import log_event
from task_scheduler import _match_cron_field, _wifi_connected, cron_dom_dow_matches, cron_matches


def compute_next_fire_at(schedule: Optional[str], after: Optional[datetime.datetime] = None) -> Optional[str]:
    """Compute the next ISO timestamp for a 5-field cron expression (pure stdlib)."""
    parts = (schedule or "").strip().split()
    if len(parts) != 5:
        return None
    base = (after or datetime.datetime.now()).replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)
    limit = base + datetime.timedelta(days=366)
    cur = base
    while cur < limit:
        if not _match_cron_field(parts[3], cur.month, 1, 12):
            year = cur.year + (1 if cur.month == 12 else 0)
            month = 1 if cur.month == 12 else cur.month + 1
            cur = cur.replace(year=year, month=month, day=1, hour=0, minute=0)
            continue
        cron_dow = (cur.weekday() + 1) % 7
        if not cron_dom_dow_matches(parts[2], parts[4], cur.day, cron_dow):
            cur = (cur + datetime.timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if not _match_cron_field(parts[1], cur.hour, 0, 23):
            cur = (cur + datetime.timedelta(hours=1)).replace(minute=0)
            continue
        if _match_cron_field(parts[0], cur.minute, 0, 59):
            return cur.isoformat(timespec="seconds")
        cur += datetime.timedelta(minutes=1)
    return None


class BackgroundTaskExecutor:
    def __init__(self, orchestrator: TaskOrchestrator, poll_seconds: float = 5.0) -> None:
        self._orch = orchestrator
        self._poll_seconds = poll_seconds
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._last_cron_minute: Dict[int, str] = {}
        self._last_wifi_up = _wifi_connected()

    async def start(self) -> None:
        recover_interrupted_tasks()
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log_event("INFO", "BackgroundTaskExecutor started (poll=5s).", "task_executor")

    async def stop(self) -> None:
        self._running = False
        self._orch.abort_all()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                self._tick()
            except Exception as exc:
                log_event("ERROR", f"BackgroundTaskExecutor tick failed: {exc}", "task_executor")
            await asyncio.sleep(self._poll_seconds)

    def _tick(self) -> None:
        now = datetime.datetime.now()
        minute_key = now.strftime("%Y-%m-%d %H:%M")
        wifi_up = _wifi_connected()
        wifi_edge = wifi_up and not self._last_wifi_up
        self._last_wifi_up = wifi_up

        for t in list_queued_tasks(limit=100):
            if not t.get("armed"):
                continue
            sched = (t.get("schedule") or "").strip()
            if t["state"] == "pending" and not sched:
                self._orch.submit_task(t["id"], priority="normal", async_run=True)
            elif sched and t["state"] in ("done", "pending"):
                due = (sched.lower() == "on_wifi_connect" and wifi_edge) or (
                    sched.lower() != "on_wifi_connect"
                    and cron_matches(sched, now)
                    and self._last_cron_minute.get(t["id"]) != minute_key
                )
                if due:
                    self._last_cron_minute[t["id"]] = minute_key
                    next_fire = None if sched.lower() == "on_wifi_connect" else compute_next_fire_at(sched, now)
                    for s in t.get("steps", []):
                        update_task_step(s["id"], state="pending", result_json=None, started_at=None, finished_at=None)
                    update_queued_task(
                        t["id"],
                        state="pending",
                        started_at=None,
                        finished_at=None,
                        report_json=None,
                        next_fire_at=next_fire,
                    )
                    self._orch.submit_task(t["id"], priority="normal", async_run=True)
