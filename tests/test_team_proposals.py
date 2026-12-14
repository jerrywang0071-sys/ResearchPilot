"""A rejected self-introduction must not speak for a member or cancel its work."""

from collections import Counter
import json

import httpx
import pytest

from researchpilot.team.matching import assign
from researchpilot.team.turn import StageFormatError, _local_focus, validate
from test_api import client, session, start
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401
from test_model_limits import response
from test_team_runtime import neutral_reviews, poll


def test_short_output_member_cannot_displace_a_capable_worker_on_a_large_task():
    members = ["gpt", "deepseek", "anthropic"]
    tasks = ["report", "page", "card"]
    scores = {
        m: dict(zip(tasks, row, strict=True))
        for m, row in zip(
            members, [(92, 98, 100), (90, 62, 85), (100, 100, 100)], strict=True
        )
    }
    assert assign(members, tasks, scores)["anthropic"] == "page"
    budgets = dict(gpt=32768, deepseek=32768, anthropic=1024)
    estimates = dict(report=4500, page=7500, card=700)
    assert assign(
        members, tasks, scores, capacities=budgets, estimates=estimates
    ) == dict(gpt="page", deepseek="report", anthropic="card")
    assert assign(members, tasks, scores, capacities=budgets, estimates={}) == assign(
        members, tasks, scores
    )
    estimates["card"] = 1500
    assert (
        assign(members, tasks, scores, capacities=budgets, estimates=estimates)[
            "anthropic"
        ]
        == "card"
    )
    for estimates in [
        dict(report=4500, page=7500),
        dict(report=4500, page=36000, card=1500),
    ]:
        assert (
            assign(members, tasks, scores, capacities=budgets, estimates=estimates)[
                "anthropic"
            ]
            == "card"
        )


@pytest.mark.parametrize(
    "phase,value",
    [
        ("working", dict(output="实际成果或使用说明", files=[])),
        ("revising", dict(output="修订后的成果和变更", files=[])),
        (
            "working",
            dict(output="说明", files=[dict(path="说明.md", content="完整正文")]),
        ),
        ("discussing", dict(message="你对这位伙伴的具体建议或问题")),
    ],
)
def test_example_values_are_not_actual_work(phase, value):
    with pytest.raises(StageFormatError, match="示例"):
        validate(phase, value)


def test_local_work_does_not_replay_prior_deliveries_or_mutate_the_shared_record():
    shared = dict(
        previous=[dict(answer="old delivery")],
        discussion=[dict(to="anthropic", text="direct"), dict(to="gpt", text="other")],
        contract="same contract",
        task="short card",
        expected_files=[],
        goal="continue",
    )
    work = _local_focus(shared, "working", "anthropic")
    assert "previous" not in work and work["discussion"] == [shared["discussion"][0]]
    for name in ("task", "goal", "contract", "expected_files"):
        assert work[name] == shared[name]
    assert (
        len(shared["discussion"]) == 2
        and shared["previous"][0]["answer"] == "old delivery"
    )
    data = shared | dict(
        incoming=dict(text="question"),
        members=[dict(model="gpt", scores={"t1": 12}, proposal="detail")],
    )
    reply = _local_focus(data, "responding", "anthropic")
    assert (
        reply["incoming"] == data["incoming"]
        and reply["discussion"] == shared["discussion"]
    )
    assert reply["members"] == [dict(model="gpt", scores={"t1": 12})]
    assert data["members"][0]["proposal"] == "detail"


def test_output_estimate_is_optional_and_cannot_change_a_member_budget():
    payload = dict(
        contract="约定",
        tasks=[
            dict(title="小", detail="卡片", estimated_tokens=500),
            dict(title="大", detail="页面"),
        ],
    )
    assert validate("planning", payload) == payload
    for bad in (0, -1, True, "1000", None):
        payload["tasks"][0]["estimated_tokens"] = bad
        with pytest.raises(StageFormatError):
            validate("planning", payload)


@pytest.mark.parametrize(
    "patch,expected",
    [
        ({"strength": "长" * 301}, "300"),
        ({"proposal": "长" * 2001}, "2000"),
        ({"strength": ["private-bad"]}, "字符串"),
        ({"strength": " "}, "不能为空"),
        ({"private-bad": "unsupported"}, "多余字段"),
    ],
)
def test_proposal_diagnostics_only_use_public_field_names(patch, expected):
    with pytest.raises(StageFormatError) as e:
        validate("proposing", {"strength": "优势", "proposal": "工作", **patch})
    assert expected in str(e.value) and "private-bad" not in str(e.value)
    assert "长" not in str(e.value)
    assert (
        validate("proposing", dict(strength="a" * 300, proposal="b" * 2000))["strength"]
        == "a" * 300
    )


@pytest.mark.parametrize(
    "bad", ["too_long", "missing", "wrong_type", "empty", "all", "cutoff", "auth"]
)
def test_three_member_proposals_and_continuation(
    tmp_path, monkeypatch, bad, local_protocols
):
    seen = Counter()
    active = ("gpt", "deepseek", "anthropic")
    bad_members = set(active) if bad == "all" else {"deepseek"}
    logs = []

    async def send(self, request):
        body = json.loads(request.content)
        messages = body.get("input") or body["messages"]
        data = json.loads(messages[-1]["content"])
        name, phase = data["self"]["model"], data["phase"]
        seen[phase, name] += 1
        logs.append(body)
        if name == "deepseek":
            assert (
                body["thinking"] == {"type": "enabled"}
                and body["reasoning_effort"] == "high"
            )
        if name == "gpt":
            assert body["reasoning"]["effort"] == "high"
        scores = {f"t{i}": 90 if name == k else 10 for i, k in enumerate(active, 1)}
        obj = {
            "proposing": dict(strength="熟悉文档", proposal="我做" + name),
            "planning": dict(
                contract="分开交付",
                tasks=[dict(title=n, detail="分析", files=[]) for n in active],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason="能力匹配", scores=scores),
            "discussing": dict(message="请核对交付边界"),
            "responding": dict(reply="同意", decision="agree", scores=scores),
            "working": dict(output="交付" + name, files=[]),
            "reviewing": dict(review="已审", needs_revision=False),
            "synthesizing": dict(answer="三人交付已汇总"),
        }[phase]
        if phase == "proposing" and name in bad_members and seen[phase, name] == 2:
            if bad == "auth":
                return httpx.Response(401)
            marker = "private-bad"
            obj = {"strength": marker + "字" * 301, "proposal": marker}
            if bad == "missing":
                obj = {"proposal": marker}
            if bad == "wrong_type":
                obj = {"strength": marker, "proposal": [marker]}
        text = json.dumps(obj, ensure_ascii=False)
        if (
            phase == "proposing"
            and name in bad_members
            and seen[phase, name] == 2
            and bad == "empty"
        ):
            text = "   "
        wire = response("custom-anthropic" if name == "anthropic" else name, text)
        if phase == "planning" and seen[phase, name] == 1:
            wire = {"error": {"message": "synthetic rejection"}}
            return httpx.Response(400, json=wire)
        if (
            phase == "proposing"
            and name == "deepseek"
            and bad == "cutoff"
            and seen[phase, name] == 2
        ):
            wire["choices"][0]["finish_reason"] = "length"
        return httpx.Response(200, json=wire)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with client(tmp_path) as c:
        sid = session(c)
        team = []
        for name, alias in [("gpt", "gpt-6.3-astra"), ("deepseek", "deepseek-flash")]:
            assert c.post(
                f"/api/models/{name}", json={"model": alias, "api_key": SECRET}
            ).is_success
            team.append(
                dict(
                    model=name,
                    model_revision=config(c, name)["revision"],
                    reasoning_effort="high",
                )
            )
        team.append(dict(model="anthropic"))
        args = dict(mode="team", team=team, team_request_limit=None)
        assert poll(c, start(c, sid, "完成学习系统", **args))["status"] == "failed"
        logs.clear()
        run = poll(c, start(c, sid, "继续", **args))
        assert run["continuation_goal"] == "完成学习系统"
        assert "private-bad" not in str((logs, run))
        if bad in ("auth", "cutoff"):
            assert run["status"] == "failed" and run["model_calls"] == 3
            assert seen["planning", "gpt"] == 1
            assert "proposal_notice" not in run["team"][1]
            return
        assert run["status"] == "completed", run["answer"]
        assert run["model_calls"] == 23 and len(run["discussion"]) == 6
        assert all(seen["peer_scoring", k] == 1 for k in active)
        assert len(
            [e for e in run["events"] if e["kind"] == "team.proposal_skipped"]
        ) == len(bad_members)
        for m in run["team"]:
            assert m["output"] == "交付" + m["model"]
            if m["model"] in bad_members:
                assert (
                    "strength" not in m
                    and "proposal" not in m
                    and "跳过" in m["proposal_notice"]
                )
            else:
                assert "proposal_notice" not in m
        assert all(seen["proposing", k] == 2 for k in active)
        for body in logs:
            messages = body.get("input") or body["messages"]
            data = json.loads(messages[-1]["content"])
            if data["phase"] == "planning":
                for m in data["members"]:
                    assert ("proposal" in m) == (m["model"] not in bad_members)
    with client(tmp_path) as c:
        assert c.get(f"/api/sessions/{sid}/runs").json()[-1] == run
