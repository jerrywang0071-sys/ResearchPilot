import asyncio

import pytest
from pydantic import BaseModel

from researchpilot.core.contracts import ToolCall, ToolResult
from researchpilot.tools.dispatcher import ToolDispatcher
from researchpilot.tools.registry import ToolRegistry, ToolSpec


class AddArgs(BaseModel):
    a: int
    b: int


async def add(*, a, b):
    return a + b


def registry_with(handler=add):
    registry = ToolRegistry()
    registry.register(ToolSpec("add", "Add integers", AddArgs, handler))
    return registry


def call(call_id="c1", name="add"):
    return ToolCall(id=call_id, name=name, arguments={"a": 2, "b": 3})


def test_duplicate_registration_rejected():
    registry = registry_with()
    with pytest.raises(ValueError):
        registry.register(ToolSpec("add", "replacement", AddArgs, add))
    assert registry.get("add").description == "Add integers"
    assert registry.get("missing") is None


def test_discovery_exposes_strict_parameter_schema_without_shared_state():
    registry = registry_with()
    dispatcher = ToolDispatcher(registry, timeout_s=1)
    (schema,) = dispatcher.schemas()
    assert schema["name"] == "add"
    assert schema["description"] == "Add integers"
    parameters = schema["parameters"]
    assert parameters["additionalProperties"] is False
    assert parameters["required"] == ["a", "b"]
    assert parameters["properties"]["a"]["type"] == "integer"
    parameters.clear()
    assert registry.schemas()[0]["parameters"]["required"] == ["a", "b"]


@pytest.mark.parametrize("timeout", [0, -1, True, float("inf"), float("nan")])
def test_timeout_must_be_finite_and_positive(timeout):
    with pytest.raises(ValueError):
        ToolDispatcher(registry_with(), timeout_s=timeout)


@pytest.mark.asyncio
async def test_valid_call_returns_output_and_id():
    result = await ToolDispatcher(registry_with(), timeout_s=1).execute(call())
    assert result == ToolResult(call_id="c1", ok=True, output=5)


@pytest.mark.asyncio
async def test_unknown_tool_returns_failure():
    dispatcher = ToolDispatcher(registry_with(), timeout_s=1)
    result = await dispatcher.execute(call(name="unknown"))
    assert result == ToolResult(call_id="c1", ok=False, error="unknown_tool")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    [{"a": 1}, {"a": 1, "b": 2, "c": 3}, {"a": "2", "b": 3}, {"a": True, "b": 3}],
)
async def test_invalid_args_do_not_call_handler(arguments):
    calls = []

    async def record(**kwargs):
        calls.append(kwargs)

    dispatcher = ToolDispatcher(registry_with(record), timeout_s=1)
    result = await dispatcher.execute(
        ToolCall(id="c1", name="add", arguments=arguments)
    )
    assert calls == []
    assert result == ToolResult(call_id="c1", ok=False, error="invalid_arguments")


@pytest.mark.asyncio
async def test_timeout_returns_failure():
    stopped = asyncio.Event()

    async def blocked(**kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    dispatcher = ToolDispatcher(registry_with(blocked), timeout_s=0.01)
    result = await asyncio.wait_for(dispatcher.execute(call()), timeout=1)
    assert stopped.is_set()
    assert result == ToolResult(call_id="c1", ok=False, error="timeout")


@pytest.mark.asyncio
async def test_swallowing_timeout_cannot_produce_success():
    async def stubborn(**kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return 5

    dispatcher = ToolDispatcher(registry_with(stubborn), timeout_s=0.01)
    result = await asyncio.wait_for(dispatcher.execute(call()), timeout=1)
    assert result == ToolResult(call_id="c1", ok=False, error="timeout")


@pytest.mark.asyncio
async def test_handler_error_returns_failure():
    async def fail(**kwargs):
        raise RuntimeError("private information")

    result = await ToolDispatcher(registry_with(fail), timeout_s=1).execute(call())
    assert result == ToolResult(call_id="c1", ok=False, error="handler_error")


@pytest.mark.asyncio
async def test_invalid_output_returns_failure():
    async def bad_output(**kwargs):
        return {"value": float("nan")}

    result = await ToolDispatcher(registry_with(bad_output), timeout_s=1).execute(
        call()
    )
    assert result == ToolResult(call_id="c1", ok=False, error="invalid_output")


@pytest.mark.asyncio
@pytest.mark.parametrize("suppress", [False, True])
async def test_cancelled_execution_propagates_cancellation(suppress):
    started = asyncio.Event()

    async def blocked(**kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if suppress:
                return 5
            raise

    dispatcher = ToolDispatcher(registry_with(blocked), timeout_s=5)
    task = asyncio.create_task(dispatcher.execute(call()))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_execute_many_preserves_order_and_continues_after_failure():
    events = []

    async def record(a, b):
        events.append(("start", a))
        await asyncio.sleep(0)
        events.append(("end", a))
        return a + b

    dispatcher = ToolDispatcher(registry_with(record), timeout_s=1)
    results = await dispatcher.execute_many(
        [
            call(),
            call("c2", "missing"),
            ToolCall(id="c3", name="add", arguments={"a": 4, "b": 5}),
        ]
    )
    assert events == [("start", 2), ("end", 2), ("start", 4), ("end", 4)]
    assert [(r.call_id, r.ok, r.output) for r in results] == [
        ("c1", True, 5),
        ("c2", False, None),
        ("c3", True, 9),
    ]
