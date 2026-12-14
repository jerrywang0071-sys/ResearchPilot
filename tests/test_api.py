import time
import json

import pytest
from fastapi.testclient import TestClient
from researchpilot.api.app import create_app


def client(home):
    c = TestClient(create_app(home), base_url="http://127.0.0.1:9070")
    c.headers["x-rp-token"] = c.get("/api/bootstrap").json()["token"]
    return c


def session(c):
    pid = c.get("/api/bootstrap").json()["projects"][0]["id"]
    return c.post(f"/api/projects/{pid}/sessions", json={"name": "s"}).json()["id"]


def start(c, sid, goal, **kw):
    res = c.post(f"/api/sessions/{sid}/runs", json={"goal": goal, **kw})
    assert res.status_code == 200, res.text
    return "/api/runs/" + res.json()["id"]


def wait(c, path):
    for _ in range(150):
        run = c.get(path).json()
        if run["status"] not in ("running", "queued"):
            return run
        time.sleep(0.02)
    raise AssertionError(run["status"])


def test_no_cross_session_and_restart(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        other = session(c)
        path = start(c, sid, "计算 2 + 3")
        result = wait(c, path)
        assert result["answer"] == "5" and result["verified"]
        assert result["snapshots"][1]["messages"][-1]["role"] == "tool"
        assert c.get(f"/api/sessions/{other}/runs").json() == []
        assert c.get("/api/stats").json()["verified"] == 1
        data = c.get(path + "/stream").text
        assert json.loads(data.split("data:")[-1])["status"] == "completed"
    with client(tmp_path) as c:
        assert c.get(path).json()["verified"]
        assert len(c.get(f"/api/sessions/{sid}/runs").json()) == 1


@pytest.mark.parametrize("action", ["cancel", "deny", "allow"])
def test_real_file_approval_and_cancel(tmp_path, action):
    with client(tmp_path) as c:
        path = start(c, session(c), "分析 sales.csv 并生成报告")
        pending = wait(c, path)
        assert pending["status"] == "awaiting_approval", pending
        assert not list(tmp_path.rglob("report.md"))
        assert (
            c.post(path + "/approve", json={"id": "wrong", "allow": True}).status_code
            == 409
        )
        if action == "cancel":
            c.post(path + "/cancel", json={})
        else:
            c.post(
                path + "/approve",
                json={"id": pending["approval"]["id"], "allow": action == "allow"},
            )
        done = wait(c, path)
        if action == "allow":
            assert done["verified"], done
            assert "合计：" in next(tmp_path.rglob("report.md")).read_text(
                encoding="utf-8"
            )
        else:
            assert not done["verified"] and not list(tmp_path.rglob("report.md"))
        if action == "cancel":
            assert done["status"] == "cancelled"


def test_plan_and_host_guard(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        bad = c.post(
            f"/api/sessions/{sid}/runs",
            json={"goal": "test", "permission": "full_access"},
        )
        assert bad.status_code in (403, 422)
        path = start(
            c, sid, "分析 sales.csv 并生成报告", mode="plan", permission="auto"
        )
        assert not wait(c, path)["verified"]
        assert not list(tmp_path.rglob("report.md"))


def test_inspector_can_be_disabled(tmp_path):
    with client(tmp_path) as c:
        assert c.post("/api/plugins/inspector", json={"enabled": False}).is_success
        done = wait(c, start(c, session(c), "计算 10 + 32"))
        assert done["answer"] == "42" and not done["snapshots"]
        assert done["events"]
