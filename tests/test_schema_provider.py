"""Opt-in review schema must never overwrite, salvage or retry a verdict."""

import json

import httpx
import pytest

from researchpilot.models.provider import ModelProviderError
from researchpilot.verification import VerifierAgent
from researchpilot.verification.schema_provider import SchemaReviewProvider

URL = "http://127.0.0.1:18086"
FACTS = dict(kind="sum", tools=["add"], a=2, b=3)


def test_only_openai_non_streaming_review_profiles_are_supported():
    with pytest.raises(ValueError):
        SchemaReviewProvider("anthropic", URL, "model")
    with pytest.raises(ValueError):
        SchemaReviewProvider("openai", URL, "model", on_delta=print)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"status":"PASSED","reason":"sum correct","missing":[]}', "PASSED"),
        ('{"status":"FAILED","reason":"insufficient proof","missing":[]}', "FAILED"),
        ('{"status":"PASSED","reason":"ok","missing":["proof"]}', "INCONCLUSIVE"),
        ('{"status":"PASSED","reason":"ok","missing_list":[]}', "INCONCLUSIVE"),
        (
            '{"status":"PASSED","status":"FAILED","reason":"ok","missing":[]}',
            "INCONCLUSIVE",
        ),
        (
            '\x60\x60\x60json\n{"status":"PASSED","reason":"ok","missing":[]}\n\x60\x60\x60',
            "INCONCLUSIVE",
        ),
    ],
)
async def test_schema_restricts_format_without_deciding_for_the_reviewer(
    tmp_path, content, expected
):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    provider = SchemaReviewProvider(
        protocol="openai",
        base_url=URL,
        model="local",
        max_tokens=153,
        transport=httpx.MockTransport(respond),
    )
    reviewer = VerifierAgent(tmp_path, provider)
    verdict = await reviewer.verify("2 + 3", "5", FACTS)
    assert verdict["status"] == expected
    (request,) = requests
    assert request.url.path == "/v1/chat/completions"
    assert "authorization" not in request.headers
    assert int(request.headers["content-length"]) == len(request.content)
    data = json.loads(request.content)
    assert data["max_tokens"] == 153 and not data["stream"] and "tools" not in data
    assert [m["role"] for m in data["messages"]] == ["system", "user"]
    assert json.loads(data["messages"][1]["content"])["checks"]["expected"] == "5"
    fmt = data["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    schema = fmt["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "reason", "missing"}
    assert set(schema["properties"]["status"]["enum"]) == {
        "PASSED",
        "FAILED",
        "INCONCLUSIVE",
    }


@pytest.mark.asyncio
async def test_no_tools_or_fallback_after_server_rejects_schema(tmp_path):
    calls = []

    def reject(request):
        calls.append(request)
        return httpx.Response(400, text="unsupported format")

    provider = SchemaReviewProvider(
        "openai", URL, "local", transport=httpx.MockTransport(reject)
    )
    with pytest.raises(ModelProviderError):
        await provider.complete([], [{"name": "write"}])
    assert not calls
    reviewer = VerifierAgent(tmp_path, provider)
    mismatch = await reviewer.verify("2 + 3", "15", FACTS)
    assert mismatch["status"] == "FAILED" and not calls
    unavailable = await reviewer.verify("2 + 3", "5", FACTS)
    assert unavailable["status"] == "INCONCLUSIVE"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_default_transport_reaches_schema_server_without_injected_client(
    tmp_path, monkeypatch
):
    def respond(request):
        assert json.loads(request.content)["response_format"]["type"] == "json_schema"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"status":"PASSED","reason":"sum correct","missing":[]}',
                        },
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(respond)
    )
    provider = SchemaReviewProvider("openai", URL, "model")
    reviewer = VerifierAgent(tmp_path, provider)
    for _ in range(2):
        assert (await reviewer.verify("2 + 3", "5", FACTS))["status"] == "PASSED"
