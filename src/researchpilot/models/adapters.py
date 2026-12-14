"""HTTP model adapters with explicit protocol and endpoint selection."""

import asyncio
import json
import math
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, PositiveInt

from researchpilot.core.contracts import Message, ModelResponse
from researchpilot.models._protocols import (
    _anthropic_blocks,
    decode,
    encode,
    parse_object,
)
from researchpilot.models._responses import ResponsesProtocol
from researchpilot.models._stream import anthropic_stream, openai_stream
from researchpilot.models.cloud import CLOUD, CloudName
from researchpilot.models.effort import (
    is_external,
    options,
    provider_for,
    use_responses,
)
from researchpilot.models.provider import ModelProviderError


@lru_cache(maxsize=1)
def _cloud_tls():
    # Share verified trust roots across proxy transports, never credentials.
    return httpx.create_ssl_context(trust_env=True)


async def cloud_client_options():
    # HTTPX reads the Windows system proxy / HTTPS_PROXY on each new client.
    return {"trust_env": True, "verify": await asyncio.to_thread(_cloud_tls)}


class ModelHTTPError(ModelProviderError):
    """Provider returned a non-success response. Never retain its body or headers."""

    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"Model HTTP {status_code}")


class ModelCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    tools: bool = True
    streaming: bool = True
    context_window: PositiveInt | None = None
    max_input: PositiveInt | None = None
    # Only the bundled launcher knows both routes serve the same local weights.
    local_delivery_retry: bool = False


class HTTPProvider:
    def __init__(
        self,
        protocol: Literal["openai", "anthropic"],
        base_url: str,
        model: str,
        api_key: str = "",
        *,
        cloud: CloudName | None = None,
        reasoning_effort: str | None = None,
        on_delta: Callable[[str], None] | None = None,
        max_tokens: int = 1024,
        timeout_s: float = 60,
        capabilities: ModelCapabilities = ModelCapabilities(),
        transport: httpx.AsyncBaseTransport | None = None,
        local_schema: dict | None = None,
        json_object: bool = False,
    ):
        if protocol not in ("openai", "anthropic") or not model.strip():
            raise ValueError("Invalid model configuration")
        if cloud is not None:
            if cloud not in CLOUD or protocol != CLOUD[cloud].protocol:
                raise ValueError("Unsupported cloud protocol")
            origin, path = CLOUD[cloud].origin, CLOUD[cloud].inference_path
            if base_url.removesuffix("/") != origin:
                raise ValueError("Incorrect cloud endpoint")
            if not api_key or not all("!" <= c <= "~" for c in api_key):
                raise ValueError("Invalid cloud API key")
        else:
            path = "/v1/messages" if protocol == "anthropic" else "/v1/chat/completions"
        url = httpx.URL(base_url)
        local = url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.host
            or url.userinfo
            or url.query
            or url.fragment
            or (not local and url.scheme != "https")
        ):
            raise ValueError("Use a trusted HTTPS endpoint or a loopback HTTP server")
        if (
            type(max_tokens) is not int
            or max_tokens <= 0
            or (
                capabilities.context_window
                and max_tokens >= capabilities.context_window
            )
        ):
            raise ValueError("Invalid output token limit")
        if (
            type(timeout_s) not in (float, int)
            or not math.isfinite(timeout_s)
            or timeout_s <= 0
        ):
            raise ValueError("Invalid timeout")
        profile = dict(protocol=protocol, model=model, base_url=base_url, cloud=cloud)
        levels = options(profile)
        if reasoning_effort is not None and reasoning_effort not in levels.levels:
            raise ValueError("Unsupported reasoning effort for this model")
        self._thinking = levels.thinking if cloud else None
        self.reasoning_effort = reasoning_effort
        self._provider = provider_for(profile)
        self._responses = None
        if use_responses(self._provider, model):
            self._responses = ResponsesProtocol()
            path = "/v1/responses"
        self.external = is_external(base_url)
        if local_schema is not None and (self.external or protocol != "openai"):
            raise ValueError("Local structured output requires loopback OpenAI")
        self._local_schema = local_schema
        if json_object and self._provider != "deepseek":
            raise ValueError("JSON object mode requires a DeepSeek endpoint")
        self._json_object = json_object
        self._cloud = cloud
        self._endpoint = base_url.rstrip("/") + path
        self._headers = {}
        if cloud is not None:
            self._headers = CLOUD[cloud].headers(api_key)
        elif protocol == "anthropic":
            self._headers["anthropic-version"] = "2023-06-01"
            if api_key:
                self._headers["x-api-key"] = api_key
        elif api_key:
            self._headers["authorization"] = "Bearer " + api_key
        self.protocol = protocol
        self.model = model
        self.max_tokens = max_tokens
        self.capabilities = capabilities
        self._on_delta = on_delta
        self._timeout = timeout_s
        self._transport = transport

    def replay_bytes(self, message: Message, with_tools: bool) -> int:
        """Count only extra fields sent on this route. Never serialize them to the audit."""
        calls = message.tool_calls
        if not calls:
            return 0
        first = calls[0]
        if self._provider == "gemini":
            extra = [
                {"extra_content": {"google": {"thought_signature": c.google_signature}}}
                for c in calls
                if c.google_signature
            ]
        elif not with_tools:
            return 0
        elif self._cloud == "claude" and first.anthropic_replay:
            extra = [
                block
                for block in _anthropic_blocks(message, True)
                if block["type"] in ("thinking", "redacted_thinking")
            ]
        elif (
            self._provider == "deepseek"
            and self.reasoning_effort
            and first.deepseek_replay
        ):
            extra = {"reasoning_content": first.deepseek_replay.get_secret_value()}
        elif (
            first.compatible_replay
            and first.compatible_replay[0] == self._cloud
            and self.reasoning_effort != "none"
        ):
            extra = {"reasoning_content": first.compatible_replay[1].get_secret_value()}
        else:
            return 0
        if not extra:
            return 0
        return len(
            json.dumps(extra, ensure_ascii=False, separators=(",", ":")).encode()
        )

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[dict]
    ) -> ModelResponse:
        stream = self._on_delta is not None
        if stream and not self.capabilities.streaming:
            raise ModelProviderError("Streaming is disabled for this model")
        if tools and not self.capabilities.tools:
            raise ModelProviderError("Tools are disabled for this model")
        if tools and self._local_schema is not None:
            raise ModelProviderError("Local structured output does not support tools")
        try:
            effort = self.reasoning_effort
            gemini = self._provider == "gemini"
            deepseek = self._provider == "deepseek" and effort is not None
            claude = self._cloud == "claude"
            compatible = (
                self._cloud
                if self._cloud in ("kimi", "glm") and effort != "none"
                else None
            )
            if self._responses:
                payload = self._responses.encode(
                    messages,
                    tools,
                    model=self.model,
                    max_tokens=self.max_tokens,
                    effort=effort,
                    stream=stream,
                )
            else:
                payload = encode(
                    self.protocol,
                    messages,
                    tools,
                    gemini=gemini,
                    deepseek=deepseek,
                    claude=claude,
                    compatible=compatible,
                )
                payload.update(model=self.model, stream=stream)
                if self._local_schema is not None:
                    payload["response_format"] = {
                        "type": "json_schema",
                        "json_schema": self._local_schema,
                    }
                elif self._json_object:
                    payload["response_format"] = {"type": "json_object"}
                limit = (
                    "max_completion_tokens" if self._provider == "gpt" else "max_tokens"
                )
                payload[limit] = self.max_tokens
                if self._provider == "deepseek":
                    payload["thinking"] = {
                        "type": "enabled" if deepseek else "disabled"
                    }
                if self._thinking == "preserved":
                    payload["thinking"] = {"type": "enabled", "clear_thinking": False}
                if self._thinking == "switch" and effort is not None:
                    payload["thinking"] = {
                        "type": "enabled" if effort == "enabled" else "disabled"
                    }
                elif effort is not None:
                    if self.protocol == "anthropic":
                        payload["output_config"] = {"effort": effort}
                        if self._thinking == "adaptive":
                            payload["thinking"] = {
                                "type": "adaptive",
                                "display": "omitted",
                            }
                    else:
                        payload["reasoning_effort"] = effort
                if stream and self._cloud == "glm":
                    if tools:
                        payload["tool_stream"] = True
                elif stream and self.protocol == "openai" and self._cloud != "kimi":
                    payload["stream_options"] = {"include_usage": True}
            network = (
                await cloud_client_options() if self.external else {"trust_env": False}
            )
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    transport=self._transport,
                    timeout=self._timeout,
                    follow_redirects=False,
                    **network,
                ) as client,
                client.stream(
                    "POST", self._endpoint, headers=self._headers, json=payload
                ) as response,
            ):
                if not response.is_success:
                    raise ModelHTTPError(response.status_code)
                if self._responses:
                    result = await self._responses.decode(response, self._on_delta)
                else:
                    if self._on_delta is None:
                        data = parse_object(await response.aread())
                    elif self.protocol == "openai":
                        data = await openai_stream(
                            response,
                            self._on_delta,
                            gemini=gemini,
                            deepseek=deepseek,
                            compatible=compatible,
                            unindexed=self._cloud in ("kimi", "glm"),
                        )
                    else:
                        data = await anthropic_stream(
                            response, self._on_delta, claude=claude
                        )
                    result = decode(
                        self.protocol,
                        data,
                        gemini=gemini,
                        deepseek=deepseek,
                        claude=claude,
                        compatible=compatible,
                    )
                if result.tool_calls and not self.capabilities.tools:
                    raise ModelProviderError("Unexpected tool response")
                return result
        except (TimeoutError, httpx.TimeoutException):
            raise ModelProviderError("Model request timed out") from None
        except httpx.HTTPError:
            raise ModelProviderError("Model transport failed") from None
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            RecursionError,
        ):
            raise ModelProviderError("Invalid model protocol data") from None
