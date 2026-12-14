"""Preserve valid ballots and suggestions without accepting ambiguous input."""

import asyncio
from collections import Counter
import json

import httpx
import pytest

from researchpilot.api.service import model_config
from researchpilot.models.adapters import ModelCapabilities
from researchpilot.team.turn import StageFormatError, TeamError, local_schema, validate
from test_api import client, session, start
from test_cloud_settings import SECRET, clear_cloud, config  # noqa: F401
from test_model_limits import response
from test_team_runtime import neutral_reviews, poll


@pytest.mark.parametrize(
    "speech",
    [
        "题库由我负责，请确认课程 ID 的类型。",
        '\ufeff{"message":"题库由我负责，请确认课程 ID 的类型。"}',
        '```json\n{"message":"题库由我负责，请确认课程 ID 的类型。"}\n```',
    ],
)
def test_accept_short_speech_only_as_a_question(speech):
    assert validate("discussing", speech) == {
        "message": "题库由我负责，请确认课程 ID 的类型。"
    }
    assert "[redacted]" in validate("discussing", "请检查 token=synthetic")["message"]
    with pytest.raises(TeamError):
        validate("responding", speech)


@pytest.mark.parametrize(
    "speech",
    [
        " ",
        "null",
        "[]",
        '{"message":"断开',
        '{"message":"甲","message":"乙"}',
        '{"message":"甲","to":"他人"}',
        '{"message":"甲","scores":{"t1":100}}',
        '请参考 {"message":"损坏"',
        '```json\n{"message":"不完整"}',
        "<think>内部片段</think>请确认。",
        '{"message":"<think>内部片段</think>请确认。"}',
        '{"message":"\\u0000"}',
        "甲" * 2001,
    ],
)
def test_never_reinterpret_bad_structures_as_speech(speech):
    with pytest.raises(TeamError, match="协商分工"):
        validate("discussing", speech)


def test_discussion_can_include_an_ordinary_comparison():
    text = "确认过滤条件 a < b。\r\n是否保留相等项？"
    assert validate("discussing", text)["message"] == text


@pytest.mark.parametrize("phase", ["bidding", "responding"])
@pytest.mark.parametrize("count", [2, 3, 4, 5])
def test_one_extra_closing_brace_preserves_the_entire_ballot(phase, count):
    # A local Qwen ballot ended with a complete object followed by a lone }.
    # Braces in the quoted explanation must never be mistaken for delimiters.
    ballot = {"scores": {f"t{i}": 100 - i for i in range(1, count + 1)}}
    if phase == "bidding":
        ballot.update(reason='接口示例 {"答复":"}"} 留在理由中。')
    else:
        ballot.update(reply="同意保留 {id} 字段。", decision="agree")
    text = json.dumps(ballot, ensure_ascii=False) + "\n}"
    assert validate(phase, text) == ballot
    assert validate(phase, "```json\n" + text + "\n```") == ballot


@pytest.mark.parametrize(
    "text",
    [
        '{"reason":"说明","scores":{"t1":45,"t2":95}} {}',
        '{"reason":"说明","scores":{"t1":45,"t2":95}} } 附加文本',
        '{"reason":"说明","scores":{"t1":45,"t2":95}}}}',
        '{"reason":"说明","scores":{"t1":45,"t2":95}]}}',
        '{"reason":"说明","scores":{"t1":45,"t2":95}',
        '{"reason":"说明","scores":{"t1":45,"t1":100,"t2":95}}}',
        '{"reason":"说明","scores":{"t1":45,"t2":101}}}',
        '{"reason":"说明","scores":{"t1":45,"t2":"95"}}}',
        '{"reason":"说明","scores":{"t1":45,"t2":true}}}',
        '{"reason":"说明","scores":{"t1":45,"t2":95},"files":[]}}',
        '["one", "two"]}',
    ],
)
def test_extra_closer_never_rescues_ambiguous_or_invalid_ballots(text):
    with pytest.raises(StageFormatError):
        validate("bidding", text)


@pytest.mark.parametrize(
    "phase,reply",
    [
        ("reviewing", '{"review":"可用","needs_revision":false}}'),
        ("working", '{"output":"草稿","files":[]}}'),
        ("revising", '{"output":"草稿","files":[]}}'),
        ("synthesizing", '{"answer":"汇总"}}'),
    ],
)
def test_ballot_repair_does_not_change_delivery_validation(phase, reply):
    with pytest.raises(StageFormatError):
        validate(phase, reply)


@pytest.mark.parametrize(
    "case",
    [
        "broken",
        "blank",
        "plain",
        "all_broken",
        "cutoff",
        "unauthorized",
        "qwen_closer",
        "qwen_missing",
        "qwen_embedded_missing",
    ],
)
def test_three_member_discussion_with_deepseek_flash(
    tmp_path, monkeypatch, case, local_protocols
):
    # Exercise all three actual wire formats. Only the transport is simulated.
    calls = Counter()
    models = ["gpt", "deepseek", "anthropic"]
    invalid = '{"message":"bad-text-never-forward'
    embedded = case == "qwen_embedded_missing"
    missing = case == "qwen_missing" or embedded
    if embedded:
        profiles = model_config()
        profiles["anthropic"]["capabilities"] = ModelCapabilities(
            local_delivery_retry=True
        )
        monkeypatch.setattr("researchpilot.api.service.model_config", lambda: profiles)

    async def send(self, req):
        body = json.loads(req.content)
        history = body.get("input") or body["messages"]
        data = json.loads(history[-1]["content"])
        key, phase = data["self"]["model"], data["phase"]
        qwen = key == "anthropic"
        structured = embedded and qwen and phase in (
            "peer_scoring",
            "bidding",
            "responding",
            "reviewing",
        )
        calls[phase, key] += 1
        assert invalid not in str(data) and "bad-text-never-forward" not in str(data)
        if key == "deepseek":
            assert body["thinking"] == {"type": "disabled"}
            assert "reasoning_effort" not in body
            assert body["response_format"] == {"type": "json_object"}
            if phase == "working":
                assert {t["function"]["name"] for t in body["tools"]} == {
                    "list_files",
                    "read_file",
                }
        elif structured:
            assert req.url.host == "127.0.0.1"
            assert req.url.path == "/v1/chat/completions"
            assert body["response_format"]["json_schema"] == local_schema(phase, 3)
            assert "tools" not in body
        else:
            assert "response_format" not in body
            if qwen:
                assert req.url.path == "/v1/messages"
        if phase == "discussing" and qwen:
            await asyncio.sleep(0.05)
        scores = {f"t{i}": 90 if who == key else 10 for i, who in enumerate(models, 1)}
        if phase in ("bidding", "responding"):
            system = body.get("system") or history[0]["content"]
            if missing and qwen and phase == "responding":
                assert "scores" not in data["self"] and "返回 {" not in system
            elif not structured:
                example = json.JSONDecoder().raw_decode(
                    "{" + system.rsplit("返回 {", 1)[1]
                )[0]
                assert example["scores"].keys() == scores.keys()
                if phase == "responding":
                    assert example["scores"] == data["self"]["scores"]
        if phase == "responding":
            assert data["incoming"]["to"] == key
            assert len(data["discussion"]) == (
                3 if case == "plain" or case.startswith("qwen_") else 2
            )
        answer = {
            "proposing": dict(strength=key, proposal="擅长" + key),
            "planning": dict(
                contract="统一接口",
                tasks=[dict(title=k, detail="说明") for k in models],
            ),
            "peer_scoring": neutral_reviews(data),
            "bidding": dict(reason=key, scores=scores),
            "discussing": dict(message="请确认接口 " + key),
            "responding": dict(reply="同意", decision="agree", scores=scores),
            "working": dict(output="成果" + key, files=[]),
            "reviewing": dict(review="已检查", needs_revision=False),
            "synthesizing": dict(answer="汇总完成"),
        }[phase]
        if missing and qwen and phase == "bidding":
            answer["scores"].pop("t3")
        text = json.dumps(answer, ensure_ascii=False)
        if (
            case in ("qwen_closer", "qwen_missing")
            and qwen
            and phase in ("bidding", "responding")
        ):
            text += "\n}"
        if (
            phase == "discussing"
            and not case.startswith("qwen_")
            and (key == "deepseek" or case == "all_broken")
        ):
            if case == "unauthorized":
                return httpx.Response(401)
            text = {"plain": "请确认接口 deepseek", "blank": "   "}.get(case, invalid)
        wire = response("custom-anthropic" if qwen and not structured else key, text)
        if phase == "discussing" and key == "deepseek":
            wire["usage"] = dict(prompt_tokens=3066, completion_tokens=237)
            if case == "cutoff":
                wire["choices"][0]["finish_reason"] = "length"
        return httpx.Response(200, json=wire)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with client(tmp_path) as c:
        team = []
        for key, model in [("gpt", "gpt-6.3-astra"), ("deepseek", "deepseek-flash")]:
            assert c.post(
                "/api/models/" + key, json=dict(model=model, api_key=SECRET)
            ).is_success
            team.append(dict(model=key, model_revision=config(c, key)["revision"]))
        team.append(dict(model="anthropic"))
        url = start(
            c, session(c), "学习系统", mode="team", team=team, permission="read_only"
        )
        run = poll(c, url)
        assert "bad-text-never-forward" not in str(run) and SECRET not in str(run)
        assert all(calls["peer_scoring", key] == 1 for key in models)
        assert calls["discussing", "deepseek"] == 1
        if case in ("cutoff", "unauthorized"):
            assert run["status"] == "failed" and not run["artifacts"]
            expected = "生成被截断" if case == "cutoff" else "服务商拒绝访问"
            assert expected in run["team"][1]["error"]
            assert [m["status"] for m in run["team"]] == [
                "cancelled",
                "failed",
                "cancelled",
            ]
            assert not any(p == "working" for p, k in calls)
            assert not any("discussion_notice" in m for m in run["team"])
            return
        assert run["status"] == "completed", run["answer"]
        skipped = {
            "broken": 1,
            "blank": 1,
            "plain": 0,
            "all_broken": 3,
            "qwen_closer": 0,
            "qwen_missing": 0,
            "qwen_embedded_missing": 0,
        }[case]
        if case.startswith("qwen_"):
            qwen = run["team"][2]
            assert qwen["scores"] == dict(t1=10, t2=10, t3=90)
            if missing:
                assert "initial_scores" not in qwen and "bid" not in qwen
                assert "自评未按任务清单逐项评分" in qwen["score_notice"]
                assert qwen["peer_weight"] == 70
            else:
                assert qwen["initial_scores"] == qwen["scores"]
            assert (
                calls["bidding", "anthropic"] == calls["responding", "anthropic"] == 1
            )
        assert sum(calls.values()) == run["model_calls"] == 23 - skipped
        assert len(run["discussion"]) == 6 - 2 * skipped
        assert (
            len([e for e in run["events"] if e["kind"] == "team.discussion_skipped"])
            == skipped
        )
        assert [m["task_id"] for m in run["team"]] == ["t1", "t2", "t3"]
        assert all(m["status"] == "completed" for m in run["team"])
        assert all(calls["working", key] == 1 for key in models)
        assert run["verified"] is False
        ds = run["team"][1]
        snap = next(
            s
            for s in run["snapshots"]
            if s["phase"] == "discussing" and s["member"] == ds["name"]
        )
        assert (snap["input_tokens"], snap["output_tokens"]) == (3066, 237)
        if skipped:
            assert "跳过" in ds["discussion_notice"] and "初评" in run["resolution"]
            assert calls["responding", "anthropic"] == 0
            peer = run["team"][2]
            assert peer["scores"] == peer["initial_scores"]
            if case == "all_broken":
                assert "没有有效提议" in run["resolution"]
                assert "讨论后" not in run["resolution"]
            assert all(
                x["model"] != "deepseek" or x["kind"] != "question"
                for x in run["discussion"]
            )
        else:
            assert any(
                line["text"] == "请确认接口 deepseek" for line in run["discussion"]
            )
            assert not any("discussion_notice" in m for m in run["team"])
    with client(tmp_path) as c:
        assert c.get(url).json()["team"] == run["team"]
