"""Exercise the team member's real model loop, workspace and approval path."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from researchpilot.execution.files import WorkspaceFiles
from researchpilot.models.adapters import ModelCapabilities
from researchpilot.team.turn import TeamError, call


def reader(root, batches, *, window=1048576, ignore_stop=False, deny=None, extra=2):
    seen, events, approvals = [], [], []
    result = dict(output="已整理", files=[dict(path="验收.md", content="静态审阅")])

    async def approve(name, args):
        approvals.append((name, args))
        return len(approvals) != deny

    async def mock(request):
        payload = json.loads(request.content)
        seen.append(payload)
        turn = len(seen)
        if payload.get("tools") or ignore_stop:
            batch = batches[turn - 1] if turn <= len(batches) else ["x", "y"]
            calls = []
            for index, name in enumerate(batch):
                key = f"{turn}-{index}" if name != "dup" else "1-0"
                action = "list_files" if name == "." else "read_file"
                args = (
                    name
                    if isinstance(name, dict)
                    else {}
                    if name == "."
                    else dict(path=name)
                )
                calls.append(
                    dict(
                        type="function",
                        id=key,
                        function=dict(name=action, arguments=json.dumps(args)),
                    )
                )
            message = dict(
                role="assistant",
                content="不要转交这段话",
                tool_calls=calls,
                reasoning_content="opaque-read-marker",
            )
            reason = "tool_calls"
        else:
            message = dict(role="assistant", content=json.dumps(result))
            reason = "stop"
        return httpx.Response(
            200, json={"choices": [dict(message=message, finish_reason=reason)]}
        )

    profile = dict(
        protocol="openai",
        model="deepseek-flash",
        cloud="deepseek",
        api_key="test-only",
        base_url="https://api.deepseek.com",
        max_tokens=1024,
        capabilities=ModelCapabilities(context_window=window),
        transport=httpx.MockTransport(mock),
    )
    member = dict(model="deepseek", name="DeepSeek", calls=4, reasoning_effort="high")
    run = dict(
        team=[{}, {}, member],
        demo=False,
        permission="ask",
        team_budget=None if extra is None else 26 + extra,
        model_calls=16,
        tool_calls=3,
        snapshots=[],
    )
    job = SimpleNamespace(
        run=run,
        models={"deepseek": profile},
        root=root,
        context="",
        previous=[],
        team_files=WorkspaceFiles(root),
        approve=approve,
        plugins=SimpleNamespace(active=lambda name: True),
        audit=lambda *args: None,
        event=lambda kind, **data: events.append((kind, data)),
    )
    data = dict(
        goal="检查项目", phase="working", task="列出验收项", expected_files=["验收.md"]
    )
    return SimpleNamespace(
        turn=call(job, member, "working", data, asyncio.Lock()),
        member=member,
        run=run,
        seen=seen,
        approvals=approvals,
        events=events,
        result=result,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "batches, requests, reads, skipped",
    [
        ([[".", "a"], ["b"]], 3, 3, 0),
        ([["a", "b", "c", "d"]], 2, 4, 0),
        ([["a", "b", "c", "d", "e"]], 2, 4, 1),
        ([["a", "b", "c"], ["d", "e"]], 3, 5, 0),
    ],
)
async def test_reserve_final_answer_even_when_model_keeps_asking_for_tools(
    tmp_path, batches, requests, reads, skipped
):
    for name in "abcde":
        (tmp_path / name).write_text("资料" + name, encoding="utf-8")
    r = reader(tmp_path, batches, extra=requests - 1)
    assert await r.turn == r.result
    assert r.member["calls"] - 4 == r.run["model_calls"] - 16 == len(r.seen) == requests
    assert len(r.approvals) == r.run["tool_calls"] - 3 == reads
    assert len(r.run["snapshots"]) == requests
    last = r.seen[-1]
    assert not last.get("tools") and not r.run["snapshots"][-1]["tools"]
    assert last["response_format"] == {"type": "json_object"}
    assert [m["role"] for m in last["messages"]] == ["system", "user"]
    data = json.loads(last["messages"][1]["content"])
    assert data["goal"] == "检查项目" and data["expected_files"] == ["验收.md"]
    names = sum(batches, [])[:reads]
    results = data["read_results"]
    assert [v["arguments"].get("path", ".") for v in results] == names
    assert [v["output"] for v in results if v["name"] == "read_file"] == [
        "资料" + name for name in names if name != "."
    ]
    assert len({v["call_id"] for v in results if v["ok"]}) == reads
    assert data.get("skipped_reads", 0) == skipped
    assert bool(r.member.get("read_notice")) == bool(skipped)
    assert "不要转交这段话" not in str(last)
    assert "opaque-read-marker" not in str((r.events, r.run, last))
    assert not (tmp_path / "验收.md").exists()


@pytest.mark.asyncio
async def test_closed_round_cannot_dispatch_one_last_call(tmp_path):
    r = reader(tmp_path, [["."], ["missing"], ["."]], ignore_stop=True)
    with pytest.raises(TeamError, match="交付.*工具"):
        await r.turn
    assert len(r.seen) == 3 and not r.seen[-1].get("tools")
    assert len(r.approvals) == r.run["tool_calls"] - 3 == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "batches,deny,count",
    [
        ([[".", "a"], ["b", "c"]], 3, 3),
        ([["."], ["../unsafe"]], None, 2),
        ([["."], [".", ".", ".", "dup"]], None, 1),
        ([[".", ".", ".", ".", "dup"]], None, 0),
    ],
)
async def test_read_guard_cannot_be_bypassed_by_the_final_round(
    tmp_path, batches, deny, count
):
    r = reader(tmp_path, batches, deny=deny)
    with pytest.raises(TeamError):
        await r.turn
    assert len(r.approvals) == count
    assert len(r.seen) == len(batches)
    assert all(req.get("tools") for req in r.seen)


@pytest.mark.asyncio
async def test_long_context_can_read_the_manual_without_repeated_paging(tmp_path):
    text = "验" * 8643 + "x" * 9918
    assert len(text) == 18561 and len(text.encode()) == 35847
    (tmp_path / "manual.md").write_text(text, encoding="utf-8")
    r = reader(tmp_path, [[".", "manual.md"], ["other"]])
    assert await r.turn == r.result
    out = json.loads(r.seen[1]["messages"][-1]["content"])["output"]
    assert isinstance(out, str) and out == text


@pytest.mark.asyncio
async def test_pagination_and_untrusted_file_contents_survive_final_handoff(tmp_path):
    (tmp_path / "a").write_text(
        "password=hidden_value\n" + "测" * 5000, encoding="utf-8"
    )
    r = reader(tmp_path, [["a"], ["missing"]], window=8192)
    assert await r.turn == r.result
    evidence = json.loads(r.seen[-1]["messages"][-1]["content"])["read_results"]
    page = evidence[0]["output"]
    assert page["next_offset"] and page["total_characters"] > page["next_offset"]
    assert not evidence[1]["ok"] and evidence[1]["error"]
    assert "hidden_value" not in str((r.seen, r.events, r.run))
    assert r.member["read_notice"]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [None, 400])
async def test_reader_can_pass_200_requests_with_genuine_progress(tmp_path, extra):
    batches = [[str(i)] for i in range(201)]
    for i in range(201):
        (tmp_path / str(i)).write_text(str(i), encoding="utf-8")
    r = reader(tmp_path, batches + [["0"]], extra=extra)
    assert await r.turn == r.result
    assert len(r.approvals) == 201 and len(r.seen) == 203
    assert len(r.run["snapshots"]) == 203
    assert r.run["model_calls"] == 219
    assert any(
        not s["messages"] and s["compression_notes"] for s in r.run["snapshots"][:-1]
    )
    assert r.run["snapshots"][-1]["messages"]
    assert not r.seen[-1].get("tools")
    data = json.loads(r.seen[-1]["messages"][1]["content"])
    assert [item["output"] for item in data["read_results"]] == [
        str(i) for i in range(201)
    ]
    assert data["skipped_reads"] == 1 and r.member["read_notice"]


@pytest.mark.asyncio
async def test_two_failed_batches_stop_without_a_fixed_limit(tmp_path):
    r = reader(tmp_path, [["missing1"], ["missing2"], ["missing3"]], extra=None)
    assert await r.turn == r.result
    assert len(r.seen) == 3 and len(r.approvals) == 2
    assert not r.seen[-1].get("tools") and r.member["read_notice"]


@pytest.mark.asyncio
async def test_offset_inside_an_already_read_page_does_not_spend_more_reads(tmp_path):
    (tmp_path / "a").write_text("资料", encoding="utf-8")
    r = reader(tmp_path, [["a"], [dict(path="a", offset=1)]], extra=None)
    assert await r.turn == r.result
    assert len(r.approvals) == 1 and len(r.seen) == 3
    assert not r.seen[-1].get("tools") and r.member["read_notice"]


@pytest.mark.asyncio
async def test_mask_complete_document_before_splitting_into_pages(tmp_path):
    (tmp_path / "a").write_text(
        "x" * 4086 + "\npassword=hidden_value\nend", encoding="utf-8"
    )
    r = reader(tmp_path, [["a"], [dict(path="a", offset=4096)]], window=8192)
    assert await r.turn == r.result
    assert len(r.approvals) == 2 and "hidden_value" not in str(
        (r.seen, r.events, r.run)
    )
