"""Kimi and GLM tool continuations are private to the originating service."""

import json

import httpx
import pytest

from researchpilot.context import ContextProvider
from researchpilot.core.contracts import Message, ToolCall
from researchpilot.models.adapters import HTTPProvider
from researchpilot.models.cloud import CLOUD
from researchpilot.models.limits import recommendations
from researchpilot.models.provider import ModelProviderError
from test_adapters import (
    SECRET,
    TOOL,
    USER,
    anthropic_message,
    openai_call,
    openai_message,
)
from test_cloud_protocols import completion


def model(name, handler, *, model_id=None, **kwargs):
    spec = CLOUD[name]
    return HTTPProvider(
        spec.protocol,
        spec.origin,
        model_id or spec.models[0],
        SECRET,
        cloud=name,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source,other", [("kimi", "glm"), ("glm", "kimi")])
@pytest.mark.parametrize("stream", [True, False])
async def test_private_continuations_under_default_effort(source, other, stream):
    requests, chunks = [], []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        assert request.headers["authorization"] == "Bearer " + SECRET
        if len(requests) == 1:
            if stream:
                return completion(
                    [
                        {"reasoning_content": "hidden-"},
                        {"reasoning_content": "batch"},
                        {"tool_calls": [openai_call()]},
                    ],
                    "tool_calls",
                    {},
                )
            data = openai_message(None, [openai_call()], "tool_calls")
            data["choices"][0]["message"]["reasoning_content"] = "hidden-batch"
            return httpx.Response(200, json=data)
        if body["stream"]:
            return completion([{"content": "4"}], "stop", {})
        return httpx.Response(200, json=openai_message("4", [], "stop"))

    ctx = ContextProvider(
        model(source, handle, on_delta=chunks.append if stream else None)
    )
    response = await ctx.complete([USER], [TOOL])
    assert not response.content and not chunks
    rounds = [
        USER,
        Message(role="assistant", content="", tool_calls=response.tool_calls),
        Message(role="tool", tool_call_id="a", content="4"),
    ]
    assert (await ctx.complete(rounds, [TOOL])).content == "4"
    assert chunks == (["4"] if stream else [])
    assert (
        "hidden-batch"
        not in str((ctx.history, ctx.snapshots, response)) + response.model_dump_json()
    )
    assert requests[1]["messages"][-2]["reasoning_content"] == "hidden-batch"
    if source == "glm":
        assert "stream_options" not in requests[0]
        assert bool(requests[0].get("tool_stream")) is stream
        assert requests[0]["thinking"] == {"type": "enabled", "clear_thinking": False}
    else:
        assert (
            not {"thinking", "temperature", "top_p", "reasoning_effort"}
            & requests[0].keys()
        )
    await model(other, handle).complete(rounds, [TOOL])
    assert "hidden-batch" not in str(requests[-1])


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,alias", [("kimi", "kimi-k2.6"), ("glm", "glm-4.7")])
@pytest.mark.parametrize("effort", ["none", "enabled"])
async def test_switch_models_never_send_effort(provider, alias, effort):
    def handle(request):
        body = json.loads(request.content)
        assert body["thinking"] == {
            "type": "enabled" if effort == "enabled" else "disabled"
        }
        assert "reasoning_effort" not in body
        return httpx.Response(200, json=openai_message("4", [], "stop"))

    await model(provider, handle, model_id=alias, reasoning_effort=effort).complete(
        [USER], []
    )


@pytest.mark.parametrize("name", ["claude", "kimi", "glm", "gemini"])
def test_fixed_origin_protocol_and_recommended_limits(name):
    spec = CLOUD[name]
    with pytest.raises(ValueError, match="endpoint"):
        HTTPProvider(
            spec.protocol, "https://example.invalid", spec.models[0], SECRET, cloud=name
        )
    wrong = "openai" if spec.protocol == "anthropic" else "anthropic"
    with pytest.raises(ValueError, match="protocol"):
        HTTPProvider(wrong, spec.origin, spec.models[0], SECRET, cloud=name)
    for alias in spec.models:
        limits = recommendations(name, alias)
        assert limits.resolve({})[1] == 32768
        assert limits.resolve({"max_tokens": 7000, "context_window": 10000}) == (
            10000,
            7000,
        )
        if limits.max_output:
            with pytest.raises(ValueError):
                limits.resolve({"max_tokens": limits.max_output + 1})


@pytest.mark.asyncio
@pytest.mark.parametrize("name,alias", [("kimi", "kimi-k2.6"), ("glm", "glm-4.7")])
async def test_off_still_parses_unindexed_calls_without_replay(name, alias):
    def handle(request):
        return completion(
            [{"tool_calls": [openai_call()], "reasoning_content": "hidden"}],
            "tool_calls",
            {},
        )

    provider = model(
        name, handle, model_id=alias, reasoning_effort="none", on_delta=lambda _: None
    )
    result = await provider.complete([USER], [TOOL])
    assert result.tool_calls[0].name == "inc"
    assert result.tool_calls[0].compatible_replay is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["kimi", "glm", "gemini", "claude"])
async def test_account_for_private_bytes_only_while_batch_is_retained(name):
    opaque = "private-marker-" + "z" * 4200
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) > 1:
            assert opaque not in request.content.decode()
            if name == "claude":
                return httpx.Response(
                    200,
                    json=anthropic_message(
                        [dict(type="text", text="done")], "end_turn"
                    ),
                )
            return httpx.Response(200, json=openai_message("done", [], "stop"))
        if name == "claude":
            data = anthropic_message(
                [
                    dict(type="thinking", thinking="", signature=opaque),
                    dict(type="tool_use", name="inc", id="a", input={"x": 3}),
                ],
                "tool_use",
            )
        else:
            call = openai_call()
            if name == "gemini":
                call["extra_content"] = {"google": {"thought_signature": opaque}}
            data = openai_message(None, [call], "tool_calls")
            if name != "gemini":
                data["choices"][0]["message"]["reasoning_content"] = opaque
        return httpx.Response(200, json=data)

    ctx = ContextProvider(model(name, handle), limit=1124, reserve=100)
    result = await ctx.complete([USER], [TOOL])
    rounds = [
        USER,
        Message(role="assistant", content="", tool_calls=result.tool_calls),
        Message(role="tool", tool_call_id="a", content="4"),
    ]
    with pytest.raises(ModelProviderError, match="Insufficient context"):
        await ctx.complete(rounds, [TOOL])
    assert ctx.overflow and len(requests) == 1
    rounds.extend(
        [
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="b", name="inc", arguments={"x": 4})],
            ),
            Message(role="tool", tool_call_id="b", content="5"),
        ]
    )
    assert (await ctx.complete(rounds, [TOOL])).content == "done"
    snap = ctx.snapshots[-1]
    assert snap["before_tokens"] > ctx.input_limit > snap["estimated_tokens"]
    assert snap["removed_groups"] == 1 and not ctx.overflow
    assert "private-marker-" not in str((ctx.history, ctx.snapshots))
