import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_all():
    # 1. Health
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["agent"] == "AURA"
    print("[PASS] /api/health passed")

    # 2. System Info
    res = client.get("/api/system/info")
    assert res.status_code == 200
    data = res.json()
    assert "cpuPercent" in data
    assert "memory" in data
    assert "disk" in data
    print("[PASS] /api/system/info passed:", data["os"], data["architecture"])

    # 3. Tool Registry
    res = client.get("/api/agent/tools")
    assert res.status_code == 200
    tools = res.json()["tools"]
    assert "open_application" in tools
    assert "media_control" in tools
    assert tools["run_command"]["tier"] == 3
    assert tools["run_command"]["requiresConfirmation"] is True
    print("[PASS] /api/agent/tools passed with", len(tools), "tools")

    # 4. Chat with Dance Detection
    res = client.post(
        "/api/chat",
        json={"messages": [{"role": "user", "content": "Dance to hip hop for me"}]},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["avatarState"] == "dancing"
    assert data["danceStyle"] == "hip_hop"
    print("[PASS] /api/chat (dance detection) passed")

    # 5. Agent Plan (Diagnostics & Device Control)
    res = client.post("/api/agent/plan", json={"task": "Run system diagnostics"})
    assert res.status_code == 200
    plan = res.json()
    assert len(plan["steps"]) >= 2
    print("[PASS] /api/agent/plan (diagnostics) passed with", len(plan["steps"]), "stages")

    res = client.post("/api/agent/plan", json={"task": "Open notepad"})
    assert res.status_code == 200
    app_plan = res.json()
    assert app_plan["steps"][0]["tool"] == "open_application"
    assert app_plan["steps"][0]["requiresConfirmation"] is True
    print("[PASS] /api/agent/plan (open_application) passed")

    # 6. Execute Step (safe Tier 1 tool)
    step = plan["steps"][0]
    res = client.post("/api/agent/execute-step", json={"step": step, "confirmed": True})
    assert res.status_code == 200
    assert res.json()["status"] == "completed"
    print("[PASS] /api/agent/execute-step passed")

    # 7. Safety Guardrail on unconfirmed destructive/Tier-3 action (even if client claims requiresConfirmation=False)
    destructive_step = {
        "id": "danger_1",
        "tool": "run_command",
        "description": "Execute arbitrary shell command",
        "params": {"command": "echo test"},
        "requiresConfirmation": False,
    }
    res = client.post("/api/agent/execute-step", json={"step": destructive_step, "confirmed": False})
    assert res.status_code == 403
    print("[PASS] Security guardrail confirmation test passed (HTTP 403 on unconfirmed Tier-3 action)")

    # 8. List Windows Tool (Tier 1)
    win_step = {
        "id": "win_1",
        "tool": "list_windows",
        "description": "List desktop windows",
        "requiresConfirmation": False,
    }
    res = client.post("/api/agent/execute-step", json={"step": win_step, "confirmed": True})
    assert res.status_code == 200
    assert "windows" in res.json()["result"]
    print("[PASS] /api/agent/execute-step (list_windows) passed")

    # 9. Code Generation Tool
    code_step = {
        "id": "code_1",
        "tool": "code_generator",
        "description": "Generate Python script",
        "params": {"task": "write script"},
        "requiresConfirmation": False,
    }
    res = client.post("/api/agent/execute-step", json={"step": code_step, "confirmed": True})
    assert res.status_code == 200
    assert res.json()["result"]["language"] == "python"
    print("[PASS] /api/agent/execute-step (code_generator) passed")

    # 10. Document Summary Tool
    summary_step = {
        "id": "sum_1",
        "tool": "document_summary",
        "description": "Summarize system logs",
        "params": {"task": "summarize logs"},
        "requiresConfirmation": False,
    }
    res = client.post("/api/agent/execute-step", json={"step": summary_step, "confirmed": True})
    assert res.status_code == 200
    assert "summary" in res.json()["result"]
    print("[PASS] /api/agent/execute-step (document_summary) passed")

    print("\nALL 10 AURA BACKEND TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_all()
