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
    assert "backendProc.kill()" in elec_src
    print("[PASS] Regression #11: Electron watchdog hung-process recovery & loop guard")

    # R12 (#12/#14): Legacy 3D files removed & tray fallback icon present
    pkg = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    for removed in ("three", "@react-three/fiber", "@react-three/drei", "canvas-confetti", "framer-motion"):
        assert removed not in pkg.get("dependencies", {})
    assert not (REPO_ROOT / "src" / "components" / "AuraFullBodyAvatar.jsx").exists()
    assert not (REPO_ROOT / "src" / "services" / "MusicService.js").exists()
    assert "FALLBACK_TRAY_PNG_BASE64" in elec_src and "loadTrayIcon" in elec_src
    print("[PASS] Regression #12/#14: Legacy 3D removed & tray icon fallback verified")

    print("\nALL 23 AURA v3.6.1 TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_all()
