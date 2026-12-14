"""Stateless model calls, including a real tool round over simulated HTTP."""

import json
import httpx
import pytest

from researchpilot.core.contracts import Message
from researchpilot.models._responses import ResponsesProtocol
from researchpilot.models.provider import ModelProviderError


USER = Message(role="user", content="Calculate both sums")
TOOL = {"name": "add", "description": "Add", "parameters": {"type": "object"}}
CIPHER = "opaque-cipher"
SECRET = "hidden-summary"
MODEL = "gpt-6.3-astra"


def call(tag):
    return dict(
        type="function_call",
        id="fc_" + tag,
        call_id="call_" + tag,
        status="completed",
        name="add",
        arguments='{"a":2,"b":3}',
    )


def text(value, phase="final_answer"):
    return dict(
        type="message",
        role="assistant",
        phase=phase,
        status="completed",
        content=[dict(type="output_text", text=value)],
    )


def complete(*items):
    return dict(
        status="completed",
        output=items,
        error=None,
        incomplete_details=None,
        usage=dict(
            input_tokens=14, input_tokens_details={"cached_tokens": 9}, output_tokens=4
        ),
    )


def sse(*events):
    return httpx.Response(
        200, text="".join("data: " + json.dumps(e) + "\n\n" for e in events)
    )


def encode(wire, messages, stream=False, effort=None):
    return wire.encode(
        messages, [TOOL], model=MODEL, max_tokens=4096, effort=effort, stream=stream
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_two_calls_with_matching_outputs_and_private_replay(stream):
    wire = ResponsesProtocol()
    chunks = []
    callback = chunks.append if stream else None
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        assert body["reasoning"] == {"effort": "max"}
        assert body["model"] == MODEL and body["store"] is False
        assert body["include"] == ["reasoning.encrypted_content"]
        assert body["max_output_tokens"] == 4096 and body["stream"] is stream
        assert body["tools"] == [dict(type="function", strict=False, **TOOL)]
        assert "previous_response_id" not in body and SECRET not in str(body)
        if len(bodies) == 1:
            assert body["input"] == [{"role": "user", "content": USER.content}]
            data = complete(
                dict(
                    type="reasoning",
                    status=None,
                    id="rs_1",
                    encrypted_content=CIPHER,
                    summary=[dict(type="summary_text", text=SECRET)],
                ),
                text("Checking", "commentary"),
                call("a"),
                call("b"),
            )
            delta = "Checking"
        else:
            _, reasoning, intro, a, b, out_b, out_a = body["input"]
            assert reasoning["encrypted_content"] == CIPHER
            assert intro["phase"] == "commentary"
            assert a["call_id"] == out_a["call_id"] == "call_a"
            assert b["call_id"] == out_b["call_id"] == "call_b"
            assert out_a["type"] == out_b["type"] == "function_call_output"
            assert out_b["output"] == "5"
            data = complete(text("Both are 5"))
            delta = "Both are 5"
        if stream:
            return sse(
                {"type": "response.reasoning_summary_text.delta", "delta": SECRET},
                {"type": "response.output_text.delta", "delta": delta},
                {"type": "response.completed", "response": data},
            )
        return httpx.Response(200, json=data)

    history = [USER]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        for step in (1, 2):
            body = encode(wire, history, stream, "max")
            res = await c.post("https://api.openai.com/v1/responses", json=body)
            result = await wire.decode(res, callback)
            assert result.input_tokens == 14 and result.cached_tokens == 9
            assert result.output_tokens == 4
            assert all(v not in result.model_dump_json() for v in (CIPHER, SECRET))
            if step == 1:
                assert len(result.tool_calls) == 2
                history.append(
                    Message(
                        role="assistant",
                        content=result.content,
                        tool_calls=result.tool_calls,
                    )
                )
                for tool in reversed(result.tool_calls):
                    history.append(
                        Message(role="tool", content="5", tool_call_id=tool.id)
                    )
    assert result.content == "Both are 5"
    assert chunks == (["Checking", "Both are 5"] if stream else [])
    assert CIPHER not in str(encode(wire, history))


@pytest.mark.asyncio
@pytest.mark.parametrize("modified", ["goal", "arguments", "fresh"])
async def test_never_replay_cached_items_on_other_input(modified):
    wire = ResponsesProtocol()
    assert "reasoning" not in encode(wire, [USER])
    data = complete(
        dict(type="reasoning", id="rs", encrypted_content=CIPHER), call("x")
    )
    reply = await wire.decode(httpx.Response(200, json=data), None)
    history = [
        USER,
        Message(role="assistant", content="", tool_calls=reply.tool_calls),
        Message(role="tool", content="ok", tool_call_id="call_x"),
    ]
    if modified == "goal":
        history[0] = Message(role="user", content="another task")
    if modified == "arguments":
        history[1].tool_calls[0].arguments["a"] = 12
    if modified == "fresh":
        encode(wire, [USER])
    assert CIPHER not in str(encode(wire, history))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        {"type": "response.failed"},
        {"type": "error"},
        {"type": "response.incomplete"},
        {"type": "response.output_item.done", "item": call("x")},
    ],
)
async def test_no_partial_tools_on_stream_errors_or_truncation(event):
    with pytest.raises(ModelProviderError):
        await ResponsesProtocol().decode(sse(event), lambda _: None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        complete(),
        complete(call("a"), call("a")),
        complete(dict(call("x"), arguments='{"x":1,"x":2}')),
        complete(dict(call("x"), status="in_progress")),
        complete(dict(text("x"), role="user")),
        complete(
            dict(type="message", role="assistant", content=[dict(type="refusal")])
        ),
        dict(complete(call("x")), status="incomplete"),
        dict(complete(call("x")), error=SECRET),
        dict(complete(call("x")), usage=[]),
    ],
)
async def test_invalid_responses(data):
    with pytest.raises(ModelProviderError) as exc:
        await ResponsesProtocol().decode(httpx.Response(200, json=data), None)
    assert SECRET not in str(exc.value)
