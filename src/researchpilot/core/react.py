import asyncio
from itertools import count
from uuid import uuid4

from researchpilot.core.budget import RunBudget
from researchpilot.core.contracts import Message, ModelResponse, RunResult, RunEvent
from researchpilot.core.strategy import Emit
from researchpilot.models.provider import ModelOutputLimit, ModelProvider
from researchpilot.tools.dispatcher import ToolDispatcher


class ReActStrategy:
    def __init__(self, *, read_policy=None):
        self.read_policy = read_policy

    async def run(
        self,
        goal: str,
        provider: ModelProvider,
        dispatcher: ToolDispatcher,
        budget: RunBudget,
        emit: Emit,
    ) -> RunResult:
        history = [Message(role="user", content=goal)]
        used_ids = set()
        models = tools = 0
        run_id, seq = uuid4().hex, count(1)

        def record(kind, **data):
            emit(RunEvent(run_id=run_id, seq=next(seq), kind=kind, data=data))

        def finish(status, answer=""):
            result = RunResult(
                status=status, answer=answer, model_calls=models, tool_calls=tools
            )
            record("run.finished", status=status, model_calls=models, tool_calls=tools)
            return result

        record("run.started")
        try:
            while budget.max_model_calls is None or models < budget.max_model_calls:
                messages, schemas = history, dispatcher.schemas()
                if self.read_policy is not None:
                    messages, schemas = self.read_policy.prepare(history, schemas)
                models += 1
                record("model.requested", turn=models)
                try:
                    reply = ModelResponse.model_validate(
                        await provider.complete(
                            [m.model_copy(deep=True) for m in messages],
                            schemas,
                        )
                    )
                except ModelOutputLimit as exc:
                    record(
                        "model.responded",
                        input_tokens=exc.input_tokens,
                        output_tokens=exc.output_tokens,
                        output_limited=True,
                    )
                    return finish("failed", "model_output_limit")
                except Exception as exc:
                    status = getattr(exc, "status_code", None)
                    if type(status) is int and 400 <= status <= 599:
                        return finish("failed", f"model_http_{status}")
                    return finish("failed", "model_error")
                record(
                    "model.responded",
                    input_tokens=reply.input_tokens,
                    output_tokens=reply.output_tokens,
                )
                calls = reply.tool_calls
                if not calls:
                    if self.read_policy is not None:
                        self.read_policy.finish()
                    return finish("completed", reply.content)
                if self.read_policy is not None and not schemas:
                    return finish("failed", "tools_after_close")
                ids = {call.id for call in calls}
                if len(ids) != len(calls) or ids & used_ids:
                    return finish("failed", "duplicate_call_id")
                if (
                    budget.max_tool_calls is not None
                    and tools + len(calls) > budget.max_tool_calls
                ):
                    return finish("budget_exhausted")
                used_ids.update(ids)
                if self.read_policy is not None:
                    calls = self.read_policy.select(calls)
                    if not calls:
                        continue
                history.append(
                    Message(role="assistant", content=reply.content, tool_calls=calls)
                )
                parallel = len(calls) > 1 and all(
                    dispatcher.can_overlap(c) for c in calls
                )
                if parallel:
                    for call in calls:
                        tools += 1
                        record("tool.requested", call_id=call.id, name=call.name)
                    outcomes = await dispatcher.execute_many(calls)
                for i, call in enumerate(calls):
                    if parallel:
                        outcome = outcomes[i]
                    else:
                        tools += 1
                        record("tool.requested", call_id=call.id, name=call.name)
                        outcome = await dispatcher.execute(call)
                    record(
                        "tool.completed",
                        call_id=call.id,
                        ok=outcome.ok,
                        error=outcome.error,
                    )
                    history.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            content=outcome.model_dump_json(),
                        )
                    )
                    if dispatcher.must_stop(call, outcome):
                        return finish("failed", outcome.error)
            return finish("budget_exhausted")
        except asyncio.CancelledError:
            record(
                "run.finished", status="cancelled", model_calls=models, tool_calls=tools
            )
            raise
