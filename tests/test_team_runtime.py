"""Exercise the live task owner and real tool loop, mocking only the remote HTTP responses."""

import asyncio
import json
import time
from collections import Counter

import httpx
import pytest

from researchpilot.context import ContextProvider
from researchpilot.team.matching import assign
from researchpilot.team.turn import TeamError, fit_prompt, local_schema
from test_api import client, session, start
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401


def neutral_reviews(data):
    """Keep allocation controls independent of the new peer assessments."""
    if data["phase"] != "peer_scoring":
        return None
    tasks = [task["id"] for task in data["tasks"]]
    peers = [peer["id"] for peer in data["peers"]]
    assert tasks == [f"t{i}" for i in range(1, len(tasks) + 1)]
    assert peers == [f"p{i}" for i in range(1, len(tasks))]
    return {
        "reviews": {
            peer: dict(scores=dict.fromkeys(tasks, 50), reason="各项适配度相当")
            for peer in peers
        }
    }


def poll(c, url, pending=False):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        r = c.get(url).json()
        if r["status"] not in ("queued", "running", "awaiting_approval") or (
            pending and r["status"] == "awaiting_approval"
        ):
            return r
        time.sleep(0.035)
    raise AssertionError((r["status"], r.get("phase"), r.get("answer", "")[:60]))


def setup(c):
    ids = []
    for key, name, effort in [
        ("gpt", "gpt-5.4-mini", "low"),
        ("gemini", "gemini-4-neon", "medium"),
    ]:
        assert c.post(
            f"/api/models/{key}", json={"model": name, "api_key": SECRET}
        ).is_success
        ids.append(
            dict(
                model=key,
                model_revision=config(c, key)["revision"],
                reasoning_effort=effort,
                specialty="设计" if key == "gpt" else "教学",
            )
        )
    return ids


class Exchange:
    def __init__(self):
        self.seen = []
        self.active = Counter()
        self.peak = Counter()
        self.stop = False
        self.bad_stage = None
        self.limit = False
        self.read = False
        self.swap = True
        self.task_files = None
        self.delivery_files = {}

    async def respond(self, request):
        payload = json.loads(request.content)
        who = {
            "api.openai.com": "gpt",
            "generativelanguage.googleapis.com": "gemini",
            "127.0.0.1": "openai",
        }[request.url.host]
        messages = payload["messages"]
        prompt = next(m["content"] for m in messages if m["role"] == "user")
        data = json.loads(prompt)
        phase = data["phase"]
        self.seen.append((phase, who, data, payload))
        self.active[phase] += 1
        self.peak[phase] = max(self.peak[phase], self.active[phase])
        try:
            while self.stop and phase == "working":
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.06)
            if self.limit and who == "gemini" and phase == "working":
                return httpx.Response(401, json={"error": SECRET})
        finally:
            self.active[phase] -= 1
        if self.read and phase == "working" and messages[-1]["role"] != "tool":
            return httpx.Response(
                200,
                json={
                    "choices": [
                        dict(
                            finish_reason="tool_calls",
                            message=dict(
                                role="assistant",
                                content=None,
                                tool_calls=[
                                    dict(
                                        type="function",
                                        id="same",
                                        function=dict(
                                            name="read_file",
                                            arguments='{"path":"sales.csv"}',
                                        ),
                                    )
                                ],
                            ),
                        )
                    ]
                },
            )
        peer = data.get("peer", {})
        body = {
            "proposing": dict(strength="优势" + who, proposal="我负责" + who),
            "planning": dict(
                contract="接口约定: index.html 引用 lesson.js",
                tasks=[
                    dict(title="课程", detail="制作题库"),
                    dict(title="界面", detail="展示课程"),
                ],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(
                reason="适合" + who,
                scores={"t1": 95, "t2": 15} if who == "gpt" else {"t1": 99, "t2": 88},
            ),
            "discussing": dict(
                message=("交换课程任务提议" if self.swap else "确认接口") + who
            ),
            "responding": dict(
                reply="同意协调" + who,
                decision="agree",
                scores={"t1": 20, "t2": 98} if who == "gpt" else {"t1": 99, "t2": 1},
            ),
            "working": dict(
                output="作品" + who,
                files=[dict(path=who + ".txt", content="草稿" + who)],
            ),
            "reviewing": dict(
                review="请增加例题" + peer.get("model", ""), needs_revision=who == "gpt"
            ),
            "revising": dict(
                output="已增加例题",
                files=[dict(path=who + ".txt", content="修订" + who)],
            ),
            "synthesizing": dict(answer="汇总两个分工的产物"),
        }[phase]
        if phase == "planning" and self.task_files is not None:
            for task, paths in zip(body["tasks"], self.task_files, strict=True):
                task["files"] = paths
        if (phase, who) in self.delivery_files:
            content = body["files"][0]["content"]
            body["files"] = [
                dict(path=path, content=content)
                for path in self.delivery_files[phase, who]
            ]
        if phase == "responding":
            assert data["incoming"]["to"] == who
            assert len(data["discussion"]) == 2
            if not data["incoming"]["text"].startswith("交换课程任务提议"):
                body["scores"] = data["self"]["scores"]
                body.update(decision="clarify", reply="保持原分工")
            if self.bad_stage == "scores":
                body["scores"] = {"t1": 100}
        if phase == "working" and self.bad_stage == "unsafe":
            body["files"][0]["path"] = "../unsafe.txt"
        txt = (
            "not json"
            if self.bad_stage == phase
            else json.dumps(body, ensure_ascii=False)
        )
        return httpx.Response(
            200,
            json={
                "choices": [
                    dict(
                        finish_reason="stop",
                        message=dict(role="assistant", content=txt),
                    )
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            },
        )


@pytest.fixture
def exchange(monkeypatch):
    fake = Exchange()

    async def dispatch(self, request):
        return await fake.respond(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", dispatch)
    return fake


@pytest.mark.parametrize("limit", [18, 19, 256, 2**53 - 1])
def test_shared_request_limit_reserves_delivery_review_and_summary(
    tmp_path, exchange, limit
):
    with client(tmp_path) as c:
        sid = session(c)
        team = setup(c)
        run = poll(
            c,
            start(
                c,
                sid,
                "学习系统",
                mode="team",
                team=team,
                team_request_limit=limit,
                permission="read_only",
            ),
        )
        assert run["status"] == "completed" and run["team_budget"] == limit
        assert run["model_calls"] == len(exchange.seen) == 17
        work = [body for phase, _, _, body in exchange.seen if phase == "working"]
        assert sum(bool(body.get("tools")) for body in work) == min(limit - 18, 2)
        assert "汇总两个分工的产物" in run["answer"]


def test_invalid_request_limits_start_no_paid_work(tmp_path, exchange):
    with client(tmp_path) as c:
        sid = session(c)
        team = setup(c)
        url = f"/api/sessions/{sid}/runs"
        for value in [0, True, 15, 16, 17, 18.5, "300", 2**53]:
            res = c.post(
                url,
                json=dict(
                    goal="审阅", mode="team", team=team, team_request_limit=value
                ),
            )
            assert res.status_code == 422
        assert (
            c.post(url, json=dict(goal="审阅", team_request_limit=300)).status_code
            == 422
        )
        assert not exchange.seen and c.get(url).json() == []


def test_real_concurrent_self_assignment_review_revision_and_history(
    tmp_path, exchange
):
    with client(tmp_path) as c:
        sid = session(c)
        team = setup(c)
        url = start(
            c, sid, "创建学习平台", mode="team", team=team, permission="read_only"
        )
        r = poll(c, url)
        assert r["status"] == "completed", (r.get("answer"), r.get("team"))
        # An older page promised the 2-person limit and omitted the field.
        assert r["team_budget"] == 20
        assert r["verified"] is False
        assert all(
            exchange.peak[p] == 2
            for p in (
                "proposing",
                "peer_scoring",
                "bidding",
                "discussing",
                "responding",
                "working",
                "reviewing",
            )
        )
        a, b = r["team"]
        assert Counter(w for p, w, *_ in exchange.seen if p == "peer_scoring") == {
            "gpt": 1,
            "gemini": 1,
        }
        assert all(m["peer_scores"] == {"t1": 50, "t2": 50} for m in r["team"])
        initial = {m["model"]: m["initial_scores"] for m in r["team"]}
        assert assign(["gpt", "gemini"], ["t1", "t2"], initial) == {
            "gpt": "t1",
            "gemini": "t2",
        }
        assert [a["task_id"], b["task_id"]] == ["t2", "t1"]
        assert "初评对应「课程」" in r["resolution"]
        assert "界面" in a["task"] and "课程" in b["task"]
        assert "已增加例题" in b["output"]
        assert "汇总" in r["answer"]
        assert all(x["status"] == "read_only" for x in r["artifacts"])
        assert not list(tmp_path.rglob("gemini.txt"))
        assert (
            r["model_calls"]
            == len(exchange.seen)
            == sum(x["calls"] for x in r["team"])
            == 17
        )
        assert len(r["discussion"]) == 4 and a["initial_scores"] != a["scores"]
        assert {s["member"] for s in r["snapshots"]} == {a["name"], b["name"]}
        for phase, who, data, body in exchange.seen:
            assert body["reasoning_effort"] == ("low" if who == "gpt" else "medium")
            assert SECRET not in str(body)
            if phase == "working":
                assert "同意协调" in str(data)
                assert len(data["discussion"]) == 4
                assert data["resolution"] == r["resolution"]
                assert {t["function"]["name"] for t in body["tools"]} == {
                    "read_file",
                    "list_files",
                }
                assert ("界面" if who == "gpt" else "课程") in data["task"]
            if phase == "reviewing":
                assert data["peer"]["model"] != who
                assert data["peer"]["files"][0]["content"].startswith("草稿")
            if phase == "revising":
                assert who == "gemini" and "请增加例题gemini" in str(data)
            if phase == "synthesizing":
                assert "已增加例题" in str(data) and "请增加例题gemini" in str(data)
            if phase == "responding":
                assert data["incoming"]["model"] != who and data["incoming"][
                    "text"
                ].startswith("交换课程任务提议")
        assert SECRET not in str(r)
        assert c.get("/api/stats").json()["input_tokens"] == 170
    with client(tmp_path) as c:
        assert c.get(url).json()["team"] == r["team"]
        assert (
            c.get(f"/api/sessions/{sid}/runs").json()[0]["artifacts"] == r["artifacts"]
        )


def test_same_initial_bids_without_swap_keep_original_allocation(tmp_path, exchange):
    exchange.swap = False
    with client(tmp_path) as c:
        url = start(
            c,
            session(c),
            "创建学习平台",
            mode="team",
            team=setup(c),
            permission="read_only",
        )
        r = poll(c, url)
        assert r["status"] == "completed"
        assert [a["task_id"] for a in r["team"]] == ["t1", "t2"]
        assert "初评对应" not in r["resolution"]
        assert all(m["scores"] == m["initial_scores"] for m in r["team"])
        assert [x["decision"] for x in r["discussion"][2:]] == ["clarify"] * 2


@pytest.mark.parametrize("course", [["lesson.js", "quiz.js"], []])
def test_file_lists_follow_final_assignment_and_revision(tmp_path, exchange, course):
    exchange.task_files = [course, ["index.html"]]
    exchange.delivery_files = {
        ("working", "gpt"): ["index.html"],
        ("working", "gemini"): course,
        ("revising", "gemini"): course[::-1],
    }
    with client(tmp_path) as c:
        url = start(
            c,
            session(c),
            "创建学习平台",
            mode="team",
            team=setup(c),
            permission="read_only",
        )
        run = poll(c, url)
        assert run["status"] == "completed", run["answer"]
        assert [t["files"] for t in run["work_packages"]] == exchange.task_files
        assert [(m["task_id"], m["expected_files"]) for m in run["team"]] == [
            ("t2", ["index.html"]),
            ("t1", course),
        ]
        assert {
            (phase, who): data["expected_files"]
            for phase, who, data, _ in exchange.seen
            if phase in ("working", "revising")
        } == {
            ("working", "gpt"): ["index.html"],
            ("working", "gemini"): course,
            ("revising", "gemini"): course,
        }
        assert {a["path"]: a["content"] for a in run["artifacts"]} == {
            "index.html": "草稿gpt",
            **dict.fromkeys(course, "修订gemini"),
        }
        assert all(a["status"] == "read_only" for a in run["artifacts"])
        assert run["team"][1]["output"] == "已增加例题"
        assert run["model_calls"] == len(exchange.seen) == 17


@pytest.mark.parametrize("phase", ["working", "revising"])
@pytest.mark.parametrize(
    "planned,returned",
    [
        (["lesson.js"], []),
        (["lesson.js", "quiz.js"], ["lesson.js"]),
        (["lesson.js"], ["lesson.js", "extra.js"]),
        (["lesson.js"], ["index.html"]),
        ([], ["lesson.js"]),
    ],
)
def test_file_mismatch_stops_before_publication(
    tmp_path, exchange, phase, planned, returned
):
    exchange.task_files = [planned, ["index.html"]]
    exchange.delivery_files = {
        ("working", "gpt"): ["index.html"],
        ("working", "gemini"): planned,
    }
    exchange.delivery_files[phase, "gemini"] = returned
    with client(tmp_path) as c:
        url = start(c, session(c), "创建学习平台", mode="team", team=setup(c))
        run = poll(c, url, pending=True)
        assert run["status"] == "failed", run["answer"]
        author = run["team"][1]
        assert author["status"] == "failed" and author["expected_files"] == planned
        assert ("交付清单" if returned else "只返回了文字") in author["error"]
        assert [
            data["expected_files"]
            for stage, who, data, _ in exchange.seen
            if stage == phase and who == "gemini"
        ] == [planned]
        assert not any(stage == "synthesizing" for stage, *_ in exchange.seen)
        if phase == "working":
            assert not any(stage == "reviewing" for stage, *_ in exchange.seen)
        assert {
            a["path"]: a["content"] for a in run["artifacts"] if a["model"] == "gemini"
        } == (dict.fromkeys(planned, "草稿gemini") if phase == "revising" else {})
        assert run["tool_calls"] == 0 and run["approval"] is None
        assert all(a["status"] == "draft" for a in run["artifacts"])


@pytest.mark.parametrize(
    "claims", [[["lesson.js"], ["Lesson.JS"]], [["lesson.js", "lesson.js"], []]]
)
def test_duplicate_file_claims_stop_before_bidding(tmp_path, exchange, claims):
    exchange.task_files = claims
    with client(tmp_path) as c:
        url = start(c, session(c), "创建学习平台", mode="team", team=setup(c))
        run = poll(c, url, pending=True)
        assert run["status"] == "failed" and "重复分配" in run["answer"]
        phases = [phase for phase, *_ in exchange.seen]
        assert phases == ["proposing", "proposing", "planning"]
        assert not run["artifacts"] and run["tool_calls"] == 0


def test_short_context_preserves_goal_and_review_material():
    ctx = ContextProvider(None, system="团队", limit=8192, reserve=1024)
    outputs = [
        dict(model=str(i), output="产" * 2500, review="评" * 600) for i in range(5)
    ]
    payload = dict(goal="完整目标", contract="完整约定", deliverables=outputs)
    trimmed = json.loads(fit_prompt(payload, ctx, []))
    assert trimmed["abridged"] and trimmed["goal"] == payload["goal"]
    assert trimmed["contract"] == payload["contract"]
    assert len(trimmed["deliverables"]) == 5
    assert all(row["output"].endswith("…") for row in trimmed["deliverables"])
    assert len(outputs[0]["output"]) == 2500
    with pytest.raises(TeamError, match="上下文"):
        fit_prompt(dict(peer=dict(files=[dict(content="长" * 8100)])), ctx, [])


def test_loopback_grammar_only_for_qwen_and_without_tool_conflict(
    tmp_path, exchange, local_protocols
):
    with client(tmp_path) as c:
        team = [setup(c)[0], dict(model="openai")]
        r = poll(
            c,
            start(
                c,
                session(c),
                "课程设计",
                mode="team",
                team=team,
                permission="read_only",
            ),
        )
        assert r["status"] == "completed", r["answer"]
        for phase, who, _, body in exchange.seen:
            if who == "gpt":
                assert "response_format" not in body
            else:
                assert body["model"] == "qwen3-0.6b"
                assert body["response_format"]["json_schema"] == local_schema(phase, 2)
                assert not body.get("tools")
        assert (
            local_schema("planning", 5)["schema"]["properties"]["tasks"]["minItems"]
            == 5
        )
        scores = local_schema("responding", 3)["schema"]["properties"]["scores"]
        assert scores["required"] == ["t1", "t2", "t3"]
        assert scores["additionalProperties"] is False


@pytest.mark.parametrize("read", [True, False])
def test_approval_expiry_stops_team(tmp_path, exchange, monkeypatch, read):
    exchange.read = read
    actual = asyncio.wait_for

    async def fast_expiry(awaitable, timeout):
        return await actual(awaitable, 0.005 if timeout == 90 else timeout)

    monkeypatch.setattr(asyncio, "wait_for", fast_expiry)
    with client(tmp_path) as c:
        url = start(
            c, session(c), "学习系统", mode="team", team=setup(c), permission="ask"
        )
        r = poll(c, url)
        assert any(e["kind"] == "approval.expired" for e in r["events"])
        assert not list(tmp_path.rglob("gemini.txt"))
        if read:
            assert r["status"] == "failed"
            assert not any(p == "reviewing" for p, *_ in exchange.seen)
        else:
            assert r["status"] == "inconclusive"
            assert [a["status"] for a in r["artifacts"]] == ["denied", "draft"]


def test_reject_stale_or_invalid_teams_before_dispatch(
    tmp_path, exchange, local_protocols
):
    with client(tmp_path) as c:
        sid = session(c)
        team = setup(c)

        def reject(members, **kw):
            body = {"goal": "build", "mode": "team", "team": members} | kw
            x = c.post(f"/api/sessions/{sid}/runs", json=body)
            assert x.status_code in (403, 409, 422), x.text

        reject([])
        reject(team[:1])
        reject(team, mode="agent")
        reject([team[0], team[0]])
        reject([{"model": "openai"}, {"model": "anthropic"}])
        reject([team[0], {"model": "offline"}])
        reject([team[0], {"model": "demo-design"}])
        reject([team[0], team[1] | dict(reasoning_effort="max")])
        reject(team, permission="full_access", confirm_host=True)
        reject(team, model="gpt")
        c.post("/api/models/gpt", json={"model": "gpt-5.5", "api_key": SECRET})
        reject(team)
        assert not exchange.seen and c.get("/api/stats").json()["runs"] == 0


def test_read_approvals_and_per_artifact_approval_are_serialized(tmp_path, exchange):
    exchange.read = True
    with client(tmp_path) as c:
        # Both readers need room to receive a tool result on the next turn
        # while the other reader may still be awaiting approval.
        url = start(
            c,
            session(c),
            "学习系统",
            mode="team",
            team=setup(c),
            team_request_limit=22,
            permission="ask",
        )
        actions = []
        for _ in range(4):
            r = poll(c, url, True)
            assert r["status"] == "awaiting_approval", r["answer"]
            info = r["approval"]
            actions.append(info["name"])
            assert c.post(
                url + "/approve", json=dict(id=info["id"], allow=True)
            ).is_success
        r = poll(c, url)
        assert actions == ["read_file", "read_file", "write_file", "write_file"]
        assert r["status"] == "completed"
        assert (
            next(tmp_path.rglob("gemini.txt")).read_text(encoding="utf8")
            == "修订gemini"
        )
        assert r["model_calls"] == 19 and r["tool_calls"] == 4


def test_incomplete_responses_preserve_initial_scores_without_speaking(
    tmp_path, exchange
):
    exchange.bad_stage = "scores"
    with client(tmp_path) as c:
        url = start(
            c, session(c), "学习系统", mode="team", team=setup(c), permission="read_only"
        )
        run = poll(c, url)
        assert run["status"] == "completed", run["answer"]
        assert sum(p == "responding" for p, *_ in exchange.seen) == 2
        assert [line["kind"] for line in run["discussion"]] == ["question"] * 2
        assert [m["task_id"] for m in run["team"]] == ["t1", "t2"]
        for member, initial in zip(
            run["team"], [dict(t1=95, t2=15), dict(t1=99, t2=88)], strict=True
        ):
            assert "回应未采纳" in member["score_notice"]
            assert member["scores"] == member["initial_scores"] == initial
        assert [item["status"] for item in run["artifacts"]] == ["read_only"] * 2
        assert not list(tmp_path.rglob("gemini.txt"))


@pytest.mark.parametrize("bad", ["format", "auth", "cancel", "unsafe"])
def test_no_publication_after_error_or_cancel(tmp_path, exchange, bad):
    exchange.stop = bad == "cancel"
    exchange.limit = bad == "auth"
    exchange.bad_stage = "reviewing" if bad == "format" else bad
    with client(tmp_path) as c:
        url = start(c, session(c), "学习系统", mode="team", team=setup(c))
        if bad == "cancel":
            end = time.monotonic() + 12
            while exchange.active["working"] < 2 and time.monotonic() < end:
                time.sleep(0.03)
            assert exchange.active["working"] == 2
            assert c.post(url + "/cancel", json={}).is_success
        r = poll(c, url)
        assert r["status"] == ("cancelled" if bad == "cancel" else "failed")
        if bad == "format":
            assert "交叉审查" in r["answer"] and "JSON" in r["answer"]
        assert not any(exchange.active.values())
        assert all(p != "synthesizing" for p, *_ in exchange.seen)
        assert not list(tmp_path.rglob("gemini.txt"))
        assert SECRET not in str(r)
