"""Failure, compaction and mixed-window review through the workspace and API."""

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from researchpilot.api.app import create_app
from researchpilot.context import ContextProvider
from researchpilot.core.contracts import Message, ModelResponse, ToolCall
from researchpilot.models.adapters import ModelCapabilities
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.team.turn import fit_prompt
from test_api import client, session, start
from test_cloud_settings import clear_cloud  # noqa: F401
from test_model_limits import response, save
from test_team_runtime import neutral_reviews, poll


@pytest.mark.asyncio
async def test_compact_prepared_team_prompt_and_show_savings_in_inspector():
    full = dict(
        goal="保留整个目标",
        contract="保留共同约定",
        discussion=[dict(text="商量具体要求" * 230) for _ in range(7)],
        previous=[dict(goal="较早的问题", answer="回答" * 400)],
        task="本次任务",
    )
    fake = ScriptedFakeProvider([ModelResponse(content="done")])
    ctx = ContextProvider(fake, system="团队工作", limit=8192, reserve=1024)
    prompt = fit_prompt(full, ctx, [])
    await ctx.complete([Message(role="user", content=prompt)], [])
    snap = ctx.snapshots[0]
    sent = json.loads(snap["messages"][-1]["content"])
    assert "abridged" in sent and "previous" not in sent
    assert all(sent[k] == full[k] for k in ["goal", "contract", "task"])
    assert (
        snap["compressed"] and snap["compression_notes"] and snap["removed_groups"] == 0
    )
    assert snap["before_tokens"] > 7168 >= snap["estimated_tokens"]
    assert len(full["discussion"][0]["text"]) > 1000


@pytest.mark.asyncio
async def test_latest_tool_result_triggers_second_fit_without_losing_the_pair():
    fake = ScriptedFakeProvider([ModelResponse(content="done")])
    ctx = ContextProvider(fake, system="系统规则", limit=8192, reserve=1024)
    tools = [dict(name="read", description="读取文件")]
    content = "最近一份资料" * 250
    prompt = fit_prompt(
        dict(
            goal="阅读内容", contract="保持接口", previous=[{"answer": "早期" * 2970}]
        ),
        ctx,
        tools,
    )
    assert "abridged" not in prompt
    await ctx.complete(
        [
            Message(role="user", content=prompt),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="x", name="read", arguments={})],
            ),
            Message(role="tool", content=content, tool_call_id="x"),
        ],
        tools,
    )
    s = ctx.snapshots[-1]
    assert s["compressed"] and s["before_tokens"] > 7168 >= s["estimated_tokens"]
    assert "工具返回" in s["compression_notes"][0]
    assert s["messages"][-1]["content"] == content
    assert "previous" not in json.loads(s["messages"][1]["content"])
    assert s["messages"][-2]["tool_calls"][0]["id"] == "x"


def test_team_tuning_preserves_model_and_invalidates_other_tabs(tmp_path):
    with client(tmp_path) as c:
        member = save(c, "deepseek")
        path = "/api/models/deepseek/limits"
        update = dict(model_revision=member["model_revision"], max_tokens=65536)
        response = c.post(path, json=update)
        assert (
            response.is_success
            and response.json()["revision"] != member["model_revision"]
        )
        assert c.post(path, json=update).status_code == 409
        boot = c.get("/api/bootstrap").json()
        m = next(m for m in boot["models"] if m["id"] == "deepseek")
        assert m["max_tokens"] == 65536 and m["context_window"] == 1048576


def test_custom_smaller_window_after_restart_can_be_fixed(tmp_path):
    def app(window):
        profile = dict(
            model="small",
            protocol="openai",
            base_url="https://gateway.invalid",
            capabilities=ModelCapabilities(context_window=window),
        )
        return TestClient(
            create_app(tmp_path, models={"custom": profile}),
            base_url="http://127.0.0.1:9070",
        )

    path = "/api/models/custom/limits"
    with app(8192) as c:
        c.headers["x-rp-token"] = c.get("/api/bootstrap").json()["token"]
        assert c.post(path, json={"max_tokens": 6144}).is_success
    with app(2048) as c:
        boot = c.get("/api/bootstrap").json()
        c.headers["x-rp-token"] = boot["token"]
        assert boot["custom_providers"][0]["invalid_budget"]
        assert "custom" not in {m["id"] for m in boot["models"]}
        assert c.post(path, json={"max_tokens": None}).is_success
        models = c.get("/api/bootstrap").json()["models"]
        assert next(m for m in models if m["id"] == "custom")["max_tokens"] == 1024


@pytest.mark.parametrize("allow_large", [True, False])
def test_large_course_file_is_reviewed_uncut_or_rejected_before_review(
    tmp_path, monkeypatch, allow_large, local_protocols
):
    reviewers = {}
    long_file = (
        "const lessons=" + json.dumps(["题目" * 13000], ensure_ascii=False) + ";"
    )
    expected = ["gpt", "deepseek", "openai"] if allow_large else ["gpt", "openai"]

    async def respond(self, req):
        payload = json.loads(req.content)
        data = json.loads((payload.get("input") or payload["messages"])[-1]["content"])
        k = data["self"]["model"]
        phase = data["phase"]
        if phase == "reviewing":
            author = data["peer"]["model"]
            assert k != author
            reviewers[author] = k
            if author == "gpt":
                assert data["peer"]["files"][0]["content"] == long_file
        scores = {
            f"t{i}": 100 if model == k else 10 for i, model in enumerate(expected, 1)
        }
        reply = {
            "proposing": dict(strength=k, proposal=k),
            "planning": dict(
                contract="使用统一格式",
                tasks=[dict(title=v, detail="单独交付") for v in expected],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason="熟悉", scores=scores),
            "discussing": dict(message="提议"),
            "responding": dict(reply="接受", decision="agree", scores=scores),
            "working": dict(
                output="完成",
                files=[dict(path="courses.js", content=long_file)]
                if k == "gpt"
                else [],
            ),
            "reviewing": dict(review="核对完成", needs_revision=False),
            "synthesizing": dict(answer="交付"),
        }[phase]
        return httpx.Response(200, json=response(k, json.dumps(reply)))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        members = [save(c, k) if k != "openai" else dict(model=k) for k in expected]
        r = poll(
            c,
            start(
                c,
                session(c),
                "做学习系统",
                mode="team",
                team=members,
                permission="read_only",
            ),
        )
        if allow_large:
            assert r["status"] == "completed", r["answer"]
            assert reviewers == {
                "gpt": "deepseek",
                "deepseek": "gpt",
                "openai": "deepseek",
            }
            assert r["model_calls"] == 23
            assert r["artifacts"][0]["content"] == long_file
            assert any(e["kind"] == "team.review_reassigned" for e in r["events"])
        else:
            assert not reviewers and r["status"] == "failed"
            assert "完整草稿" in r["answer"] and "上下文" in r["answer"]
        assert not list(tmp_path.rglob("courses.js"))


def test_deepseek_high_truncation_reports_actual_usage_and_does_not_retry(
    tmp_path, monkeypatch
):
    calls = []

    async def respond(self, req):
        payload = json.loads(req.content)
        calls.append(payload)
        if payload["model"] != "deepseek-flash":
            await asyncio.sleep(2)
            return httpx.Response(
                200, json=response("gpt", '{"strength":"交付","proposal":"设计"}')
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    dict(
                        finish_reason="length",
                        message=dict(role="assistant", content="partial-draft"),
                    )
                ],
                "usage": dict(prompt_tokens=3975, completion_tokens=4096),
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        members = [
            save(c, "deepseek", context_window=1048576, max_tokens=4096)
            | dict(reasoning_effort="high"),
            save(c, "gpt"),
        ]
        r = poll(c, start(c, session(c), "搭建课程系统", mode="team", team=members))
        assert r["status"] == "failed" and "partial-draft" not in str(r)
        deep = [p for p in calls if p["model"] == "deepseek-flash"]
        assert (
            len(deep) == 1
            and deep[0]["max_tokens"] == 4096
            and deep[0]["reasoning_effort"] == "high"
        )
        snap = next(s for s in r["snapshots"] if "DeepSeek" in s["member"])
        assert snap["output_limited"] and not snap["compressed"]
        assert (snap["input_tokens"], snap["output_tokens"]) == (3975, 4096)
        assert (snap["budget"], snap["reserved"]) == (1048576, 4096)
        assert all(
            t in r["answer"] for t in ["3,975", "4,096", "1,048,576", "推理强度"]
        )
        assert c.get("/api/stats").json()["output_tokens"] == 4096
