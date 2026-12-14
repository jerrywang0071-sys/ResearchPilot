"""In-process DeepSeek round trips. No credential or external request required."""

import json

import pytest
from pydantic import BaseModel

from researchpilot import AgentRuntime, ToolRegistry, ToolSpec
from researchpilot.context import ContextProvider
from researchpilot.core.contracts import Message
from researchpilot.models._protocols import decode, encode
from researchpilot.models._stream import openai_stream
from test_cloud_protocols import call, completion

MARKER = "opaque-test-value\n 临时 "
TOOLS = [{"name": "add", "description": "Add", "parameters": {"type": "object"}}]


def response(calls, replay=MARKER):
    message = dict(
        role="assistant",
        content=None if calls else "5",
        tool_calls=calls,
        reasoning_content=replay,
    )
    return {
        "choices": [
            dict(message=message, finish_reason="tool_calls" if calls else "stop")
        ]
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_roundtrip_keeps_transport_out_of_text_events_and_history(stream):
    requests, chunks, events = [], [], []

    class MockDeepSeek:
        _cloud = "deepseek"

        async def complete(self, messages, tools):
            requests.append(encode("openai", messages, tools, deepseek=True))
            step = len(requests)
            calls = [call(index=0) | {"id": f"call-{step}"}] if step < 3 else []
            wire = response(calls, MARKER + str(step))
            if stream:
                choice = wire["choices"][0]
                deltas = [
                    {"reasoning_content": MARKER},
                    {"reasoning_content": str(step)},
                    {"content": choice["message"]["content"], "tool_calls": calls},
                ]
                wire = await openai_stream(
                    completion(deltas, choice["finish_reason"], {}),
                    chunks.append,
                    deepseek=True,
                )
            reply = decode("openai", wire, deepseek=True)
            assert "opaque-test-value" not in repr(reply) + reply.model_dump_json()
            return reply

    class Add(BaseModel):
        a: int
        b: int

    async def add(a, b):
        return a + b

    registry = ToolRegistry()
    registry.register(ToolSpec("add", "Add", Add, add))
    model = ContextProvider(MockDeepSeek())
    result = await AgentRuntime(model, registry, emit=events.append).run("sum")
    assert result.status == "completed" and result.answer == "5"
    assert chunks == (["5"] if stream else [])
    assert len(requests) == 3
    for i, body in enumerate(requests):
        assistant = [m for m in body["messages"] if m["role"] == "assistant"]
        assert [m["reasoning_content"] for m in assistant] == [
            MARKER + str(n + 1) for n in range(i)
        ]
    assert "opaque-test-value" not in str(
        (events, model.history, model.snapshots, result)
    )


def test_batch_value_appears_once_only_on_deepseek_tool_requests():
    batch = response([call() | {"id": key} for key in "ab"])

    def request_messages(reply):
        return [
            Message(role="user", content="compute"),
            Message(role="assistant", content="", tool_calls=reply.tool_calls),
            Message(role="tool", content="5", tool_call_id="a"),
            Message(role="tool", content="5", tool_call_id="b"),
        ]

    messages = request_messages(decode("openai", batch, deepseek=True))
    active = encode("openai", messages, TOOLS, deepseek=True)
    assert active["messages"][1]["reasoning_content"] == MARKER
    assert json.dumps(active).count("opaque-test-value") == 1
    inactive = request_messages(decode("openai", batch))
    restored = [Message.model_validate_json(m.model_dump_json()) for m in messages]
    for payload in (
        encode("openai", inactive, TOOLS, deepseek=True),
        encode("openai", restored, TOOLS, deepseek=True),
        encode("openai", messages, TOOLS),
        encode("openai", messages, TOOLS, gemini=True),
        encode("anthropic", messages, TOOLS),
        encode("openai", messages, [], deepseek=True),
    ):
        assert "reasoning_content" not in str(payload)
        assert "opaque-test-value" not in str(payload)


@pytest.mark.asyncio
async def test_bad_replay_cannot_reach_tool_or_stream_callback():
    bad = {"unexpected": MARKER}
    with pytest.raises(ValueError, match="Invalid DeepSeek replay data"):
        decode("openai", response([call()], replay=bad), deepseek=True)
    chunks = []
    with pytest.raises(ValueError, match="Invalid DeepSeek replay fragment"):
        await openai_stream(
            completion([{"reasoning_content": bad}], "tool_calls", {}),
            chunks.append,
            deepseek=True,
        )
    assert not chunks


@pytest.mark.asyncio
@pytest.mark.parametrize("thinking,calls", [(True, []), (False, [call(index=0)])])
async def test_stream_discards_unused_transport_fields(thinking, calls):
    deltas = [{"reasoning_content": MARKER}, {"tool_calls": calls, "content": "5"}]
    wire = await openai_stream(
        completion(deltas, "tool_calls" if calls else "stop", {}),
        lambda _: None,
        deepseek=thinking,
    )
    assert "reasoning_content" not in str(wire)
