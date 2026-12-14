"""Native Messages round trips. No network or real keys."""

import json

import httpx
import pytest
from pydantic import BaseModel

from researchpilot import AgentRuntime, ToolRegistry, ToolSpec
from researchpilot.context import ContextProvider
from researchpilot.core.contracts import Message
from researchpilot.models._protocols import decode, encode
from researchpilot.models._stream import anthropic_stream
from researchpilot.models.adapters import HTTPProvider
from researchpilot.models.provider import ModelOutputLimit, ModelProviderError
from test_adapters import TOOL, USER, anthropic_message, sse

SIGNED = dict(type="thinking", thinking="private-note\n  文", signature="private-sig")
OMITTED = dict(type="thinking", thinking="", signature="private-empty")
REDACTED = dict(type="redacted_thinking", data="private-data")
CALL = dict(type="tool_use", name="inc", id="a", input={"x": 3})
BATCH = [
    SIGNED,
    dict(type="text", text="first"),
    CALL,
    REDACTED,
    OMITTED,
    dict(type="text", text="second"),
    CALL | {"id": "b", "input": {"x": 9}},
]


def frames(blocks, reason):
    yield dict(type="message_start", message=dict(role="assistant", content=[]))
    for index, block in enumerate(blocks):
        start, deltas = block.copy(), []
        if block["type"] == "thinking":
            start.update(thinking="", signature="")
            text = block["thinking"]
            for fragment in (text[:5], text[5:]):
                deltas.append(dict(type="thinking_delta", thinking=fragment))
            if "signature" in block:
                deltas.append(
                    dict(type="signature_delta", signature=block["signature"])
                )
        elif block["type"] == "tool_use":
            start["input"] = {}
            raw = json.dumps(block["input"])
            for part in (raw[:3], raw[3:]):
                deltas.append(dict(type="input_json_delta", partial_json=part))
        yield dict(type="content_block_start", index=index, content_block=start)
        for delta in deltas:
            yield dict(type="content_block_delta", index=index, delta=delta)
        yield dict(type="content_block_stop", index=index)
    yield dict(
        type="message_delta",
        delta=dict(stop_reason=reason),
        usage=dict(output_tokens=42),
    )
    yield dict(type="message_stop")


def stream_response(events):
    return httpx.Response(200, content=b"".join(sse(events)))


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_native_batch_preserves_order_and_keeps_signatures_private(stream):
    requests, chunks, events = [], [], []

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            blocks, reason = BATCH, "tool_use"
        else:
            blocks, reason = [SIGNED, dict(type="text", text="done")], "end_turn"
        if stream:
            return stream_response(frames(blocks, reason))
        return httpx.Response(200, json=anthropic_message(blocks, reason))

    class Increment(BaseModel):
        x: int

    async def inc(x):
        return x + 1

    registry = ToolRegistry()
    registry.register(ToolSpec("inc", "Increment", Increment, inc))
    model = ContextProvider(
        HTTPProvider(
            "anthropic",
            "https://api.anthropic.com",
            "claude-sonnet-4-6",
            "test-only",
            cloud="claude",
            reasoning_effort="high",
            transport=httpx.MockTransport(handler),
            on_delta=chunks.append if stream else None,
        )
    )
    result = await AgentRuntime(model, registry, emit=events.append).run("increment")
    assert result.status == "completed" and result.answer == "done"
    assert len(requests) == 2
    assistant, results = requests[1]["messages"][-2:]
    assert assistant == dict(role="assistant", content=BATCH)
    assert [item["tool_use_id"] for item in results["content"]] == ["a", "b"]
    outputs = [json.loads(item["content"])["output"] for item in results["content"]]
    assert outputs == [4, 10]
    assert chunks == (["first", "second", "done"] if stream else [])
    assert "private-" not in str((model.snapshots, model.history, result, events))


@pytest.mark.asyncio
async def test_replay_stays_on_native_unmodified_tool_continuations():
    blocks = [SIGNED, REDACTED, OMITTED, CALL]
    chunks = []
    wire = await anthropic_stream(
        stream_response(frames(blocks, "tool_use")), chunks.append, claude=True
    )
    assert not chunks
    with pytest.raises(ValueError, match="Unsupported content"):
        decode("anthropic", wire)
    reply = decode("anthropic", wire, claude=True)
    assert "private-" not in repr(reply) + reply.model_dump_json()
    assistant = Message(role="assistant", content="", tool_calls=reply.tool_calls)
    messages = [USER, assistant, Message(role="tool", content="4", tool_call_id="a")]
    active = encode("anthropic", messages, [TOOL], claude=True)
    assert active["messages"][1]["content"] == blocks
    restored = [Message.model_validate_json(m.model_dump_json()) for m in messages]
    changed = reply.tool_calls[0].model_copy(update={"arguments": {"x": "masked"}})
    edited = [
        USER,
        assistant.model_copy(update={"tool_calls": [changed]}),
        messages[-1],
    ]
    safe = encode("anthropic", edited, [TOOL], claude=True)
    assert safe["messages"][1]["content"][0]["input"] == {"x": "masked"}
    for payload in (
        safe,
        encode("anthropic", restored, [TOOL], claude=True),
        encode("anthropic", messages, [], claude=True),
        encode("anthropic", messages, [TOOL]),
        encode("openai", messages, [TOOL]),
    ):
        assert "private-" not in str(payload)


@pytest.mark.asyncio
async def test_incomplete_signature_and_out_of_order_deltas_never_expose_thinking():
    chunks = []
    unsigned = dict(type="thinking", thinking="private-note")
    broken = list(frames([unsigned, CALL], "tool_use"))
    wire = await anthropic_stream(stream_response(broken), chunks.append, claude=True)
    with pytest.raises(ValueError, match="Missing Claude"):
        decode("anthropic", wire, claude=True)
    with pytest.raises(ModelOutputLimit) as error:
        await anthropic_stream(
            stream_response(frames([unsigned], "max_tokens")),
            chunks.append,
            claude=True,
        )
    assert error.value.output_tokens == 42
    valid = list(frames([SIGNED, CALL], "tool_use"))
    with pytest.raises(ValueError, match="Unsupported stream block"):
        await anthropic_stream(stream_response(valid), chunks.append)
    with pytest.raises(ModelProviderError, match="Incomplete model stream"):
        await anthropic_stream(stream_response(valid[:-1]), chunks.append, claude=True)
    for extra in (valid[2], valid[4]):
        bad = valid[:5] + [extra] + valid[5:]
        with pytest.raises(ValueError, match="Unexpected block delta"):
            await anthropic_stream(stream_response(bad), chunks.append, claude=True)
    assert chunks == []


@pytest.mark.parametrize(
    "block",
    [
        SIGNED | {"signature": " "},
        SIGNED | {"thinking": None},
        REDACTED | {"data": 1},
        dict(type="unknown"),
    ],
)
def test_invalid_blocks_cannot_authorize_a_tool(block):
    with pytest.raises(ValueError):
        decode("anthropic", anthropic_message([block, CALL], "tool_use"), claude=True)
