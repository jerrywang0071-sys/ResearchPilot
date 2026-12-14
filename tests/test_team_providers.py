"""Three different wire formats sharing the same workbench conversation."""

import asyncio
from collections import Counter
import json

import httpx
import pytest

from test_api import client, session, start
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401
from test_team_runtime import neutral_reviews, poll


@pytest.mark.parametrize("read_rounds", [1, 2])
def test_three_cloud_models_discuss_and_see_peer_drafts(
    tmp_path, monkeypatch, read_rounds
):
    members = {
        "gpt": ("gpt-6.3-astra", "max", "/v1/responses"),
        "gemini": ("gemini-4-neon", "medium", "/v1beta/openai/chat/completions"),
        "deepseek": ("deepseek-v4-pro", "high", "/chat/completions"),
    }
    seen = Counter()
    active = peak = 0
    all_working = asyncio.Event()
    deep_work = []

    def tool_round(*calls):
        msg = dict(
            role="assistant",
            content="",
            tool_calls=[
                dict(
                    id=key,
                    type="function",
                    function=dict(name=name, arguments=json.dumps(args)),
                )
                for key, name, args in calls
            ],
            reasoning_content="tool-round-marker",
        )
        return httpx.Response(
            200, json=dict(choices=[dict(message=msg, finish_reason="tool_calls")])
        )

    async def request(self, request):
        nonlocal active, peak
        body = json.loads(request.content)
        history = body.get("input") or body["messages"]
        data = json.loads(next(m["content"] for m in history if m["role"] == "user"))
        who, phase = data["self"]["model"], data["phase"]
        name, level, path = members[who]
        assert body["model"] == name and request.url.path == path
        assert SECRET not in str(body)
        if who == "deepseek":
            assert body["response_format"] == {"type": "json_object"}
            assert "JSON" in history[0]["content"]
        else:
            assert "response_format" not in body
        if who == "gpt":
            assert not body["store"] and body["reasoning"]["effort"] == level
        else:
            assert body["reasoning_effort"] == level
            if who == "deepseek":
                assert body["thinking"] == {"type": "enabled"}
        seen[who] += 1
        if who == "deepseek" and phase == "working":
            deep_work.append(body)
            if len(deep_work) <= 2:
                assert {t["function"]["name"] for t in body["tools"]} == {
                    "list_files",
                    "read_file",
                }
            if len(deep_work) == 1:
                calls = [("list", "list_files", {})]
                if read_rounds == 2:
                    calls.append(("first", "read_file", {"path": "a.txt"}))
                return tool_round(*calls)
            if len(deep_work) == 2:
                assert json.loads(history[-1]["content"])["ok"]
                assert history[2]["reasoning_content"] == "tool-round-marker"
                if read_rounds == 2:
                    return tool_round(("second", "read_file", {"path": "b.txt"}))
            elif body.get("tools"):
                # A model that keeps exploring while tools are advertised.
                return tool_round(("again", "list_files", {}))
        if phase == "working":
            active += 1
            peak = max(peak, active)
            if active == 3:
                all_working.set()
            try:
                await asyncio.wait_for(all_working.wait(), timeout=5)
            finally:
                active -= 1
            assert len(data["discussion"]) == 6
            assert any(x.get("decision") == "counter" for x in data["discussion"])
        if phase == "responding":
            assert data["incoming"]["to"] == who
            assert data["incoming"]["text"] == "提议给" + who
        if phase == "reviewing":
            peer = data["peer"]
            assert peer["model"] != who
            assert peer["output"] == "成果" + peer["model"]
        if phase == "synthesizing":
            assert {x["model"] for x in data["deliverables"]} == set(members)
        scores = {f"t{i}": 99 if key == who else 1 for i, key in enumerate(members, 1)}
        value = {
            "proposing": dict(strength=who, proposal="我负责" + who),
            "planning": dict(
                contract="分别交付三段文字",
                tasks=[
                    dict(title=t, detail="说明") for t in ("计划", "知识卡", "测验")
                ],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason="熟悉这一项", scores=scores),
            "discussing": dict(
                message="提议给" + data.get("peer", {}).get("model", "")
            ),
            "responding": dict(
                reply="另提方案，保留分工", decision="counter", scores=scores
            ),
            "working": dict(output="成果" + who, files=[]),
            "reviewing": dict(review="互审完成", needs_revision=False),
            "synthesizing": dict(answer="三份成果已汇总"),
        }[phase]
        text = json.dumps(value, ensure_ascii=False)
        if who == "gpt":
            item = dict(
                type="message",
                role="assistant",
                content=[dict(type="output_text", text=text)],
            )
            return httpx.Response(200, json=dict(status="completed", output=[item]))
        message = dict(role="assistant", content=text)
        return httpx.Response(
            200, json=dict(choices=[dict(message=message, finish_reason="stop")])
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", request)
    with client(tmp_path / "workbench") as c:
        team = []
        for key, (name, effort, _) in members.items():
            assert c.post(
                "/api/models/" + key, json=dict(model=name, api_key=SECRET)
            ).is_success
            team.append(
                dict(
                    model=key,
                    model_revision=config(c, key)["revision"],
                    reasoning_effort=effort,
                )
            )
        if read_rounds == 2:
            root = tmp_path / "project"
            root.mkdir()
            (root / "a.txt").write_text("甲", encoding="utf-8")
            (root / "b.txt").write_text("乙", encoding="utf-8")
            pid = c.post("/api/projects/import", json={"path": str(root)}).json()["id"]
            sid = c.post(f"/api/projects/{pid}/sessions", json={"name": "s"}).json()[
                "id"
            ]
        else:
            sid = session(c)
        # Two peers still have tool-capable requests in flight when DeepSeek
        # asks to read. Leave two extra read rounds for the latter.
        opts = {"team_request_limit": 30 if read_rounds == 2 else None}
        r = poll(c, start(c, sid, "学习系统", mode="team", team=team, **opts))
        assert r["status"] == "completed", r["answer"]
        assert r["team_budget"] == opts.get("team_request_limit")
        assert peak == 3 and r["model_calls"] == 23 + read_rounds
        assert seen == {"gpt": 9, "gemini": 7, "deepseek": 7 + read_rounds}
        assert all(len(m["peer_reviews"]) == 2 for m in r["team"])
        assert r["tool_calls"] == (1 if read_rounds == 1 else 3)
        assert "tool-round-marker" not in str(r)
        if read_rounds == 2:
            first, _, final = deep_work
            assert not final.get("tools") and "tool-round-marker" not in str(final)
            assert "reasoning_content" not in str(final)
            assert [m["role"] for m in final["messages"]] == ["system", "user"]
            original = json.loads(first["messages"][1]["content"])
            delivery = json.loads(final["messages"][1]["content"])
            results = delivery.pop("read_results")
            assert delivery == original
            assert results == [
                dict(
                    call_id="list",
                    name="list_files",
                    arguments={},
                    ok=True,
                    output=["a.txt", "b.txt"],
                    error=None,
                ),
                dict(
                    call_id="first",
                    name="read_file",
                    arguments={"path": "a.txt"},
                    ok=True,
                    output="甲",
                    error=None,
                ),
                dict(
                    call_id="second",
                    name="read_file",
                    arguments={"path": "b.txt"},
                    ok=True,
                    output="乙",
                    error=None,
                ),
            ]
        assert r["answer"] == "三份成果已汇总" and not r["verified"]
        assert SECRET not in str(r)
