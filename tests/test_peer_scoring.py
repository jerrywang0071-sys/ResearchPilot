"""Pre-allocation peer assessments through the workbench, with only HTTP simulated."""

import json
from types import SimpleNamespace

import httpx
import pytest

from researchpilot.team.session import TeamSession
from researchpilot.team.turn import StageFormatError, local_schema, validate
from test_api import client, session, start
from test_cloud_settings import clear_cloud  # noqa: F401
from test_team_runtime import Exchange, poll, setup


def answer(value):
    return httpx.Response(
        200,
        json={
            "choices": [
                dict(
                    finish_reason="stop",
                    message=dict(
                        role="assistant", content=json.dumps(value, ensure_ascii=False)
                    ),
                )
            ]
        },
    )


def launch(tmp_path, monkeypatch, *, invalid="", swap=True):
    mock = Exchange()
    mock.swap = False
    calls = []

    async def dispatch(self, req):
        body = json.loads(req.content)
        user = next(x for x in body["messages"] if x["role"] == "user")
        data = json.loads(user["content"])
        who, phase = data["self"]["model"], data["phase"]
        calls.append((who, phase, data))
        if phase == "peer_scoring":
            assert "tools" not in body and "members" not in data
            assert len(data["peers"]) == 1 and data["peers"][0]["id"] == "p1"
            assert "scores" not in str(data) and "不可见的理由" not in str(data)
            assert data["peers"][0]["specialty"] == ("教学" if who == "gpt" else "设计")
            assert not {"model", "name", "bid"} & data["peers"][0].keys()
            if invalid == "http" and who == "gpt":
                return httpx.Response(401)
            prefer_first = (who == "gpt") == swap
            ballot = dict(
                p1=dict(
                    scores=dict(
                        t1=100 if prefer_first else 0, t2=0 if prefer_first else 100
                    ),
                    reason="不可见的理由" + who,
                )
            )
            if invalid in ("other", "neither") and who == "gemini":
                ballot["p2"] = dict(reason="坏票不应留存", scores=dict(t1=5, t2=5))
            if invalid == "missing":
                ballot["p1"]["scores"].pop("t1")
            if invalid == "copied":
                ballot["p1"]["reason"] = data["peers"][0]["strength"]
            return answer(dict(reviews=ballot))
        if phase in {"bidding", "discussing", "responding"}:
            assert "不可见的理由" not in str(data)
        if (
            who == "gpt"
            and invalid in ("self", "neither")
            and phase in ("bidding", "responding")
        ):
            return answer({"t1": {"scores": [90]}, "t2": {"scores": [10]}})
        return await mock.respond(req)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", dispatch)
    with client(tmp_path) as c:
        url = start(
            c,
            session(c),
            "学习系统",
            mode="team",
            team=setup(c),
            team_request_limit=18,
            permission="read_only",
        )
        run = poll(c, url)
        requested = [e for e in run["events"] if e["kind"] == "model.requested"]
        assert (
            run["model_calls"] == len(requested) == sum(m["calls"] for m in run["team"])
        )
        assert run["model_calls"] <= 18
        # A failed sibling may cancel an already budgeted concurrent turn
        # before the HTTP transport is entered. Successful runs have no gap.
        gap = len(requested) - len(calls)
        assert gap in ({0, 1} if invalid in ("neither", "http") else {0})
        if gap:
            assert any(m["status"] == "cancelled" for m in run["team"])
    with client(tmp_path) as c:
        assert c.get(url).json() == run
    return run, calls


@pytest.mark.parametrize("swap", [False, True])
def test_independent_peers_can_reverse_an_unchanged_self_bid(
    tmp_path,
    monkeypatch,
    swap,
):
    run, calls = launch(tmp_path, monkeypatch, swap=swap)
    assert run["status"] == "completed", run["answer"]
    phases = [p for _, p, _ in calls]
    assert phases[3:7] == ["peer_scoring"] * 2 + ["bidding"] * 2
    a, b = run["team"]
    assert a["scores"] == a["initial_scores"] == {"t1": 95, "t2": 15}
    assert [a["task_id"], b["task_id"]] == (["t2", "t1"] if swap else ["t1", "t2"])
    assert a["peer_weight"] == b["peer_weight"] == 70
    assert a["combined_scores"]["t1"] == (28.5 if swap else 98.5)
    assert [v["model"] for v in a["peer_reviews"]] == ["gemini"]
    assert b["peer_reviews"][0]["reason"] == "不可见的理由gpt"
    assert "70%" in run["resolution"]
    assert {who: d["task"] for who, p, d in calls if p == "working"} == {
        x["model"]: x["task"] for x in (a, b)
    }


@pytest.mark.parametrize(
    "invalid", ["self", "other", "missing", "copied", "neither", "http"]
)
def test_bad_ballots_are_atomic_and_never_forged(
    tmp_path,
    monkeypatch,
    invalid,
):
    run, calls = launch(tmp_path, monkeypatch, invalid=invalid)
    a, b = run["team"]
    assert "坏票不应留存" not in str((run, calls))
    if invalid in ("neither", "http"):
        assert run["status"] == "failed" and not run["artifacts"]
        assert all(p not in ("working", "discussing") for _, p, _ in calls)
        assert ("拒绝访问" if invalid == "http" else "有效") in run["answer"]
        return
    assert run["status"] == "completed", run["answer"]
    if invalid == "self":
        assert "scores" not in a and "initial_scores" not in a
        assert a["score_notice"] and a["peer_weight"] == 100
        assert a["combined_scores"] == a["peer_scores"] and len(run["discussion"]) == 3
    else:
        assert not a["peer_reviews"] and b["peer_notice"]
        assert a["peer_weight"] == 0 and a["combined_scores"] == a["scores"]
        assert b["peer_weight"] == (0 if invalid in ("missing", "copied") else 70)


@pytest.mark.parametrize("n", [2, 3, 4, 5])
def test_schema_requires_every_other_member_and_task(n):
    schema = local_schema("peer_scoring", n)["schema"]
    peers = schema["properties"]["reviews"]
    assert peers["required"] == [f"p{i}" for i in range(1, n)]
    assert peers["additionalProperties"] is False
    ballot = peers["properties"]["p1"]
    if "$ref" in ballot:
        ballot = schema["$defs"][ballot["$ref"].split("/")[-1]]
    assert ballot["properties"]["scores"]["required"] == [
        f"t{i}" for i in range(1, n + 1)
    ]


@pytest.mark.parametrize("bad", [True, None, 0.5, -1, 101, "50"])
def test_peer_ratings_are_strict(bad):
    with pytest.raises(StageFormatError):
        validate(
            "peer_scoring",
            dict(reviews=dict(p1=dict(scores=dict(t1=bad, t2=10), reason="依据"))),
        )


@pytest.mark.parametrize(
    "reason", ["", "a" * 301, "a\x01", "<think>private</think>", "<Analysis>"]
)
def test_peer_reason_must_be_public_text(reason):
    with pytest.raises(StageFormatError):
        validate(
            "peer_scoring",
            dict(reviews=dict(p1=dict(scores=dict(t1=50, t2=50), reason=reason))),
        )


def test_template_is_not_an_independent_ballot():
    equal = dict(t1=50, t2=50)
    with pytest.raises(StageFormatError):
        validate("bidding", dict(scores=equal, reason="优先选择及依据"))
    with pytest.raises(StageFormatError):
        validate(
            "responding", dict(scores=equal, decision="agree", reply="对建议的明确答复")
        )
    assert (
        validate(
            "bidding", dict(scores=equal, reason="两项都是文字任务，缺少其他证据")
        )["scores"]
        == equal
    )


def test_writer_knows_space_for_full_peer_review(tmp_path):
    def member(key, window, output):
        return dict(
            model=key,
            name=key,
            specialty="",
            task="复查",
            context_window=window,
            max_tokens=output,
        )

    writer = member("writer", 1048576, 32768)
    small = member("small", 8192, 1024)
    run = dict(
        team=[writer, small],
        goal="检查",
        demo=False,
        resolution="已分工",
        discussion=[],
    )
    job = SimpleNamespace(
        run=run,
        root=tmp_path,
        previous=[],
        context="",
        models={"writer": {}, "small": {}},
    )
    session = TeamSession(job)
    assert session.request(writer, "working")["review_input"] == 7168
    assert "review_input" not in session.request(small, "working")
    job.models["small"]["capabilities"] = SimpleNamespace(max_input=4000)
    assert session.request(writer, "working")["review_input"] == 4000
    assert writer["max_tokens"] == 32768
