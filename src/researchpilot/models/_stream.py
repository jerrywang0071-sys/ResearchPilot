"""Reassemble SSE frames into complete responses before exposing any tool call."""

from collections.abc import AsyncIterator, Callable

import httpx

from researchpilot.models._protocols import output_limit, parse_object, tool_parts
from researchpilot.models.provider import ModelProviderError


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    # httpx.aiter_lines() silently replaces invalid UTF-8, even in tool arguments.
    buffer = bytearray()
    fields = []
    async for chunk in response.aiter_bytes():
        buffer.extend(chunk)
        lines = buffer.split(b"\n")
        buffer = lines.pop()
        for raw in lines:
            line = raw.decode("utf-8").removesuffix("\r")
            if not line and fields:
                yield "\n".join(fields)
                fields.clear()
            elif line.startswith("data:"):
                fields.append(line[5:].removeprefix(" "))
    raise ModelProviderError("Incomplete model stream")


def _index(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Invalid stream index")
    return value


def _emit(text: str, callback: Callable[[str], None]) -> None:
    if not isinstance(text, str):
        raise ValueError("Invalid text delta")
    if text:
        text.encode("utf-8")
        callback(text)


async def openai_stream(
    response: httpx.Response,
    callback: Callable[[str], None],
    *,
    gemini: bool = False,
    deepseek: bool = False,
    compatible: str | None = None,
    unindexed: bool = False,
) -> dict:
    text, calls, replay = [], [], []
    reason, usage = None, None
    async for raw in _events(response):
        if raw == "[DONE]":
            message = {
                "role": "assistant",
                "content": "".join(text),
                "tool_calls": calls,
            }
            if calls and replay:
                message["reasoning_content"] = "".join(replay)
            return {
                "choices": [{"message": message, "finish_reason": reason}],
                "usage": usage,
            }
        event = parse_object(raw)
        if "error" in event:
            raise ModelProviderError("Model stream error")
        if event.get("usage") is not None:
            usage = event["usage"]
        if not event["choices"] and usage is not None:
            continue
        (choice,) = event["choices"]
        if reason is not None or _index(choice["index"]) != 0:
            raise ValueError("Unexpected choice")
        if choice.get("finish_reason") == "length":
            raise output_limit("openai", usage)
        delta = choice["delta"]
        if (
            delta.get("role", "assistant") != "assistant"
            or delta.get("refusal")
            or delta.get("function_call")
        ):
            raise ModelProviderError("Unsupported model response")
        if delta.get("content") is not None:
            _emit(delta["content"], callback)
            text.append(delta["content"])
        if (
            (deepseek or compatible)
            and not gemini
            and delta.get("reasoning_content") is not None
        ):
            fragment = delta["reasoning_content"]
            if not isinstance(fragment, str):
                raise ValueError(
                    "Invalid DeepSeek replay fragment"
                    if deepseek
                    else "Invalid reasoning replay fragment"
                )
            replay.append(fragment)
        for part in tool_parts(delta):
            # Some providers send complete, unindexed calls. Never guess a fragment's owner.
            if (gemini or unindexed) and "index" not in part and part.get("id"):
                index = len(calls)
            else:
                index = _index(part["index"])
            fn = part["function"]
            if index == len(calls):
                calls.append(
                    {
                        "type": part["type"],
                        "id": part["id"],
                        "function": {"name": fn["name"], "arguments": ""},
                    }
                )
            elif part.get("id") or fn.get("name"):
                raise ValueError("Repeated tool metadata")
            if gemini and part.get("extra_content"):
                calls[index]["extra_content"] = part["extra_content"]
            calls[index]["function"]["arguments"] += fn.get("arguments", "")
        reason = choice.get("finish_reason")


async def anthropic_stream(
    response: httpx.Response, callback: Callable[[str], None], *, claude: bool = False
) -> dict:
    blocks, active, usage, inputs = [], {}, {}, {}
    started, reason = False, None
    delta_outputs = None
    async for raw in _events(response):
        event = parse_object(raw)
        kind = event["type"]
        if kind == "ping":
            continue
        if kind == "message_start" and not started:
            message = event["message"]
            if message["role"] != "assistant":
                raise ValueError("Invalid role")
            usage.update(message.get("usage", {}))
            started = True
        elif not started:
            raise ValueError("Missing message start")
        elif kind == "message_stop" and not active:
            for index, raw_input in inputs.items():
                blocks[index]["input"] = parse_object(raw_input)
            return {
                "role": "assistant",
                "content": blocks,
                "stop_reason": reason,
                "usage": usage,
            }
        elif kind == "message_delta" and not active:
            final = event.get("usage")
            if isinstance(final, dict):
                delta_outputs = final.get("output_tokens", delta_outputs)
            if event["delta"].get("stop_reason") == "max_tokens":
                if isinstance(final, dict):
                    usage.update(final)
                # message_start may report a single initial token, not the total.
                usage["output_tokens"] = delta_outputs
                raise output_limit("anthropic", usage)
            usage.update(event.get("usage", {}))
            if event["delta"].get("stop_reason") is not None:
                reason = event["delta"]["stop_reason"]
        elif kind == "content_block_start" and reason is None:
            index = _index(event["index"])
            if index != len(blocks):
                raise ValueError("Unexpected block index")
            block = event["content_block"]
            if block["type"] == "text":
                _emit(block["text"], callback)
            elif claude and block["type"] in ("thinking", "redacted_thinking"):
                # A redacted block arrives complete. Neither kind is public text.
                if block["type"] == "thinking" and block.get("signature", "") != "":
                    raise ValueError("Unexpected initial thinking signature")
            elif block["type"] != "tool_use":
                raise ValueError("Unsupported stream block")
            blocks.append(block)
            active[index] = []
        elif kind == "content_block_delta":
            index = _index(event["index"])
            parts = active[index]
            block = blocks[index]
            delta = event["delta"]
            if block["type"] == "text" and delta["type"] == "text_delta":
                _emit(delta["text"], callback)
                parts.append(delta["text"])
            elif block["type"] == "tool_use" and delta["type"] == "input_json_delta":
                parts.append(delta["partial_json"])
            elif block["type"] == "thinking" and not block.get("signature"):
                if delta["type"] == "thinking_delta":
                    parts.append(delta["thinking"])
                elif delta["type"] == "signature_delta":
                    signature = delta["signature"]
                    if not isinstance(signature, str) or not signature.strip():
                        raise ValueError("Invalid Claude thinking signature")
                    block["signature"] = signature
                else:
                    raise ValueError("Unexpected thinking delta")
            else:
                raise ValueError("Unexpected block delta")
        elif kind == "content_block_stop":
            index = _index(event["index"])
            parts = "".join(active.pop(index))
            block = blocks[index]
            if block["type"] == "text":
                block["text"] += parts
            elif block["type"] == "thinking":
                # Validate the completed signature in decode, after the stream
                # has had a chance to report max_tokens and its final usage.
                block["thinking"] += parts
            elif parts:
                if block.get("input"):
                    raise ValueError("Repeated tool input")
                inputs[index] = parts
        else:
            raise ModelProviderError("Unexpected model stream event")
