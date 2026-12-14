import asyncio
import json

import httpx
import pytest

from researchpilot.core.contracts import Message, ModelResponse, ToolCall, ToolResult
from researchpilot.models.adapters import HTTPProvider, ModelCapabilities
from researchpilot.models.provider import ModelProviderError

PROTOCOLS = ("openai", "anthropic")
USER = Message(role="user", content="compute")
TOOL = {"name": "inc", "description": "increment", "parameters": {"type": "object"}}
CALL = ToolCall(id="a", name="inc", arguments={"x": 3})
SECRET = "placeholder-only"


def provider(protocol, handler, **kwargs):
    return HTTPProvider(
        protocol,
        "http://127.0.0.1:9123/",
        "local",
        SECRET,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def openai_call(id="a", arguments='{"x":3}'):
    return {
        "type": "function",
        "id": id,
        "function": {"name": "inc", "arguments": arguments},
    }


def openai_message(content, calls, reason):
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": calls,
                },
                "finish_reason": reason,
            }
        ]
    }


def anthropic_message(blocks, reason):
    return {
        "type": "message",
        "role": "assistant",
        "content": blocks,
        "stop_reason": reason,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", PROTOCOLS)
async def test_two_calls_and_results_round_trip(protocol):
    requests = []

    def handler(request):
        data = json.loads(request.content)
        requests.append(data)
        assert data["model"] == "local" and not data["stream"]
        assert data["max_tokens"] == 128
        if protocol == "openai":
            assert request.url.path == "/v1/chat/completions"
            assert request.headers["authorization"] == "Bearer " + SECRET
            assert data["tools"] == [{"type": "function", "function": TOOL}]
            assert data["messages"][0] == {"role": "system", "content": "rules"}
            if len(requests) == 1:
                response = openai_message(
                    None, [openai_call(), openai_call("b")], "tool_calls"
                )
                response["usage"] = {"prompt_tokens": 17, "completion_tokens": 3}
            else:
                assistant, a, b = data["messages"][2:]
                assert [c["id"] for c in assistant["tool_calls"]] == ["a", "b"]
                assert json.loads(
                    assistant["tool_calls"][0]["function"]["arguments"]
                ) == {"x": 3}
                assert [a["tool_call_id"], b["tool_call_id"]] == ["a", "b"]
                assert a["role"] == b["role"] == "tool"
                assert ToolResult.model_validate_json(a["content"]).output == 4
                response = openai_message("done", [], "stop")
        else:
            assert request.url.path == "/v1/messages"
            assert request.headers["x-api-key"] == SECRET
            assert request.headers["anthropic-version"] == "2023-06-01"
            assert data["system"] == "rules" and data["messages"][0]["role"] == "user"
            assert data["tools"] == [
                {
                    "name": "inc",
                    "description": "increment",
                    "input_schema": {"type": "object"},
                }
            ]
            blocks = [
                {"type": "tool_use", "id": i, "name": "inc", "input": {"x": 3}}
                for i in ("a", "b")
            ]
            if len(requests) == 1:
                response = anthropic_message(blocks, "tool_use")
                response["usage"] = {
                    "input_tokens": 10,
                    "cache_creation_input_tokens": 2,
                    "cache_read_input_tokens": 5,
                    "output_tokens": 3,
                }
            else:
                assistant, user = data["messages"][1:]
                assert assistant == {"role": "assistant", "content": blocks}
                assert user["role"] == "user"
                a, b = user["content"]
                assert [a["tool_use_id"], b["tool_use_id"]] == ["a", "b"]
                assert a["type"] == b["type"] == "tool_result"
                assert ToolResult.model_validate_json(a["content"]).output == 4
                assert b["is_error"] is True
                response = anthropic_message(
                    [{"type": "text", "text": "done"}], "end_turn"
                )
        return httpx.Response(200, json=response)

    model = provider(protocol, handler, max_tokens=128)
    messages = [Message(role="system", content="rules"), USER]
    reply = await model.complete(messages, [TOOL])
    assert reply.tool_calls == [CALL, ToolCall(id="b", name="inc", arguments={"x": 3})]
    assert reply.finish_reason == "tool_calls"
    assert (reply.input_tokens, reply.output_tokens) == (17, 3)
    messages.append(
        Message(role="assistant", content=reply.content, tool_calls=reply.tool_calls)
    )
    for result in (
        ToolResult(call_id="a", ok=True, output=4),
        ToolResult(call_id="b", ok=False, error="failed"),
    ):
        messages.append(
            Message(
                role="tool",
                tool_call_id=result.call_id,
                content=result.model_dump_json(),
            )
        )
    answer = await model.complete(messages, [TOOL])
    assert answer == ModelResponse(content="done")
    assert answer.finish_reason == "stop"


def openai_stream():
    for delta, reason in (
        ({"role": "assistant", "content": "你"}, None),
        ({"content": "好"}, None),
        ({"tool_calls": [{"index": 0, **openai_call(arguments='{"x":')}]}, None),
        ({"tool_calls": [{"index": 0, "function": {"arguments": "3}"}}]}, None),
        ({}, "tool_calls"),
    ):
        yield {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
    yield {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 4}}
    yield "[DONE]"


def anthropic_stream():
    yield {
        "type": "message_start",
        "message": {
            "role": "assistant",
            "usage": {"input_tokens": 9, "output_tokens": 1},
        },
    }
    yield {"type": "ping"}
    yield {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    }
    for text in ("你", "好"):
        yield {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        }
    yield {"type": "content_block_stop", "index": 0}
    yield {
        "type": "content_block_start",
        "index": 1,
        "content_block": {"type": "tool_use", "id": "a", "name": "inc", "input": {}},
    }
    for part in ('{"x":', "3}"):
        yield {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": part},
        }
    yield {"type": "content_block_stop", "index": 1}
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use"},
        "usage": {"output_tokens": 4},
    }
    yield {"type": "message_stop"}


def sse(events):
    for event in events:
        if isinstance(event, dict) and "type" in event:
            yield f"event: {event['type']}\n".encode()
        data = (
            event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
        )
        yield f"data: {data}\n\n".encode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "protocol,source", [("openai", openai_stream), ("anthropic", anthropic_stream)]
)
async def test_stream_emits_before_eof_and_assembles_tool_arguments(protocol, source):
    deltas = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": keepalive\n\n"
            for chunk in sse(source()):
                if "好".encode() in chunk:
                    assert deltas == ["你"]
                yield chunk[:-3]
                yield chunk[-3:]

    def handler(request):
        data = json.loads(request.content)
        assert data["stream"] is True
        if protocol == "openai":
            assert data["stream_options"]["include_usage"] is True
        return httpx.Response(200, stream=Stream())

    result = await provider(protocol, handler, on_delta=deltas.append).complete(
        [USER], [TOOL]
    )
    assert deltas == ["你", "好"]
    assert result == ModelResponse(
        content="你好", tool_calls=[CALL], input_tokens=9, output_tokens=4
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "protocol,events",
    [
        ("openai", list(openai_stream())[:-1]),
        ("openai", ["[DONE]"]),
        ("openai", [{"error": {"message": SECRET}}, "[DONE]"]),
        ("anthropic", list(anthropic_stream())[:-1]),
        ("anthropic", [{"type": "error", "error": {"message": SECRET}}]),
        ("anthropic", [{"type": "message_stop"}]),
        (
            "anthropic",
            [e for e in anthropic_stream() if e["type"] != "content_block_stop"],
        ),
    ],
)
async def test_incomplete_or_failed_stream_is_not_a_response(protocol, events):
    model = provider(
        protocol,
        lambda _: httpx.Response(200, content=b"".join(sse(events))),
        on_delta=lambda _: None,
    )
    with pytest.raises(ModelProviderError) as exc:
        await model.complete([USER], [TOOL])
    assert SECRET not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "protocol,data",
    [
        ("openai", openai_message("partial", [], "length")),
        ("openai", openai_message(None, [openai_call(arguments="[]")], "tool_calls")),
        ("openai", openai_message(None, [openai_call(arguments="{")], "tool_calls")),
        (
            "openai",
            openai_message(
                None, [openai_call(arguments='{"x":1,"x":2}')], "tool_calls"
            ),
        ),
        ("openai", openai_message(None, [openai_call(), openai_call()], "tool_calls")),
        ("openai", openai_message("bad", [openai_call()], "stop")),
        ("openai", openai_message("bad", {}, "stop")),
        ("openai", {**openai_message("bad", [], "stop"), "usage": []}),
        ("openai", {"choices": []}),
        (
            "anthropic",
            anthropic_message([{"type": "text", "text": "partial"}], "max_tokens"),
        ),
        (
            "anthropic",
            anthropic_message([{"type": "text", "text": "refusal"}], "refusal"),
        ),
        (
            "anthropic",
            anthropic_message(
                [{"type": "tool_use", "name": "inc", "input": {}}], "tool_use"
            ),
        ),
        ("anthropic", anthropic_message([{"type": "text", "text": "x"}], "tool_use")),
        ("anthropic", {"type": "error", "error": {"message": SECRET}}),
    ],
)
async def test_truncated_or_invalid_reply_is_rejected(protocol, data):
    model = provider(protocol, lambda _: httpx.Response(200, json=data))
    with pytest.raises(ModelProviderError) as exc:
        await model.complete([USER], [TOOL])
    assert SECRET not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 429, 500])
async def test_http_error_is_sanitized_and_not_retried(status):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(
            status, headers={"location": "https://invalid.test/"}, text=SECRET
        )

    with pytest.raises(ModelProviderError) as exc:
        await provider("openai", handler).complete([USER], [])
    assert str(status) in str(exc.value) and SECRET not in str(exc.value)
    assert paths == ["/v1/chat/completions"]


@pytest.mark.asyncio
async def test_timeout_and_cancellation():
    def timeout(_):
        raise httpx.ReadTimeout(SECRET)

    def cancel(_):
        raise asyncio.CancelledError

    with pytest.raises(ModelProviderError) as exc:
        await provider("anthropic", timeout).complete([USER], [])
    assert SECRET not in str(exc.value)
    with pytest.raises(asyncio.CancelledError):
        await provider("anthropic", cancel).complete([USER], [])


@pytest.mark.asyncio
async def test_deadline_applies_even_when_provider_keeps_sending_events():
    class Pings(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(10):
                await asyncio.sleep(0.01)
                yield b": keepalive\n\n"
            for frame in sse(openai_stream()):
                yield frame

    model = provider(
        "openai",
        lambda _: httpx.Response(200, stream=Pings()),
        timeout_s=0.05,
        on_delta=lambda _: None,
    )
    with pytest.raises(ModelProviderError, match="timed out"):
        await model.complete([USER], [TOOL])


@pytest.mark.asyncio
async def test_invalid_utf8_is_not_silently_replaced_in_streamed_tool_name():
    content = b"".join(sse(openai_stream())).replace(b'"inc"', b'"i\xffc"')
    model = provider(
        "openai",
        lambda _: httpx.Response(200, content=content),
        on_delta=lambda _: None,
    )
    with pytest.raises(ModelProviderError):
        await model.complete([USER], [TOOL])


@pytest.mark.asyncio
async def test_invalid_history_and_disabled_capabilities_rejected_before_request():
    def unexpected(_):
        pytest.fail("request should not be sent")

    model = provider("openai", unexpected, capabilities=ModelCapabilities(tools=False))
    with pytest.raises(ModelProviderError):
        await model.complete([USER], [TOOL])
    with pytest.raises(ModelProviderError):
        await provider(
            "anthropic",
            unexpected,
            on_delta=print,
            capabilities=ModelCapabilities(streaming=False),
        ).complete([USER], [])
    with pytest.raises(ModelProviderError):
        await provider("anthropic", unexpected).complete(
            [USER, Message(role="tool", tool_call_id="x", content="4")], [TOOL]
        )


@pytest.mark.parametrize(
    "protocol,url",
    [
        ("invalid", "https://model.test"),
        ("openai", "http://model.test"),
        ("anthropic", "https://secret@model.test"),
        ("anthropic", "https://model.test/?key=secret"),
    ],
)
def test_invalid_configuration(protocol, url):
    with pytest.raises(ValueError):
        HTTPProvider(protocol, url, "local")


def test_context_window_must_leave_room_for_input():
    with pytest.raises(ValueError):
        HTTPProvider(
            "openai",
            "https://model.test",
            "local",
            max_tokens=32,
            capabilities=ModelCapabilities(context_window=32),
        )
