import asyncio

import pytest
from pydantic import BaseModel, ValidationError

from researchpilot.core.budget import RunBudget
from researchpilot.core.contracts import ModelResponse, RunResult, ToolCall, ToolResult
from researchpilot.core.runtime import AgentRuntime
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.tools.registry import ToolRegistry, ToolSpec


class Args(BaseModel):
    a: int
    b: int


def fixture(*responses, **config):
    calls = []

    async def add(a, b):
        calls.append((a, b))
        return a + b

    registry = ToolRegistry()
    registry.register(ToolSpec("add", "Add two integers", Args, add))
    model = ScriptedFakeProvider(responses)
    return AgentRuntime(model, registry, **config), model, calls


def request(*ids, name="add"):
    return ModelResponse(
        content="",
        tool_calls=[ToolCall(id=i, name=name, arguments={"a": 2, "b": 3}) for i in ids],
    )


@pytest.mark.asyncio
async def test_react_overlaps_only_independent_safe_batch_in_call_order():
    second = asyncio.Event()

    async def calculate(a, b):
        if a == 2:
            await asyncio.wait_for(second.wait(), 0.5)
        else:
            second.set()
        return a + b

    registry = ToolRegistry()
    registry.register(ToolSpec("add", "add", Args, calculate, parallel_safe=True))
    batch = request("first", "second")
    batch.tool_calls[1].arguments["a"] = 4
    provider = ScriptedFakeProvider([batch, ModelResponse(content="done")])
    await AgentRuntime(provider, registry).run("two independent sums")
    tools = provider.requests[1][0][-2:]
    assert [x.tool_call_id for x in tools] == ["first", "second"]
    assert [ToolResult.model_validate_json(x.content).output for x in tools] == [5, 7]


@pytest.mark.asyncio
async def test_react_returns_tool_result_to_model():
    runtime, model, calls = fixture(request("r"), ModelResponse(content="5"))
    result = await runtime.run("2+3")
    assert result == RunResult(
        status="completed", answer="5", model_calls=2, tool_calls=1
    )
    assert calls == [(2, 3)]
    messages, tools = model.requests[1]
    assert [m.role for m in messages] == ["user", "assistant", "tool"]
    assert tools[0]["name"] == "add"
    assert messages[2].tool_call_id == "r"
    assert ToolResult.model_validate_json(messages[2].content).output == 5


@pytest.mark.asyncio
async def test_strategy_is_injectable():
    class Echo:
        async def run(self, goal, provider, dispatcher, budget, emit):
            return RunResult(
                status="completed", answer=goal, model_calls=0, tool_calls=0
            )

    runtime, model, _ = fixture(strategy=Echo())
    assert (await runtime.run("text")).answer == "text"
    assert not model.requests


@pytest.mark.asyncio
async def test_model_budget_stops_without_extra_request():
    runtime, model, _ = fixture(request("1"), budget=RunBudget(max_model_calls=1))
    assert (await runtime.run("test")).status == "budget_exhausted"
    assert len(model.requests) == 1


@pytest.mark.asyncio
async def test_tool_budget_stops_before_over_budget_batch():
    runtime, _, calls = fixture(request("1", "2"), budget=RunBudget(max_tool_calls=1))
    result = await runtime.run("test")
    assert result.status == "budget_exhausted" and result.tool_calls == 0
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("script", [(request("1", "1"),), (request("1"), request("1"))])
async def test_duplicate_ids_fail_before_replay(script):
    runtime, _, calls = fixture(*script)
    assert (await runtime.run("test")).status == "failed"
    assert len(calls) == len(script) - 1


@pytest.mark.asyncio
async def test_unknown_tool_is_returned_to_model_as_failure():
    runtime, model, _ = fixture(
        request("x", name="missing"), ModelResponse(content="retry")
    )
    await runtime.run("test")
    assert not ToolResult.model_validate_json(model.requests[1][0][-1].content).ok


@pytest.mark.asyncio
async def test_provider_error_yields_failed_run():
    result = await fixture()[0].run("test")
    assert result.status == "failed" and result.model_calls == 1 and not result.verified


@pytest.mark.asyncio
async def test_separate_runs_do_not_share_history_or_budget():
    runtime, model, _ = fixture(
        ModelResponse(content="a"),
        ModelResponse(content="b"),
        budget=RunBudget(max_model_calls=1),
    )
    results = await asyncio.gather(runtime.run("one"), runtime.run("two"))
    assert [r.model_calls for r in results] == [1, 1]
    assert [[m.content for m in messages] for messages, _ in model.requests] == [
        ["one"],
        ["two"],
    ]


def test_negative_budget_rejected():
    with pytest.raises(ValidationError):
        RunBudget(max_tool_calls=-1)
