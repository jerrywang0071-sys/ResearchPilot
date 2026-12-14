"""Wire-level cloud regressions, using exclusively in-process HTTP fixtures."""

import json

import httpx
import pytest
from pydantic import BaseModel

from researchpilot import AgentRuntime, ToolRegistry, ToolSpec
from researchpilot.context import ContextProvider
from researchpilot.core.contracts import Message, ModelResponse
from researchpilot.models.adapters import HTTPProvider, ModelHTTPError
from researchpilot.models.provider import ModelProviderError

HOSTS = {
    "gpt": ("https://api.openai.com", "/v1/chat/completions"),
    "gemini": (
        "https://generativelanguage.googleapis.com",
        "/v1beta/openai/chat/completions",
    ),
    "deepseek": ("https://api.deepseek.com", "/chat/completions"),
}
KEY = "test-key-only"
SIGNATURE = "opaque-test-signature"
METADATA = {"google": {"thought_signature": SIGNATURE}}
GOAL = Message(role="user", content="compute")


def provider(cloud, handler, **opts):
    return HTTPProvider(
        "openai",
        HOSTS[cloud][0],
        "sample",
        KEY,
        cloud=cloud,
        transport=httpx.MockTransport(handler),
        **opts,
    )


def completion(deltas, finish, usage):
    events = [{"choices": [{"index": 0, "delta": d}]} for d in deltas]
    events.append(
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
            "usage": usage,
        }
    )
    return httpx.Response(
        200,
        text="".join("data: " + json.dumps(e) + "\n\n" for e in events)
        + "data: [DONE]\n\n",
    )


def call(**extra):
    return dict(
        id="sum_01",
        type="function",
        function=dict(name="add", arguments='{"a":2,"b":3}'),
        **extra,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cloud", HOSTS)
@pytest.mark.parametrize("stream", [False, True])
async def test_two_turn_tool_use_cloud_contract(cloud, stream):
    payloads = []
    chunks = []
    values = []
    usage = {"prompt_tokens": 30, "completion_tokens": 4}
    if cloud == "deepseek":
        usage["prompt_cache_hit_tokens"] = 9

    def handler(request):
        assert str(request.url) == "".join(HOSTS[cloud])
        assert request.headers["authorization"] == "Bearer " + KEY
        data = json.loads(request.content)
        payloads.append(data)
        assert data["model"] == "sample" and data["stream"] is stream
        assert ("stream_options" in data) == stream
        assert data["tools"][0]["function"]["name"] == "add"
        assert KEY not in str(data) and "private-reasoning" not in str(data)
        if cloud == "gpt":
            assert data["max_completion_tokens"] == 535 and "max_tokens" not in data
        else:
            assert data["max_tokens"] == 535 and "max_completion_tokens" not in data
        if cloud == "deepseek":
            assert data["thinking"] == {"type": "disabled"}
        else:
            assert "thinking" not in data

        if len(payloads) == 1:
            # Google can omit the chunk index and end with 'stop' after a tool.
            tool = call(extra_content=METADATA)
            if cloud != "gemini" and stream:
                tool.update(index=0)
            body = dict(tool_calls=[tool], reasoning_content="private-reasoning")
            finish = "stop" if cloud == "gemini" else "tool_calls"
        else:
            assistant, result = data["messages"][-2:]
            (sent,) = assistant["tool_calls"]
            assert sent["id"] == result["tool_call_id"] == "sum_01"
            assert json.loads(result["content"])["output"] == 5
            if cloud == "gemini":
                assert sent["extra_content"] == METADATA
            else:
                assert SIGNATURE not in str(data)
            body = dict(content="5")
            finish = "stop"

        if stream:
            return completion([body], finish, usage)
        return httpx.Response(
            200,
            json=dict(
                choices=[
                    dict(message=dict(role="assistant", **body), finish_reason=finish)
                ],
                usage=usage,
            ),
        )

    class Add(BaseModel):
        a: int
        b: int

    async def add(a, b):
        values.append((a, b))
        return a + b

    registry = ToolRegistry()
    registry.register(ToolSpec("add", "Add", Add, add))
    events = []
    model = ContextProvider(
        provider(
            cloud, handler, max_tokens=535, on_delta=chunks.append if stream else None
        )
    )
    result = await AgentRuntime(model, registry, emit=events.append).run(GOAL.content)
    assert result.status == "completed" and result.answer == "5"
    assert values == [(2, 3)] and len(payloads) == 2
    assert chunks == (["5"] if stream else [])
    assert model.snapshots[1]["input_tokens"] == 30
    if cloud == "deepseek":
        assert model.snapshots[1]["cached_tokens"] == 9
    for secret in (KEY, SIGNATURE, "private-reasoning"):
        assert secret not in str((events, model.history, model.snapshots, result))


@pytest.mark.asyncio
async def test_gemini_signed_fragments_not_disclosed_to_another_provider():
    tool = call(index=0)
    tool["function"]["arguments"] = '{"a":2,'
    tail = {"index": 0, "function": {"arguments": '"b":3}'}, "extra_content": METADATA}

    def handle(_):
        return completion([{"tool_calls": [t]} for t in (tool, tail)], "tool_calls", {})

    reply = await provider("gemini", handle, on_delta=lambda _: None).complete(
        [GOAL], []
    )
    copy = ModelResponse.model_validate(reply.model_copy(deep=True))
    assert copy.tool_calls[0].google_signature == SIGNATURE
    assert SIGNATURE not in repr(copy) + copy.model_dump_json()
    messages = [
        GOAL,
        Message(role="assistant", content="", tool_calls=copy.tool_calls),
        Message(role="tool", tool_call_id="sum_01", content="5"),
    ]

    def handle_other(request):
        assert SIGNATURE not in request.content.decode()
        return completion([{"content": "5"}], "stop", {})

    result = await provider("gpt", handle_other, on_delta=lambda _: None).complete(
        messages, []
    )
    assert result.content == "5"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 400, 401, 402, 403, 404, 429, 500])
async def test_status_code_without_response_or_secret(status):
    def handler(_):
        return httpx.Response(
            status, headers={"location": "https://elsewhere.invalid"}, text=KEY
        )

    with pytest.raises(ModelHTTPError) as error:
        await provider("deepseek", handler).complete([GOAL], [])
    assert isinstance(error.value, ModelProviderError)
    assert error.value.status_code == status
    assert KEY not in str(error.value) + repr(error.value)


@pytest.mark.parametrize(
    "cloud,base,key,protocol",
    [
        ("unknown", "https://api.openai.com", KEY, "openai"),
        ("deepseek", "https://api.openai.com", KEY, "openai"),
        ("gpt", "https://api.openai.com.invalid", KEY, "openai"),
        ("gpt", "https://api.openai.com/path", KEY, "openai"),
        ("gemini", "http://localhost", KEY, "openai"),
        ("gemini", "https://generativelanguage.googleapis.com", KEY, "anthropic"),
        ("gemini", "https://generativelanguage.googleapis.com", "", "openai"),
        ("deepseek", "https://api.deepseek.com", KEY + "\n", "openai"),
    ],
)
def test_cloud_credentials_are_bound_to_the_selected_provider(
    cloud, base, key, protocol
):
    with pytest.raises(ValueError) as error:
        HTTPProvider(protocol, base, "test", key, cloud=cloud)
    assert KEY not in str(error.value)
