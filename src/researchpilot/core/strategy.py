from collections.abc import Callable
from typing import Protocol

from researchpilot.core.budget import RunBudget
from researchpilot.core.contracts import RunEvent, RunResult
from researchpilot.models.provider import ModelProvider
from researchpilot.tools.dispatcher import ToolDispatcher

type Emit = Callable[[RunEvent], None]


class ExecutionStrategy(Protocol):
    async def run(
        self,
        goal: str,
        provider: ModelProvider,
        dispatcher: ToolDispatcher,
        budget: RunBudget,
        emit: Emit,
    ) -> RunResult: ...
