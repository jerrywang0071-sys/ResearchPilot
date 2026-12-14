"""Validated tool dispatch with explicit concurrency and cancellation boundaries."""

import asyncio
import math
from collections.abc import Sequence

from pydantic import ValidationError

from researchpilot.core.contracts import ToolCall, ToolResult
from researchpilot.tools.registry import ToolRegistry


class ToolError(Exception):
    """Only allow public error codes to cross the tool boundary."""

    def __init__(self, code: str):
        self.code = (
            code
            if code
            in {
                "permission_denied",
                "unsafe_path",
                "file_error",
                "file_too_large",
                "backend_unavailable",
                "command_failed",
                "timeout",
                "invalid_arguments",
            }
            else "handler_error"
        )
        super().__init__(self.code)


class ToolDispatcher:
    def __init__(self, registry: ToolRegistry, timeout_s: float) -> None:
        if (
            type(timeout_s) not in (int, float)
            or not math.isfinite(timeout_s)
            or timeout_s <= 0
        ):
            raise ValueError("Tool timeout must be finite and positive")
        self._registry = registry
        self._timeout_s = timeout_s

    def schemas(self) -> list[dict]:
        return self._registry.schemas()

    def must_stop(self, call: ToolCall, outcome: ToolResult) -> bool:
        if outcome.ok:
            return False
        if outcome.error in {"permission_denied", "unsafe_path"}:
            return True
        spec = self._registry.get(call.name)
        return bool(spec and spec.side_effects and outcome.error != "invalid_arguments")

    async def execute(self, call: ToolCall) -> ToolResult:
        def failure(code: str) -> ToolResult:
            return ToolResult(call_id=call.id, ok=False, error=code)

        spec = self._registry.get(call.name)
        if spec is None:
            return failure("unknown_tool")

        try:
            validated = ToolCall.model_validate(call)
            args = spec.args_model.model_validate(
                validated.arguments, strict=True, extra="forbid"
            )
        except Exception:
            return failure("invalid_arguments")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._timeout_s
        task = asyncio.current_task()
        initial_cancellations = task.cancelling()
        try:
            async with asyncio.timeout_at(deadline):
                output = await spec.handler(**dict(args))
        except TimeoutError:
            return failure("timeout")
        except ToolError as exc:
            return failure(exc.code)
        except Exception:
            return failure("handler_error")
        finally:
            # The timeout context removes its own cancellation, not the caller's.
            if task.cancelling() > initial_cancellations:
                raise asyncio.CancelledError

        # A handler can suppress its timeout or return without yielding.
        if loop.time() >= deadline:
            return failure("timeout")
        try:
            return ToolResult(call_id=call.id, ok=True, output=output)
        except ValidationError:
            return failure("invalid_output")

    def can_overlap(self, call: ToolCall) -> bool:
        spec = self._registry.get(call.name)
        return bool(
            spec
            and spec.parallel_safe
            and not spec.side_effects
            and spec.backend == "pure"
        )

    async def execute_many(self, calls: Sequence[ToolCall]) -> list[ToolResult]:
        results = []
        pending = []

        async def flush():
            if not pending:
                return
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(self.execute(call)) for call in pending]
            results.extend(task.result() for task in tasks)
            pending.clear()

        for call in calls:
            if self.can_overlap(call):
                pending.append(call)
            else:
                await flush()
                results.append(await self.execute(call))
        await flush()
        return results
