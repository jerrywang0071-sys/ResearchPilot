"""One workbench conversation using four distinct cloud credentials."""

from collections import Counter
import json

import httpx

from test_adapters import anthropic_message, openai_message
from test_api import client, session, start
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401
from test_team_runtime import neutral_reviews, poll


MEMBERS = {
    "claude": ("claude-sonnet-5-5", "high", "https://api.anthropic.com/v1/messages"),
    "kimi": ("kimi-k3.1-pro", "high", "https://api.moonshot.cn/v1/chat/completions"),
    "gemini": (
        "gemini-4-carbon",
        "medium",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    ),
    "glm": ("glm-5.4", "low", "https://open.bigmodel.cn/api/paas/v4/chat/completions"),
}


def test_four_cloud_members_share_drafts_but_keep_credentials_and_replay_private(
    tmp_path, monkeypatch
):
    keys = {who: f"{SECRET}-{who}" for who in MEMBERS}
    requests = []
    readers = {"kimi", "glm"}
    requested = set()

    async def respond(self, request):
        body = json.loads(request.content)
        history = body["messages"]
        data = json.loads(next(m["content"] for m in history if m["role"] == "user"))
        who, phase = data["self"]["model"], data["phase"]
        requests.append((who, phase, request, body, data))
        if who in readers and phase == "working" and who not in requested:
            # Identical tool IDs across members must not mix private continuations.
            requested.add(who)
            call = dict(
                type="function",
                id="read",
                function=dict(name="read_file", arguments='{"path":"sales.csv"}'),
            )
            reply = openai_message(None, [call], "tool_calls")
            reply["choices"][0]["message"]["reasoning_content"] = "private-round-" + who
            return httpx.Response(200, json=reply)
        scores = {f"t{i}": 99 if key == who else 1 for i, key in enumerate(MEMBERS, 1)}
        value = {
            "proposing": dict(strength=who, proposal="我负责" + who),
            "planning": dict(
                contract="各写一段分析",
                tasks=[
                    dict(title=t, detail="分析数据", files=[])
                    for t in ("概况", "趋势", "地区", "建议")
                ],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason="熟悉这一项", scores=scores),
            "discussing": dict(message="统一数据口径"),
            "responding": dict(reply="同意", decision="agree", scores=scores),
            "working": dict(output="成果" + who, files=[]),
            "reviewing": dict(review="已核对", needs_revision=False),
            "synthesizing": dict(answer="四份成果已汇总"),
        }[phase]
        text = json.dumps(value, ensure_ascii=False)
        if who == "claude":
            reply = anthropic_message([dict(type="text", text=text)], "end_turn")
        else:
            reply = openai_message(text, [], "stop")
        return httpx.Response(200, json=reply)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    with client(tmp_path) as c:
        sample = next(tmp_path.rglob("sales.csv")).read_text(encoding="utf-8")
        sid = session(c)
        team = []
        for who, (name, effort, _) in MEMBERS.items():
            assert c.post(
                f"/api/models/{who}", json=dict(model=name, api_key=keys[who])
            ).is_success
            team.append(
                dict(
                    model=who,
                    model_revision=config(c, who)["revision"],
                    reasoning_effort=effort,
                )
            )
        url = start(c, sid, "分析数据", mode="team", team=team, team_request_limit=None)
        run = poll(c, url)

    seen = Counter()
    replay = {}
    for who, phase, request, body, data in requests:
        model, effort, url = MEMBERS[who]
        assert str(request.url) == url and body["model"] == model
        assert SECRET not in str(body)
        assert sum(v.count(SECRET) for v in request.headers.values()) == 1
        if who == "claude":
            assert request.headers["x-api-key"] == keys[who]
            assert body["output_config"]["effort"] == effort
        else:
            assert request.headers["authorization"] == "Bearer " + keys[who]
            assert body["reasoning_effort"] == effort
        seen[who] += 1
        history = body["messages"]
        if history[-1]["role"] == "tool":
            assert who in readers and phase == "working"
            assistant, result = history[-2:]
            replay[who] = assistant.get("reasoning_content")
            assert assistant["tool_calls"][0]["id"] == result["tool_call_id"] == "read"
            output = json.loads(result["content"])["output"]
            assert output.splitlines() == sample.splitlines()
            assert str(body).count("private-round-") <= 1
        else:
            assert "private-round-" not in str(body)
            if who in readers and phase == "working":
                assert any(t["function"]["name"] == "read_file" for t in body["tools"])
        if phase == "reviewing":
            peer = data["peer"]
            assert peer["model"] != who and peer["output"] == "成果" + peer["model"]
        if phase == "synthesizing":
            assert who == "claude"
            assert {d["model"]: d["output"] for d in data["deliverables"]} == {
                key: "成果" + key for key in MEMBERS
            }
    assert run["status"] == "completed", run["answer"]
    assert run["answer"] == "四份成果已汇总" and len(run["discussion"]) == 8
    assert seen == {"claude": 9, "kimi": 8, "gemini": 7, "glm": 8}
    assert Counter(w for w, p, *_ in requests if p == "peer_scoring") == Counter(
        MEMBERS.keys()
    )
    assert run["model_calls"] == len(requests) and run["tool_calls"] == 2
    assert SECRET not in str(run) and "private-round-" not in str(run)

    with client(tmp_path) as c:
        assert c.get(f"/api/sessions/{sid}/runs").json() == [run]
    assert replay == {who: "private-round-" + who for who in readers}
