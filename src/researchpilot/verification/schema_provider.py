"""Opt-in OpenAI-compatible structured responses for a tool-free review."""

import json
from collections.abc import Sequence

import httpx

from researchpilot.core.contracts import Message, ModelResponse
from researchpilot.models.adapters import HTTPProvider
from researchpilot.models.provider import ModelProviderError

_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "review",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["PASSED", "FAILED", "INCONCLUSIVE"],
                },
                "reason": {"type": "string"},
                "missing": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["status", "reason", "missing"],
        },
    },
}


class _ReviewTransport(httpx.AsyncBaseTransport):
    """Augment only HTTPProvider's outgoing JSON. Return the unmodified response."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None):
        self._transport = (
            transport
            if transport is not None
            else httpx.AsyncHTTPTransport(trust_env=False)
        )

    async def __aenter__(self):
        await self._transport.__aenter__()
        return self

    async def __aexit__(self, *args):
        await self._transport.__aexit__(*args)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payload["response_format"] = _FORMAT
        headers = request.headers.copy()
        del headers["content-length"]
        updated = httpx.Request(
            request.method,
            request.url,
            json=payload,
            headers=headers,
            extensions=request.extensions,
        )
        return await self._transport.handle_async_request(updated)


class SchemaReviewProvider(HTTPProvider):
    def __init__(
        self,
        protocol: str,
        base_url: str,
        model: str,
        api_key: str = "",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        **kwargs,
    ):
        if protocol != "openai" or kwargs.get("on_delta") is not None:
            raise ValueError(
                "Schema review requires non-streaming OpenAI-compatible requests"
            )
        super().__init__(
            protocol,
            base_url,
            model,
            api_key,
            transport=_ReviewTransport(transport),
            **kwargs,
        )

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[dict]
    ) -> ModelResponse:
        if tools:
            raise ModelProviderError("Review tools are disabled")
        return await super().complete(messages, tools)
