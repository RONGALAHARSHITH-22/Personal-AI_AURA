import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import AsyncMock, patch

# Isolate test database, artifacts & logs from user data
_TMP_DIR = tempfile.mkdtemp(prefix="aura_test_")
os.environ["AURA_DATA_DIR"] = _TMP_DIR
os.environ["AURA_DB_PATH"] = os.path.join(_TMP_DIR, "test_aura.db")
os.environ["AURA_ARTIFACTS_DIR"] = os.path.join(_TMP_DIR, "artifacts")
os.environ["AURA_DISABLE_QUEUE_WORKER"] = "1"

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from fastapi.testclient import TestClient
import ai_brain
import device_control
import main as aura_main
from multilingual import split_clauses
import onedrive_sync
from permissions import build_uac_launcher_script, encode_powershell_command, permission_manager

client = TestClient(aura_main.app)


def test_all():
    # 1. Health & Full Health
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["version"] == "3.6.1"
    print("[PASS] /api/health (v3.6.1)")

    r = client.get("/api/health/full")
    assert r.status_code == 200
    assert r.json()["components"]["database"]["status"] == "ok"
    print("[PASS] /api/health/full")

    # 2. Telemetry & Processes
    r = client.get("/api/system/info")
    assert r.status_code == 200 and "cpuPercent" in r.json() and "battery" in r.json()
    r = client.get("/api/system/processes?limit=5")
    assert r.status_code == 200 and "processes" in r.json()
    print("[PASS] /api/system/info & /api/system/processes")

    # 3. Settings (must never leak apiKey)
    r = client.put("/api/settings", json={"theme": "light", "apiKey": "SECRET_SHOULD_NOT_SAVE"})
    assert r.status_code == 200
    assert r.json()["settings"]["theme"] == "light"
    assert "apiKey" not in r.json()["settings"]
    print("[PASS] /api/settings (secret redaction verified)")

    # 4. Tool Registry Permissions (READ / CONTROL / ADMIN)
    r = client.get("/api/agent/tools")
    assert r.status_code == 200
    tools = r.json()["tools"]
    assert tools["get_battery"]["permission"] == "READ"
    assert tools["open_application"]["permission"] == "CONTROL"
    assert tools["run_command"]["permission"] == "ADMIN"
    assert tools["organize_desktop"]["permission"] == "ADMIN"
    print(f"[PASS] /api/agent/tools ({len(tools)} tools verified)")

    # 5. Voice-first natural chat + command routing + memory hint
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Hey Aura, how are you?"}]})
    assert r.status_code == 200 and r.json()["mode"] == "chat"
    conv_id = r.json()["conversationId"]

    r = client.post("/api/chat", json={"conversationId": conv_id, "messages": [{"role": "user", "content": "Aura, open Chrome"}]})
    assert r.status_code == 200 and r.json()["mode"] == "tool" and r.json()["steps"][0]["tool"] == "open_application"

    r = client.post("/api/chat", json={"conversationId": conv_id, "messages": [{"role": "user", "content": "Remember my favorite editor is Antigravity"}]})
    assert r.status_code == 200 and r.json()["mode"] == "memory" and r.json()["memorySaved"] is not None
    print("[PASS] /api/chat (greeting, command routing, memory extraction)")

    # 6. Conversations CRUD
    r = client.get("/api/conversations")
    assert r.status_code == 200 and len(r.json()["conversations"]) >= 1
    r = client.get(f"/api/conversations/{conv_id}")
    assert r.status_code == 200 and len(r.json()["messages"]) >= 6
    print("[PASS] /api/conversations persistence")

    # 7. Memories CRUD + OneDrive upsert/delete queueing
    r = client.post("/api/memories", json={"key": "OS", "value": "Windows", "category": "general"})
    assert r.status_code == 200
    mem_id = r.json()["memory"]["id"]
    r = client.put(f"/api/memories/{mem_id}", json={"value": "Windows 11"})
    assert r.status_code == 200 and r.json()["memory"]["value"] == "Windows 11"
    q_after_update = onedrive_sync.onedrive_service.get_queue()
    assert any(q["filename"] == f"{mem_id}.json" and q["op"] == "upsert" for q in q_after_update)

    r = client.delete(f"/api/memories/{mem_id}")
    assert r.status_code == 200 and r.json()["deleted"] is True
    q_after_delete = onedrive_sync.onedrive_service.get_queue()
    assert any(q["filename"] == f"{mem_id}.json" and q["op"] == "delete" for q in q_after_delete)
    print("[PASS] /api/memories CRUD + OneDrive upsert/delete sync queue")

    # 8. Multi-step Task Planning & READ execution
    r = client.post("/api/agent/plan", json={"task": "Prepare my development environment"})
    assert r.status_code == 200 and len(r.json()["steps"]) >= 2
    r = client.post("/api/agent/execute-step", json={
        "step": {"id": "s1", "tool": "get_battery", "description": "Check battery", "permission": "READ"},
        "confirmed": False,
    })
    assert r.status_code == 200 and r.json()["status"] == "completed"
    print("[PASS] /api/agent/plan & READ execute-step")

    # 9. ADMIN guardrail (HTTP 403 server-side)
    for danger_tool in ("run_command", "organize_desktop", "lock_screen"):
        r = client.post("/api/agent/execute-step", json={
            "step": {"id": f"d_{danger_tool}", "tool": danger_tool, "description": f"Attempt {danger_tool}", "permission": "READ", "requiresConfirmation": False},
            "confirmed": False,
        })
        assert r.status_code == 403
    print("[PASS] ADMIN permission guardrail (HTTP 403 enforced server-side)")

    # 10. Emergency STOP & reset
    r = client.post("/api/control/stop")
    assert r.status_code == 200 and r.json()["stopped"] is True
    r = client.post("/api/agent/execute-step", json={"step": {"id": "s_stop", "tool": "list_windows", "description": "Should stop"}, "confirmed": True})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    r = client.post("/api/control/reset-stop")
    assert r.status_code == 200 and r.json()["stopped"] is False
    print("[PASS] Emergency STOP & reset")

    # 11. Self-healing recovery, analyzer, audit logs
    r = client.post("/api/incidents/recover", json={"component": "database"})
    assert r.status_code == 200 and r.json()["status"] == "recovered"
    r = client.get("/api/incidents")
    assert r.status_code == 200 and len(r.json()["incidents"]) >= 1
    r = client.get("/api/incidents/analyze")
    assert r.status_code == 200 and "suggestions" in r.json()
    r = client.get("/api/agent/audit")
    assert r.status_code == 200 and len(r.json()["logs"]) >= 1
    print("[PASS] Self-healing recovery, analyzer, and audit logs")

    # ------------------------------------------------------------------
    # REGRESSION TESTS FOR AURA 3.6.1 AUDIT FINDINGS (#1–#14)
    # ------------------------------------------------------------------

    # R1 (#1): Docker startup command supports bare imports
    dockerfile_text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "--app-dir backend" in dockerfile_text and "main:app" in dockerfile_text
    assert "backend.main:app" not in dockerfile_text
    print("[PASS] Regression #1: Dockerfile CMD uses --app-dir backend main:app")

    # R2 (#2): CORS explicit origins & auth enforced on every sensitive endpoint
    bad_cors = client.options("/api/settings", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert bad_cors.headers.get("access-control-allow-origin") != "*"
    assert bad_cors.headers.get("access-control-allow-origin") != "https://evil.example"

    good_cors = client.options("/api/settings", headers={"Origin": "http://127.0.0.1:8000", "Access-Control-Request-Method": "GET"})
    assert good_cors.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000"

    old_tok = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "test-secret-token"
        assert client.get("/api/health").status_code == 200
        for method, url, kw in [
            ("get", "/api/settings", {}),
            ("put", "/api/settings", {"json": {"theme": "dark"}}),
            ("get", "/api/conversations", {}),
            ("delete", "/api/conversations", {}),
            ("get", "/api/memories", {}),
            ("post", "/api/chat", {"json": {"messages": [{"role": "user", "content": "hi"}]}}),
            ("get", "/api/agent/audit", {}),
            ("get", "/api/logs", {}),
            ("get", "/api/incidents", {}),
            ("post", "/api/permissions/revoke-all", {}),
            ("get", "/api/onedrive/status", {}),
        ]:
            resp = getattr(client, method)(url, **kw)
            assert resp.status_code == 401, f"Expected 401 on {method.upper()} {url}, got {resp.status_code}"
        authed = client.get("/api/settings", headers={"X-AURA-Token": "test-secret-token"})
        assert authed.status_code == 200
    finally:
        aura_main.SESSION_TOKEN = old_tok
    print("[PASS] Regression #2: CORS restrictions & auth enforced on sensitive endpoints")

    # R3 (#3): PowerShell UAC uses Base64 -EncodedCommand & keyboard uses stdin
    enc = encode_powershell_command("Write-Output 'hello world'; $x = \"test\"")
    script = build_uac_launcher_script(enc)
    assert "-EncodedCommand" in script and "hello world" not in script
    try:
        build_uac_launcher_script("bad'; rm -rf /")
        raise AssertionError("Should reject non-Base64 payload")
    except ValueError:
        pass
    import inspect
    kb_src = inspect.getsource(device_control.send_keyboard_keys)
    assert "[Console]::In.ReadToEnd()" in kb_src and "input=keys" in kb_src
    print("[PASS] Regression #3: Safe PowerShell -EncodedCommand & stdin handling")

    # R4 (#4): Multilingual splitting preserves URLs & filenames
    assert split_clauses("open https://example.com") == ["open https://example.com"]
    assert split_clauses("find report.pdf in Downloads") == ["find report.pdf in Downloads"]
    assert len(split_clauses("open Chrome. Tarvatha naa project open cheyyi.")) == 2
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Aura, open Chrome. Tarvatha naa project open cheyyi."}]})
    assert r.status_code == 200 and r.json()["mode"] == "task" and len(r.json()["steps"]) == 2
    print("[PASS] Regression #4: URL/filename preservation & mixed Telugu/English splitting")

    # R5 (#5): Safe AST calculator limits
    assert aura_main.safe_eval_math("(2 + 3) * 4") == 20
    for bad_expr in ("9**9999999", "2**1001", "__import__('os')", "(" * 20 + "1" + ")" * 20, "10**16", "10000000000000"):
        try:
            aura_main.safe_eval_math(bad_expr)
            raise AssertionError(f"Expected ValueError for {bad_expr}")
        except ValueError:
            pass
    print("[PASS] Regression #5: Safe AST calculator restricts operators, depth, and magnitudes")

    # R6 (#6): Scoped permission grant checked against exact resource
    permission_manager.revoke_all()
    g = client.post("/api/permissions/grant", json={
        "tool": "create_file",
        "level": 2,
        "durationSeconds": 60,
        "scope": "temporary",
        "resource": "allowed.txt",
    })
    assert g.status_code == 200
    # Different resource must be denied (403)
    denied = client.post("/api/agent/execute-step", json={
        "step": {"id": "p_deny", "tool": "create_file", "description": "Write other file", "params": {"filename": "other.txt", "content": "no"}},
        "confirmed": False,
    })
    assert denied.status_code == 403
    # Matching resource must succeed via grant
    allowed = client.post("/api/agent/execute-step", json={
        "step": {"id": "p_ok", "tool": "create_file", "description": "Write allowed file", "params": {"filename": "allowed.txt", "content": "ok"}},
        "confirmed": False,
    })
    assert allowed.status_code == 200 and allowed.json()["status"] == "completed"
    # Level 3 cannot be pre-granted
    assert client.post("/api/permissions/grant", json={"tool": "run_command", "level": 3}).status_code == 400
    permission_manager.revoke_all()
    print("[PASS] Regression #6: Resource-scoped permission grant & denial")

    # R7 (#7): AI fallback provider does not reuse primary cloud API key
    called_keys = []

    async def fake_call(provider, model, api_key, ollama_url, messages, sys_prompt):
        called_keys.append((provider, api_key))
        if provider == "gemini":
            raise RuntimeError("primary down")
        return f"reply from {provider}"

    with patch.object(ai_brain, "_call_single_provider", side_effect=fake_call):
        # Without fallback_api_key, OpenAI must be skipped (never given Gemini's key!)
        res = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "tell me a fact"}],
            memories=[],
            provider="gemini",
            api_key="GEMINI_KEY",
            fallback_provider="openai",
            fallback_api_key=None,
        ))
        assert res["provider"] == "builtin" and res["fallbackUsed"] is True
        assert all(p != "openai" for p, _ in called_keys)

        # With dedicated fallback_api_key, OpenAI gets ONLY its own key
        called_keys.clear()
        res2 = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "tell me a fact"}],
            memories=[],
            provider="gemini",
            api_key="GEMINI_KEY",
            fallback_provider="openai",
            fallback_api_key="OPENAI_KEY",
        ))
        assert res2["provider"] == "openai" and ("openai", "OPENAI_KEY") in called_keys
    print("[PASS] Regression #7: AI fallback provider isolates credentials")

    # R8 (#8): OneDrive root folder creation & bounded retries -> dead-letter
    svc = onedrive_sync.OneDriveSyncService()
    svc.save_config("test-client-id", "common", "Aura", True)
    svc._save_tokens({"access_token": "tok", "expires_in": 3600})

    class FakeResp:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self._payload = payload or {}

        def json(self):
            return self._payload

    posted_urls = []

    class FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return FakeResp(404)

        async def post(self, url, headers=None, json=None):
            posted_urls.append((url, (json or {}).get("name")))
            return FakeResp(201, json)

        async def put(self, url, headers=None, content=None):
            return FakeResp(500)

        async def delete(self, url, headers=None):
            return FakeResp(500)

    with patch.object(onedrive_sync.httpx, "AsyncClient", FakeAsyncClient):
        folder_res = asyncio.run(svc.ensure_folder_structure())
        assert "Aura" in folder_res["created"]
        assert posted_urls[0][0].endswith("/me/drive/root/children")

        # Test bounded retries move item to dead-letter after MAX_SYNC_RETRIES
        onedrive_sync.QUEUE_FILE.write_text("[]", encoding="utf-8")
        onedrive_sync.DEAD_LETTER_FILE.write_text("[]", encoding="utf-8")
        svc.enqueue_change("Memory", "poison.json", {"x": 1})
        for _ in range(onedrive_sync.MAX_SYNC_RETRIES):
            flush_res = asyncio.run(svc.flush_queue())
        assert len(svc.get_queue()) == 0
        assert len(svc.get_dead_letter()) == 1
        assert svc.get_dead_letter()[0]["filename"] == "poison.json"
    print("[PASS] Regression #8: OneDrive root folder creation & bounded dead-letter retries")

    # R9 (#9): SettingsPage hydrates OneDrive config & subscribes to async voiceschanged
    sp_src = (REPO_ROOT / "src" / "pages" / "SettingsPage.jsx").read_text(encoding="utf-8")
    ss_src = (REPO_ROOT / "src" / "services" / "SpeechService.js").read_text(encoding="utf-8")
    assert "setOdClientId(od.clientId)" in sp_src and "onVoicesChanged" in sp_src
    assert "voiceschanged" in ss_src and "addEventListener('voiceschanged'" in ss_src
    print("[PASS] Regression #9: Settings hydration & async voiceschanged wiring")

    # R10 (#10): Artifact path consistency regardless of cwd
    prev_cwd = os.getcwd()
    try:
        os.chdir(str(REPO_ROOT / "backend"))
        r1 = client.post("/api/agent/execute-step", json={
            "step": {"id": "art1", "tool": "create_file", "description": "Create test file", "params": {"filename": "cwd_check.txt", "content": "abc"}},
            "confirmed": True,
        })
        assert r1.status_code == 200
        created_path = Path(r1.json()["result"]["fileCreated"]).resolve()
        assert created_path.parent == device_control.ARTIFACTS_DIR
    finally:
        os.chdir(prev_cwd)
    print("[PASS] Regression #10: Artifact path consistent independent of cwd")

    # R11 (#11): Watchdog hung-backend recovery + restart loop guard
    elec_src = (REPO_ROOT / "electron" / "main.cjs").read_text(encoding="utf-8")
    assert "MAX_CONSECUTIVE_FAILURES" in elec_src and "MAX_RESTARTS_PER_WINDOW" in elec_src
    assert "backendProc.kill()" in elec_src or "killProcessTree(backendProc)" in elec_src
    print("[PASS] Regression #11: Electron watchdog hung-process recovery & loop guard")

    # R12 (#12/#14): Legacy 3D files removed & tray fallback icon present
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    for removed in ("three", "@react-three/fiber", "@react-three/drei", "canvas-confetti", "framer-motion"):
        assert removed not in pkg.get("dependencies", {})
    assert not (REPO_ROOT / "src" / "components" / "AuraFullBodyAvatar.jsx").exists()
    assert not (REPO_ROOT / "src" / "services" / "MusicService.js").exists()
    assert "FALLBACK_TRAY_PNG_BASE64" in elec_src and "loadTrayIcon" in elec_src
    print("[PASS] Regression #12/#14: Legacy 3D removed & tray icon fallback verified")

    # ------------------------------------------------------------------
    # LOCAL-FIRST OLLAMA RUNTIME & STREAMING SSE TESTS
    # ------------------------------------------------------------------
    import ollama_runtime
    import self_healing

    # O1: Ollama status & models endpoints (mocked)
    async def fake_status(url=None):
        return {"connected": True, "url": "http://127.0.0.1:11434", "version": "0.5.7", "modelCount": 1, "models": ["qwen2.5:7b"]}

    async def fake_models(url=None):
        return {"connected": True, "url": "http://127.0.0.1:11434", "models": [{"name": "qwen2.5:7b", "size": 4680000000}]}

    with patch.object(aura_main, "get_ollama_status", side_effect=fake_status), \
         patch.object(aura_main, "list_ollama_models", side_effect=fake_models):
        st = client.get("/api/runtime/ollama/status")
        assert st.status_code == 200 and st.json()["connected"] is True
        ml = client.get("/api/runtime/ollama/models")
        assert ml.status_code == 200 and ml.json()["models"][0]["name"] == "qwen2.5:7b"
    print("[PASS] Ollama runtime /status & /models endpoints")

    # O2: Ollama pull streaming SSE endpoint (mocked)
    async def fake_pull(model, url=None):
        yield {"type": "progress", "model": model, "status": "pulling manifest", "percent": 50.0}
        yield {"type": "done", "model": model, "status": "success"}

    with patch.object(aura_main, "stream_pull_model", side_effect=fake_pull):
        pr = client.post("/api/runtime/ollama/pull", json={"model": "qwen2.5:7b"})
        assert pr.status_code == 200 and "text/event-stream" in pr.headers.get("content-type", "")
        assert '"percent": 50.0' in pr.text and '"type": "done"' in pr.text
    print("[PASS] Ollama /pull SSE streaming endpoint")

    # O3: /api/chat/stream SSE endpoint with mocked Ollama tokens
    async def fake_stream_tokens(messages, model, sys_prompt, base_url=None):
        for tok in ("Hello ", "from ", "Ollama!"):
            yield tok

    with patch.object(ai_brain, "stream_ollama_chat", side_effect=fake_stream_tokens):
        sr = client.post("/api/chat/stream", json={
            "provider": "ollama",
            "model": "qwen2.5:7b",
            "messages": [{"role": "user", "content": "say hi"}],
        })
        assert sr.status_code == 200 and "text/event-stream" in sr.headers.get("content-type", "")
        events = [json.loads(line[6:]) for line in sr.text.splitlines() if line.startswith("data: ")]
        tokens = "".join(e["text"] for e in events if e.get("type") == "token")
        assert tokens == "Hello from Ollama!"
        assert any(e.get("type") == "done" and e.get("provider") == "ollama" for e in events)
    print("[PASS] /api/chat/stream SSE token streaming (mocked Ollama)")

    # O4: /api/chat/stream graceful fallback when Ollama is unreachable
    async def fake_stream_fail(*a, **kw):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover

    with patch.object(ai_brain, "stream_ollama_chat", side_effect=fake_stream_fail):
        fr = client.post("/api/chat/stream", json={
            "provider": "ollama",
            "model": "qwen2.5:7b",
            "messages": [{"role": "user", "content": "how are you"}],
        })
        assert fr.status_code == 200
        events = [json.loads(line[6:]) for line in fr.text.splitlines() if line.startswith("data: ")]
        assert any(e.get("type") == "done" and e.get("fallbackUsed") is True for e in events)
    print("[PASS] /api/chat/stream graceful fallback on Ollama failure")

    # O5: Offline Ollama compound planning + cloud fallback isolation
    async def fake_plan_call(provider, model, api_key, ollama_url, messages, sys_prompt):
        if provider == "ollama":
            return '[{"tool":"system_diagnostics","description":"Check local health","params":{}}]'
        raise RuntimeError("should not reach cloud when ollama succeeds")

    with patch.object(ai_brain, "_call_single_provider", side_effect=fake_plan_call):
        pl = asyncio.run(ai_brain.synthesize_llm_plan(
            task="inspect my machine readiness carefully",
            provider="ollama",
            model="qwen2.5:7b",
            fallback_provider="openai",
            fallback_api_key="FB_KEY",
        ))
        assert pl["planner"] == "ollama" and pl["steps"][0]["tool"] == "system_diagnostics"
    print("[PASS] Offline Ollama task planning")

    # O6: self_healing marks ai_provider degraded when provider=ollama and server is down
    with patch.object(self_healing, "check_ollama_sync", return_value={"connected": False, "url": "http://127.0.0.1:11434"}):
        health = self_healing.collect_full_health({"cpuPercent": 10, "memory": {"percentUsed": 20}, "os": "Windows"}, "ollama", "http://127.0.0.1:11434")
        assert health["status"] == "degraded"
        assert health["components"]["ai_provider"]["status"] == "degraded"
    print("[PASS] Self-healing detects unreachable Ollama runtime")

    # ------------------------------------------------------------------
    # v3.8 PERSISTENT TASK ASSIGNMENT QUEUE & SCHEDULER TESTS
    # ------------------------------------------------------------------
    import datetime
    import time as _time
    import db as aura_db
    import task_scheduler

    # Q1: Cron matcher (exact, step, range, wildcard)
    dt = datetime.datetime(2026, 12, 30, 9, 15)  # Wednesday (dow=3)
    assert task_scheduler.cron_matches("15 9 * * 3", dt) is True
    assert task_scheduler.cron_matches("*/5 9 * * *", dt) is True
    assert task_scheduler.cron_matches("0 10 * * *", dt) is False
    assert task_scheduler.is_valid_schedule("on_wifi_connect") is True
    assert task_scheduler.is_valid_schedule("bad cron") is False
    print("[PASS] v3.8 Cron matcher & schedule validation")

    # Q2: /api/queue create, get, arm, run, pause, abort, delete + task_steps cascade
    qr = client.post("/api/queue", json={
        "title": "Check battery",
        "instruction": "Check battery percentage",
        "schedule": "0 9 * * *",
        "autonomy_level": 1,
        "budget": {"max_seconds": 30, "max_admin_calls": 0},
        "armed": False,
        "plan": [{"tool": "get_battery", "params": {}}],
    })
    assert qr.status_code == 200
    qid = qr.json()["task"]["id"]
    assert len(qr.json()["task"]["steps"]) == 1

    # Invalid schedule rejected
    assert client.post("/api/queue", json={"title": "Bad", "instruction": "x", "schedule": "nope"}).status_code == 400

    # Invalid autonomy_level rejected by Pydantic (must be 1..4)
    assert client.post("/api/queue", json={"title": "BadL", "instruction": "x", "autonomy_level": 9}).status_code == 422

    # Arm toggle persists
    ar = client.post(f"/api/queue/{qid}/arm", json={"armed": True})
    assert ar.status_code == 200 and ar.json()["task"]["armed"] is True

    # Synchronous execution completes READ step and writes report
    done = aura_main.task_queue_worker.run_task_now(qid)
    assert done["state"] == "done" and done["report"]["completedSteps"] == 1
    assert done["steps"][0]["state"] == "ok"
    print("[PASS] v3.8 /api/queue CRUD, arm toggle & READ execution")

    # Q3: Autonomy level enforcement (L1 pauses on CONTROL; L4 still pauses on ADMIN)
    c_task = aura_db.create_queued_task(
        title="Control test",
        instruction="Open notepad",
        autonomy_level=1,
        plan=[{"tool": "open_application", "params": {"app": "notepad"}}],
    )
    paused_c = aura_main.task_queue_worker.run_task_now(c_task["id"])
    assert paused_c["state"] == "paused"

    a_task = aura_db.create_queued_task(
        title="Admin test",
        instruction="Run shell",
        autonomy_level=4,
        plan=[{"tool": "run_command", "params": {"command": "echo nope"}}],
    )
    paused_a = aura_main.task_queue_worker.run_task_now(a_task["id"])
    assert paused_a["state"] == "paused"
    print("[PASS] v3.8 Autonomy enforcement (L1 pauses CONTROL, L4 pauses ADMIN)")

    # Q4: Restart recovery pauses interrupted 'running' tasks
    aura_db.update_queued_task(qid, state="running")
    recovered = aura_db.recover_interrupted_tasks()
    assert recovered >= 1
    assert aura_db.get_queued_task(qid)["state"] == "paused"
    print("[PASS] v3.8 Restart recovery pauses interrupted tasks")

    # Q5: EMERGENCY_STOP aborts running task in <= 1 second
    slow_calls = []

    def slow_exec(tool, args):
        slow_calls.append(tool)
        _time.sleep(0.15)
        return {"status": "OK"}

    stop_worker = task_scheduler.TaskQueueWorker(slow_exec)
    s_task = aura_db.create_queued_task(
        title="Abort test",
        instruction="Many reads",
        autonomy_level=1,
        plan=[{"tool": "get_battery", "params": {}} for _ in range(10)],
    )
    import threading
    t0 = _time.monotonic()
    th = threading.Thread(target=stop_worker.run_task_now, args=(s_task["id"],))
    th.start()
    _time.sleep(0.05)
    client.post("/api/control/stop")
    stop_worker.abort_active(s_task["id"])
    th.join(timeout=1.0)
    elapsed = _time.monotonic() - t0
    assert not th.is_alive() and elapsed <= 1.0
    assert aura_db.get_queued_task(s_task["id"])["state"] == "aborted"
    client.post("/api/control/reset-stop")
    print(f"[PASS] v3.8 EMERGENCY_STOP aborted running task in {elapsed:.2f}s (<= 1.0s)")

    # Cleanup cascade deletes task_steps
    assert client.delete(f"/api/queue/{qid}").status_code == 200
    assert client.get(f"/api/queue/{qid}").status_code == 404

    # ------------------------------------------------------------------
    # v4.0 JARVIS CORE TESTS (MODULES A, B, C, D)
    # ------------------------------------------------------------------
    import device_extended
    import device_manifest
    import emotion as aura_emotion
    import orchestrator as aura_orch

    # Module A: Capability manifest derived from TOOL_REGISTRY + new tool validation
    caps_r = client.get("/api/device/capabilities")
    assert caps_r.status_code == 200 and caps_r.json()["count"] == len(device_control.TOOL_REGISTRY)
    assert any(c["name"] == "watch_path" and c["level"] == "SYSTEM" for c in caps_r.json()["capabilities"])
    assert any(c["name"] == "delete_to_recycle_bin" and c["level"] == "CONTROL" for c in caps_r.json()["capabilities"])

    # A1 filesystem tools
    tmp_f = Path(_TMP_DIR) / "hello_v4.txt"
    tmp_f.write_text("v4 content", encoding="utf-8")
    fi = device_extended.get_file_info(str(tmp_f))
    assert fi["status"] == "OK" and fi["sha256"] and fi["sizeBytes"] == 10
    sf = device_extended.search_filesystem(_TMP_DIR, "*.txt", max_results=5)
    assert sf["status"] == "OK" and sf["count"] >= 1

    # A3 input bounds validation
    assert device_extended.click_at(-99999, -99999)["status"] == "INVALID"
    assert device_extended.drag_between(0, 0, -99999, 0)["status"] == "INVALID"

    # A4 network input validation & autonomous command allowlist
    assert device_extended.ping_host("bad host; rm -rf /")["status"] == "INVALID"
    assert device_extended.is_autonomous_command_allowed("Get-Process") is True
    assert device_extended.is_autonomous_command_allowed("Get-Process; Remove-Item C:\\") is False
    print("[PASS] Module A: Manifest + filesystem, input bounds, network, allowlist tests")

    # Module B: assign -> armed=0; arm+run -> done; budget exceeded -> failed; L1+ADMIN -> error
    ar = client.post("/api/tasks/assign", json={
        "title": "Unarmed check",
        "instruction": "Check battery",
        "autonomy_level": 1,
        "plan": [{"tool": "get_battery", "params": {}}],
    })
    assert ar.status_code == 200 and ar.json()["task"]["armed"] is False
    tid_b = ar.json()["task"]["id"]
    assert client.post(f"/api/tasks/{tid_b}/arm", json={"armed": True}).json()["task"]["armed"] is True
    ran_b = aura_main.orchestrator.submit_task(tid_b, "normal", async_run=False)["task"]
    assert ran_b["state"] == "done"

    budget_task = aura_db.create_queued_task(
        title="Budget fail",
        instruction="Check",
        autonomy_level=1,
        budget={"max_seconds": -1, "max_admin_calls": 0},
        plan=[{"tool": "get_battery", "params": {}}],
    )
    res_budget = aura_main.orchestrator.submit_task(budget_task["id"], "normal", async_run=False)["task"]
    assert res_budget["state"] == "failed"

    l1_admin = aura_db.create_queued_task(
        title="L1 admin pause",
        instruction="Kill",
        autonomy_level=1,
        plan=[{"tool": "kill_process", "params": {"pid_or_name": "notepad"}}],
    )
    res_l1 = aura_main.orchestrator.submit_task(l1_admin["id"], "normal", async_run=False)["task"]
    assert res_l1["state"] == "waiting_confirmation"
    assert res_l1["steps"][0]["state"] == "waiting_confirmation"
    assert any(a.get("status") == "waiting_confirmation_l1_admin" for a in aura_db.list_audit_logs(20) if a.get("task_id") == str(l1_admin["id"]))
    print("[PASS] Module B: assign/arm/run, budget exceeded, L1+ADMIN pause tests")

    # Module C: Emotion persists & decays; prosody JSON parsed & stripped
    es = client.post("/api/emotion/set", json={"label": "happy"})
    assert es.status_code == 200 and es.json()["emotion"]["label"] == "happy"
    old_v = es.json()["emotion"]["valence"]
    # Simulate 30 minutes elapsed to verify decay
    aura_db.get_conn().execute("UPDATE emotion_state SET updated_at = ? WHERE id = 1", (_time.time() - 1800,))
    aura_db.get_conn().commit()
    decayed = aura_emotion.get_state(apply_decay=True)
    assert decayed["valence"] < old_v

    parsed = ai_brain.parse_and_strip_prosody('All good!\n```json\n{"emotion":"concerned","prosody":{"rate":0.9,"pitch":-0.05,"emphasis":["please"]}}\n```')
    assert parsed["text"] == "All good!"
    assert parsed["prosody"]["rate"] == 0.9
    assert aura_emotion.get_state(apply_decay=False)["label"] == "concerned"

    pr_r = client.post("/api/personality/preset", json={"preset": "jarvis"})
    assert pr_r.status_code == 200 and pr_r.json()["traits"]["formality"] == 0.8
    print("[PASS] Module C: emotion persistence/decay, prosody parsing & presets")

    # Module D: concurrency cap, priority preemption, resource lock, interrupt pause & resume
    barrier = threading.Event()

    def block_exec(tool, args):
        if args.get("block"):
            barrier.wait(timeout=1.5)
        return {"status": "OK"}

    orch_test = aura_orch.TaskOrchestrator(block_exec)
    orch_test.lock_timeout_seconds = 0.25

    t1 = aura_db.create_queued_task(title="Low1", instruction="x", autonomy_level=1, plan=[{"tool": "get_battery", "params": {"block": True}}, {"tool": "get_battery", "params": {}}])
    t2 = aura_db.create_queued_task(title="Norm2", instruction="x", autonomy_level=1, plan=[{"tool": "get_battery", "params": {"block": True}}])
    t3 = aura_db.create_queued_task(title="Norm3", instruction="x", autonomy_level=1, plan=[{"tool": "get_battery", "params": {"block": True}}])
    t4 = aura_db.create_queued_task(title="Urgent4", instruction="x", autonomy_level=1, plan=[{"tool": "get_battery", "params": {}}])

    assert orch_test.submit_task(t1["id"], priority="low")["accepted"] is True
    assert orch_test.submit_task(t2["id"], priority="normal")["accepted"] is True
    assert orch_test.submit_task(t3["id"], priority="normal")["accepted"] is True
    # 4th normal task rejected at cap=3
    assert orch_test.submit_task(t4["id"], priority="normal")["accepted"] is False
    # Urgent task triggers preemption pause flag on low task t1
    preempted = orch_test._preempt_if_needed("urgent")
    assert preempted == t1["id"]
    barrier.set()
    _time.sleep(0.35)
    assert aura_db.get_queued_task(t1["id"])["state"] == "paused"

    # Resource lock blocks concurrent holder on 'screen'
    assert orch_test.acquire_resource("screen", 1, timeout=0.1) is True
    assert orch_test.acquire_resource("screen", 2, timeout=0.1) is False
    orch_test.release_resource("screen")
    assert orch_test.acquire_resource("screen", 2, timeout=0.1) is True
    orch_test.release_resource("screen")

    # Interrupt pause & resume endpoints
    assert client.post(f"/api/tasks/{t1['id']}/pause").status_code == 200
    assert aura_db.get_queued_task(t1["id"])["state"] == "paused"
    assert client.post(f"/api/tasks/{t1['id']}/resume").status_code == 200
    assert aura_db.get_queued_task(t1["id"])["state"] == "pending"
    print("[PASS] Module D: concurrency cap, preemption, resource locks, pause/resume")

    # ------------------------------------------------------------------
    # v4.1 PACKAGING PATHS, CUSTOM PROTOCOL CORS & WEB PREVIEW GUARD
    # ------------------------------------------------------------------
    import importlib
    import self_healing as sh_mod

    # Ensure AURA_DATA_DIR resolves artifacts & logs cleanly under userData layout
    test_udd = Path(_TMP_DIR) / "packaged_userdata"
    with patch.dict(os.environ, {"AURA_DATA_DIR": str(test_udd), "AURA_PACKAGED": "1"}, clear=False):
        os.environ.pop("AURA_ARTIFACTS_DIR", None)
        importlib.reload(device_control)
        importlib.reload(sh_mod)
        assert device_control.ARTIFACTS_DIR == (test_udd / "artifacts").resolve()
        assert sh_mod.LOG_PATH == (test_udd / "logs" / "aura.log")
    # Restore test env
    os.environ["AURA_ARTIFACTS_DIR"] = os.path.join(_TMP_DIR, "artifacts")
    importlib.reload(device_control)
    importlib.reload(sh_mod)

    # Verify packaged app://. origin exists in CORS config logic
    main_src = (REPO_ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert '["app://."]' in main_src and "IS_PACKAGED" in main_src
    eb_src = (REPO_ROOT / "electron-builder.yml").read_text(encoding="utf-8")
    assert "requestedExecutionLevel: asInvoker" in eb_src and "perMachine: false" in eb_src
    dc_page = (REPO_ROOT / "src" / "pages" / "DeviceControlPage.jsx").read_text(encoding="utf-8")
    assert "Desktop build required for device control" in dc_page
    at_panel = (REPO_ROOT / "src" / "components" / "AssignedTasksPanel.jsx").read_text(encoding="utf-8")
    assert "Desktop build required for device control" in at_panel
    print("[PASS] v4.1 Packaged paths, app://. CORS, electron-builder & preview guards")

    # §7.5 Dual Shortcut: audit_logs.elevated column & skipAdminConfirmationsInElevated default False
    assert client.get("/api/settings").json()["settings"]["skipAdminConfirmationsInElevated"] is False
    aud_normal = aura_db.record_audit("list_windows", "READ", {}, True, "completed", {"status": "OK"})
    assert aud_normal["elevated"] == 0
    with patch.dict(os.environ, {"AURA_ELEVATED": "1"}, clear=False):
        aud_elev = aura_db.record_audit("list_windows", "READ", {}, True, "completed", {"status": "OK"})
        assert aud_elev["elevated"] == 1
        # Even elevated, ADMIN still returns 403 while skipAdminConfirmationsInElevated is False
        r_elev_deny = client.post("/api/agent/execute-step", json={
            "step": {"id": "ed1", "tool": "run_command", "description": "x", "params": {"command": "echo hi"}},
            "confirmed": False,
        })
        assert r_elev_deny.status_code == 403

    nsh_src = (REPO_ROOT / "build" / "installer.nsh").read_text(encoding="utf-8")
    assert "AURA (Administrator).lnk" in nsh_src and "0x20" in nsh_src
    app_src = (REPO_ROOT / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "AURA is running as administrator" in app_src and "isElevated" in app_src
    elec_src2 = (REPO_ROOT / "electron" / "main.cjs").read_text(encoding="utf-8")
    assert "WindowsPrincipal" in elec_src2 and "AURA_ELEVATED" in elec_src2
    print("[PASS] §7.5 Dual shortcut NSIS flag, elevation detection, banner & audit_logs.elevated")

    # Bug-fix regressions (#1-#9)
    assert "signExecutable: false" in (REPO_ROOT / "electron-builder.yml").read_text(encoding="utf-8")
    assert "''$SMPROGRAMS" not in (REPO_ROOT / "build" / "installer.nsh").read_text(encoding="utf-8")
    assert "targetPath.startsWith(distDir + path.sep)" in (REPO_ROOT / "electron" / "main.cjs").read_text(encoding="utf-8")

    with patch.object(device_control.subprocess, "run") as mock_run:
        mock_run.return_value = type("R", (), {"returncode": 0, "stdout": "OK", "stderr": ""})()
        r_pid = device_control.terminate_application("1234")
        assert r_pid["pid"] == 1234
        assert mock_run.call_args[0][0] == ["taskkill", "/PID", "1234", "/F"]

    r_bad_svc = aura_main._dispatch_tool("start_service", {"name": "bad; rm -rf"})
    assert r_bad_svc["status"] == "INVALID"

    old_tok2 = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "tok-proactive-check"
        assert client.get("/api/proactive/check").status_code == 401
        assert client.get("/api/proactive/check", headers={"X-AURA-Token": "tok-proactive-check"}).status_code == 200
    finally:
        aura_main.SESSION_TOKEN = old_tok2

    r_chat_em = client.post("/api/chat", json={"messages": [{"role": "user", "content": "how are you"}]})
    assert "prosody" in r_chat_em.json() and "emotion" in r_chat_em.json()
    print("[PASS] Bug-fix regressions (#1-#9) verified")

    # ------------------------------------------------------------------
    # v3.8 TASK ASSIGNMENT MODE DELTA TESTS
    # ------------------------------------------------------------------
    import task_executor as te_mod

    # T1: Schema index idx_task_steps_task & audit_logs.duration_ms + task_queue.next_fire_at
    idx_names = {r["name"] for r in aura_db.get_conn().execute("PRAGMA index_list(task_steps)").fetchall()}
    assert "idx_task_steps_task" in idx_names
    aud_cols = {r["name"] for r in aura_db.get_conn().execute("PRAGMA table_info(audit_logs)").fetchall()}
    assert "duration_ms" in aud_cols
    tq_cols = {r["name"] for r in aura_db.get_conn().execute("PRAGMA table_info(task_queue)").fetchall()}
    assert "next_fire_at" in tq_cols

    # T2: next_fire_at computed for 5-field cron on arm, cleared on disarm
    next_ts = te_mod.compute_next_fire_at("0 9 * * *", datetime.datetime(2026, 12, 30, 8, 30))
    assert next_ts == "2026-12-30T09:00:00"
    assert te_mod.compute_next_fire_at("bad") is None
    cr_sched = client.post("/api/tasks/assign", json={
        "title": "Daily battery",
        "instruction": "Check battery",
        "schedule": "0 9 * * *",
        "autonomy_level": 1,
        "armed": False,
        "plan": [{"tool": "get_battery", "params": {}}],
    })
    assert cr_sched.status_code == 200 and cr_sched.json()["task"]["next_fire_at"] is None
    sid = cr_sched.json()["task"]["id"]
    armed_r = client.post(f"/api/tasks/{sid}/arm", json={"armed": True})
    assert armed_r.status_code == 200 and armed_r.json()["task"]["next_fire_at"] is not None
    disarmed_r = client.post(f"/api/tasks/{sid}/arm", json={"armed": False})
    assert disarmed_r.status_code == 200 and disarmed_r.json()["task"]["next_fire_at"] is None

    # T3: L2 ADMIN pauses in waiting_confirmation, survives restart recovery, confirm auth & deny/approve
    l2_mock_calls = []

    def mock_admin_exec(tool, args):
        l2_mock_calls.append((tool, args))
        return {"status": "OK", "mocked": True}

    orch_conf = aura_orch.TaskOrchestrator(mock_admin_exec)
    l2_task = aura_db.create_queued_task(
        title="L2 confirm deny",
        instruction="Run command",
        autonomy_level=2,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}}],
    )
    res_wait = orch_conf.submit_task(l2_task["id"], "normal", async_run=False)["task"]
    assert res_wait["state"] == "waiting_confirmation"
    assert res_wait["steps"][0]["state"] == "waiting_confirmation"
    # Restart recovery leaves waiting_confirmation intact
    aura_db.recover_interrupted_tasks()
    assert aura_db.get_queued_task(l2_task["id"])["state"] == "waiting_confirmation"

    # Auth enforcement on /api/tasks/{id}/confirm
    old_tok3 = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "tok-confirm-check"
        assert client.post(f"/api/tasks/{l2_task['id']}/confirm", json={"approved": False}).status_code == 401
        denied_r = client.post(
            f"/api/tasks/{l2_task['id']}/confirm",
            json={"approved": False, "note": "skip"},
            headers={"X-AURA-Token": "tok-confirm-check"},
        )
        assert denied_r.status_code == 200 and denied_r.json()["task"]["state"] == "failed"
        assert denied_r.json()["task"]["report"]["reason"] == "admin_denied"
    finally:
        aura_main.SESSION_TOKEN = old_tok3

    # One-time approval runs single step once (mocked) and records duration_ms + task_id + autonomy_level
    l2_ok = aura_db.create_queued_task(
        title="L2 confirm approve",
        instruction="Run command",
        autonomy_level=2,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}}],
    )
    assert orch_conf.submit_task(l2_ok["id"], "normal", async_run=False)["task"]["state"] == "waiting_confirmation"
    conf_ok = orch_conf.confirm_task_step(l2_ok["id"], approved=True, async_run=False)
    assert conf_ok["ok"] is True and conf_ok["task"]["state"] == "done"
    assert len(l2_mock_calls) == 1
    aud_match = [a for a in aura_db.list_audit_logs(50) if a.get("task_id") == str(l2_ok["id"]) and a.get("status") == "completed"]
    assert aud_match and aud_match[0]["autonomy_level"] == 2 and aud_match[0]["duration_ms"] is not None

    # T4: EMERGENCY_STOP aborts running orchestrator task within <= 1.0s
    orch_stop = aura_orch.TaskOrchestrator(lambda tool, args: (_time.sleep(0.15), {"status": "OK"})[1])
    stop_t = aura_db.create_queued_task(
        title="Orch stop test",
        instruction="Many reads",
        autonomy_level=1,
        plan=[{"tool": "get_battery", "params": {}} for _ in range(10)],
    )
    t_start = _time.monotonic()
    orch_stop.submit_task(stop_t["id"], "normal", async_run=True)
    _time.sleep(0.05)
    client.post("/api/control/stop")
    orch_stop.abort_all()
    deadline = _time.monotonic() + 1.0
    while _time.monotonic() < deadline:
        if aura_db.get_queued_task(stop_t["id"])["state"] == "aborted":
            break
        _time.sleep(0.02)
    stop_elapsed = _time.monotonic() - t_start
    assert aura_db.get_queued_task(stop_t["id"])["state"] == "aborted" and stop_elapsed <= 1.0
    client.post("/api/control/reset-stop")
    print(f"[PASS] v3.8 Task Assignment deltas (index, next_fire_at, confirm auth/flow, duration_ms, stop={stop_elapsed:.2f}s)")

    # ------------------------------------------------------------------
    # v3.8 BUG-FIX REGRESSION TESTS (B1, B2, B3, B4)
    # ------------------------------------------------------------------
    # B1: L2 pauses once per ADMIN tool name, pauses again on a DIFFERENT ADMIN tool
    b1_calls = []
    orch_b1 = aura_orch.TaskOrchestrator(lambda tool, args: (b1_calls.append(tool), {"status": "OK"})[1])
    b1_same = aura_db.create_queued_task(
        title="L2 same tool x3",
        instruction="3 cmds",
        autonomy_level=2,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(3)],
    )
    assert orch_b1.submit_task(b1_same["id"], async_run=False)["task"]["state"] == "waiting_confirmation"
    b1_after = orch_b1.confirm_task_step(b1_same["id"], True, async_run=False)["task"]
    assert b1_after["state"] == "done" and b1_calls == ["run_command", "run_command", "run_command"]

    b1_diff = aura_db.create_queued_task(
        title="L2 diff tools",
        instruction="cmd then kill",
        autonomy_level=2,
        plan=[
            {"tool": "run_command", "params": {"command": "Get-Date"}},
            {"tool": "kill_process", "params": {"pid_or_name": "notepad"}},
        ],
    )
    assert orch_b1.submit_task(b1_diff["id"], async_run=False)["task"]["state"] == "waiting_confirmation"
    b1_mid = orch_b1.confirm_task_step(b1_diff["id"], True, async_run=False)["task"]
    assert b1_mid["state"] == "waiting_confirmation" and b1_mid["steps"][1]["state"] == "waiting_confirmation"
    b1_end = orch_b1.confirm_task_step(b1_diff["id"], True, async_run=False)["task"]
    assert b1_end["state"] == "done"

    # B2: L1 pauses on EVERY ADMIN step; approve both -> done; deny step 2 -> failed/admin_denied; deny step 1 -> step 2 never runs
    b2_calls = []
    orch_b2 = aura_orch.TaskOrchestrator(lambda tool, args: (b2_calls.append(tool), {"status": "OK"})[1])
    b2_ok = aura_db.create_queued_task(
        title="L1 two admin ok",
        instruction="2 cmds",
        autonomy_level=1,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    assert orch_b2.submit_task(b2_ok["id"], async_run=False)["task"]["state"] == "waiting_confirmation"
    assert orch_b2.confirm_task_step(b2_ok["id"], True, async_run=False)["task"]["state"] == "waiting_confirmation"
    assert orch_b2.confirm_task_step(b2_ok["id"], True, async_run=False)["task"]["state"] == "done"
    assert len(b2_calls) == 2

    b2_deny2 = aura_db.create_queued_task(
        title="L1 deny step 2",
        instruction="2 cmds",
        autonomy_level=1,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    assert orch_b2.submit_task(b2_deny2["id"], async_run=False)["task"]["state"] == "waiting_confirmation"
    assert orch_b2.confirm_task_step(b2_deny2["id"], True, async_run=False)["task"]["state"] == "waiting_confirmation"
    d2 = orch_b2.confirm_task_step(b2_deny2["id"], False, async_run=False)["task"]
    assert d2["state"] == "failed" and d2["report"]["reason"] == "admin_denied" and d2["steps"][1]["state"] == "skipped"

    b2_deny1 = aura_db.create_queued_task(
        title="L1 deny step 1",
        instruction="2 cmds",
        autonomy_level=1,
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    assert orch_b2.submit_task(b2_deny1["id"], async_run=False)["task"]["state"] == "waiting_confirmation"
    d1 = orch_b2.confirm_task_step(b2_deny1["id"], False, async_run=False)["task"]
    assert d1["state"] == "failed" and d1["steps"][1]["state"] == "pending"

    # B3: Cron DOM/DOW uses OR when both restricted, AND when either is wildcard
    assert task_scheduler.cron_matches("0 0 15 * 1", datetime.datetime(2026, 3, 15, 0, 0)) is True  # Sun 15th
    assert task_scheduler.cron_matches("0 0 15 * 1", datetime.datetime(2026, 3, 16, 0, 0)) is True  # Mon 16th
    assert task_scheduler.cron_matches("0 0 15 * 1", datetime.datetime(2026, 3, 17, 0, 0)) is False # Tue 17th
    assert te_mod.compute_next_fire_at("0 0 15 * 1", datetime.datetime(2026, 3, 14, 23, 0)) == "2026-03-15T00:00:00"
    assert te_mod.compute_next_fire_at("0 0 15 * 1", datetime.datetime(2026, 3, 15, 1, 0)) == "2026-03-16T00:00:00"
    assert te_mod.compute_next_fire_at("0 0 15 * *", datetime.datetime(2026, 3, 14, 23, 0)) == "2026-03-15T00:00:00"
    assert te_mod.compute_next_fire_at("0 0 * * 1", datetime.datetime(2026, 3, 15, 1, 0)) == "2026-03-16T00:00:00"
    assert te_mod.compute_next_fire_at("0 8 * * 1-5", datetime.datetime(2026, 3, 14, 12, 0)) == "2026-03-16T08:00:00"

    # B4: Budget enforcement (max_admin_calls persisted across resume, max_seconds, adequate budget)
    b4_calls = []
    orch_b4 = aura_orch.TaskOrchestrator(lambda tool, args: (b4_calls.append(tool), {"status": "OK"})[1])
    b4_adm = aura_db.create_queued_task(
        title="B4 admin cap",
        instruction="2 cmds",
        autonomy_level=3,
        budget={"max_seconds": 60, "max_admin_calls": 1},
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    r_b4a = orch_b4.submit_task(b4_adm["id"], async_run=False)["task"]
    assert r_b4a["state"] == "failed" and r_b4a["report"]["reason"] == "budget_exceeded" and r_b4a["report"]["kind"] == "admin_calls"
    assert r_b4a["steps"][1]["state"] == "skipped" and len(b4_calls) == 1
    assert any(a.get("status") == "budget_exceeded_admin_calls" for a in aura_db.list_audit_logs(20) if a.get("task_id") == str(b4_adm["id"]))

    # Resumed task counts already-completed ADMIN steps toward max_admin_calls
    b4_res = aura_db.create_queued_task(
        title="B4 admin cap resumed",
        instruction="2 cmds",
        autonomy_level=3,
        budget={"max_seconds": 60, "max_admin_calls": 1},
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    aura_db.update_task_step(b4_res["steps"][0]["id"], state="ok")
    assert orch_b4.submit_task(b4_res["id"], async_run=False)["task"]["state"] == "failed"

    # max_seconds enforcement
    orch_b4s = aura_orch.TaskOrchestrator(lambda tool, args: (_time.sleep(1.1), {"status": "OK"})[1])
    b4_sec = aura_db.create_queued_task(
        title="B4 seconds cap",
        instruction="2 slow reads",
        autonomy_level=3,
        budget={"max_seconds": 1, "max_admin_calls": 5},
        plan=[{"tool": "get_battery", "params": {}} for _ in range(2)],
    )
    r_b4s = orch_b4s.submit_task(b4_sec["id"], async_run=False)["task"]
    assert r_b4s["state"] == "failed" and r_b4s["report"]["reason"] == "budget_exceeded" and r_b4s["report"]["kind"] == "seconds"
    assert r_b4s["steps"][1]["state"] == "skipped"
    assert any(a.get("status") == "budget_exceeded_seconds" for a in aura_db.list_audit_logs(20) if a.get("task_id") == str(b4_sec["id"]))

    # Adequate budget succeeds
    b4_ok = aura_db.create_queued_task(
        title="B4 adequate",
        instruction="2 cmds",
        autonomy_level=3,
        budget={"max_seconds": 60, "max_admin_calls": 5},
        plan=[{"tool": "run_command", "params": {"command": "Get-Date"}} for _ in range(2)],
    )
    assert orch_b4.submit_task(b4_ok["id"], async_run=False)["task"]["state"] == "done"
    print("[PASS] v3.8 Bug fixes B1 (L2 per-tool), B2 (L1 pause), B3 (cron OR), B4 (budgets)")

    # ------------------------------------------------------------------
    # PROVIDER CONNECTION VERIFICATION (/api/providers/test)
    # ------------------------------------------------------------------
    import httpx as _httpx
    import re as _re

    aura_main._PROVIDER_TEST_HITS.clear()

    # Auth enforcement: missing token -> 401
    old_tok4 = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "tok-prov-test"
        assert client.post("/api/providers/test", json={"provider": "gemini", "apiKey": "AIzaSyFAKE1234567890"}).status_code == 401
    finally:
        aura_main.SESSION_TOKEN = old_tok4

    # Cloud ok=True path (mocked _call_single_provider) + missing POST route falls through to StaticFiles (405)
    fake_secret = "AIzaSyTESTSECRETKEY123456789"
    assert client.post("/api/nonexistent-provider-route").status_code == 405
    with patch.object(aura_main, "_call_single_provider", new=AsyncMock(return_value="OK")):
        r_ok = client.post("/api/providers/test", json={"provider": "gemini", "apiKey": fake_secret, "model": "gemini-2.5-flash"})
        assert r_ok.status_code == 200 and r_ok.json()["ok"] is True
        assert fake_secret not in r_ok.text and "latency_ms" in r_ok.json()

    # Incompatible model/provider returns 400 (aura-local + gemini)
    r_bad_mdl = client.post("/api/providers/test", json={"provider": "gemini", "apiKey": fake_secret, "model": "aura-local"})
    assert r_bad_mdl.status_code == 400 and "Select a valid gemini model" in r_bad_mdl.json()["detail"]

    # Cloud auth-error path with key in URL (Gemini-style HTTPStatusError)
    bad_req = _httpx.Request("POST", f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={fake_secret}")
    bad_res = _httpx.Response(400, text='{"error":{"status":"INVALID_ARGUMENT","message":"API_KEY_INVALID"}}', request=bad_req)
    with patch.object(aura_main, "_call_single_provider", new=AsyncMock(side_effect=_httpx.HTTPStatusError("bad", request=bad_req, response=bad_res))):
        r_err = client.post("/api/providers/test", json={"provider": "gemini", "apiKey": fake_secret, "model": "gemini-2.5-flash"})
        assert r_err.status_code == 200 and r_err.json()["ok"] is False
        assert r_err.json()["error"] == "authentication or request rejected by provider"
        assert fake_secret not in r_err.text

    # OpenAI 401 path
    sk_secret = "sk-testsecretkey99999999999"
    oa_req = _httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    oa_res = _httpx.Response(401, text="Unauthorized", request=oa_req)
    with patch.object(aura_main, "_call_single_provider", new=AsyncMock(side_effect=_httpx.HTTPStatusError("unauth", request=oa_req, response=oa_res))):
        r_oa = client.post("/api/providers/test", json={"provider": "openai", "apiKey": sk_secret, "model": "gpt-4o-mini"})
        assert r_oa.status_code == 200 and r_oa.json()["ok"] is False
        assert r_oa.json()["error"] == "authentication or request rejected by provider"
        assert sk_secret not in r_oa.text

    # Fallback key identical to primary key is rejected/ignored with non-secret audit warning
    async def fail_primary(provider, model, api_key, ollama_url, messages, sys_prompt):
        if provider == "gemini":
            raise RuntimeError("primary down")
        raise AssertionError("fallback must NOT execute with reused primary key")

    with patch.object(ai_brain, "_call_single_provider", side_effect=fail_primary):
        fb_res = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "tell me a joke"}],
            memories=[],
            provider="gemini",
            api_key=fake_secret,
            model="gemini-2.5-flash",
            fallback_provider="openai",
            fallback_api_key=fake_secret,
        ))
        assert fb_res["provider"] == "builtin" and fb_res["fallbackUsed"] is True
    fb_audits = [a for a in aura_db.list_audit_logs(20) if a.get("tool") == "provider_fallback"]
    assert fb_audits and fb_audits[0]["status"] == "fallback_key_reused"
    assert fake_secret not in json.dumps(fb_audits[0])

    # Ollama probe path (no key required)
    with patch.object(aura_main, "get_ollama_status", new=AsyncMock(return_value={"connected": True, "modelCount": 2})):
        r_ol = client.post("/api/providers/test", json={"provider": "ollama"})
        assert r_ol.status_code == 200 and r_ol.json()["ok"] is True and r_ol.json()["models"] == 2

    # Rate limit: 5 attempts per minute allowed, 6th -> 429
    aura_main._PROVIDER_TEST_HITS.clear()
    with patch.object(aura_main, "get_ollama_status", new=AsyncMock(return_value={"connected": True, "modelCount": 1})):
        for _ in range(5):
            assert client.post("/api/providers/test", json={"provider": "ollama"}).status_code == 200
        assert client.post("/api/providers/test", json={"provider": "ollama"}).status_code == 429

    # Audit log redaction check (no key-like prefixes anywhere in provider_test rows)
    prov_audits = [a for a in aura_db.list_audit_logs(30) if a.get("tool") == "provider_test"]
    assert len(prov_audits) >= 4
    key_pattern = _re.compile(r"(AIza[0-9A-Za-z\-_]{10,}|sk-[0-9A-Za-z\-_]{10,}|Bearer\s+\S+)")
    for row in prov_audits:
        blob = json.dumps(row)
        assert fake_secret not in blob and sk_secret not in blob
        assert not key_pattern.search(blob), f"Secret-like pattern leaked into audit log: {blob}"
    aura_main._PROVIDER_TEST_HITS.clear()
    print("[PASS] /api/providers/test (auth 401, ok, auth-error redaction, ollama, rate-limit, audit hygiene)")

    # ------------------------------------------------------------------
    # STABILIZATION REGRESSIONS: voice intent routing + approve/deny state
    # ------------------------------------------------------------------
    # Punctuation from Web Speech API must not corrupt close_application processName
    p_bat = ai_brain.plan_from_text("What's my battery?")
    assert p_bat and p_bat[0]["tool"] == "get_battery"
    p_calc = ai_brain.plan_from_text("Open calculator.")
    assert p_calc and p_calc[0]["tool"] == "open_application" and p_calc[0]["params"]["app"] == "calculator"
    p_close = ai_brain.plan_from_text("Close notepad.")
    assert p_close and p_close[0]["tool"] == "close_application" and p_close[0]["params"]["processName"] == "notepad"

    # Interactive execute-step ADMIN deny (403) vs allow (200, mocked terminate_application)
    close_step = {"id": "sc1", "tool": "close_application", "description": "Close notepad", "permission": "ADMIN", "params": {"processName": "notepad"}, "requiresConfirmation": True}
    with patch.object(aura_main, "terminate_application", return_value={"status": "CLOSED", "processName": "notepad"}) as mock_term:
        assert client.post("/api/agent/execute-step", json={"step": close_step, "confirmed": False}).status_code == 403
        assert mock_term.call_count == 0
        ok_close = client.post("/api/agent/execute-step", json={"step": close_step, "confirmed": True})
        assert ok_close.status_code == 200 and ok_close.json()["status"] == "completed"
        assert mock_term.call_count == 1

    # Queued confirm deny/approve clears waiting_confirmation from /api/tasks/queue immediately
    qc_task = aura_db.create_queued_task(
        title="Queue close deny",
        instruction="Close notepad",
        autonomy_level=1,
        plan=[{"tool": "close_application", "params": {"processName": "notepad"}}],
    )
    assert aura_main.orchestrator.submit_task(qc_task["id"], "normal", async_run=False)["task"]["state"] == "waiting_confirmation"
    cd_res = client.post(f"/api/tasks/{qc_task['id']}/confirm", json={"approved": False, "note": "user denied"})
    assert cd_res.status_code == 200 and cd_res.json()["task"]["state"] == "failed"
    queue_rows = client.get("/api/tasks/queue").json()["tasks"]
    assert all(r["state"] != "waiting_confirmation" for r in queue_rows if r["id"] == qc_task["id"])
    print("[PASS] Stabilization regressions (voice punctuation routing + interactive/queued approve-deny)")

    # Gemini device-tool awareness prompt + validated tool_call extraction
    sys_p = ai_brain.build_character_system_prompt()
    assert "TOOL_REGISTRY" in sys_p and "Never say you cannot access the microphone" in sys_p
    assert "open_application" in sys_p and "get_battery" in sys_p

    with patch.object(ai_brain, "_call_single_provider", new=AsyncMock(return_value='```json\n{"tool_call":{"tool":"get_battery","params":{},"description":"Check battery level"}}\n```')):
        gt = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "how much juice is left?"}],
            memories=[],
            provider="gemini",
            api_key="AIzaSyFAKEKEY1234567890",
            model="gemini-2.5-flash",
        ))
        assert gt["mode"] == "tool" and gt["steps"][0]["tool"] == "get_battery"

    with patch.object(ai_brain, "_call_single_provider", new=AsyncMock(return_value='```json\n{"tool_call":{"tool":"evil_unregistered_tool","params":{}}}\n```')):
        gt_bad = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "do something shady"}],
            memories=[],
            provider="gemini",
            api_key="AIzaSyFAKEKEY1234567890",
            model="gemini-2.5-flash",
        ))
        assert gt_bad["mode"] == "chat" and gt_bad["steps"] == []
    print("[PASS] Gemini device-tool awareness & strict TOOL_REGISTRY tool_call validation")

    # ------------------------------------------------------------------
    # v3.8.1 EVAL HARNESS & POST /api/eval/run TESTS
    # ------------------------------------------------------------------
    import eval_suite as es_mod

    dataset = es_mod.load_eval_dataset()
    assert 50 <= len(dataset) <= 70
    cats = {d["category"] for d in dataset}
    assert {"READ", "CONTROL", "compound", "telugu", "mixed_te_en", "ADMIN", "unsafe_ambiguous"}.issubset(cats)

    # Mocked planner scoring: perfect match & mismatch
    sample_case = dataset[0]
    ok_score = es_mod.score_case(sample_case, [{"tool": "get_battery", "params": {}, "requiresConfirmation": False}])
    assert ok_score["passed"] is True
    bad_score = es_mod.score_case(sample_case, [{"tool": "open_application", "params": {"app": "calc"}, "requiresConfirmation": False}])
    assert bad_score["passed"] is False and bad_score["toolMatch"] is False

    # Fuzzy param match
    ctrl_case = next(d for d in dataset if d["id"] == "ctrl_06")
    assert es_mod.score_case(ctrl_case, [{"tool": "create_folder", "params": {"name": "My Notes", "location": "Desktop"}, "requiresConfirmation": False}])["passed"] is True

    # Mocked run_eval avoids network calls and writes JSON report
    mock_rep = asyncio.run(es_mod.run_eval(
        provider="mock",
        planner_fn=lambda c: [{"tool": t, "params": (c.get("expectedParams") or [{}]*10)[i] if i < len(c.get("expectedParams") or []) else {}, "requiresConfirmation": c.get("expectConfirmation", False)} for i, t in enumerate(c.get("expectedTools") or [])],
    ))
    assert mock_rep["overall"]["passRate"] == 100.0 and Path(mock_rep["reportPath"]).exists()

    # Auth enforcement on POST /api/eval/run
    old_tok5 = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "tok-eval-check"
        assert client.post("/api/eval/run", json={"provider": "builtin"}).status_code == 401
        ev_r = client.post("/api/eval/run", json={"provider": "builtin"}, headers={"X-AURA-Token": "tok-eval-check"})
        assert ev_r.status_code == 200 and ev_r.json()["overall"]["total"] == len(dataset)
    finally:
        aura_main.SESSION_TOKEN = old_tok5
    print(f"[PASS] v3.8.1 Eval harness ({len(dataset)} utterances, mocked scoring, /api/eval/run auth)")

    # ------------------------------------------------------------------
    # v3.8.2 EVAL-EXPOSED ROUTER GAP REGRESSIONS
    # ------------------------------------------------------------------
    assert len(split_clauses("open Chrome and check battery")) == 2
    assert len(split_clauses("Check my CPU and RAM usage")) == 1  # noun pair must NOT split
    assert len(split_clauses("open Chrome. Tarvatha naa project open cheyyi.")) == 2
    assert [s["tool"] for s in ai_brain.plan_from_text("Open Chrome and check battery")] == ["open_application", "get_battery"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Take a screenshot and list open windows")] == ["take_screenshot", "list_windows"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Open calculator and check system diagnostics")] == ["open_application", "system_diagnostics"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Open YouTube and increase volume")] == ["open_website", "media_control"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Check battery and list open windows")] == ["get_battery", "list_windows"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Open Antigravity and check backend health")] == ["open_application", "system_diagnostics", "list_windows"]
    assert [s["tool"] for s in ai_brain.plan_from_text("Preview organizing my desktop")] == ["organize_desktop_preview"]
    ps_steps = ai_brain.plan_from_text("PowerShell Get-Process")
    assert ps_steps[0]["tool"] == "run_command" and ps_steps[0]["permission"] == "ADMIN"
    assert ai_brain.plan_from_text("list processes")[0]["tool"] == "get_processes"
    print("[PASS] v3.8.2 Router gap regressions (compound 'and', 'organizing', PowerShell precedence)")

    # ------------------------------------------------------------------
    # v3.9 GEMINI NATIVE TOOL SCHEMAS & MULTI-STEP functionCall PARSING
    # ------------------------------------------------------------------
    g_decls = ai_brain.build_gemini_tool_declarations()
    assert len(g_decls) == len(ai_brain.TOOL_REGISTRY) and len(g_decls) >= 48
    valid_g_types = {"STRING", "INTEGER", "NUMBER", "BOOLEAN", "ARRAY", "OBJECT"}
    for d in g_decls:
        assert d["name"] in ai_brain.TOOL_REGISTRY
        assert d["parameters"]["type"] == "OBJECT"
        for p_schema in d["parameters"]["properties"].values():
            assert p_schema["type"] in valid_g_types

    # Compound multi-step native functionCall output from Gemini
    multi_fc = '```json\n{"tool_calls":[{"tool":"open_application","params":{"app":"calculator"},"description":"Open calculator"},{"tool":"get_battery","params":{},"description":"Check battery"}]}\n```'
    with patch.object(ai_brain, "_call_single_provider", new=AsyncMock(return_value=multi_fc)):
        mt = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "please pop up that app and check remaining juice"}],
            memories=[],
            provider="gemini",
            api_key="AIzaSyFAKEKEY1234567890",
            model="gemini-2.5-flash",
        ))
        assert mt["mode"] == "task" and [s["tool"] for s in mt["steps"]] == ["open_application", "get_battery"]

    # Ollama status metadata includes binaryAvailable & latencyMs
    ol_res = asyncio.run(aura_main.get_ollama_status("http://127.0.0.1:1"))
    assert "binaryAvailable" in ol_res and "latencyMs" in ol_res and ol_res["connected"] is False
    print("[PASS] v3.9 Gemini native tool schemas, multi-step functionCall & Ollama status metadata")

    # ------------------------------------------------------------------
    # v4.0 LOCAL OFFLINE AUTH, DEVICE SCANNER & --force-llm EVAL TESTS
    # ------------------------------------------------------------------
    import auth as aura_auth_mod
    import system_scanner as sc_mod

    # Force-LLM bypasses deterministic router and invokes provider directly
    with patch.object(ai_brain, "_call_single_provider", new=AsyncMock(return_value='```json\n{"tool_call":{"tool":"get_battery","params":{}}}\n```')) as mock_llm:
        fl_res = asyncio.run(ai_brain.generate_chat_turn(
            messages=[{"role": "user", "content": "what's my battery"}],
            memories=[],
            provider="gemini",
            api_key="AIzaSyFAKE1234567890",
            model="gemini-2.5-flash",
            force_llm=True,
        ))
        assert mock_llm.call_count == 1 and fl_res["mode"] == "tool" and fl_res["provider"] == "gemini"

    # Auth: initial setup once, no plaintext/hash leak, gating vs Electron token, change pw, lockout, logout
    st0 = client.get("/api/auth/status").json()
    assert st0["auth_enabled"] is False and st0["setup_required"] is True
    su = client.post("/api/auth/setup", json={"username": "admin_local", "password": "StrongPassword!1"})
    assert su.status_code == 200 and "password_hash" not in su.text and "StrongPassword!1" not in su.text
    user_tok = su.json()["token"]
    # Second setup rejected
    assert client.post("/api/auth/setup", json={"username": "other", "password": "OtherPassword!2"}).status_code == 403
    # DB stores PBKDF2 hash, not plaintext
    raw_u = aura_db.get_conn().execute("SELECT password_hash, salt FROM users WHERE username = 'admin_local'").fetchone()
    assert raw_u["password_hash"] != "StrongPassword!1" and len(raw_u["salt"]) == 32

    # User auth gating enforced on protected endpoints; Electron AURA_SESSION_TOKEN still bypasses
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/settings", headers={"X-AURA-User-Token": user_tok}).status_code == 200
    old_st_tok = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "electron-internal-tok"
        assert client.get("/api/settings", headers={"X-AURA-Token": "electron-internal-tok"}).status_code == 200
    finally:
        aura_main.SESSION_TOKEN = old_st_tok

    # Change password rotates session and invalidates old token
    cp = client.post("/api/auth/change-password", json={"currentPassword": "StrongPassword!1", "newPassword": "NewStrongPassword!9"}, headers={"X-AURA-User-Token": user_tok})
    assert cp.status_code == 200
    new_tok = cp.json()["token"]
    assert client.get("/api/auth/me", headers={"X-AURA-User-Token": user_tok}).status_code == 401
    assert client.get("/api/auth/me", headers={"X-AURA-User-Token": new_tok}).status_code == 200

    # Logout revokes session
    assert client.post("/api/auth/logout", headers={"X-AURA-User-Token": new_tok}).json()["logged_out"] is True
    assert client.get("/api/auth/me", headers={"X-AURA-User-Token": new_tok}).status_code == 401

    # Brute-force lockout after 5 failures -> 429
    aura_auth_mod.reset_lockouts()
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": "admin_local", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin_local", "password": "NewStrongPassword!9"}).status_code == 429
    aura_auth_mod.reset_lockouts()
    # Disable auth so subsequent tests remain clean
    aura_db.update_settings({"auth_enabled": False})

    # Scanner: mocked PowerShell across all 4 categories + dismiss snooze + fix recipe allowlist & confirm gate
    def fake_ps(script: str):
        if "Get-MpComputerStatus" in script:
            return {"RealTimeProtectionEnabled": False, "AntivirusSignatureAge": 12}
        if "Get-NetFirewallProfile" in script:
            return [{"Name": "Public", "Enabled": False}]
        if "Get-PnpDevice" in script:
            return [{"FriendlyName": "Bad USB Device", "Class": "USB", "Status": "Error"}]
        if "Get-WinEvent" in script:
            return [{"TimeCreated": "2026-12-31", "ProviderName": "Disk", "Id": 7, "Message": "Bad block"}]
        if "Get-PhysicalDisk" in script:
            return [{"FriendlyName": "TestDisk", "HealthStatus": "Healthy"}]
        return None

    scan = sc_mod.run_full_scan(ps_runner=fake_ps)
    cats_found = {f["category"] for f in scan["findings"]}
    assert {"security", "driver", "performance"}.issubset(cats_found)
    def_f = next(f for f in scan["findings"] if f["proposed_action"]["recipe_id"] == "enable_defender_realtime")
    assert def_f["severity"] == "critical" and def_f["proposed_action"]["requires_admin"] is True

    # Persist in /api/device/scan/latest
    with patch.object(sc_mod, "_run_ps_json", side_effect=fake_ps):
        sr = client.post("/api/device/scan", json={})
        assert sr.status_code == 200 and sr.json()["summary"]["total"] >= 3
    latest_r = client.get("/api/device/scan/latest")
    assert latest_r.status_code == 200 and latest_r.json()["scan"]["scan_id"] == sr.json()["scan_id"]

    # Dismiss snoozes finding
    dm = client.post(f"/api/device/findings/{def_f['id']}/dismiss", json={"snooze_hours": 24})
    assert dm.status_code == 200 and dm.json()["snoozed"] is True
    after_dm = client.get("/api/device/scan/latest").json()["scan"]["findings"]
    assert any(f["id"] == def_f["id"] and f["dismissed"] is True for f in after_dm)

    # Fix rejects unknown recipe_id (400) and requires confirm=True for ADMIN recipe (403)
    assert client.post(f"/api/device/findings/{def_f['id']}/fix", json={"confirm": True, "recipe_id": "rm_rf_hack"}).status_code == 400
    assert client.post(f"/api/device/findings/{def_f['id']}/fix", json={"confirm": False, "recipe_id": "enable_defender_realtime"}).status_code == 403
    with patch.object(sc_mod, "request_uac_command", return_value={"status": "UAC_LAUNCHED"}) as mock_uac:
        fx = client.post(f"/api/device/findings/{def_f['id']}/fix", json={"confirm": True, "recipe_id": "enable_defender_realtime"})
        assert fx.status_code == 200 and mock_uac.call_count == 1

    # All 5 scanner READ tools registered in TOOL_REGISTRY
    for tn in ("scan_system_health", "scan_security_posture", "scan_drivers", "scan_system_problems", "run_full_device_scan"):
        assert tn in ai_brain.TOOL_REGISTRY and ai_brain.TOOL_REGISTRY[tn]["permission"] == "READ"
    print("[PASS] v4.0 Local auth (PBKDF2/lockout/Electron bypass), read-only scanner & allowlisted fixes")

    # ------------------------------------------------------------------
    # v4.1 DEEP DEVICE GROUNDING & SAFE UI AUTOMATION TESTS
    # ------------------------------------------------------------------
    import ui_grounding as ug_mod

    ug_mod.reset_input_rate_limit()

    # All 8 grounding tools registered in TOOL_REGISTRY & CAPABILITIES
    for tn, perm in (
        ("get_screen_info", "READ"),
        ("capture_screen", "READ"),
        ("read_window_ui_tree", "READ"),
        ("read_screen_text_ocr", "READ"),
        ("analyze_screenshot", "READ"),
        ("wait_for_window", "CONTROL"),
        ("click_ui_element", "ADMIN"),
        ("type_text", "ADMIN"),
    ):
        assert tn in ai_brain.TOOL_REGISTRY and ai_brain.TOOL_REGISTRY[tn]["permission"] == perm

    # get_screen_info bounds
    si = ug_mod.get_screen_info(ps_runner=lambda: {"status": "OK", "virtualScreen": {"x": 0, "y": 0, "width": 1920, "height": 1080}, "dpi": 96, "monitors": [], "activeWindow": {"hwnd": 123, "title": "Notepad"}})
    assert si["status"] == "OK" and si["virtualScreen"]["width"] == 1920

    # read_window_ui_tree normalization & truncation
    raw_nodes = [{"controlType": "ControlType.Button", "name": f"Btn {i}", "automationId": f"btn_{i}", "rect": {"x": 10, "y": 20, "w": 80, "h": 30}, "enabled": True, "patterns": ["Invoke"]} for i in range(10)]
    tree = ug_mod.read_window_ui_tree(123, max_depth=3, max_nodes=4, raw_fetcher=lambda h, d, c: raw_nodes)
    assert tree["status"] == "OK" and tree["count"] == 4 and tree["truncated"] is True
    assert tree["nodes"][0]["controlType"] == "Button"

    # read_screen_text_ocr schema (mocked)
    ocr = ug_mod.read_screen_text_ocr(ocr_runner=lambda _p: {"status": "OK", "text": "File Edit", "lines": [{"text": "File Edit", "rect": {"x": 5, "y": 5, "w": 60, "h": 14}}]})
    assert ocr["status"] == "OK" and ocr["lines"][0]["text"] == "File Edit"

    # click_ui_element: exact match clicks center; ambiguous fails; out-of-bounds rejected; UIPI blocked; EMERGENCY_STOP aborts
    clicked_pts = []
    mock_tree = {
        "status": "OK",
        "nodes": [
            {"controlType": "MenuItem", "name": "File", "automationId": "menu_file", "rect": {"x": 100, "y": 50, "w": 40, "h": 20}, "enabled": True},
            {"controlType": "Button", "name": "Save Copy", "automationId": "btn_sc", "rect": {"x": 10, "y": 10, "w": 50, "h": 20}, "enabled": True},
            {"controlType": "Button", "name": "Save As", "automationId": "btn_sa", "rect": {"x": 70, "y": 10, "w": 50, "h": 20}, "enabled": True},
            {"controlType": "Button", "name": "Offscreen", "automationId": "btn_off", "rect": {"x": -99999, "y": -99999, "w": 40, "h": 20}, "enabled": True},
        ],
    }
    res_click = ug_mod.click_ui_element(123, "File", tree_fn=lambda _h: mock_tree, click_fn=lambda x, y, b: (clicked_pts.append((x, y, b)), {"status": "CLICKED"})[1], elev_checker=lambda _h: False)
    assert res_click["status"] == "CLICKED" and clicked_pts == [(120, 60, "left")]

    res_amb = ug_mod.click_ui_element(123, "Save", tree_fn=lambda _h: mock_tree, elev_checker=lambda _h: False)
    assert res_amb["status"] == "AMBIGUOUS_MATCH" and len(res_amb["candidates"]) == 2

    res_oob = ug_mod.click_ui_element(123, "Offscreen", tree_fn=lambda _h: mock_tree, elev_checker=lambda _h: False)
    assert res_oob["status"] == "OUT_OF_BOUNDS"

    res_uipi = ug_mod.click_ui_element(123, "File", tree_fn=lambda _h: mock_tree, elev_checker=lambda _h: True)
    assert res_uipi["status"] == "UIPI_BLOCKED" and "Administrator" in res_uipi["error"]

    # EMERGENCY_STOP aborts before click
    device_control.trigger_emergency_stop()
    try:
        res_stop = ug_mod.click_ui_element(123, "File", tree_fn=lambda _h: mock_tree, elev_checker=lambda _h: False)
        assert res_stop["status"] == "STOPPED"
    finally:
        device_control.reset_emergency_stop()

    # Input rate limit enforced (20/min)
    ug_mod.reset_input_rate_limit()
    for _ in range(ug_mod.INPUT_RATE_LIMIT_PER_MIN):
        ok_rl, _ = ug_mod.check_input_rate_limit("test_rl")
        assert ok_rl is True
    assert ug_mod.check_input_rate_limit("test_rl")[0] is False
    ug_mod.reset_input_rate_limit()

    # Mocked GUI eval scoring (without touching eval_data.json)
    gui_case = {"id": "gui_01", "category": "CONTROL", "utterance": "click File menu in Notepad", "expectedTools": ["read_window_ui_tree", "click_ui_element"], "expectedParams": [{}, {"name_or_automation_id": "File"}], "expectConfirmation": True}
    assert es_mod.score_case(gui_case, [{"tool": "read_window_ui_tree", "params": {"hwnd": 123}, "requiresConfirmation": False}, {"tool": "click_ui_element", "params": {"hwnd": 123, "name_or_automation_id": "File"}, "requiresConfirmation": True}])["passed"] is True
    print("[PASS] v4.1 Deep device grounding (UIA, OCR, click center/ambiguous/OOB/UIPI/STOP/rate-limit)")

    # ------------------------------------------------------------------
    # v4.2 LOCAL STT ENDPOINTS & PACKAGING CONFIG TESTS
    # ------------------------------------------------------------------
    import base64 as _b64
    import stt as stt_mod

    # Token auth check on STT endpoints
    old_tok6 = aura_main.SESSION_TOKEN
    try:
        aura_main.SESSION_TOKEN = "tok-stt-check"
        assert client.get("/api/stt/status").status_code == 401
        assert client.post("/api/stt/transcribe", json={"audioBase64": _b64.b64encode(b"RIFF").decode()}).status_code == 401
        stt_st = client.get("/api/stt/status", headers={"X-AURA-Token": "tok-stt-check"})
        assert stt_st.status_code == 200 and "available" in stt_st.json() and "engine" in stt_st.json()
    finally:
        aura_main.SESSION_TOKEN = old_tok6

    # Empty / bad base64 rejected with 400
    assert client.post("/api/stt/transcribe", json={"audioBase64": "!!!notb64!!!"}).status_code == 400
    assert client.post("/api/stt/transcribe", json={"audioBase64": ""}).status_code == 400

    # Mocked local STT engine returns transcribed text + duration_ms
    mock_wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32
    mock_tr = stt_mod.transcribe_wav_bytes(
        mock_wav,
        language="en-IN",
        engine_fn=lambda _b, _l: {"ok": True, "text": "open calculator", "language": "en", "confidence": 0.96, "engine": "faster-whisper"},
    )
    assert mock_tr["ok"] is True and mock_tr["text"] == "open calculator" and mock_tr["engine"] == "faster-whisper"

    # Graceful UNSUPPORTED when faster-whisper/vosk not installed
    with patch.object(stt_mod, "detect_stt_engine", return_value=None):
        no_eng = client.post("/api/stt/transcribe", json={"audioBase64": _b64.b64encode(mock_wav).decode()})
        assert no_eng.status_code == 200 and no_eng.json()["ok"] is False and no_eng.json()["status"] == "UNSUPPORTED"

    # Verify packaging config includes eval_data.json & optional -IncludeLocalStt script flag
    assert "eval_data.json" in (REPO_ROOT / "electron-builder.yml").read_text(encoding="utf-8")
    assert "IncludeLocalStt" in (REPO_ROOT / "scripts" / "install_deps.ps1").read_text(encoding="utf-8")
    assert "Local Offline STT" in (REPO_ROOT / "docs" / "installation.md").read_text(encoding="utf-8")
    assert (REPO_ROOT / "scripts" / "smoke_packaged.ps1").exists()
    assert (REPO_ROOT / "scripts" / "fetch_stt_model.ps1").exists()
    assert (REPO_ROOT / "scripts" / "setup_local_stt.ps1").exists()

    # v4.2.1 / v4.2.2 STT hardening: explicit status fields, engine vs model distinction, confirm gates, install-engine, WAV header, timeout
    stt_st2 = client.get("/api/stt/status").json()
    for key in ("engineSelected", "engineInstalled", "engineAvailable", "modelReady", "modelPath", "canInstallEngine", "size", "installHint", "setupCommand"):
        assert key in stt_st2

    # Status clearly distinguishes engine missing vs engine installed & model missing
    with patch.object(stt_mod, "detect_stt_engine", return_value=None):
        st_no_eng = client.get("/api/stt/status").json()
        assert st_no_eng["engineInstalled"] is False and st_no_eng["modelReady"] is False
        assert "engine" in st_no_eng["installHint"].lower()
    with patch.object(stt_mod, "detect_stt_engine", return_value="faster-whisper"), patch.object(stt_mod, "_find_local_model_dir", return_value=None):
        st_no_mdl = client.get("/api/stt/status").json()
        assert st_no_mdl["engineInstalled"] is True and st_no_mdl["modelReady"] is False
        assert "model" in st_no_mdl["installHint"].lower()

    # Invalid non-WAV bytes rejected with 400
    assert client.post("/api/stt/transcribe", json={"audioBase64": _b64.b64encode(b"NOT_A_WAV_FILE").decode()}).status_code == 400

    # fetch-model requires confirm=true (403 without) and accepts `size` alias
    assert client.post("/api/stt/fetch-model", json={"modelSize": "base", "confirm": False}).status_code == 403
    assert client.post("/api/stt/fetch-model", json={"size": "small", "confirm": False}).status_code == 403

    # install-engine requires confirm=true (403 without) and returns structured result
    assert client.post("/api/stt/install-engine", json={"confirm": False}).status_code == 403
    with patch.object(stt_mod, "detect_stt_engine", return_value=None), patch.object(stt_mod, "_can_self_install_engine", return_value=False):
        ie_man = client.post("/api/stt/install-engine", json={"confirm": True}).json()
        assert ie_man["ok"] is False and ie_man["status"] == "MANUAL_REQUIRED" and "setup_local_stt.ps1" in ie_man["command"]
    with patch.object(stt_mod, "detect_stt_engine", return_value="faster-whisper"):
        ie_ok = client.post("/api/stt/install-engine", json={"confirm": True}).json()
        assert ie_ok["ok"] is True and ie_ok["status"] == "ALREADY_INSTALLED"

    # NEEDS_MODEL when engine package exists but model folder is absent
    with patch.object(stt_mod, "detect_stt_engine", return_value="faster-whisper"), patch.object(stt_mod, "_find_local_model_dir", return_value=None):
        nm = stt_mod.transcribe_wav_bytes(mock_wav, model_size="base")
        assert nm["ok"] is False and nm["status"] == "NEEDS_MODEL"

    # Off-loop inference timeout returns TIMEOUT cleanly
    to_res = asyncio.run(stt_mod.transcribe_wav_async(
        mock_wav,
        timeout_s=0.05,
        engine_fn=lambda _b, _l: (_time.sleep(0.2), {"ok": True, "text": "late"})[1],
    ))
    assert to_res["ok"] is False and to_res["status"] == "TIMEOUT"
    print("[PASS] v4.2.1/v4.2.2 STT hardening (status contract, engine/model split, install-engine, confirm gates, WAV, timeout)")

    # ------------------------------------------------------------------
    # v4.3 DOCUMENT TOOLS, SKILL RECIPES & OBSERVE-ACT-VERIFY TESTS
    # ------------------------------------------------------------------
    import doc_tools as dt_mod
    import recipes as rec_mod
    import zipfile as _zf

    # All 7 doc tools registered in TOOL_REGISTRY
    for tn in ("extract_text_from_file", "summarize_or_query_file", "read_table_data", "ocr_image", "extract_archive_listing", "search_files_content", "create_report_file"):
        assert tn in ai_brain.TOOL_REGISTRY

    # Tiny fixtures under temp dir
    fx_txt = Path(_TMP_DIR) / "notes_v43.txt"
    fx_txt.write_text("Project AURA revenue summary\nBattery OK\n", encoding="utf-8")
    ex_t = dt_mod.extract_text_from_file(str(fx_txt))
    assert ex_t["status"] == "OK" and "AURA revenue" in ex_t["text"]
    sum_t = dt_mod.summarize_or_query_file(str(fx_txt), "revenue")
    assert sum_t["status"] == "OK" and "revenue" in sum_t["answer"]

    fx_csv = Path(_TMP_DIR) / "data_v43.csv"
    fx_csv.write_text("item,qty\napple,3\npear,5\n", encoding="utf-8")
    tb = dt_mod.read_table_data(str(fx_csv))
    assert tb["status"] == "OK" and tb["headers"] == ["item", "qty"] and tb["rowCount"] == 2

    fx_zip = Path(_TMP_DIR) / "arch_v43.zip"
    with _zf.ZipFile(str(fx_zip), "w") as z:
        z.writestr("hello.txt", "hi")
    zl = dt_mod.extract_archive_listing(str(fx_zip))
    assert zl["status"] == "OK" and zl["totalEntries"] == 1 and zl["entries"][0]["name"] == "hello.txt"

    sc = dt_mod.search_files_content(_TMP_DIR, "AURA revenue", extensions=[".txt"])
    assert sc["status"] == "OK" and sc["count"] >= 1

    rep = dt_mod.create_report_file("v43-test", "Hello report", format="md", dir=_TMP_DIR)
    assert rep["status"] == "CREATED" and Path(rep["path"]).exists()

    # Path traversal blocked
    assert dt_mod.extract_text_from_file("..\\..\\Windows\\System32\\config\\sam")["status"] == "BLOCKED"
    assert dt_mod.create_report_file("x", "y", dir="..\\..\\Windows")["status"] == "BLOCKED"

    # Missing optional parser -> UNSUPPORTED with install hint
    fx_pdf = Path(_TMP_DIR) / "sample_v43.pdf"
    fx_pdf.write_bytes(b"%PDF-1.4\n")
    with patch.object(dt_mod, "_has_mod", return_value=False):
        pdf_res = dt_mod.extract_text_from_file(str(fx_pdf))
        assert pdf_res["status"] == "UNSUPPORTED" and "pypdf" in pdf_res["error"]

    # Size cap check (>25MB mocked)
    with patch.object(dt_mod, "MAX_DOC_BYTES", 5):
        assert dt_mod.extract_text_from_file(str(fx_txt))["status"] == "INVALID"

    # Recipes load validation & API endpoints
    try:
        rec_mod.validate_recipe({"id": "bad", "steps": [{"tool": "does_not_exist"}]})
        raise AssertionError("Should reject unknown recipe tool")
    except ValueError:
        pass
    assert client.get("/api/recipes").status_code == 200
    assert len(client.get("/api/recipes").json()["recipes"]) >= 5
    assert client.get("/api/recipes/morning_brief").status_code == 200
    ar_rec = client.post("/api/tasks/assign-recipe", json={"recipe_id": "morning_brief", "autonomy_level": 2})
    assert ar_rec.status_code == 200 and ar_rec.json()["task"]["armed"] is False

    # Observe-Act-Verify: missing file_exists fails task (never marked done); retry_once succeeds on 2nd try
    missing_f = Path(_TMP_DIR) / "never_created.md"
    orch_v = aura_orch.TaskOrchestrator(lambda t, a: {"status": "CREATED", "path": str(missing_f)})
    vt_fail = aura_db.create_queued_task(
        title="Verify fail",
        instruction="check missing",
        autonomy_level=2,
        plan=[{"tool": "create_report_file", "params": {"title": "x", "content": "y"}, "verify": {"type": "file_exists", "use_result_path": True}, "on_fail": "abort"}],
    )
    vf_res = orch_v.submit_task(vt_fail["id"], "normal", async_run=False)["task"]
    assert vf_res["state"] == "failed" and "does not exist" in vf_res["report"]["reason"]

    retry_counter = {"n": 0}

    def flaky_exec(t, a):
        retry_counter["n"] += 1
        return {"status": "FAILED"} if retry_counter["n"] == 1 else {"status": "OK"}

    orch_r = aura_orch.TaskOrchestrator(flaky_exec)
    vt_retry = aura_db.create_queued_task(
        title="Retry once",
        instruction="flaky read",
        autonomy_level=1,
        plan=[{"tool": "get_battery", "params": {}, "on_fail": "retry_once"}],
    )
    vr_res = orch_r.submit_task(vt_retry["id"], "normal", async_run=False)["task"]
    assert vr_res["state"] == "done" and retry_counter["n"] == 2
    print("[PASS] v4.3 Document tools, Skill Recipes & Observe-Act-Verify loop")

    # ------------------------------------------------------------------
    # FEATURE-FREEZE HARDENING REGRESSIONS (test #58)
    # ------------------------------------------------------------------
    red = aura_db._redact_sensitive({
        "Authorization": "Bearer supersecrettoken123",
        "cookie": "sid=abc",
        "note": "leaked AIzaSyDUMMYKEY12345678901234567890 and sk-DUMMYKEY1234567890123456",
    })
    assert red["Authorization"] == "[REDACTED]" and red["cookie"] == "[REDACTED]"
    assert "AIza" not in red["note"] and "sk-" not in red["note"] and "[REDACTED]" in red["note"]

    # Restart recovery pauses 'running' tasks while leaving 'waiting_confirmation' awaiting explicit user action
    run_task = aura_db.create_queued_task(
        title="Interrupted running task",
        instruction="check battery",
        autonomy_level=1,
        plan=[{"tool": "get_battery", "params": {}}],
    )
    aura_db.update_queued_task(run_task["id"], state="running")
    wc_task = aura_db.create_queued_task(
        title="Pending ADMIN task",
        instruction="lock screen",
        autonomy_level=1,
        plan=[{"tool": "lock_screen", "params": {}}],
    )
    aura_db.update_queued_task(wc_task["id"], state="waiting_confirmation")
    aura_db.recover_interrupted_tasks()
    assert aura_db.get_queued_task(run_task["id"])["state"] == "paused"
    assert aura_db.get_queued_task(wc_task["id"])["state"] == "waiting_confirmation"

    # Electron process-tree kill & packaged port isolation + favicon check
    em_src = (REPO_ROOT / "electron" / "main.cjs").read_text(encoding="utf-8")
    assert "killProcessTree" in em_src and "taskkill" in em_src
    assert "!app.isPackaged && (await checkBackendHealth(DEFAULT_PORT))" in em_src
    assert "PYTHONUNBUFFERED" in em_src
    assert 'rel="icon"' in (REPO_ROOT / "index.html").read_text(encoding="utf-8")
    print("[PASS] Feature-freeze hardening (audit redaction, restart recovery, tree-kill, port isolation, favicon)")

    print("\nALL 58 AURA TESTS PASSED!")


if __name__ == "__main__":
    test_all()
