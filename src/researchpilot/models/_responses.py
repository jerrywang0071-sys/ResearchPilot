"""Stateless Responses transport. Keep encrypted items out of application history."""

from collections.abc import Callable, Sequence
from hashlib import sha256

import httpx

from researchpilot.core.contracts import Message, ModelResponse, ToolCall
from researchpilot.models._protocols import encode, output_limit, parse_object
from researchpilot.models._stream import _emit, _events
from researchpilot.models.provider import ModelProviderError


def _key(message: Message) -> bytes:
    # Bind opaque items to the exact assistant text, arguments and ordered call IDs.
    return sha256(message.model_dump_json().encode()).digest()


async def _complete(response: httpx.Response, on_delta: Callable | None) -> dict:
    if on_delta is None:
        return parse_object(await response.aread())
    async for raw in _events(response):
        event = parse_object(raw)
        kind = event["type"]
        if kind == "response.incomplete":
            _check_limit(event.get("response") or {})
        if kind in {"response.failed", "response.incomplete", "error"} or event.get(
            "error"
        ):
            raise ModelProviderError("Responses stream failed")
        if kind == "response.output_text.delta":
            _emit(event["delta"], on_delta)
        if kind == "response.completed":
            # Partial function argument deltas never authorize a tool call.
            return event["response"]
    raise ModelProviderError("Incomplete Responses stream")


def _check_limit(data):
    if (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens":
        raise output_limit("responses", data.get("usage"))


class ResponsesProtocol:
    """One instance per provider, scoped to a single active task."""

    def __init__(self):
        self._turn = None
        self._replay = {}

    def encode(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict],
        *,
        model: str,
        max_tokens: int,
        effort: str | None,
        stream: bool,
    ) -> dict:
        # Reuse the existing strict validation of tools and result pairing.
        validated = encode("openai", messages, tools)
        start = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
        turn = (model, _key(messages[start]))
        if turn != self._turn or start < 0 or messages[-1].role != "tool":
            self._replay.clear()
        self._turn = turn

        items = []
        for i, (message, entry) in enumerate(
            zip(messages, validated["messages"], strict=True)
        ):
            if message.role == "tool":
                items.append(
                    dict(
                        type="function_call_output",
                        call_id=message.tool_call_id,
                        output=message.content,
                    )
                )
                continue
            if message.tool_calls and i > start:
                batch = self._replay.get(_key(message))
                if batch:
                    items.extend(batch)
                    continue
            if message.content or not message.tool_calls:
                items.append(dict(role=message.role, content=message.content))
            for call in entry.get("tool_calls", []):
                items.append(
                    dict(type="function_call", call_id=call["id"], **call["function"])
                )

        body = dict(
            model=model,
            input=items,
            store=False,
            include=["reasoning.encrypted_content"],
            stream=stream,
            max_output_tokens=max_tokens,
        )
        if effort is not None:
            body["reasoning"] = {"effort": effort}
        if tools:
            body["tools"] = [
                dict(type="function", strict=False, **tool["function"])
                for tool in validated["tools"]
            ]
        return body

    async def decode(
        self, response: httpx.Response, on_delta: Callable[[str], None] | None
    ) -> ModelResponse:
        try:
            data = await _complete(response, on_delta)
            return self._parse(data)
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            self._replay.clear()
            raise ModelProviderError("Malformed Responses data") from None
        except ModelProviderError:
            self._replay.clear()
            raise

    def _parse(self, data: dict) -> ModelResponse:
        _check_limit(data)
        if (
            data["status"] != "completed"
            or data.get("error") is not None
            or data.get("incomplete_details") is not None
            or not isinstance(data["output"], list)
        ):
            raise ModelProviderError("Incomplete Responses output")

        calls, text, replay = [], [], []
        for item in data["output"]:
            kind = item["type"]
            status = item.get("status", "completed")
            if status != "completed" and not (kind == "reasoning" and status is None):
                raise ModelProviderError("Incomplete Responses item")
            if kind == "reasoning":
                cipher = item.get("encrypted_content")
                if cipher:
                    if not isinstance(cipher, str):
                        raise ValueError("Invalid encrypted item")
                    opaque = dict(type=kind, encrypted_content=cipher, summary=[])
                    if item.get("id"):
                        opaque["id"] = item["id"]
                    replay.append(opaque)
            elif kind == "function_call":
                call = ToolCall(
                    id=item["call_id"],
                    name=item["name"],
                    arguments=parse_object(item["arguments"]),
                )
                calls.append(call)
                replay.append(
                    dict(
                        type=kind,
                        call_id=call.id,
                        name=call.name,
                        arguments=item["arguments"],
                    )
                )
            elif kind == "message" and item["role"] == "assistant":
                parts = []
                for part in item["content"]:
                    if part["type"] != "output_text":
                        raise ModelProviderError("Unsupported Responses content")
                    parts.append(part["text"])
                segment = "".join(parts)
                text.append(segment)
                msg = dict(role="assistant", content=segment)
                if item.get("phase") in {"commentary", "final_answer"}:
                    msg["phase"] = item["phase"]
                replay.append(msg)
            else:
                raise ModelProviderError("Unsupported Responses item")

        content = "".join(text)
        if not (content or calls) or len({c.id for c in calls}) != len(calls):
            raise ModelProviderError("Empty response or duplicate tool call")
        usage = data.get("usage")
        if usage is None:
            usage = {}
        if not isinstance(usage, dict):
            raise ValueError("Invalid usage")
        result = ModelResponse(
            content=content,
            tool_calls=calls,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            cached_tokens=(usage.get("input_tokens_details") or {}).get(
                "cached_tokens"
            ),
        )
        if calls:
            assistant = Message(role="assistant", content=content, tool_calls=calls)
            self._replay[_key(assistant)] = replay
        else:
            self._replay.clear()
        return result
