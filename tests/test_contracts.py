from decimal import Decimal
from unittest.mock import MagicMock, Mock

import pytest
from pydantic import ValidationError

from researchpilot.core.contracts import (
    Message,
    ModelResponse,
    RunResult,
    ToolCall,
    ToolResult,
)


def test_tool_message_requires_call_id():
    with pytest.raises(ValidationError):
        Message(role="tool", content="5")


@pytest.mark.parametrize("call_id", ["", "  "])
def test_blank_call_id_cannot_identify_a_call(call_id):
    with pytest.raises(ValidationError):
        ToolCall(id=call_id, name="add", arguments={})
    with pytest.raises(ValidationError):
        ToolResult(call_id=call_id, ok=True)
    with pytest.raises(ValidationError):
        Message(role="tool", content="5", tool_call_id=call_id)


def test_failed_tool_result_requires_error():
    with pytest.raises(ValidationError):
        ToolResult(call_id="c1", ok=False)


@pytest.mark.parametrize(
    "fields",
    [
        {"ok": False, "error": "  "},
        {"ok": False, "error": "timeout", "output": 0},
        {"ok": True, "error": "timeout"},
        {"ok": "false", "error": "timeout"},
    ],
)
def test_tool_result_rejects_ambiguous_outcomes(fields):
    with pytest.raises(ValidationError):
        ToolResult(call_id="c1", **fields)


def test_failure_is_preserved_in_tool_message():
    failure = ToolResult(call_id="c1", ok=False, error="timeout")
    message = Message(role="tool", content=failure.model_dump_json(), tool_call_id="c1")
    assert ToolResult.model_validate_json(message.content).model_dump() == {
        "call_id": "c1",
        "ok": False,
        "output": None,
        "error": "timeout",
    }


def test_unknown_usage_is_none():
    response = ModelResponse(content="ready")
    assert response.input_tokens is None
    assert response.output_tokens is None
    assert ModelResponse(content="", input_tokens=0).input_tokens == 0


@pytest.mark.parametrize(
    "model,fields", [(Message, {"role": "assistant"}), (ModelResponse, {})]
)
def test_tool_calls_have_independent_defaults(model, fields):
    first = model(content="", **fields)
    second = model(content="", **fields)
    first.tool_calls.append(ToolCall(id="c1", name="add", arguments={"a": 2, "b": 3}))
    assert second.tool_calls == []


def test_nested_json_round_trips_through_calls_and_results():
    payload = {"items": [1, -2.5, True, None, {"字符": "你好🌍"}]}
    call = ToolCall(id="c1", name="echo", arguments=payload)
    result = ToolResult(call_id=call.id, ok=True, output=call.arguments)
    restored = ToolResult.model_validate_json(result.model_dump_json()).output
    assert restored == payload
    assert type(restored["items"][0]) is int
    assert type(restored["items"][1]) is float


@pytest.mark.parametrize("fake", [MagicMock, Mock])
def test_tool_call_rejects_objects_impersonating_floats(fake):
    with pytest.raises(ValidationError):
        ToolCall(id="c1", name="echo", arguments={"x": fake(spec=float)})


@pytest.mark.parametrize("fake", [MagicMock, Mock])
def test_tool_result_rejects_objects_impersonating_floats(fake):
    with pytest.raises(ValidationError):
        ToolResult(call_id="c1", ok=True, output=[fake(spec=float)])


@pytest.mark.parametrize(
    "model, fields",
    [
        (ToolCall, {"id": "c1", "name": "echo", "arguments": {"\ud800": 1}}),
        (ToolCall, {"id": "\ud800", "name": "echo", "arguments": {}}),
        (ToolResult, {"call_id": "c1", "ok": True, "output": [{"\udc00": 1}]}),
        (ToolResult, {"call_id": "c1", "ok": True, "output": {"x": ["\ud800"]}}),
        (ToolResult, {"call_id": "c1", "ok": False, "error": "\ud800"}),
        (Message, {"role": "user", "content": "\ud800"}),
        (ModelResponse, {"content": "\udc00"}),
        (
            RunResult,
            dict(status="failed", answer="\ud800", model_calls=1, tool_calls=0),
        ),
    ],
)
def test_contracts_reject_unencodable_text(model, fields):
    with pytest.raises(ValidationError):
        model(**fields)


@pytest.mark.parametrize(
    "invalid",
    [
        object(),
        Decimal("1.2"),
        (1, 2),
        {1: "key"},
        float("nan"),
        float("inf"),
        -float("inf"),
    ],
)
def test_only_finite_json_is_allowed_in_nested_payloads(invalid):
    payload = {"items": [{"value": invalid}]}
    with pytest.raises(ValidationError):
        ToolCall(id="c1", name="echo", arguments=payload)
    with pytest.raises(ValidationError):
        ToolResult(call_id="c1", ok=True, output=payload)


def test_nonfinite_numbers_are_rejected_on_json_input():
    with pytest.raises(ValidationError):
        ToolCall.model_validate_json(
            '{"id":"c1","name":"echo","arguments":{"x":[NaN]}}'
        )
    with pytest.raises(ValidationError):
        ToolResult.model_validate_json('{"call_id":"c1","ok":true,"output":[Infinity]}')


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        ModelResponse(content="", extra=object())


def test_nested_tool_call_is_revalidated_after_arguments_change():
    call = ToolCall(id="c1", name="echo", arguments={})
    call.arguments["value"] = object()
    with pytest.raises(ValidationError):
        ModelResponse(content="", tool_calls=[call])


@pytest.mark.parametrize("invalid", [-1, True, 1.5, "1"])
def test_usage_and_call_counts_require_nonnegative_integers(invalid):
    with pytest.raises(ValidationError):
        ModelResponse(content="", input_tokens=invalid)
    with pytest.raises(ValidationError):
        ModelResponse(content="", output_tokens=invalid)
    with pytest.raises(ValidationError):
        RunResult(status="failed", answer="", model_calls=invalid, tool_calls=0)
    with pytest.raises(ValidationError):
        RunResult(status="failed", answer="", model_calls=0, tool_calls=invalid)


@pytest.mark.parametrize("status", ["completed", "failed", "budget_exhausted"])
def test_run_cannot_claim_independent_verification(status):
    fields = dict(status=status, answer="", model_calls=1, tool_calls=0)
    result = RunResult(**fields)
    assert result.verified is False
    with pytest.raises(ValidationError):
        RunResult(**fields, verified=True)
    with pytest.raises(ValidationError):
        result.verified = True


def test_verified_requires_a_boolean():
    with pytest.raises(ValidationError):
        RunResult(status="failed", answer="", model_calls=0, tool_calls=0, verified=0)
