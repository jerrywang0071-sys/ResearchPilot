"""Only observed token counters may survive a truncated generation."""

import json

import httpx
import pytest

from researchpilot.core.contracts import Message
from researchpilot.models.adapters import HTTPProvider
from researchpilot.models.provider import ModelOutputLimit

PRIVATE = "not-for-diagnostics"


class TerminalFrame(httpx.AsyncByteStream):
    """There may be neither a usage trailer nor a close after the stop reason."""

    def __init__(self, frames):
        self.frames = frames

    async def __aiter__(self):
        for frame in self.frames:
            yield ("data: " + json.dumps(frame) + "\n\n").encode()
        pytest.fail("read past the truncation event")


async def truncated(protocol, body, stream=False):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if stream:
            return httpx.Response(200, stream=TerminalFrame(body))
        return httpx.Response(200, json=body)

    provider = HTTPProvider(
        "anthropic" if protocol == "anthropic" else "openai",
        "https://api.openai.com" if protocol == "responses" else "http://127.0.0.1",
        "gpt-6.3-astra" if protocol == "responses" else "sample",
        api_key=PRIVATE,
        transport=httpx.MockTransport(handler),
        on_delta=(lambda text: None) if stream else None,
    )
    with pytest.raises(ModelOutputLimit) as captured:
        await provider.complete([Message(role="user", content="test")], [])
    assert len(calls) == 1
    exc = captured.value
    assert PRIVATE not in repr((exc, vars(exc)))
    return exc.input_tokens, exc.output_tokens, exc.cached_tokens


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "cached",
    [{"prompt_cache_hit_tokens": 5}, {"prompt_tokens_details": {"cached_tokens": 5}}],
)
async def test_chat_length(stream, cached):
    choice = dict(index=0, finish_reason="length")
    choice["delta" if stream else "message"] = dict(
        content=PRIVATE, reasoning_content=PRIVATE
    )
    body = dict(
        choices=[choice],
        usage=dict(prompt_tokens=15, completion_tokens=4096, other=PRIVATE, **cached),
    )
    assert await truncated("openai", [body] if stream else body, stream) == (
        15,
        4096,
        5,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_responses_partial_output(stream):
    body = dict(
        status="incomplete",
        incomplete_details={"reason": "max_output_tokens"},
        output=[dict(type="reasoning", encrypted_content=PRIVATE)],
        usage=dict(
            input_tokens=15,
            output_tokens=40,
            input_tokens_details=dict(cached_tokens=0),
        ),
    )
    if stream:
        body = [dict(type="response.incomplete", response=body)]
    assert await truncated("responses", body, stream) == (15, 40, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_anthropic_counts_cache_once(stream):
    usage = dict(
        input_tokens=8, cache_creation_input_tokens=2, cache_read_input_tokens=5
    )
    if stream:
        body = [
            dict(type="message_start", message=dict(role="assistant", usage=usage)),
            dict(
                type="message_delta",
                delta={"stop_reason": "max_tokens"},
                usage=dict(output_tokens=25),
            ),
        ]
    else:
        body = dict(
            stop_reason="max_tokens",
            content=PRIVATE,
            usage=dict(usage, output_tokens=25),
        )
    assert await truncated("anthropic", body, stream) == (15, 25, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "usage",
    [
        None,
        PRIVATE,
        {},
        {
            "prompt_tokens": True,
            "completion_tokens": -1,
            "prompt_tokens_details": PRIVATE,
        },
    ],
)
async def test_bad_usage_still_stops_without_retries(usage):
    body = dict(choices=[dict(finish_reason="length")], usage=usage)
    assert await truncated("openai", body) == (None, None, None)


@pytest.mark.asyncio
async def test_invalid_fields_do_not_mask_valid_counters():
    body = dict(
        stop_reason="max_tokens",
        usage=dict(input_tokens=9, cache_read_input_tokens=2.5, output_tokens=0),
    )
    assert await truncated("anthropic", body) == (None, 0, None)
    body = dict(
        incomplete_details=dict(reason="max_output_tokens"),
        usage=dict(input_tokens=12, output_tokens="45", input_tokens_details=PRIVATE),
    )
    assert await truncated("responses", body) == (12, None, None)


@pytest.mark.asyncio
async def test_earlier_usage_survives_but_initial_generation_is_not_a_total():
    frames = [
        dict(choices=[], usage=dict(prompt_tokens=28, completion_tokens=8)),
        dict(choices=[dict(index=0, delta={}, finish_reason="length")]),
    ]
    assert await truncated("openai", frames, True) == (28, 8, None)
    message = dict(role="assistant", usage=dict(input_tokens=10, output_tokens=1))
    frames = [
        dict(type="message_start", message=message),
        dict(type="message_delta", delta={"stop_reason": "max_tokens"}),
    ]
    assert await truncated("anthropic", frames, True) == (10, None, None)
