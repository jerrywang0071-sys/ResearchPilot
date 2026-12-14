from researchpilot.core.budget import RunBudget
from researchpilot.core.contracts import RunResult
from researchpilot.core.react import ReActStrategy
from researchpilot.core.strategy import Emit, ExecutionStrategy
from researchpilot.models.provider import ModelProvider
from researchpilot.tools.dispatcher import ToolDispatcher
from researchpilot.tools.registry import ToolRegistry


class AgentRuntime:
    def __init__(
        self,
        provider: ModelProvider,
        registry: ToolRegistry,
        strategy: ExecutionStrategy | None = None,
        budget: RunBudget | None = None,
        emit: Emit | None = None,
        *,
        timeout_s: float = 30,
    ):
        self.provider = provider
        self.dispatcher = ToolDispatcher(registry, timeout_s)
        self.strategy = strategy if strategy is not None else ReActStrategy()
        self.budget = budget if budget is not None else RunBudget()
        self.emit = emit if emit is not None else lambda event: None

    async def run(self, goal: str) -> RunResult:
        return await self.strategy.run(
            goal, self.provider, self.dispatcher, self.budget, self.emit
        )
