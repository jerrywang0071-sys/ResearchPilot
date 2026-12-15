"""Exercise the public HTTP surface, without the UI or external services."""

from datetime import datetime
import json

import pytest
from fastapi.testclient import TestClient

from researchpilot.api.app import create_app
from researchpilot.api.audit import AuditLog, summary
from researchpilot.storage import Store
from test_api import client, session, start, wait


def events(home):
    return [
        json.loads(line)
        for line in (home / "logs/audit.log").read_text("utf8").splitlines()
    ]


def test_memory_create_edit_delete_audit_without_content(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        pid = c.get("/api/bootstrap").json()["projects"][0]["id"]
        base = f"/api/projects/{pid}/memory"
        memo = dict(
            session_id=sid, kind="working", scope="session", content="private-note"
        )
        create = c.post(base, json=memo)
        key = create.json()["id"]
        update = c.post(base, json=memo | {"id": key, "content": "replacement-note"})
        delete = c.delete(f"{base}/{key}", params={"session_id": sid})
        assert c.get(base, params={"session_id": sid}).json() == []
        rows = events(tmp_path)
        assert len(rows) == 4  # one new session, three memory operations, no reads
        for row, resp, action in zip(
            rows[1:],
            [create, update, delete],
            ["memory.create", "memory.update", "memory.delete"],
            strict=True,
        ):
            assert row["operation"] == action
            assert row["request_id"] == resp.headers["x-request-id"]
            assert datetime.fromisoformat(row["time"]).tzinfo
            assert row["duration_ms"] >= 0
            assert row["status"] == resp.status_code == 200 and row["success"]
            assert row["params"]["pid"] == pid
            assert row["params"]["session_id"] == sid
        assert rows[1]["response"]["id"] == rows[2]["params"]["id"] == key
        assert rows[2]["params"]["content_length"] == len("replacement-note")
        assert rows[3]["response"]["ok"] and rows[3]["params"]["key"] == key
        raw = json.dumps(rows)
        assert not any(
            t in raw
            for t in ["private-note", "replacement-note", c.headers["x-rp-token"]]
        )


def test_sensitive_values_never_echo_or_enter_log(tmp_path):
    marker = "private-example-value"
    with client(tmp_path) as c:
        assert c.post(
            "/api/models/gpt", json={"model": "gpt-5-mini", "api_key": marker}
        ).is_success
        assert c.post(
            "/api/projects/files",
            json={
                "name": marker,
                "files": [{"name": marker + ".txt", "content": marker}],
            },
        ).is_success
        bad = c.post("/api/memory", json={"enabled": marker, marker: True})
        assert bad.status_code == 422 and marker not in bad.text
        denied = c.post(
            "/api/memory", headers={"x-rp-token": marker}, json={"enabled": False}
        )
        assert denied.status_code == 403
        assert c.get("/api/bootstrap").json()["memory_enabled"]
        assert (
            c.post("/api/plugins/" + marker, json={"enabled": True}).status_code == 404
        )
        assert c.post("/api/unknown/" + marker + "?key=" + marker).status_code == 404
        assert c.post("/api/models/gpt/clear", json={}).is_success
        rows = events(tmp_path)
        assert [row["status"] for row in rows] == [200, 200, 422, 403, 404, 404, 200]
        assert rows[0]["params"]["model"] == "gpt-5-mini"
        assert rows[1]["params"]["file_count"] == 1
        assert rows[3]["route"] == "/api/memory" and not rows[3]["success"]
        raw = json.dumps(rows)
        assert not any(
            s in raw
            for s in (
                marker,
                "api_key",
                "x-rp-token",
                c.headers["x-rp-token"],
                tmp_path.name,
            )
        )


@pytest.mark.parametrize(
    "body,status",
    [
        ('{"enabled":false,"enabled":true}', 422),
        ('{"enabled":"false"}', 422),
        ('{"enabled":false,"unexpected":true}', 422),
        ('{"enabled":false' + " " * 1048576 + "}", 413),
        ('{"enabled":', 422),
    ],
)
def test_direct_invalid_writes_keep_previous_value(tmp_path, body, status):
    with client(tmp_path) as c:
        assert (
            c.post(
                "/api/memory",
                content=body,
                headers={"content-type": "application/json"},
            ).status_code
            == status
        )
        assert c.get("/api/bootstrap").json()["memory_enabled"]
        assert events(tmp_path)[0]["status"] == status


def test_reject_ambiguous_requests_before_side_effects(tmp_path, monkeypatch):
    def never():
        pytest.fail("Must not open picker")

    monkeypatch.setattr("researchpilot.api.local_projects._pick_directory", never)
    with client(tmp_path) as c:
        assert c.post("/api/projects/browse", json={"ignore": True}).status_code == 422
        assert (
            c.post("/api/memory?enabled=1", json={"enabled": False}).status_code == 422
        )
        assert (
            c.post(
                "/api/memory",
                content='{"enabled":false}',
                headers={"content-type": "text/plain"},
            ).status_code
            == 415
        )
        assert (
            c.post("/api/models/gpt/clear", json={"model": "unrelated"}).status_code
            == 422
        )
        assert c.post("/api/eval", json={"extra": 1}).status_code == 422
        assert c.get("/api/bootstrap").json()["memory_enabled"]
        assert all(not row["success"] for row in events(tmp_path))


def test_background_run_has_its_own_outcome_and_approval(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        path = start(c, sid, "分析 sales.csv 并生成报告")
        pending = wait(c, path)
        approval = pending["approval"]["id"]
        assert c.post(path + "/cancel", json={"id": "wrong"}).status_code == 422
        assert c.post(
            path + "/approve", json={"id": approval, "allow": True}
        ).is_success
        assert wait(c, path)["verified"]
    rows = events(tmp_path)
    launch = next(r for r in rows if r.get("route") == "/api/sessions/{sid}/runs")
    approval_event = next(r for r in rows if r.get("operation") == "approve")
    end = next(r for r in rows if r["event"] == "run.finished")
    assert end["run_id"] == launch["response"]["id"] == pending["id"]
    assert end["status"] == "completed" and end["verified"]
    assert (
        approval_event["params"]["id"] == approval and approval_event["params"]["allow"]
    )
    assert "sales.csv" not in json.dumps(rows, ensure_ascii=False)


def test_error_record_does_not_copy_exception_text(tmp_path, monkeypatch):
    app = create_app(tmp_path)

    def broken(*a):
        raise RuntimeError("private-server-info")

    monkeypatch.setattr("researchpilot.api.service.Service.set_option", broken)
    with TestClient(
        app, base_url="http://localhost", raise_server_exceptions=False
    ) as c:
        c.headers["x-rp-token"] = c.get("/api/bootstrap").json()["token"]
        r = c.post("/api/memory", json={"enabled": False})
        assert r.status_code == 500
        assert events(tmp_path)[0]["status"] == 500
        assert events(tmp_path)[0]["request_id"] == r.headers["x-request-id"]
        assert c.get("/api/bootstrap").json()["memory_enabled"]
        assert "private-server-info" not in r.text + str(events(tmp_path))


def test_rejected_writes_include_every_registered_action(tmp_path):
    endpoints = (
        "projects",
        "projects/browse",
        "projects/files",
        "projects/import",
        "projects/p/sessions",
        "sessions/s/runs",
        "runs/r/approve",
        "runs/r/cancel",
        "models/gpt",
        "models/gpt/clear",
        "models/gpt/limits",
        "models/gpt/check",
        "memory",
        "projects/p/memory",
        "projects/p/skills/builtin:report",
        "mcp/local_docs",
        "plugins/inspector",
        "learning",
        "eval",
    )
    with client(tmp_path) as c:
        for path in endpoints:
            assert (
                c.post("/api/" + path, headers={"x-rp-token": "invalid"}).status_code
                == 403
            )
        assert (
            c.delete(
                "/api/projects/p/memory/k", headers={"x-rp-token": "invalid"}
            ).status_code
            == 403
        )
        rows = events(tmp_path)
        assert len(rows) == len({r["route"] for r in rows}) == 20
        assert all(r["route"].startswith("/api/") and r["status"] == 403 for r in rows)
        assert len({r["request_id"] for r in rows}) == 20
        assert all(not r["params"] for r in rows)


def test_log_rotation_and_restart_preserve_history(tmp_path, monkeypatch):
    monkeypatch.setattr("researchpilot.api.audit._MAX_BYTES", 1)
    with client(tmp_path) as c:
        first = c.post("/api/memory", json={"enabled": False})
    with client(tmp_path) as c:
        assert not c.get("/api/bootstrap").json()["memory_enabled"]
        second = c.post("/api/memory", json={"enabled": True})
        previous = json.loads((tmp_path / "logs/audit.log.1").read_text("utf8"))
        assert previous["request_id"] == first.headers["x-request-id"]
        assert events(tmp_path)[0]["request_id"] == second.headers["x-request-id"]


def test_unwritable_audit_warns_without_repeating_an_operation(tmp_path, caplog):
    (tmp_path / "logs").write_text("occupied")
    with client(tmp_path) as c:
        response = c.post("/api/projects", json={"name": "sensitive-title"})
        assert (
            response.is_success and response.headers["x-audit-status"] == "unavailable"
        )
        assert len(c.get("/api/bootstrap").json()["projects"]) == 2
        assert "无法写入操作日志" in caplog.text
        assert "sensitive-title" not in caplog.text


def test_cancellation_is_distinct_from_accepted_launch(tmp_path):
    with client(tmp_path) as c:
        path = start(c, session(c), "分析 sales.csv 并生成报告")
        assert wait(c, path)["approval"]
        assert c.post(path + "/cancel").is_success
    rows = events(tmp_path)
    accepted = next(row for row in rows if row.get("operation") == "run")
    terminal = [row for row in rows if row["event"] == "run.finished"]
    assert accepted["success"] and len(terminal) == 1
    assert accepted["response"]["id"] == terminal[0]["run_id"]
    assert terminal[0]["status"] == "cancelled" and not terminal[0]["verified"]


def test_no_ambiguous_header_or_session_selection(tmp_path):
    with client(tmp_path) as c:
        sid = session(c)
        pid = c.get("/api/bootstrap").json()["projects"][0]["id"]
        token = c.headers["x-rp-token"]
        duplicate = [("x-rp-token", token), ("x-rp-token", token)]
        assert (
            c.post(
                "/api/memory", json={"enabled": False}, headers=duplicate
            ).status_code
            == 403
        )
        url = f"/api/projects/{pid}/memory"
        memo = dict(session_id=sid, kind="semantic", scope="project", content="hidden")
        key = c.post(url, json=memo).json()["id"]
        assert (
            c.delete(f"{url}/{key}?session_id={sid}&session_id={sid}").status_code
            == 422
        )
        assert c.get(url).json()[0]["id"] == key


def test_model_and_limits_rollback_together_on_storage_failure(tmp_path):
    app = create_app(tmp_path)
    store = Store(tmp_path / "pilot.sqlite3")
    with store.connection() as db:
        db.execute("""CREATE TRIGGER fail_model_save BEFORE INSERT ON records
            WHEN NEW.key='model/gpt' BEGIN SELECT RAISE(ABORT,'test error'); END""")
    with TestClient(
        app, base_url="http://localhost", raise_server_exceptions=False
    ) as c:
        before = c.get("/api/bootstrap").json()
        c.headers["x-rp-token"] = before["token"]
        r = c.post(
            "/api/models/gpt",
            json={"model": "gpt-5-mini", "api_key": "dummy-key", "max_tokens": 1024},
        )
        assert r.status_code == 500
        assert store.get("config", "limits/gpt") is None
        assert before["providers"] == c.get("/api/bootstrap").json()["providers"]
        assert events(tmp_path)[0]["status"] == 500
        assert "dummy-key" not in str(events(tmp_path))


def test_summary_preserves_supported_efforts_and_budget_stop(tmp_path):
    for effort in (
        "none",
        "minimal",
        "enabled",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ):
        assert summary(
            {
                "team": [
                    {"model": "gpt", "reasoning_effort": effort, "specialty": "hidden"}
                ]
            }
        ) == {"team": [{"model": "gpt", "reasoning_effort": effort}]}
    AuditLog(tmp_path).finished(
        {"id": "unknown", "status": "budget_exhausted", "verified": False}
    )
    assert events(tmp_path)[0]["status"] == "budget_exhausted"


def test_large_eval_result_keeps_only_response_counts(tmp_path, monkeypatch):
    marker = "private-evaluation-data"

    async def fake_eval(root):
        return {"rows": [{"name": "a"}, {"name": "b"}], "notes": marker * 5000}

    monkeypatch.setattr("researchpilot.eval.evaluate", fake_eval)
    with client(tmp_path) as c:
        result = c.post("/api/eval", json={})
        assert result.status_code == 200 and marker in result.text
        rows = events(tmp_path)
        assert rows[0]["response"] == {"row_count": 2}
        assert marker not in str(rows)


def test_approval_result_and_file_text_are_not_logged(tmp_path):
    marker = "分析 sales.csv 并生成报告"
    with client(tmp_path) as c:
        path = start(c, session(c), marker)
        pending = wait(c, path)
        assert pending["approval"]
        denied = c.post(
            path + "/approve", json={"id": pending["approval"]["id"], "allow": False}
        )
        assert denied.is_success and marker in denied.text
        assert not wait(c, path)["verified"]
    rows = events(tmp_path)
    assert marker not in str(rows) and "report.md" not in str(rows)
    approval = next(row for row in rows if row.get("operation") == "approve")
    assert approval["params"]["allow"] is False
    assert approval["response"]["id"] == pending["id"]


def test_invalid_foreign_id_is_not_retained_on_rejection(tmp_path):
    example = "b" * 12 + "4aaa8" + "c" * 15
    with client(tmp_path) as c:
        assert (
            c.post(f"/api/projects/{example}/sessions", json={"name": "s"}).status_code
            == 404
        )
        assert example not in str(events(tmp_path))
