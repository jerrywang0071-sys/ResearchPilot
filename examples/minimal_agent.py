"""Run a deterministic two-turn interaction without external services."""

import asyncio

from pydantic import BaseModel
from researchpilot import AgentRuntime, ToolRegistry, ToolSpec
from researchpilot.core.contracts import ModelResponse, ToolCall
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.telemetry.events import EventCollector


class Numbers(BaseModel):
    a: int
    b: int


async def add(a: int, b: int) -> int:
    return a + b


async def main():
    registry = ToolRegistry()
    registry.register(ToolSpec("add", "Add two integers", Numbers, add))
    provider = ScriptedFakeProvider(
        [
            ModelResponse(
                content="",
                tool_calls=[ToolCall(id="sum", name="add", arguments={"a": 2, "b": 3})],
            ),
            ModelResponse(content="5"),
        ]
    )
    events = EventCollector()
    result = await AgentRuntime(provider, registry, emit=events.emit).run("2 + 3")
    for event in events.snapshot():
        print(event.seq, event.kind, event.data)
    print(result)


if __name__ == "__main__":
    asyncio.run(main())
