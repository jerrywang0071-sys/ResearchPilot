"""Conversion between local messages and the two supported wire formats."""

import json
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from researchpilot.core.contracts import (
    JsonValue,
    Message,
    ModelResponse,
    ToolCall,
    ToolResult,
    _NonBlank,
    _Text,
)
from researchpilot.models.provider import ModelOutputLimit, ModelProviderError


class _ToolSchema(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: _NonBlank
    description: _Text
    parameters: dict[_Text, JsonValue]


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def parse_object(raw: str | bytes) -> dict:
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    return data


def _openai_call(call: ToolCall, gemini: bool) -> dict:
    payload = {
        "id": call.id,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": json.dumps(call.arguments, ensure_ascii=False),
        },
    }
    if gemini and call.google_signature:
        payload["extra_content"] = {
            "google": {"thought_signature": call.google_signature}
        }
    return payload


def _tool_result(message: Message) -> dict:
    block = {
        "type": "tool_result",
        "tool_use_id": message.tool_call_id,
        "content": message.content,
    }
    try:
        result = ToolResult.model_validate_json(message.content)
    except ValidationError:
        return block  # Plain text tool output from an SDK caller.
    if result.call_id != message.tool_call_id:
        raise ValueError("Tool result ID mismatch")
    if not result.ok:
        block["is_error"] = True
    return block


def _anthropic_parts(blocks: list, claude: bool) -> tuple[str, list[ToolCall]]:
    text, calls = [], []
    for block in blocks:
        kind = block["type"]
        if kind == "text":
            text.append(block["text"])
        elif kind == "tool_use":
            calls.append(
                ToolCall(id=block["id"], name=block["name"], arguments=block["input"])
            )
        elif claude and kind in ("thinking", "redacted_thinking"):
            opaque = block.get("data" if kind == "redacted_thinking" else "signature")
            if not isinstance(opaque, str) or not opaque.strip():
                raise ValueError("Missing Claude thinking payload")
            opaque.encode("utf-8")
            if kind == "thinking":
                # With display=omitted the signed text is the empty string.
                if not isinstance(block.get("thinking"), str):
                    raise ValueError("Invalid Claude thinking block")
                block["thinking"].encode("utf-8")
        else:
            raise ValueError("Unsupported content block")
    return "".join(text), calls


def _anthropic_blocks(msg: Message, replay: bool) -> list:
    secret = msg.tool_calls[0].anthropic_replay
    if replay and secret is not None:
        blocks = parse_object(secret.get_secret_value())["content"]
        text, calls = _anthropic_parts(blocks, True)
        # ContextProvider can redact text and arguments before a cloud request.
        # Never restore the original batch over those edits.
        if text == msg.content and [c.model_dump_json() for c in calls] == [
            c.model_dump_json() for c in msg.tool_calls
        ]:
            return blocks
    blocks = [{"type": "text", "text": msg.content}] if msg.content else []
    blocks.extend(
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
        for c in msg.tool_calls
    )
    return blocks


def encode(
    protocol: str,
    messages: Sequence[Message],
    tools: Sequence[dict],
    *,
    gemini: bool = False,
    deepseek: bool = False,
    claude: bool = False,
    compatible: str | None = None,
) -> dict:
    anthropic = protocol == "anthropic"
    history, system = [], []
    pending = set()
    for source in messages:
        msg = Message.model_validate(source)
        if msg.role == "tool":
            pending.remove(msg.tool_call_id)
            if anthropic:
                if history[-1]["role"] == "assistant":
                    history.append({"role": "user", "content": []})
                history[-1]["content"].append(_tool_result(msg))
            else:
                history.append(
                    {
                        "role": "tool",
                        "content": msg.content,
                        "tool_call_id": msg.tool_call_id,
                    }
                )
            continue
        if pending or msg.tool_call_id is not None:
            raise ValueError("Unpaired tool result")
        entry = {"role": msg.role, "content": msg.content}
        if msg.tool_calls:
            pending = {c.id for c in msg.tool_calls}
            if msg.role != "assistant" or len(pending) != len(msg.tool_calls):
                raise ValueError("Invalid tool calls")
            if anthropic:
                entry["content"] = _anthropic_blocks(msg, claude and bool(tools))
            else:
                entry["tool_calls"] = [_openai_call(c, gemini) for c in msg.tool_calls]
                if protocol == "openai" and not gemini and tools:
                    first = msg.tool_calls[0]
                    replay = first.deepseek_replay if deepseek else None
                    if (
                        compatible
                        and first.compatible_replay
                        and first.compatible_replay[0] == compatible
                    ):
                        replay = first.compatible_replay[1]
                    if replay is not None:
                        entry["reasoning_content"] = replay.get_secret_value()
        if anthropic and msg.role == "system":
            if history:
                raise ValueError("System instructions must precede the conversation")
            system.append(msg.content)
        else:
            history.append(entry)
    if pending or not history:
        raise ValueError("Incomplete request")
    payload = {"messages": history}
    if system:
        payload["system"] = "\n\n".join(system)
    if tools:
        specs = [_ToolSchema.model_validate(tool) for tool in tools]
        if anthropic:
            payload["tools"] = [
                {
                    "name": s.name,
                    "description": s.description,
                    "input_schema": s.parameters,
                }
                for s in specs
            ]
        else:
            payload["tools"] = [
                {"type": "function", "function": s.model_dump()} for s in specs
            ]
    return payload


def _function(call: dict, gemini: bool) -> ToolCall:
    if call["type"] != "function":
        raise ValueError("Unsupported tool type")
    function = call["function"]
    signature = None
    if gemini:
        signature = (
            (call.get("extra_content") or {}).get("google", {}).get("thought_signature")
        )
    return ToolCall(
        id=call["id"],
        name=function["name"],
        arguments=parse_object(function["arguments"]),
        google_signature=signature,
    )


def _inputs(usage: dict) -> int | None:
    if usage.get("input_tokens") is None:
        return None
    counts = [
        usage.get(k, 0)
        for k in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    ]
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError("Invalid token usage")
    return sum(counts)


def output_limit(protocol: str, usage) -> ModelOutputLimit:
    """Invalid or missing counters must not turn truncation into a retryable error."""
    if not isinstance(usage, dict):
        usage = {}
    if protocol == "anthropic":
        try:
            inputs = _inputs(usage)
        except ValueError:
            inputs = None
        outputs = usage.get("output_tokens")
        cached = usage.get("cache_read_input_tokens")
    else:
        chat = protocol == "openai"
        inputs = usage.get("prompt_tokens" if chat else "input_tokens")
        outputs = usage.get("completion_tokens" if chat else "output_tokens")
        details = usage.get("prompt_tokens_details" if chat else "input_tokens_details")
        cached = usage.get("prompt_cache_hit_tokens") if chat else None
        if isinstance(details, dict):
            cached = details.get("cached_tokens", cached)
    return ModelOutputLimit(
        "Model output truncated",
        input_tokens=inputs,
        output_tokens=outputs,
        cached_tokens=cached,
    )


def tool_parts(message: dict) -> list:
    raw = message.get("tool_calls")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("Invalid tool calls")
    return raw


def decode(
    protocol: str,
    data: dict,
    *,
    gemini: bool = False,
    deepseek: bool = False,
    claude: bool = False,
    compatible: str | None = None,
) -> ModelResponse:
    usage = data.get("usage")
    if usage is None:
        usage = {}
    if "error" in data:
        raise ModelProviderError("Model returned an error")
    if protocol == "openai":
        (choice,) = data["choices"]
        if choice.get("finish_reason") == "length":
            raise output_limit(protocol, usage)
    elif data.get("stop_reason") == "max_tokens":
        raise output_limit(protocol, usage)
    if not isinstance(usage, dict):
        raise ValueError("Invalid usage")
    if protocol == "openai":
        message = choice["message"]
        if message.get("refusal") or message.get("function_call"):
            raise ModelProviderError("Unsupported model response")
        calls = [_function(c, gemini) for c in tool_parts(message)]
        if (
            (deepseek or compatible in ("kimi", "glm"))
            and not gemini
            and calls
            and message.get("reasoning_content") is not None
        ):
            # One value per assistant tool batch. Only the first call carries it.
            replay = message["reasoning_content"]
            if not isinstance(replay, str):
                raise ValueError(
                    "Invalid DeepSeek replay data"
                    if deepseek
                    else "Invalid reasoning replay data"
                )
            replay.encode("utf-8")
            calls[0] = calls[0].model_copy(
                update={"deepseek_replay": SecretStr(replay)}
                if deepseek
                else {"compatible_replay": (compatible, SecretStr(replay))}
            )
        content = message.get("content")
        if content is None and calls:
            content = ""
        reason = choice["finish_reason"]
        if gemini and calls and reason == "stop":
            # Google's compatibility endpoint can send 'stop' after a tool batch.
            reason = "tool_calls"
        expected = "tool_calls" if calls else "stop"
        inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        cached = (usage.get("prompt_tokens_details") or {}).get(
            "cached_tokens", usage.get("prompt_cache_hit_tokens")
        )
    else:
        message = data
        content, calls = _anthropic_parts(data["content"], claude)
        if claude and calls:
            # One in-memory copy preserves interleaved text, signatures and tools.
            replay = json.dumps(
                {"content": data["content"]}, ensure_ascii=False, allow_nan=False
            )
            calls[0] = calls[0].model_copy(
                update={"anthropic_replay": SecretStr(replay)}
            )
        reason = data["stop_reason"]
        expected = "tool_use" if calls else "end_turn"
        inputs, outputs = _inputs(usage), usage.get("output_tokens")
        cached = usage.get("cache_read_input_tokens")
    if message["role"] != "assistant" or reason != expected or not (content or calls):
        raise ModelProviderError("Incomplete model response")
    if len({c.id for c in calls}) != len(calls):
        raise ModelProviderError("Duplicate tool call ID")
    return ModelResponse(
        content=content,
        tool_calls=calls,
        input_tokens=inputs,
        output_tokens=outputs,
        cached_tokens=cached,
    )
