"""Regression checks for team file handoff and an explicit continuation."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from researchpilot.models.adapters import ModelCapabilities
from researchpilot.execution.files import WorkspaceFiles
from researchpilot.storage import Store
from researchpilot.team.config import continuation_goal
from researchpilot.team.turn import (
    StageFormatError,
    TeamError,
    call,
    local_schema,
    validate,
)
from test_model_limits import response
from fastapi import HTTPException
from test_api import client, session, start
from test_cloud_settings import clear_cloud  # noqa: F401
from test_team_runtime import exchange, poll, setup  # noqa: F401


def test_plan_distinguishes_legacy_omission_from_text_only_or_invalid_manifest():
    task = dict(title="交付", detail="按分工执行")
    plan = dict(contract="约定", tasks=[task, task | dict(files=[])])
    assert validate("planning", plan) == plan
    plan["tasks"][1]["files"] = None
    with pytest.raises(StageFormatError):
        validate("planning", plan)
    schema = local_schema("planning", 2)["schema"]["$defs"]["Task"]
    assert "files" in schema["required"]
    assert schema["properties"]["files"]["type"] == "array"


def test_delivery_diagnostics_do_not_quote_untrusted_response():
    with pytest.raises(StageFormatError, match="空白内容"):
        validate("working", " \n ")
    with pytest.raises(StageFormatError, match="第 2 行第 1 列") as err:
        validate("working", '{"output":"勿记录",\ninvalid}')
    assert "勿记录" not in str(err.value)


@pytest.mark.parametrize(
    "barrier",
    [
        dict(status="cancelled"),
        dict(status="inconclusive"),
        dict(mode="agent"),
        dict(pending_effects=["unresolved"]),
        dict(artifacts=[dict(status="saved")]),
        dict(demo=True),
    ],
)
def test_no_resume_across_unrelated_or_uncertain_runs(barrier):
    failed = dict(mode="team", status="failed", goal="一份旧目标")
    with pytest.raises(HTTPException) as err:
        continuation_goal("继续", [failed, failed | barrier])
    assert err.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "broken",
        "empty_manifest",
        "empty_response",
        "last_call",
        "already_retried",
        "revision_only",
        "malformed_twice",
        "gateway",
        "external",
        "cutoff",
        "unsafe",
        "after_read",
    ],
)
async def test_only_embedded_qwen_can_regenerate_a_bad_delivery_without_tools(
    tmp_path, case
):
    seen = []
    text = '{"output":"草稿","files":[{"path":"README.md","content":"不应转发","extra":[]}}'
    good = dict(output="说明", files=[dict(path="README.md", content="一\n二\n三")])

    def result(obj):
        return json.dumps(obj, ensure_ascii=False)

    async def mock(request):
        assert (request.url.scheme, request.url.host, request.url.port) == (
            ("https", "model.invalid", None)
            if case == "external"
            else ("http", "127.0.0.1", 18888)
        )
        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if case == "after_read" and len(seen) == 1:
            return httpx.Response(
                200,
                json=dict(
                    role="assistant",
                    stop_reason="tool_use",
                    content=[
                        dict(type="tool_use", id="t", name="list_files", input={})
                    ],
                ),
            )
        if request.url.path == "/v1/messages":
            output = text
            if case == "empty_manifest":
                output = result(dict(output="已生成", files=[]))
            if case == "empty_response":
                output = ""
            if case == "revision_only" and len(seen) == 1:
                output = result(good)
            if case == "unsafe":
                output = result(
                    dict(output="已生成", files=[dict(path="../x", content="bad")])
                )
            payload = response("custom-anthropic", output)
            if case == "cutoff":
                payload["stop_reason"] = "max_tokens"
        else:
            payload = response(
                "openai", text if case == "malformed_twice" else result(good)
            )
        return httpx.Response(200, json=payload)

    profile = dict(
        protocol="anthropic",
        model="qwen3-0.6b",
        api_key="test-only",
        base_url="https://model.invalid"
        if case == "external"
        else "http://127.0.0.1:18888",
        capabilities=ModelCapabilities(local_delivery_retry=case != "gateway"),
        transport=httpx.MockTransport(mock),
    )
    member = dict(
        model="anthropic",
        name="qwen",
        calls=0,
        reasoning_effort=None,
        expected_files=["README.md"],
    )
    record = dict(
        team=[{}, member],
        model_calls=0,
        tool_calls=0,
        team_budget=1 if case == "last_call" else 20,
        permission="read_only",
        demo=False,
        snapshots=[],
    )
    events = []
    job = SimpleNamespace(
        models={"anthropic": profile},
        run=record,
        root=tmp_path,
        previous=[],
        context="",
        team_files=WorkspaceFiles(tmp_path),
        plugins=SimpleNamespace(active=lambda k: True),
        audit=lambda *args: None,
        event=lambda kind, **kw: events.append((kind, kw)),
    )
    data = dict(
        phase="working", task="说明", goal="学习系统", expected_files=["README.md"]
    )
    turn = call(job, member, "working", data, asyncio.Lock())
    if case in ("broken", "empty_manifest", "already_retried", "revision_only"):
        assert await turn == good
    else:
        with pytest.raises(TeamError):
            await turn
    revising = case in ("already_retried", "revision_only")
    if revising:
        revision = call(
            job, member, "revising", data | dict(phase="revising"), asyncio.Lock()
        )
        if case == "already_retried":
            with pytest.raises(StageFormatError):
                await revision
        else:
            assert await revision == good
    retry = revising or case in ("broken", "empty_manifest", "malformed_twice")
    assert (
        len(seen)
        == len(record["snapshots"])
        == record["model_calls"]
        == member["calls"]
        == (3 if revising else 2 if retry or case == "after_read" else 1)
    )
    assert seen[0][0] == "/v1/messages"
    assert bool(seen[0][1].get("tools")) == (case != "last_call")
    assert profile["protocol"] == "anthropic"
    if retry:
        [(endpoint, body)] = [row for row in seen if row[0] == "/v1/chat/completions"]
        assert endpoint == "/v1/chat/completions" and "tools" not in body
        assert body["model"] == "qwen3-0.6b"
        schema = body["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["files"]["minItems"] == 1
        assert schema["$defs"]["File"]["properties"]["path"]["enum"] == ["README.md"]
        assert member["delivery_notice"] and any(
            k == "team.delivery_retry" for k, _ in events
        )
    assert "不应转发" not in str((record, events, seen))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("phase", ["working", "revising"])
def test_delivery_requires_nonblank_files_or_an_explicit_text_result(phase):
    for value in (
        dict(output="缺少文件清单"),
        dict(output="完成", files=[dict(path="note.md", content=" \n\t")]),
        dict(output="完成", files=[dict(path="note.md", content="\ufeff \t\u200b")]),
    ):
        with pytest.raises(StageFormatError):
            validate(phase, json.dumps(value))
    for files in ([], [dict(path="note.md", content='  首行\r\n  "第二行"\n')]):
        value = dict(output="文字交付", files=files)
        assert validate(phase, json.dumps(value)) == value


def test_continue_after_failed_team_does_not_lose_goal(tmp_path, exchange):  # noqa: F811
    goal = "设计一个学习系统"
    with client(tmp_path) as c:
        sid = session(c)
        team = setup(c)
        exchange.bad_stage = "working"
        failed = poll(c, start(c, sid, goal, mode="team", team=team))
        assert failed["status"] == "failed" and not failed["artifacts"]
        # An older version may already have failed on a bare "continue".
        store = Store(tmp_path / "pilot.sqlite3")
        store.put(
            "runs",
            "older",
            failed | dict(id="older", goal="继续", answer="旧错误勿转发"),
        )
        exchange.bad_stage = None
        exchange.seen.clear()
        run = poll(
            c, start(c, sid, "继续", mode="team", team=team, permission="read_only")
        )
        assert run["status"] == "completed"
        assert run["goal"] == "继续" and run["continuation_goal"] == goal
        assert len(exchange.seen) == run["model_calls"] == 17
        assert all(data["goal"] == goal for _, _, data, _ in exchange.seen)
        assert all("旧错误勿转发" not in str(body) for *_, body in exchange.seen)
        assert all(f["status"] == "read_only" for f in run["artifacts"])
        assert c.get("/api/runs/" + failed["id"]).json() == failed
        new_sid = session(c)
        before = len(exchange.seen)
        result = c.post(
            f"/api/sessions/{new_sid}/runs",
            json=dict(goal="继续", mode="team", team=team),
        )
        assert result.status_code == 422 and len(exchange.seen) == before
        assert c.get(f"/api/sessions/{new_sid}/runs").json() == []
        exchange.seen.clear()
        more = "继续做新的项目"
        other = poll(
            c, start(c, sid, more, mode="team", team=team, permission="read_only")
        )
        assert "continuation_goal" not in other
        assert all(data["goal"] == more for _, _, data, _ in exchange.seen)
