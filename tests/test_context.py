import json
import pytest
from researchpilot.context import ContextProvider, redact
from researchpilot.core.contracts import Message, ModelResponse, ToolCall
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.models.provider import ModelProviderError


@pytest.mark.asyncio
async def test_keep_constraints_pairs_and_original():
    call = ToolCall(name="read", id="a", arguments={})
    messages = [
        Message(role="user", content="goal"),
        Message(role="assistant", content="", tool_calls=[call]),
        Message(role="tool", tool_call_id="a", content="s" * 6000),
        Message(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="b", name="list", arguments={})],
        ),
        Message(role="tool", content="ok", tool_call_id="b"),
    ]
    provider = ScriptedFakeProvider([ModelResponse(content="done", input_tokens=0)])
    c = ContextProvider(provider, system="constraint", limit=800, reserve=100)
    await c.complete(messages, [])
    sent = provider.requests[0][0]
    assert "constraint" in sent[0].content
    assert [m.content for m in sent[1:]] == ["goal", "", "ok"]
    assert sent[2].tool_calls[0].id == sent[3].tool_call_id == "b"
    assert len(c.history[3]["content"]) == 6000
    assert len(messages) == 5
    s = c.snapshots[0]
    assert (
        s["compressed"]
        and s["cost"] is None
        and s["input_tokens"] == 0
        and s["output_tokens"] is None
    )
    assert s["estimated_tokens"] <= 700


@pytest.mark.asyncio
async def test_refuse_if_protected_data_exceeds_limit():
    provider = ScriptedFakeProvider([])
    with pytest.raises(ModelProviderError):
        await ContextProvider(provider, limit=140, reserve=40).complete(
            [Message(role="user", content="x" * 850)], []
        )
    assert not provider.requests


def test_secrets_redacted_even_in_nested_tool_json():
    content = {
        "token": "TOPSECRET",
        "output": '{"password":"TOPSECRET"}',
        "other": "Bearer TOPSECRET",
    }
    assert "TOPSECRET" not in json.dumps(redact(content))
    assert content["token"] == "TOPSECRET"


def test_whole_header_redaction():
    sample = "Authorization: Basic TOPSECRET\nCookie: pref=a; sessionid=TOPSECRET\nok"
    assert "TOPSECRET" not in redact(sample) and redact(sample).endswith("ok")


@pytest.mark.asyncio
async def test_reported_cache_hits_reach_inspector():
    from researchpilot.models._protocols import decode

    o = decode(
        "openai",
        dict(
            choices=[
                dict(message=dict(role="assistant", content="5"), finish_reason="stop")
            ],
            usage=dict(prompt_tokens=64, prompt_tokens_details=dict(cached_tokens=42)),
        ),
    )
    a = decode(
        "anthropic",
        dict(
            role="assistant",
            content=[dict(type="text", text="5")],
            stop_reason="end_turn",
            usage=dict(input_tokens=22, cache_read_input_tokens=42),
        ),
    )
    for reply in [o, a]:
        ctx = ContextProvider(ScriptedFakeProvider([reply]))
        await ctx.complete([Message(role="user", content="2+3")], [])
        assert ctx.snapshots[0]["input_tokens"] == 64
        assert ctx.snapshots[0]["cached_tokens"] == 42
