import asyncio
import runpy
from pathlib import Path

import pytest

from researchpilot import AgentRuntime, ReActStrategy, RunBudget, ToolRegistry
from researchpilot.telemetry.events import EventCollector
from researchpilot.core.contracts import ModelResponse
from researchpilot.models.fake import ScriptedFakeProvider
from test_runtime import fixture, request


@pytest.mark.asyncio
async def test_trace_has_ordered_events_and_matching_call_id():
    events = EventCollector()
    agent, _, _ = fixture(
        request("add-1"), ModelResponse(content="5"), emit=events.emit
    )
    await agent.run("private request")
    trace = events.snapshot()
    assert [e.kind for e in trace] == [
        "run.started",
        "model.requested",
        "model.responded",
        "tool.requested",
        "tool.completed",
        "model.requested",
        "model.responded",
        "run.finished",
    ]
    assert [e.seq for e in trace] == list(range(1, 9))
    assert len({e.run_id for e in trace}) == 1
    assert trace[3].data["call_id"] == trace[4].data["call_id"] == "add-1"
    assert "private request" not in repr(trace)
    trace[3].data.clear()
    assert events.snapshot()[3].data["call_id"] == "add-1"


@pytest.mark.asyncio
async def test_budget_exhaustion_has_terminal_event():
    recorder = EventCollector()
    agent = AgentRuntime(
        ScriptedFakeProvider([]),
        ToolRegistry(),
        ReActStrategy(),
        RunBudget(max_model_calls=0),
        recorder.emit,
    )
    await agent.run("go")
    assert recorder.snapshot()[-1].data["status"] == "budget_exhausted"


@pytest.mark.asyncio
async def test_cancel_records_terminal_event():
    recorder = EventCollector()
    started = asyncio.Event()

    class Slow:
        async def complete(self, messages, tools):
            started.set()
            await asyncio.Event().wait()

    agent = AgentRuntime(Slow(), ToolRegistry(), emit=recorder.emit)
    task = asyncio.create_task(agent.run("stop"))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert recorder.snapshot()[-1].data["status"] == "cancelled"


def test_minimal_example_does_not_need_external_services(capsys):
    runpy.run_path(
        str(Path(__file__).parents[1] / "examples/minimal_agent.py"),
        run_name="__main__",
    )
    output = capsys.readouterr().out
    for piece in ("answer='5'", "model_calls=2", "tool_calls=1", "verified=False"):
        assert piece in output
