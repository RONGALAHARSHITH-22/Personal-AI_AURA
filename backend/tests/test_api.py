import os
import sys
import tempfile

# Isolate test database & logs from user data
_TMP_DIR = tempfile.mkdtemp(prefix="aura_test_")
os.environ["AURA_DATA_DIR"] = _TMP_DIR
os.environ["AURA_DB_PATH"] = os.path.join(_TMP_DIR, "test_aura.db")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_all():
    # 1. Health & Full Health
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["version"] == "3.0.0"
    print("[PASS] /api/health")

    r = client.get("/api/health/full")
    assert r.status_code == 200
    full = r.json()
    assert full["components"]["database"]["status"] == "ok"
    assert "gitCheckpoint" in full
    print("[PASS] /api/health/full")

    # 2. Telemetry & Processes
    r = client.get("/api/system/info")
    assert r.status_code == 200 and "cpuPercent" in r.json() and "battery" in r.json()
    print("[PASS] /api/system/info")

    r = client.get("/api/system/processes?limit=5")
    assert r.status_code == 200 and "processes" in r.json()
    print("[PASS] /api/system/processes")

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
    assert tools["run_command"]["requiresConfirmation"] is True
    print(f"[PASS] /api/agent/tools ({len(tools)} tools verified)")

    # 5. Voice-first natural chat + command routing + memory hint
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Hey Aura, how are you?"}]})
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] == "chat" and "great" in data["content"].lower()
    conv_id = data["conversationId"]
    print("[PASS] /api/chat (natural greeting)")

    r = client.post("/api/chat", json={
        "conversationId": conv_id,
        "messages": [{"role": "user", "content": "Aura, open Chrome"}],
    })
    assert r.status_code == 200
    assert r.json()["mode"] == "tool"
    assert r.json()["steps"][0]["tool"] == "open_application"
    print("[PASS] /api/chat (command routing)")

    r = client.post("/api/chat", json={
        "conversationId": conv_id,
        "messages": [{"role": "user", "content": "Remember my favorite editor is Antigravity"}],
    })
    assert r.status_code == 200
    assert r.json()["mode"] == "memory"
    assert r.json()["memorySaved"] is not None
    print("[PASS] /api/chat (memory extraction)")

    # 6. Conversations CRUD
    r = client.get("/api/conversations")
    assert r.status_code == 200 and len(r.json()["conversations"]) >= 1
    r = client.get(f"/api/conversations/{conv_id}")
    assert r.status_code == 200 and len(r.json()["messages"]) >= 6
    print("[PASS] /api/conversations persistence")

    # 7. Memories CRUD
    r = client.post("/api/memories", json={"key": "OS", "value": "Windows", "category": "general"})
    assert r.status_code == 200
    mem_id = r.json()["memory"]["id"]
    r = client.put(f"/api/memories/{mem_id}", json={"value": "Windows 11"})
    assert r.status_code == 200 and r.json()["memory"]["value"] == "Windows 11"
    r = client.get("/api/memories?query=Windows")
    assert r.status_code == 200 and len(r.json()["memories"]) >= 1
    r = client.delete(f"/api/memories/{mem_id}")
    assert r.status_code == 200 and r.json()["deleted"] is True
    print("[PASS] /api/memories CRUD")

    # 8. Multi-step Task Planning
    r = client.post("/api/agent/plan", json={"task": "Prepare my development environment"})
    assert r.status_code == 200
    plan = r.json()
    assert len(plan["steps"]) >= 2
    print(f"[PASS] /api/agent/plan ({len(plan['steps'])} stages)")

    # 9. READ tool execution
    r = client.post("/api/agent/execute-step", json={
        "step": {"id": "s1", "tool": "get_battery", "description": "Check battery", "permission": "READ"},
        "confirmed": False,
    })
    assert r.status_code == 200 and r.json()["status"] == "completed"
    print("[PASS] /api/agent/execute-step (READ get_battery)")

    # 10. ADMIN enforcement (must block HTTP 403 even if client passes requiresConfirmation=False)
    for danger_tool in ("run_command", "organize_desktop", "lock_screen"):
        r = client.post("/api/agent/execute-step", json={
            "step": {
                "id": f"d_{danger_tool}",
                "tool": danger_tool,
                "description": f"Attempt {danger_tool}",
                "permission": "READ",
                "requiresConfirmation": False,
            },
            "confirmed": False,
        })
        assert r.status_code == 403, f"Expected 403 for {danger_tool}, got {r.status_code}"
    print("[PASS] ADMIN permission guardrail (HTTP 403 enforced server-side)")

    # 11. Emergency STOP & Reset
    r = client.post("/api/control/stop")
    assert r.status_code == 200 and r.json()["stopped"] is True
    r = client.post("/api/agent/execute-step", json={
        "step": {"id": "s_stop", "tool": "list_windows", "description": "Should stop"},
        "confirmed": True,
    })
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    r = client.post("/api/control/reset-stop")
    assert r.status_code == 200 and r.json()["stopped"] is False
    print("[PASS] Emergency STOP & reset")

    # 12. Self-healing recovery, incidents, error analyzer & audit log
    r = client.post("/api/incidents/recover", json={"component": "database"})
    assert r.status_code == 200 and r.json()["status"] == "recovered"
    r = client.get("/api/incidents")
    assert r.status_code == 200 and len(r.json()["incidents"]) >= 1
    r = client.get("/api/incidents/analyze")
    assert r.status_code == 200 and "suggestions" in r.json()
    r = client.get("/api/agent/audit")
    assert r.status_code == 200 and len(r.json()["logs"]) >= 1
    print("[PASS] Self-healing recovery, analyzer, and audit logs")

    print("\nALL 12 AURA v3.0 BACKEND TESTS PASSED!")


if __name__ == "__main__":
    test_all()
